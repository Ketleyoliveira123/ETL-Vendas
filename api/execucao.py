"""Orquestração da execução do ETL de um upload pré-validado (P5.2/P5.3). Não conhece HTTP.

Duas partes, para a execução assíncrona (o trabalhador da P5.4 está em
`api.trabalhador_execucao`; se a thread dele não subir, `falhar_sem_iniciar`):
  - `iniciar_execucao` (na requisição): confere tudo o que é barato ANTES de criar a
    execução, porque `criar_execucao` consome o upload (UNIQUE por upload, D2);
  - `executar_execucao` (no trabalhador): cópia verificada, ETL em staging, validação,
    backup e promoção, com a rede de segurança descrita abaixo.

Fluxo de `iniciar_execucao`:
  1. sem trava: o upload existe, está `pre_validada` e não tem execução;
  2. `adquirir_com_recuperacao("execucao", <uuid4 novo>)`;
  3. sob a trava: relê o upload, lista os arquivos registrados, confere por `stat` que os
     três `raw/<tipo>.csv` existem com o tamanho registrado (PRÉ-checagem: a validação
     definitiva é o SHA-256 da cópia) e confere o disco por volume (conferência 1);
  4. `criar_execucao`. Qualquer falha antes daqui solta a trava e não consome o upload.

Fluxo de `executar_execucao`, em `runs/<upload>/.exec-<execucao_id>/`:
  limpeza: `copiar_verificando` (tamanho + SHA-256), `limpar_dados`, contagens → integracao:
  `integrar_dados` → carga: `carregar_dados` no `staging.db` → validacao_staging:
  `integrity_check`, COUNT(vendas), coerência das contagens e D5 (iguais às da
  pré-validação), conferência de disco 2 com o tamanho REAL do staging → backup:
  `preparar_backup` → promocao: `promover_staging`. Cada contagem é gravada ANTES do
  avanço da etapa. O ETL é importado dentro da função (subir a API não importa o ETL) e
  recebe só caminhos dentro da área; roda na MESMA thread do orquestrador, então a trava
  só é solta ou abandonada depois que a chamada do ETL terminou (condição 2 da P5).

Rede de segurança:
  - `Exception` antes de chamar `promover_staging` (o operacional não foi escrito):
    `falhar_execucao(tecnico)`. Se ela também falhar: abandono COMPROVADO (abaixo);
  - D4 (P5.3): `CoordenacaoIndisponivel` vinda de `promover_staging` só nasce na entrada
    do lock exclusivo, ANTES de `promover_execucao` (o operacional não foi tocado e a trava
    é nossa): `falhar_execucao(tecnico)`, `banco_restaurado` NULL, sem restauração. Sem
    operacional, a reserva desta execução é removida DEPOIS do `falhou` gravado (a mesma
    ordem de `promover_staging` nos desfechos que não tocam no operacional);
  - qualquer outra `Exception` vinda de `promover_staging` (inclusive `TravaPerdida`):
    nunca `falhar` (condição 3). Abandono comprovado; a execução fica pendente em
    `processando`/`promocao` para a recuperação. Conservador: vale até para exceções
    anteriores ao promotor (a recuperação restaura um operacional intacto, o que é seguro);
  - `promover_staging` RETORNOU: a promoção já gravou o desfecho e apagou a trava no mesmo
    COMMIT. Nenhuma chamada à trava nem ao app_meta depois disso (nem releitura): o
    desfecho vem do `ResultadoPromocao`;
  - `KeyboardInterrupt`, `SystemExit` e outras `BaseException` (Q7): só
    `abandonar(invalidar=True)` e relança na hora; nada de `falhar`, limpeza ou espera.
    A recuperação marca a órfã depois.

Classificação (P5.3): toda falha da execução é `tecnico` (decisão Q1 da P5.3). Os arquivos
copiados têm o SHA-256 dos que passaram na pré-validação e o ETL é o mesmo: um erro de
conteúdo COMPROVADO (`classificar_falha`) agora significa que a regra mudou, não os dados
— o mesmo critério da D5. A `mensagem_erro` (interna, nunca exposta) começa com a
categoria (`CATEGORIAS`), para diagnóstico; o código seguro da API continua vindo só de
`tipo_erro`/`banco_restaurado` (P5.1).

Abandono comprovado (`situacao_posse`): só a thread de renovação estende o prazo e o
`abandonar` impede renovações novas; então, com a thread MORTA, o `expira_em` no banco é
definitivo:
  - `orfa_comprovada`: thread morta e banco lido (linha ausente/de outro token → órfã já;
    minha → órfã a partir de `expira_em`), ou a linha apagada pelo próprio `abandonar`;
  - `orfa_nao_confirmada`: thread morta, leitura falhou; só o limite em memória;
  - `critica`: thread viva depois do `join` do `abandonar`. Nada é afirmado (sem prazo).
    Nunca corrompe: ninguém libera a trava à força; o pior efeito é de disponibilidade.

Área pendente (Q5, sem migração): a remoção é estrita (todos os erros, `lexists` no
fim). Se sobrar, o desfecho diz `area_pendente`, o log registra e o marcador
`runs/<upload>/.exec-<id>.limpeza.json` (FORA da área, gravação atômica) guarda o
histórico: tentativas, datas, falhas e o NOME da classe do último erro (sem caminho nem
mensagem). Limpeza das áreas deixadas para trás (P5.6, D7): `limpar_areas_de_execucao`
(api/limpeza.py) roda aqui, com a trava global em mãos, ANTES da conferência de disco 1
(o espaço liberado já conta), e também na pré-validação; nunca na subida. A decisão de
remover vem SÓ do app_meta — o `<id>` é UUID v4 de uma execução DESTE upload em `concluida`
ou `falhou`, confirmados numa consulta só; `processando` nunca é removida; 24 h de idade
mínima; no máximo 20 remoções por chamada. Uma falha da limpeza é registrada e ignorada:
nunca impede nem transforma em falha uma execução válida. O marcador é só histórico e sai
depois da área.

Disco: a conferência é preventiva e não garante integridade. A garantia para falha
durante a escrita no operacional é a restauração verificada da P4.5 (ou a execução fica
pendente). `FATOR_STAGING` (Q6) vem da medição com CSVs sintéticos: pior caso 4,07× a
entrada (vendas dominantes); valor 5 confirmado (Q4 da P5.3).
"""
import gc
import json
import logging
import os
import shutil
import sqlite3
import stat
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from api.banco_operacional import (
    PRAZO_LOCK_ESCRITA_S,
    PRAZO_PADRAO_S,
    _remover_parcial,
    caminho_reserva,
    preparar_backup,
    promover_staging,
)
from api.coordenacao_operacional import CoordenacaoIndisponivel
from api.limpeza import limpar_areas_de_execucao
from api.meta.conexao import agora_utc, conectar, ler_data
from api.meta.execucoes import (
    adquirir_com_recuperacao,
    avancar_etapa,
    consultar_execucao_do_upload,
    criar_execucao,
    falhar_execucao,
    registrar_contagens,
)
from api.meta.repositorio import TIPOS_ARQUIVO, TransicaoInvalida, buscar_upload, listar_arquivos
from api.pre_validacao import (
    FATOR_DISCO,
    MARGEM_DISCO,
    ArquivosAlterados,
    EspacoInsuficiente,
    _disco_cheio,
    classificar_falha,
    copiar_verificando,
    limitar_mensagem,
)

