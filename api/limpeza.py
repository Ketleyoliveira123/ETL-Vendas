"""Limpeza segura das áreas temporárias abandonadas: pré-validação (P4.5.6) e execução (P5.6).

As duas limpezas seguem as mesmas garantias; as diferenças da execução estão no fim deste
texto ("Áreas de execução").

Pré-validação (`limpar_areas_abandonadas`):

A pré-validação trabalha em `runs/<upload>/.pre-<uuid4>/` e remove a área ao terminar.
Um processo morto (ou uma remoção que falhou) deixa a área para trás. Esta limpeza as
remove, com estas garantias:

1. só roda com a trava GLOBAL em mãos (`trava`): as áreas nascem apenas dentro de
   `pre_validar_upload`, sob essa mesma trava; com ela, nenhuma pré-validação está ativa
   em nenhuma instância. A posse é reconferida (`trava.verificar()`) imediatamente antes
   de cada remoção; perdida a posse, a limpeza para;
2. só considera caminhos EXATAMENTE `runs/<uuid4>/.pre-<uuid4>`, em que o upload está
   registrado no app_meta, a área é um diretório de verdade e nada nela é link, junction ou
   outro ponto de reanálise (a pré-validação nunca cria um), e o primeiro nível contém só
   o que a pré-validação cria (`raw`, `trabalho`);
3. idade mínima de 24 h, medida pela modificação MAIS RECENTE em toda a árvore (não só a
   do diretório); data no futuro não conta como antiga;
4. nunca levanta: cada área é tratada à parte, e qualquer falha é registrada no log e
   ignorada. Uma remoção parcial muda a data da área, que só volta a ser candidata 24 h
   depois;
5. no máximo `MAXIMO_POR_CHAMADA` remoções por chamada, para não alongar a requisição.

Não roda na subida da aplicação. Nunca toca nos originais (`raw/` do upload), nas pastas
`.parcial-` do upload nem em nada fora de `runs/<uuid4>/`.

Limite conhecido (registrado): um dono que perdeu a trava e ficou parado mais de 24 h sem
escrever teria a área removida; ao voltar, falharia ao ler a própria cópia, e o fencing da
trava impede que ele grave qualquer desfecho. Os originais não são afetados.

Áreas de execução (`limpar_areas_de_execucao`, P5.6, D7). A execução trabalha em
`runs/<upload>/.exec-<execucao_id>/` e remove a área ao terminar; um processo morto ou uma
remoção que falhou a deixa para trás (às vezes com o marcador `.exec-<id>.limpeza.json` ao
lado, que é só histórico). A decisão de remover vem SÓ do app_meta:
1. trava GLOBAL em mãos, depois da recuperação da aquisição; `trava.verificar()` antes de
   CADA remoção; perdida a posse, a limpeza para na hora;
2. caminho EXATAMENTE `runs/<uuid4>/.exec-<uuid4>`, diretório real, sem link, junction ou
   ponto de reanálise em nenhum nível; a identidade do diretório (dispositivo e inode) é
   conferida de novo imediatamente antes da remoção; qualquer dúvida mantém a área;
3. UMA consulta confirma, juntos, o id da execução, o upload dono (o nome da pasta) e o
   estado final (`concluida` ou `falhou`); `processando`, id desconhecido ou de outro upload
   mantêm a área;
4. primeiro nível só com o que a execução cria (`raw`, `processed`, `staging.db`,
   `staging.db-journal`);
5. idade mínima de 24 h pela modificação mais recente da árvore: um dono "zumbi" (congelado
   além do prazo da trava e marcado `falhou` pela recuperação) pode voltar a escrever, e o
   ETL recria `processed/` com `mkdir(parents=True)`;
6. marcadores: o da execução sai DEPOIS da área; um marcador órfão (área ausente) sai pelo
   mesmo critério do app_meta; restos `.limpeza.json.tmp-<uuid4>` saem com mais de 24 h;
7. nunca levanta e no máximo `MAXIMO_POR_CHAMADA` remoções por chamada (áreas, marcadores e
   restos somados).
Roda em `iniciar_execucao` (antes da conferência de disco 1) e em `pre_validar_upload`, nunca
na subida. Nunca toca em `raw/` do upload, `.parcial-*`, `.pre-*`, backups, reserva, descarte
nem no banco operacional.
"""
import logging
import os
import re
import shutil
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from api.meta.conexao import conectar
from api.meta.repositorio import NaoEncontrado, buscar_upload
from api.meta.trava import TravaPerdida
from api.pre_validacao import PREFIXO_AREA