__all__ = [
    "OPERACAO",
    "PREFIXO_AREA_EXECUCAO",
    "SUFIXO_MARCADOR",
    "FATOR_STAGING",
    "CATEGORIAS",
    "ExecucaoExistente",
    "ValidacaoStagingFalhou",
    "ExecucaoIniciada",
    "DesfechoExecucao",
    "iniciar_execucao",
    "executar_execucao",
    "falhar_sem_iniciar",
]

logger = logging.getLogger(__name__)

OPERACAO = "execucao"
PREFIXO_AREA_EXECUCAO = ".exec-"
SUFIXO_MARCADOR = ".limpeza.json"
NOME_STAGING = "staging.db"
FATOR_STAGING = 5          # Q6 da P5.2 / Q4 da P5.3 (medido: até 4,07× a entrada)
CATEGORIAS = ("arquivos_alterados", "espaco_insuficiente", "validacao_staging", "conteudo", "etl", "backup",
              "coordenacao_indisponivel", "interno")
VERSAO_MARCADOR = 1
TENTATIVAS_REMOCAO = 3
ESPERA_REMOCAO = 0.2


class ExecucaoExistente(TransicaoInvalida):
    """O upload já tem execução (D2: para tentar de novo, é preciso um upload novo)."""

    def __init__(self, upload_id, execucao_id):
        self.upload_id = upload_id
        self.execucao_id = execucao_id
        super().__init__(f"o upload {upload_id} já tem a execução {execucao_id}")


class ValidacaoStagingFalhou(Exception):
    """O staging ou as contagens não passaram na validação (inclui D5)."""


@dataclass(frozen=True)
class ExecucaoIniciada:
    """Execução criada; a trava continua SEGURADA e passa a ser de quem recebe isto."""
    trava: object
    execucao_id: str
    upload_id: str
    esperados: dict
    pre_contagens: tuple   # (pre_lidas, pre_aprovadas, pre_rejeitadas) do upload


@dataclass(frozen=True)
class DesfechoExecucao:
    """Resultado de `executar_execucao`. Nunca carrega a exceção original.

    `motivo`: o da promoção (`promovida`, `promocao_falhou`, `escrita_externa`,
    `operacional_em_uso`), `falha_tecnica` (falha registrada antes da promoção),
    `falha_nao_registrada` (o registro da falha também falhou: posse abandonada) ou
    `pendente_restauracao` (exceção durante a promoção). `pendente`: a execução ficou em
    `processando` à espera da recuperação. `estado`/`etapa` None = não puderam ser lidos.
    """
    execucao_id: str
    upload_id: str
    estado: str | None
    etapa: str | None
    motivo: str
    pendente: bool
    banco_restaurado: int | None = None
    categoria: str | None = None   # só nas falhas registradas antes da promoção (CATEGORIAS)
    situacao_posse: str = "liberada"
    orfa_a_partir_de: datetime | None = None
    area_pendente: bool = False
    registro_pendencia: bool | None = None


@dataclass
class _Andamento:
    etapa: str = "limpeza"
    fase: str = "preparo"            # preparo, copia, etl, registro, validacao, disco, backup, promocao
    promocao_chamada: bool = False
    ausencia: bool = False           # preparar_backup devolveu None (operacional ausente)


@dataclass(frozen=True)
class _Posse:
    situacao: str
    a_partir_de: datetime | None = None
    estado: str | None = None
    etapa: str | None = None


# --- auxiliares ------------------------------------------------------------------------------

def _descrever(erro):
    return limitar_mensagem(f"{type(erro).__name__}: {erro}")


def _tamanho_ou_zero(caminho):
    try:
        return os.stat(caminho).st_size
    except FileNotFoundError:
        return 0


def _volume_de(caminho):
    """(volume, ancestral existente mais próximo). `os.stat` segue junções: o volume é o
    do destino real, não o do diretório pai."""
    atual = Path(caminho)
    while not os.path.exists(atual) and atual.parent != atual:
        atual = atual.parent
    return os.stat(atual).st_dev, atual


def _conferir_disco(exigencias, margem):
    """`exigencias`: [(caminho de destino, bytes)]. Agrupa pelo volume REAL do destino e
    confere cada volume contra o próprio espaço livre, com a margem uma vez por volume."""
    por_volume = {}
    for caminho, quantidade in exigencias:
        volume, existente = _volume_de(caminho)
        registro = por_volume.setdefault(volume, [existente, 0])
        registro[1] += quantidade
    for existente, quantidade in por_volume.values():
        necessario = quantidade + margem
        livre = shutil.disk_usage(existente).free
        if livre < necessario:
            raise EspacoInsuficiente(
                f"espaço livre no volume de {existente} ({livre} bytes) menor que o necessário "
                f"({necessario} bytes)")