logger = logging.getLogger(__name__)

__all__ = ["IDADE_MINIMA_S", "MAXIMO_POR_CHAMADA", "ResultadoLimpeza", "limpar_areas_abandonadas",
           "limpar_areas_de_execucao"]

IDADE_MINIMA_S = 24 * 60 * 60
MAXIMO_POR_CHAMADA = 20
CONTEUDO_ESPERADO = frozenset({"raw", "trabalho"})
# execução (P5.6); os nomes são os de api.execucao (não importado aqui: api.execucao importa
# este módulo; um teste confere que são iguais)
PREFIXO_EXECUCAO = ".exec-"
SUFIXO_MARCADOR = ".limpeza.json"
CONTEUDO_EXECUCAO = frozenset({"raw", "processed", "staging.db", "staging.db-journal"})
ESTADOS_FINAIS = ("concluida", "falhou")

_UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


@dataclass(frozen=True)
class ResultadoLimpeza:
    removidas: tuple = ()
    falhas: tuple = ()


class _NaoElegivel(Exception):
    """A área não atende a algum critério: fica onde está."""


def _e_link(info):
    """Link simbólico, junction ou qualquer ponto de reanálise do Windows."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & _REPARSE)


def _diretorio_real(caminho):
    info = os.lstat(caminho)
    return stat.S_ISDIR(info.st_mode) and not _e_link(info)


def _mais_recente(area):
    """Maior mtime da árvore inteira, sem seguir nada; recusa a área se houver link."""
    maior = os.lstat(area).st_mtime
    pendentes = [area]
    while pendentes:
        with os.scandir(pendentes.pop()) as entradas:
            for entrada in entradas:
                info = entrada.stat(follow_symlinks=False)
                if _e_link(info):
                    raise _NaoElegivel(f"contém link ou ponto de reanálise: {entrada.name}")
                maior = max(maior, info.st_mtime)
                if stat.S_ISDIR(info.st_mode):
                    pendentes.append(entrada.path)
    return maior


def _candidatas(runs):
    """`runs/<uuid4>/.pre-<uuid4>` que são diretórios reais (sem seguir links)."""
    with os.scandir(runs) as uploads:
        pastas = sorted(e.path for e in uploads if _UUID4.fullmatch(e.name))
    for pasta in pastas:
        try:
            if not _diretorio_real(pasta):
                continue
            with os.scandir(pasta) as entradas:
                nomes = sorted(e.name for e in entradas if e.name.startswith(PREFIXO_AREA))
        except OSError as erro:
            logger.warning("limpeza: não foi possível listar %s: %s", pasta, erro)
            continue
        for nome in nomes:
            if _UUID4.fullmatch(nome[len(PREFIXO_AREA):]):
                yield Path(pasta) / nome
            else:
                logger.info("limpeza: %s ignorada (nome fora do padrão da pré-validação)", Path(pasta) / nome)


def _conferir(settings, area, limite):
    if not _diretorio_real(area):
        raise _NaoElegivel("não é um diretório real")
    try:
        buscar_upload(settings, area.parent.name)
    except NaoEncontrado:
        raise _NaoElegivel("o upload não está registrado") from None
    with os.scandir(area) as entradas:
        inesperados = sorted(e.name for e in entradas if e.name not in CONTEUDO_ESPERADO)
    if inesperados:
        raise _NaoElegivel(f"conteúdo que a pré-validação não cria: {inesperados}")
    recente = _mais_recente(area)
    if recente > limite:
        raise _NaoElegivel("modificada há menos de 24 h (ou com data no futuro)")


def _remover(area):
    erros = []
    shutil.rmtree(area, onexc=lambda funcao, caminho, erro: erros.append((caminho, erro)))
    if erros or os.path.lexists(area):
        caminho, erro = erros[0] if erros else (area, "a área continua existindo")
        raise OSError(f"{len(erros)} falha(s) ao remover; primeira em {caminho}: {erro}")


def limpar_areas_abandonadas(settings, trava):
    """Remove as áreas abandonadas elegíveis (ver o docstring do módulo). Nunca levanta.

    `trava`: a trava global, já adquirida por quem chama. Devolve `ResultadoLimpeza`.
    """
    removidas, falhas = [], []
    try:
        runs = Path(settings.runs_dir)
        if not os.path.lexists(runs) or not _diretorio_real(runs):
            return ResultadoLimpeza()
        limite = time.time() - IDADE_MINIMA_S
        for area in _candidatas(runs):
            if len(removidas) + len(falhas) >= MAXIMO_POR_CHAMADA:
                logger.info("limpeza: limite de %d áreas por chamada atingido", MAXIMO_POR_CHAMADA)
                break
            try:
                _conferir(settings, area, limite)
                trava.verificar()   # posse reconferida imediatamente antes de remover
                _remover(area)
            except _NaoElegivel as motivo:
                logger.info("limpeza: %s mantida: %s", area, motivo)
            except TravaPerdida as erro:
                logger.warning("limpeza interrompida: a trava foi perdida (%s)", erro)
                break
            except Exception as erro:  # noqa: BLE001 — registrar e seguir
                logger.warning("limpeza: falha ao tratar %s: %r", area, erro)
                falhas.append(area)
            else:
                logger.warning("limpeza: área abandonada da pré-validação removida: %s", area)
                removidas.append(area)
    except Exception as erro:  # noqa: BLE001 — a limpeza nunca derruba quem chamou
        logger.warning("limpeza das áreas abandonadas falhou: %r", erro)
    return ResultadoLimpeza(tuple(removidas), tuple(falhas))


# --- áreas de execução (P5.6) -----------------------------------------------------------------

_MARCADOR = re.compile(r"\.exec-(" + _UUID4.pattern + r")\.limpeza\.json")
_TEMPORARIO = re.compile(r"\.exec-(" + _UUID4.pattern + r")\.limpeza\.json\.tmp-" + _UUID4.pattern)


def _identidade(caminho):
    info = os.lstat(caminho)
    return info.st_dev, info.st_ino


def _execucao_finalizada(settings, execucao_id, upload_id):
    """Uma consulta: id, upload dono e estado final, juntos (cuidado 1 da P5.6)."""
    if not os.path.isfile(settings.banco_meta):   # nunca criar um app_meta vazio
        raise _NaoElegivel("o app_meta não existe")
    with conectar(settings.banco_meta) as conn:
        return conn.execute(
            "SELECT 1 FROM execucoes WHERE id = ? AND upload_id = ? AND estado IN (?, ?)",
            (execucao_id, upload_id, *ESTADOS_FINAIS)).fetchone() is not None


def _arquivo_real(caminho):
    info = os.lstat(caminho)
    return stat.S_ISREG(info.st_mode) and not _e_link(info)


def _conferir_area_execucao(settings, area, limite):
    """Devolve a identidade conferida da área; `_NaoElegivel` em qualquer dúvida."""
    if not _diretorio_real(area):
        raise _NaoElegivel("não é um diretório real")
    identidade = _identidade(area)
    if not _execucao_finalizada(settings, area.name[len(PREFIXO_EXECUCAO):], area.parent.name):
        raise _NaoElegivel("o app_meta não confirma uma execução finalizada deste upload com este id")
    with os.scandir(area) as entradas:
        inesperados = sorted(e.name for e in entradas if e.name not in CONTEUDO_EXECUCAO)
    if inesperados:
        raise _NaoElegivel(f"conteúdo que a execução não cria: {inesperados}")
    if _mais_recente(area) > limite:
        raise _NaoElegivel("modificada há menos de 24 h (ou com data no futuro)")
    return identidade


def _itens_de_execucao(runs):
    """(tipo, caminho) por upload: áreas, depois marcadores, depois restos de marcador."""
    with os.scandir(runs) as uploads:
        pastas = sorted(e.path for e in uploads if _UUID4.fullmatch(e.name))
    for pasta in pastas:
        try:
            if not _diretorio_real(pasta):
                continue
            with os.scandir(pasta) as entradas:
                nomes = sorted(e.name for e in entradas if e.name.startswith(PREFIXO_EXECUCAO))
        except OSError as erro:
            logger.warning("limpeza de execução: não foi possível listar %s: %s", pasta, erro)
            continue
        areas, marcadores, restos = [], [], []
        for nome in nomes:
            if _UUID4.fullmatch(nome[len(PREFIXO_EXECUCAO):]):
                areas.append(nome)
            elif _MARCADOR.fullmatch(nome):
                marcadores.append(nome)
            elif _TEMPORARIO.fullmatch(nome):
                restos.append(nome)
            else:
                logger.info("limpeza de execução: %s ignorado (nome fora do padrão)", Path(pasta) / nome)
        for tipo, lista in (("area", areas), ("marcador", marcadores), ("resto", restos)):
            for nome in lista:
                yield tipo, Path(pasta) / nome


def _tratar_area(settings, trava, area, limite):
    identidade = _conferir_area_execucao(settings, area, limite)
    trava.verificar()   # posse reconferida imediatamente antes de remover
    if not _diretorio_real(area) or _identidade(area) != identidade:
        raise _NaoElegivel("o diretório mudou entre a conferência e a remoção")
    _remover(area)


def _tratar_marcador(settings, trava, marcador):
    execucao_id = _MARCADOR.fullmatch(marcador.name).group(1)
    if os.path.lexists(marcador.with_name(PREFIXO_EXECUCAO + execucao_id)):
        raise _NaoElegivel("a área da execução ainda existe")
    if not _arquivo_real(marcador):
        raise _NaoElegivel("não é um arquivo comum")
    if not _execucao_finalizada(settings, execucao_id, marcador.parent.name):
        raise _NaoElegivel("o app_meta não confirma uma execução finalizada deste upload com este id")
    trava.verificar()
    os.unlink(marcador)


def _tratar_resto(trava, resto, limite):
    if not _arquivo_real(resto):
        raise _NaoElegivel("não é um arquivo comum")
    if os.lstat(resto).st_mtime > limite:
        raise _NaoElegivel("modificado há menos de 24 h (ou com data no futuro)")
    trava.verificar()
    os.unlink(resto)


def limpar_areas_de_execucao(settings, trava):
    """Remove as áreas de execução abandonadas elegíveis e os marcadores (ver o docstring do
    módulo, "Áreas de execução"). Nunca levanta.

    `trava`: a trava global, já adquirida (e com a recuperação feita) por quem chama.
    Devolve `ResultadoLimpeza`.
    """
    removidas, falhas = [], []
    try:
        runs = Path(settings.runs_dir)
        if not os.path.lexists(runs) or not _diretorio_real(runs):
            return ResultadoLimpeza()
        limite = time.time() - IDADE_MINIMA_S
        for tipo, item in _itens_de_execucao(runs):
            if len(removidas) + len(falhas) >= MAXIMO_POR_CHAMADA:
                logger.info("limpeza de execução: limite de %d remoções por chamada atingido", MAXIMO_POR_CHAMADA)
                break
            try:
                if tipo == "area":
                    _tratar_area(settings, trava, item, limite)
                elif tipo == "marcador":
                    _tratar_marcador(settings, trava, item)
                else:
                    _tratar_resto(trava, item, limite)
            except _NaoElegivel as motivo:
                logger.info("limpeza de execução: %s mantido: %s", item, motivo)
            except TravaPerdida as erro:
                logger.warning("limpeza de execução interrompida: a trava foi perdida (%s)", erro)
                break
            except Exception as erro:  # noqa: BLE001 — registrar e seguir
                logger.warning("limpeza de execução: falha ao tratar %s: %r", item, erro)
                falhas.append(item)
            else:
                logger.warning("limpeza de execução: %s removido: %s", tipo, item)
                removidas.append(item)
    except Exception as erro:  # noqa: BLE001 — a limpeza nunca derruba quem chamou
        logger.warning("limpeza das áreas de execução falhou: %r", erro)
    return ResultadoLimpeza(tuple(removidas), tuple(falhas))