def _conferir_arquivos_por_stat(raw, esperados):
    """PRÉ-checagem barata (não prova integridade: isso é o SHA-256 da cópia)."""
    if not Path(raw).is_dir():
        raise ArquivosAlterados("raw", "pasta do upload ausente")
    for tipo in TIPOS_ARQUIVO:
        try:
            info = os.stat(Path(raw) / f"{tipo}.csv")
        except FileNotFoundError:
            raise ArquivosAlterados(tipo, "arquivo ausente") from None
        if not stat.S_ISREG(info.st_mode):
            raise ArquivosAlterados(tipo, "não é um arquivo comum")
        if info.st_size != esperados[tipo].tamanho_bytes:
            raise ArquivosAlterados(tipo, "tamanho diferente do registrado")


def _exigir_pre_validada(upload):
    if upload.estado != "pre_validada":
        raise TransicaoInvalida(
            f"upload {upload.id!r} está em {upload.estado!r}; a execução exige 'pre_validada'")


def _exigir_sem_execucao(settings, upload_id):
    existente = consultar_execucao_do_upload(settings, upload_id)
    if existente is not None:
        raise ExecucaoExistente(upload_id, existente.execucao.id)


# --- abandono comprovado -----------------------------------------------------------------------

def _abandonar_comprovando(trava, settings):
    """Abandona a posse e diz, sem afirmar além do comprovado, quando a execução é órfã."""
    apagou = trava.abandonar(invalidar=True)
    thread = getattr(trava, "_thread", None)   # só a thread de renovação estende o prazo
    if thread is not None and thread.is_alive():
        logger.critical("execução %s: a renovação da trava não parou depois do abandono; situação "
                        "crítica: nenhum prazo de órfã pode ser afirmado", trava.referencia)
        return _Posse("critica")
    try:
        with conectar(settings.banco_meta) as conn:
            linha = conn.execute(
                "SELECT execucoes.estado, execucoes.etapa, trava.token, trava.expira_em FROM execucoes "
                "LEFT JOIN trava ON trava.id = 1 WHERE execucoes.id = ?", (trava.referencia,)).fetchone()
    except Exception as erro:  # noqa: BLE001 — a falha da leitura é o próprio resultado
        if apagou:
            situacao, limite = "orfa_comprovada", None   # o DELETE desta posse foi confirmado
        else:
            situacao, limite = "orfa_nao_confirmada", ler_data(trava.expira_em)
        logger.error("execução %s: posse abandonada; a leitura de conferência falhou (%s); situação %s, "
                     "órfã a partir de %s", trava.referencia, _descrever(erro), situacao, limite or "agora")
        return _Posse(situacao, limite)
    if linha is None:
        logger.error("execução %s: posse abandonada e a execução não foi encontrada", trava.referencia)
        return _Posse("orfa_comprovada")
    estado, etapa, token, expira_em = linha
    if estado != "processando":
        logger.warning("execução %s: posse abandonada, mas a execução já está %s", trava.referencia, estado)
        return _Posse("liberada", None, estado, etapa)
    limite = ler_data(expira_em) if token == trava.token else None
    logger.error("execução %s: posse abandonada; órfã comprovada a partir de %s (etapa %s)",
                 trava.referencia, limite or "agora", etapa)
    return _Posse("orfa_comprovada", limite, estado, etapa)


def _soltar_sem_transicao(trava, settings):
    """Solta a trava de uma execução que NÃO foi criada; nunca levanta."""
    try:
        trava.liberar()
    except Exception as erro:  # noqa: BLE001
        logger.warning("não foi possível liberar a trava %s (%s); abandonando a posse",
                       trava.referencia, _descrever(erro))
        _abandonar_comprovando(trava, settings)


# --- 1. início (na requisição) -----------------------------------------------------------------

def _limpar_sem_falhar(settings, trava):
    """Limpeza D7 (P5.6): nunca levanta; uma falha dela não impede a execução."""
    try:
        limpar_areas_de_execucao(settings, trava)
    except Exception as erro:  # noqa: BLE001 — a limpeza é acessória
        logger.warning("limpeza das áreas de execução ignorada: %r", erro)


def iniciar_execucao(settings, upload_id, *, instancia, restaurador=None, config_trava=None,
                     margem_disco=MARGEM_DISCO):
    """Cria a execução do upload e devolve `ExecucaoIniciada` com a trava SEGURADA.

    Exceções (nenhuma consome o upload nem deixa trava): `NaoEncontrado`,
    `TransicaoInvalida` (inclui `ExecucaoExistente`), `TravaOcupada`,
    `RecuperacaoPendente`, `ArquivosAlterados`, `EspacoInsuficiente`, ou a de
    `criar_execucao`. `KeyboardInterrupt`/`SystemExit` abandonam a posse e propagam.
    """
    _exigir_pre_validada(buscar_upload(settings, upload_id))
    _exigir_sem_execucao(settings, upload_id)

    execucao_id = str(uuid.uuid4())
    trava = adquirir_com_recuperacao(settings, OPERACAO, execucao_id, instancia=instancia,
                                     config=config_trava, restaurador=restaurador)
    try:
        upload = buscar_upload(settings, upload_id)
        _exigir_pre_validada(upload)
        _exigir_sem_execucao(settings, upload_id)
        esperados = {arquivo.tipo: arquivo for arquivo in listar_arquivos(settings, upload_id)}
        diretorio = Path(settings.runs_dir) / upload_id
        _conferir_arquivos_por_stat(diretorio / "raw", esperados)

        total = sum(esperados[t].tamanho_bytes for t in TIPOS_ARQUIVO)
        _limpar_sem_falhar(settings, trava)
        operacional = Path(settings.banco_operacional)
        tamanho_operacional = _tamanho_ou_zero(operacional)
        _conferir_disco([
            (diretorio, FATOR_DISCO * total),
            (settings.backups_dir, tamanho_operacional),
            (operacional.parent, tamanho_operacional + FATOR_STAGING * total),
        ], margem_disco)

        criar_execucao(trava, upload_id)
    except Exception:
        _soltar_sem_transicao(trava, settings)
        raise
    except BaseException:
        trava.abandonar(invalidar=True)
        raise
    logger.info("execução %s criada para o upload %s", execucao_id, upload_id)
    return ExecucaoIniciada(trava, execucao_id, upload_id, esperados,
                            (upload.pre_lidas, upload.pre_aprovadas, upload.pre_rejeitadas))


# --- 2. execução (no trabalhador) --------------------------------------------------------------

def _validar_staging(staging, contagens, pre_contagens):
    uri = Path(staging).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        integridade = conn.execute("PRAGMA integrity_check").fetchall()
        vendas = conn.execute("SELECT count(*) FROM vendas").fetchone()[0]
    if integridade != [("ok",)]:
        raise ValidacaoStagingFalhou(f"o staging falhou no integrity_check: {integridade[:3]}")
    lidas, aprovadas, rejeitadas = contagens["lidas"], contagens["aprovadas"], contagens["rejeitadas"]
    integradas, carregadas = contagens["integradas"], contagens["carregadas"]
    if vendas != carregadas:
        raise ValidacaoStagingFalhou(f"o staging tem {vendas} vendas; a carga informou {carregadas}")
    if not aprovadas == integradas == carregadas:
        raise ValidacaoStagingFalhou(
            f"contagens incoerentes: aprovadas={aprovadas}, integradas={integradas}, carregadas={carregadas}")
    if lidas != aprovadas + rejeitadas:
        raise ValidacaoStagingFalhou(f"contagens incoerentes: lidas={lidas}, aprovadas={aprovadas}, "
                                     f"rejeitadas={rejeitadas}")
    if (lidas, aprovadas, rejeitadas) != tuple(pre_contagens):
        raise ValidacaoStagingFalhou(
            f"contagens diferentes das da pré-validação (D5): {(lidas, aprovadas, rejeitadas)} ≠ "
            f"{tuple(pre_contagens)}")


def _avancar(trava, andamento, etapa):
    avancar_etapa(trava, etapa)
    andamento.etapa = etapa


def _rodar(iniciada, settings, area, andamento, *, prazo_s, prazo_lock_s, margem_disco):
    from src import clean_data, load_data, merge_data   # nunca no topo (test_api_fundacao)

    trava = iniciada.trava
    diretorio = Path(settings.runs_dir) / iniciada.upload_id
    raw, processed, staging = area / "raw", area / "processed", area / NOME_STAGING

    area.mkdir()   # exclusiva desta execução (o id é novo)
    andamento.fase = "copia"
    copiar_verificando(diretorio / "raw", raw, iniciada.esperados)

    andamento.fase = "etl"
    resumo = clean_data.limpar_dados(raw, processed)
    andamento.fase = "registro"
    contagens = {"lidas": resumo["lidas"], "aprovadas": resumo["aprovadas"], "rejeitadas": resumo["rejeitadas"]}
    if contagens["lidas"] != contagens["aprovadas"] + contagens["rejeitadas"]:
        raise ValidacaoStagingFalhou(f"a limpeza devolveu contagens incoerentes: {contagens}")
    registrar_contagens(trava, **contagens)
    _avancar(trava, andamento, "integracao")

    andamento.fase = "etl"
    contagens["integradas"] = merge_data.integrar_dados(processed)
    andamento.fase = "registro"
    registrar_contagens(trava, integradas=contagens["integradas"])
    _avancar(trava, andamento, "carga")

    andamento.fase = "etl"
    contagens["carregadas"] = load_data.carregar_dados(processed, staging)
    andamento.fase = "registro"
    registrar_contagens(trava, carregadas=contagens["carregadas"])
    _avancar(trava, andamento, "validacao_staging")

    andamento.fase = "validacao"
    _validar_staging(staging, contagens, iniciada.pre_contagens)
    andamento.fase = "disco"
    operacional = Path(settings.banco_operacional)
    tamanho_operacional = _tamanho_ou_zero(operacional)
    _conferir_disco([
        (settings.backups_dir, tamanho_operacional),
        (operacional.parent, tamanho_operacional + os.stat(staging).st_size),
    ], margem_disco)
    andamento.fase = "registro"
    _avancar(trava, andamento, "backup")

    andamento.fase = "backup"
    stat_referencia = preparar_backup(trava, settings, prazo_s=prazo_s)
    andamento.etapa = "promocao"
    andamento.ausencia = stat_referencia is None

    andamento.fase = "promocao"
    andamento.promocao_chamada = True
    return promover_staging(trava, settings, staging, stat_referencia=stat_referencia,
                            prazo_s=prazo_s, prazo_lock_s=prazo_lock_s)


def _categorizar(erro, andamento, raw):
    """(categoria, detalhe). Ordem: as falhas com tipo próprio primeiro, depois a fase."""
    if isinstance(erro, CoordenacaoIndisponivel) and andamento.fase == "promocao":
        return "coordenacao_indisponivel", ""
    if isinstance(erro, ArquivosAlterados):
        return "arquivos_alterados", ""
    if isinstance(erro, EspacoInsuficiente) or _disco_cheio(erro):
        return "espaco_insuficiente", ""
    if isinstance(erro, ValidacaoStagingFalhou):
        return "validacao_staging", ""
    if andamento.fase == "etl":
        try:
            ocorrencia = classificar_falha(andamento.etapa, erro, raw)
        except Exception as falha:  # noqa: BLE001 — classificar nunca pode mudar o desfecho
            logger.warning("execução: a classificação da falha falhou (%s)", _descrever(falha))
            ocorrencia = None
        if ocorrencia is not None:
            return "conteudo", (f"erro de conteúdo comprovado ({ocorrencia.codigo}) com os mesmos arquivos que "
                                "a pré-validação aprovou: a regra mudou, não os dados; ")
        return "etl", ""
    if andamento.fase == "backup":
        return "backup", ""
    return "interno", ""


def _remover_reserva(settings, execucao_id):
    """D4 sem operacional: remove a reserva vazia desta execução (nada foi copiado nela)."""
    reserva = caminho_reserva(settings, execucao_id)
    try:
        _remover_parcial(reserva)
    except OSError as erro:
        logger.warning("execução %s: a reserva da promoção não pôde ser removida (%s)",
                       execucao_id, type(erro).__name__)


def _falhar_antes_da_promocao(iniciada, settings, andamento, causa, categoria, detalhe=""):
    trava = iniciada.trava
    mensagem = limitar_mensagem(f"[{categoria}] falha técnica na etapa {andamento.etapa}: {detalhe}{causa}")
    try:
        falhar_execucao(trava, tipo_erro="tecnico", mensagem=mensagem)
    except Exception as erro:  # noqa: BLE001
        logger.error("execução %s: não foi possível registrar a falha (%s); abandonando a posse",
                     iniciada.execucao_id, _descrever(erro))
        posse = _abandonar_comprovando(trava, settings)
        return DesfechoExecucao(iniciada.execucao_id, iniciada.upload_id, posse.estado, posse.etapa,
                                "falha_nao_registrada", posse.estado in (None, "processando"),
                                categoria=categoria, situacao_posse=posse.situacao,
                                orfa_a_partir_de=posse.a_partir_de)
    if categoria == "coordenacao_indisponivel" and andamento.ausencia:
        _remover_reserva(settings, iniciada.execucao_id)   # Q2: só depois do `falhou` gravado
    return DesfechoExecucao(iniciada.execucao_id, iniciada.upload_id, "falhou", andamento.etapa,
                            "falha_tecnica", False, categoria=categoria)


def falhar_sem_iniciar(iniciada, settings, erro):
    """A thread do trabalhador não subiu (P5.4): nada da execução rodou, nem a área existe.

    Grava `falhou`/`tecnico` (`[interno]`) e apaga a trava na MESMA transação, com a posse
    conferida (`falhar_execucao`); só então o desfecho é `falha_tecnica`. Se o registro
    falhar, o abandono comprovado da P5.2 assume: `falha_nao_registrada`, e a execução fica
    para a recuperação. Nunca levanta `Exception`.
    """
    return _falhar_antes_da_promocao(iniciada, settings, _Andamento(), _descrever(erro), "interno",
                                     "o trabalhador não pôde ser iniciado; ")


def _pendente_na_promocao(iniciada, settings):
    posse = _abandonar_comprovando(iniciada.trava, settings)
    return DesfechoExecucao(iniciada.execucao_id, iniciada.upload_id, posse.estado, posse.etapa,
                            "pendente_restauracao", posse.estado in (None, "processando"),
                            situacao_posse=posse.situacao, orfa_a_partir_de=posse.a_partir_de)


def executar_execucao(iniciada, settings, *, prazo_s=PRAZO_PADRAO_S, prazo_lock_s=PRAZO_LOCK_ESCRITA_S,
                      margem_disco=MARGEM_DISCO):
    """Executa a execução iniciada até o desfecho (ver docstring do módulo).

    Devolve `DesfechoExecucao` para toda `Exception` (nunca a relança).
    `KeyboardInterrupt`/`SystemExit` (e outras `BaseException`) abandonam a posse e propagam.
    """
    area = Path(settings.runs_dir) / iniciada.upload_id / f"{PREFIXO_AREA_EXECUCAO}{iniciada.execucao_id}"
    andamento = _Andamento()
    resultado = causa = None
    categoria, detalhe = "interno", ""
    try:
        resultado = _rodar(iniciada, settings, area, andamento, prazo_s=prazo_s,
                           prazo_lock_s=prazo_lock_s, margem_disco=margem_disco)
    except Exception as erro:
        causa = _descrever(erro)
        categoria, detalhe = _categorizar(erro, andamento, area / "raw")
        logger.error("execução %s: falha na etapa %s (%s)", iniciada.execucao_id, andamento.etapa,
                     "durante a promoção" if andamento.promocao_chamada else "antes da promoção",
                     exc_info=True)
    except BaseException as erro:
        iniciada.trava.abandonar(invalidar=True)
        erro.add_note(f"execução {iniciada.execucao_id}: posse abandonada; a recuperação trata a órfã")
        raise

    # fora do `except`: a exceção (e os frames que ela prende) já foi solta antes de mexer
    # em arquivos — no Windows, um handle preso impediria remover a área
    if resultado is not None:
        # a promoção já gravou o desfecho e apagou a trava: nada mais no app_meta
        desfecho = DesfechoExecucao(iniciada.execucao_id, iniciada.upload_id, resultado.estado, "promocao",
                                    resultado.motivo, False, resultado.banco_restaurado)
    elif andamento.promocao_chamada and categoria != "coordenacao_indisponivel":
        desfecho = _pendente_na_promocao(iniciada, settings)
    else:   # antes da promoção, ou D4 (lock não pedido: nada tocado)
        desfecho = _falhar_antes_da_promocao(iniciada, settings, andamento, causa, categoria, detalhe)

    removida, registro = _limpar_area(area, iniciada.execucao_id, iniciada.upload_id)
    return replace(desfecho, area_pendente=not removida, registro_pendencia=registro)


# --- área e marcador de pendência ----------------------------------------------------------------

def _caminho_marcador(area):
    return area.with_name(area.name + SUFIXO_MARCADOR)


def _remover_estrito(area):
    """Remove a área; True só se ela não existe mais. Devolve (removida, tipo do último erro)."""
    ultimo = None
    for tentativa in range(TENTATIVAS_REMOCAO):
        if not os.path.lexists(area):
            return True, None
        erros = []
        shutil.rmtree(area, onexc=lambda funcao, caminho, erro: erros.append(erro))
        if not os.path.lexists(area):
            return True, None
        ultimo = type(erros[0]).__name__ if erros else "AreaRemanescente"
        gc.collect()
        time.sleep(ESPERA_REMOCAO * (tentativa + 1))
    return False, ultimo


def _gravar_marcador(area, execucao_id, upload_id, ultimo_erro):
    marcador = _caminho_marcador(area)
    anterior = {}
    try:
        anterior = json.loads(marcador.read_text(encoding="utf-8"))
        if not isinstance(anterior, dict) or anterior.get("execucao_id") != execucao_id:
            anterior = {}
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        anterior = {}
    agora = agora_utc()
    dados = {
        "versao": VERSAO_MARCADOR,
        "execucao_id": execucao_id,
        "upload_id": upload_id,
        "tentativas": int(anterior.get("tentativas", 0)) + 1,
        "primeira_tentativa_em": anterior.get("primeira_tentativa_em", agora),
        "ultima_tentativa_em": agora,
        "falhas": int(anterior.get("falhas", 0)) + 1,
        "ultimo_erro_tipo": ultimo_erro,
    }
    temporario = marcador.with_name(f"{marcador.name}.tmp-{uuid.uuid4()}")
    try:
        with open(temporario, "x", encoding="utf-8") as arquivo:
            json.dump(dados, arquivo, ensure_ascii=False, sort_keys=True)
            arquivo.flush()
            os.fsync(arquivo.fileno())
        os.replace(temporario, marcador)
    except BaseException:
        try:
            temporario.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _limpar_area(area, execucao_id, upload_id):
    """Devolve (removida, registro_pendencia). Nunca levanta `Exception`."""
    try:
        removida, ultimo_erro = _remover_estrito(area)
    except Exception as erro:  # noqa: BLE001
        removida, ultimo_erro = False, type(erro).__name__
    if removida:
        try:
            _caminho_marcador(area).unlink(missing_ok=True)
        except OSError as erro:
            logger.warning("execução %s: área removida, mas o marcador antigo ficou (%s)",
                           execucao_id, type(erro).__name__)
        return True, None
    logger.warning("execução %s: a área de execução não pôde ser removida (último erro: %s); pendência "
                   "registrada para a limpeza", execucao_id, ultimo_erro)
    try:
        _gravar_marcador(area, execucao_id, upload_id, ultimo_erro)
    except Exception as erro:  # noqa: BLE001
        logger.error("execução %s: a área ficou e o marcador de pendência NÃO pôde ser gravado (%s)",
                     execucao_id, type(erro).__name__)
        return False, False
    return False, True
