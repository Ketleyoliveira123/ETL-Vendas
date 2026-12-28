"""Banco operacional (salesflow.db): backup, verificação, restauração e promoção (P4.5.3/P4.5.4).

É a camada da P4.5 que conhece o caminho do operacional: o `api/meta` só recebe os
callbacks injetados (contratos `Restaurador` de `api/meta/execucoes.py` e `Promotor` de
`api/meta/promocao.py`).

Mecanismo: a API de backup do SQLite (`Connection.backup()`), nunca a troca do arquivo.
- Atômica: uma cópia interrompida (até com o processo morto) é desfeita pelo journal do
  próprio destino na próxima abertura; o destino fica com o conteúdo anterior inteiro.
- Não depende de renomear um arquivo aberto (no Windows: WinError 5/32 com qualquer
  conexão aberta no operacional) nem arrisca aplicar um `-journal` antigo a outro arquivo
  (medido na P4.5.3: um arquivo trocado "por fora" ao lado de um journal quente antigo
  recebe esse journal e mistura conteúdos, mesmo com `integrity_check` = ok).

Prazo efetivo (padrão 30 s): o `backup()` do CPython tenta de novo PARA SEMPRE enquanto o
destino está ocupado (SQLITE_BUSY), mesmo com `timeout` na conexão. A função de progresso
é chamada a cada tentativa e a cada passo de `PAGINAS_POR_PASSO` páginas: passado o
prazo, ela lança `PrazoEsgotado`, o backup é abortado e o destino continua como estava.
As consultas (`integrity_check`, assinatura) são interrompidas pelo progress handler do
SQLite no mesmo prazo, e o hash de arquivos confere o prazo a cada bloco. As conexões da
cópia usam um busy timeout curto, para que nenhuma espera do SQLite passe muito do prazo.

Seção crítica da promoção (P4.5.4): `SecaoDePromocao` é UM prazo para a seção inteira
(decisão da P4.5: 30 s), compartilhado por `medir_stat`, a promoção e, se ela falhar, a
restauração. Uma promoção que esgota o prazo não deixa tempo para restaurar: a restauração
falha (R1), nada é gravado no app_meta, a posse é abandonada e a próxima recuperação
(subida ou aquisição) restaura. O operacional nunca fica com conteúdo misturado.

Idempotência: restaurar é copiar o backup inteiro de novo. Repetir dá o mesmo conteúdo
lógico, mas não os mesmos bytes (o SQLite atualiza contadores no cabeçalho): por isso a
confirmação compara a `assinatura_logica` do operacional com a da origem, além do
`integrity_check`. O hash do ARQUIVO só é usado para o backup e o staging, que não mudam.

Invariantes:
- o arquivo de backup de uma execução é criado uma vez e nunca sobrescrito; depois de
  criado, só é aberto em modo somente leitura (`mode=ro`), assim como o staging;
- o operacional só é aberto para ESCRITA na cópia (promoção ou restauração) e na
  conferência logo depois dela; o backup o abre só para leitura (I5);
- o `-journal` do operacional nunca é apagado à mão: é ele que desfaz uma cópia
  interrompida;
- toda conexão é fechada explicitamente (sem depender do coletor de lixo).

Primeira execução, sem operacional (P4.5.7, "backup de ausência"):
- `preparar_backup` mede o operacional: presente → backup + hash (v2); AUSENTE (nem o
  arquivo nem `-journal`/`-wal`/`-shm`) → cria com exclusividade o arquivo RESERVADO
  `<operacional>.promocao-<execução>` e registra no app_meta (v3, `ausencia_reserva`) que o
  operacional não existia, junto com a identidade (`volume:índice`) da reserva. Auxiliares
  sem o arquivo principal são ambíguos (`OperacionalInconsistente`): nada é feito;
- a promoção copia o staging para a RESERVA, confere e só então a renomeia para o caminho
  do operacional (o rename não sobrescreve: se algo apareceu lá, falha). O caminho do
  operacional nunca tem conteúdo pela metade, e o arquivo promovido conserva a identidade
  registrada;
- restaurar a ausência remove SÓ o que comprovadamente é da tentativa: o operacional só se
  tiver a identidade registrada, sem auxiliares e sem nenhum leitor (lock EXCLUSIVE do
  SQLite dentro do prazo; no Windows, o rename para `<operacional>.descartado-<execução>`
  ainda falha se houver qualquer handle aberto); a reserva e o descarte, pelo nome com o id
  da execução. Qualquer dúvida → `RestauracaoNaoConfirmada`, nada removido, execução
  pendente (R4). Retomável e idempotente: cada passo confere o estado antes de agir;
- o banco ausente nunca se confunde com backup ausente ou inválido: com hash registrado,
  um arquivo de backup que falta continua sendo `BackupReprovado`.

Coordenação com as leituras (P4.6.4): só se escreve no operacional segurando o lock
EXCLUSIVO de `api/coordenacao_operacional.py` (as leituras da API seguram o compartilhado):
- a espera pelo lock tem orçamento PRÓPRIO (`PRAZO_LOCK_ESCRITA_S`, decisão 2 da P4.6: 12 s,
  maior que o prazo de leitura de 10 s mais a revalidação), ANTES do prazo da operação: o
  relógio da seção crítica (ou da restauração) só começa com o lock em mãos;
- promoção (`promover_staging`): pega o lock antes de entrar na seção crítica do app_meta
  (ordem: coordenação → app_meta) e o solta só depois do COMMIT. A restauração DENTRO da
  promoção usa o lock que já está seguro (o lock não é reentrante). Lock não obtido →
  nada foi tocado → `falhou`/`operacional_em_uso` (decisão 3 da P4.6);
- restauração na recuperação (`RestauradorOperacional.restaurar`): roda dentro do BEGIN
  IMMEDIATE do app_meta e pega o lock ali (ordem invertida, aceita: a recuperação nunca
  roda junto com uma promoção viva e os dois lados têm prazo). Lock não obtido → exceção →
  a recuperação trata como restauração não concluída (R1): nada é gravado e a execução
  continua pendente;
- arquivo de coordenação ausente ou inválido (`CoordenacaoIndisponivel`): falha fechada,
  nada é tocado e a exceção propaga (na promoção, antes do passo 4).

Requisitos de implantação (registrados ao encerrar a P4.5):
- proxy/servidor aceitando requisições de pelo menos 120 s (pré-validação síncrona);
- memória: pico próximo de 1 GiB por pré-validação (uma por vez, pela trava global);
- disco: 10× o total dos arquivos do upload + 100 MiB livres na área de `runs/`, mais o
  espaço de um backup do operacional por execução em `backups/`;
- `data/` num sistema de arquivos local (o rename e os locks do SQLite dependem disso);
- (P4.6) esse sistema de arquivos precisa aceitar link físico (hard link): é assim que
  `preparar_coordenacao` publica `coordenacao_operacional.db` de forma atômica (NTFS aceita);
- (P4.6) `src/run_queries.py` lê o operacional fora da coordenação da API (só leitura,
  transação única): não rodá-lo com a API ou o ETL ativos.
Validação: TODOS os testes da P4.5 rodaram só no Windows 11 (Python 3.13.5, SQLite
3.49.1). As garantias sobre handles abertos (rename/remoção recusados com o arquivo em uso)
são do Windows; em outro sistema, o lock EXCLUSIVE do SQLite continua valendo, mas o
comportamento precisa ser validado antes da implantação.
"""
import hashlib
import logging
import os
import sqlite3
import stat
import time
import uuid
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from api.coordenacao_operacional import LockIndisponivel, escrita_exclusiva

logger = logging.getLogger(__name__)

__all__ = [
    "PRAZO_LOCK_ESCRITA_S",
    "PRAZO_PADRAO_S",
    "BackupReprovado",
    "OperacionalInconsistente",
    "PrazoEsgotado",
    "PromocaoNaoConfirmada",
    "RestauracaoNaoConfirmada",
    "RestauradorOperacional",
    "SecaoDePromocao",
    "assinatura_logica",
    "caminho_backup",
    "caminho_reserva",
    "caminho_descarte",
    "copiar_banco",
    "criar_backup",
    "medir_stat",
    "preparar_backup",
    "promover_staging",
    "sha256_arquivo",
]

PRAZO_PADRAO_S = 30.0          # decisão da P4.5: prazo máximo efetivo (cópia; seção crítica)
PRAZO_LOCK_ESCRITA_S = 12.0    # decisão 2 da P4.6: espera pelo lock exclusivo, ANTES do prazo acima
PAGINAS_POR_PASSO = 256        # granularidade da conferência do prazo durante a cópia
ESPERA_OCUPADO_S = 0.05        # pausa do backup() entre tentativas com o destino ocupado
TIMEOUT_CONEXAO_S = 0.1        # busy timeout das conexões da cópia: quem manda é o prazo
INSTRUCOES_POR_CONFERENCIA = 1000   # frequência do progress handler que interrompe consultas
TAMANHO_BLOCO = 1 << 20
_SUFIXOS_SQLITE = ("-journal", "-wal", "-shm")


class PrazoEsgotado(TimeoutError):
    """A operação não terminou dentro do prazo; o destino da cópia não foi alterado."""


class BackupReprovado(Exception):
    """O backup não pode ser usado: ausente, sem hash registrado, alterado ou corrompido."""


class RestauracaoNaoConfirmada(Exception):
    """A cópia terminou, mas o operacional não confere com o backup."""


class PromocaoNaoConfirmada(Exception):
    """O staging não pode ser promovido, ou o operacional não confere com ele depois da cópia."""


class OperacionalInconsistente(Exception):
    """Há `-journal`/`-wal`/`-shm` do operacional sem o arquivo principal: estado ambíguo."""


# --- utilitários ------------------------------------------------------------------------------

def _validar_prazo_s(prazo_s):
    if not isinstance(prazo_s, (int, float)) or isinstance(prazo_s, bool) or not prazo_s > 0:
        raise ValueError(f"prazo_s deve ser um número positivo; recebido {prazo_s!r}")
    return float(prazo_s)


def _validar_execucao_id(execucao_id):
    try:
        valido = str(uuid.UUID(execucao_id)) == execucao_id and uuid.UUID(execucao_id).version == 4
    except (ValueError, TypeError, AttributeError):
        valido = False
    if not valido:
        raise ValueError(f"id de execução inválido para o backup: {execucao_id!r}")
    return execucao_id


def caminho_backup(settings, execucao_id):
    """`backups_dir/<execucao_id>.db`. Só aceita UUID v4 canônico (nada de caminhos)."""
    return Path(settings.backups_dir) / f"{_validar_execucao_id(execucao_id)}.db"


def caminho_reserva(settings, execucao_id):
    """Arquivo reservado da promoção na ausência: `<operacional>.promocao-<execucao_id>`."""
    operacional = Path(settings.banco_operacional)
    return operacional.with_name(f"{operacional.name}.promocao-{_validar_execucao_id(execucao_id)}")


def caminho_descarte(settings, execucao_id):
    """Para onde o operacional da tentativa vai antes de ser apagado (restauração da ausência)."""
    operacional = Path(settings.banco_operacional)
    return operacional.with_name(f"{operacional.name}.descartado-{_validar_execucao_id(execucao_id)}")


def _marco(nome):
    """Ponto nomeado dos fluxos da ausência. Não faz nada: é o gancho dos testes de interrupção."""


def _auxiliares(caminho):
    """`-journal`/`-wal`/`-shm` existentes do arquivo."""
    return [Path(f"{caminho}{sufixo}") for sufixo in _SUFIXOS_SQLITE if os.path.lexists(f"{caminho}{sufixo}")]


def _identidade(info):
    """`volume:índice` do arquivo (no Windows, o índice NTFS: muda se o arquivo for recriado)."""
    if not info.st_ino:
        raise OSError("o sistema de arquivos não informa a identidade dos arquivos (st_ino = 0)")
    return f"{info.st_dev}:{info.st_ino}"


def _arquivo_com_identidade(caminho, identidade):
    """True se `caminho` é um arquivo comum (não link) com a identidade registrada."""
    info = os.lstat(caminho)
    regular = stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400
    return regular and _identidade(info) == identidade


def _verificar_prazo(prazo, situacao):
    """Ponto único de conferência do prazo (também é o gancho dos testes de interrupção)."""
    if prazo is not None and time.monotonic() >= prazo:
        raise PrazoEsgotado(f"prazo esgotado: {situacao}")


def _restante(prazo, situacao):
    _verificar_prazo(prazo, situacao)
    return prazo - time.monotonic()


def sha256_arquivo(caminho, prazo=None):
    """SHA-256 do arquivo; com `prazo`, confere o prazo a cada bloco lido."""
    digest = hashlib.sha256()
    with open(caminho, "rb") as arquivo:
        while bloco := arquivo.read(TAMANHO_BLOCO):
            _verificar_prazo(prazo, f"hash de {Path(caminho).name}")
            digest.update(bloco)
    return digest.hexdigest()


def medir_stat(caminho):
    """`(st_size, st_mtime_ns)` do arquivo: a detecção LIMITADA de escrita externa (R3/L1).

    Arquivo ausente (e sem auxiliares) → None, a referência da ausência (P4.5.7). Auxiliares
    sem o arquivo → `OperacionalInconsistente`.
    """
    try:
        info = os.stat(caminho)
    except FileNotFoundError:
        if _auxiliares(caminho):
            raise OperacionalInconsistente(
                f"arquivos auxiliares do operacional sem o arquivo principal: {_auxiliares(caminho)}") from None
        return None
    return (info.st_size, info.st_mtime_ns)


def _abrir_somente_leitura(caminho, timeout=TIMEOUT_CONEXAO_S):
    """Abre sem poder escrever nem criar o arquivo (`mode=ro`)."""
    uri = Path(caminho).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=timeout)


@contextmanager
def _consultas_com_prazo(conn, prazo, situacao):
    """Interrompe qualquer consulta de `conn` quando o prazo passar → `PrazoEsgotado`."""
    if prazo is not None:
        conn.set_progress_handler(lambda: 1 if time.monotonic() >= prazo else 0, INSTRUCOES_POR_CONFERENCIA)
    try:
        yield conn
    except sqlite3.OperationalError as erro:
        if (getattr(erro, "sqlite_errorcode", 0) or 0) & 0xFF == sqlite3.SQLITE_INTERRUPT:
            raise PrazoEsgotado(f"prazo esgotado: {situacao}") from erro
        raise
    finally:
        if prazo is not None:
            conn.set_progress_handler(None, 0)


def _integro(conn):
    return conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def _identificador(nome):
    return '"' + nome.replace('"', '""') + '"'


def assinatura_logica(conn):
    """SHA-256 do conteúdo lógico: definições do esquema e todas as linhas, em ordem estável.

    Independe dos bytes do arquivo (páginas livres, contadores do cabeçalho). Os valores
    entram pelo `repr`, que distingue tipos (1, 1.0, '1', b'1') e preserva floats.
    """
    digest = hashlib.sha256()
    for objeto in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"):
        digest.update(repr(tuple(objeto)).encode("utf-8"))
    tabelas = conn.execute(
        "SELECT name, wr, ncol FROM pragma_table_list "
        "WHERE schema = 'main' AND type = 'table' AND (name NOT LIKE 'sqlite_%' OR name = 'sqlite_sequence') "
        "ORDER BY name").fetchall()
    for nome, sem_rowid, colunas in tabelas:
        ordem = ", ".join(str(i) for i in range(1, colunas + 1)) if sem_rowid else "rowid"
        digest.update(f"\x00tabela {nome!r}\x00".encode("utf-8"))
        for linha in conn.execute(f"SELECT * FROM {_identificador(nome)} ORDER BY {ordem}"):
            digest.update(repr(tuple(linha)).encode("utf-8"))
    return digest.hexdigest()


# --- cópia com prazo --------------------------------------------------------------------------

def copiar_banco(origem, destino, *, prazo):
    """Copia `origem` (aberta só para leitura) sobre `destino` com a API de backup do SQLite.

    `prazo` é absoluto (`time.monotonic()`). Ocupado ou lento demais → `PrazoEsgotado`, e
    o destino continua como estava. A origem precisa existir; o destino é criado se faltar.
    """
    _verificar_prazo(prazo, "antes de iniciar a cópia")
    with closing(_abrir_somente_leitura(origem)) as fonte, \
            closing(sqlite3.connect(destino, timeout=TIMEOUT_CONEXAO_S)) as alvo:
        def progresso(status, restantes, total):
            _verificar_prazo(prazo, f"cópia para {Path(destino).name} (status {status}, "
                                    f"{restantes}/{total} páginas restantes)")

        fonte.backup(alvo, pages=PAGINAS_POR_PASSO, progress=progresso, sleep=ESPERA_OCUPADO_S)


def _conferir_destino(destino, esperada, prazo, erro):
    """Depois da cópia: `integrity_check` + assinatura lógica igual à da origem.

    O destino é aberto para escrita de propósito: só assim o SQLite desfaz um journal
    pendente. Falha → `erro(mensagem)`.
    """
    with closing(sqlite3.connect(destino, timeout=_restante(prazo, "conferência"))) as conn, \
            _consultas_com_prazo(conn, prazo, f"conferência de {Path(destino).name}"):
        if not _integro(conn):
            raise erro(f"o operacional falhou no integrity_check após a cópia: {destino}")
        obtida = assinatura_logica(conn)
    if obtida != esperada:
        raise erro(f"o conteúdo do operacional não confere com a origem (assinatura {obtida} ≠ {esperada})")


# --- backup -----------------------------------------------------------------------------------

def _remover_parcial(parcial):
    """Apaga a cópia parcial E os arquivos auxiliares dela (defesa: ver P4.5.3, M10)."""
    for caminho in (parcial, *(Path(f"{parcial}{sufixo}") for sufixo in _SUFIXOS_SQLITE)):
        caminho.unlink(missing_ok=True)


def criar_backup(settings, execucao_id, *, prazo_s=PRAZO_PADRAO_S):
    """Faz o backup do operacional em `backups_dir/<execucao_id>.db` e devolve o SHA-256.

    1. recusa se o backup desta execução já existe (`FileExistsError`: nunca sobrescreve);
    2. copia para `<id>.db.parcial` (sobra de uma tentativa interrompida é descartada);
    3. confere o `integrity_check` da cópia, aberta só para leitura;
    4. calcula o SHA-256 e só então dá ao arquivo o nome definitivo.
    Qualquer falha remove a cópia parcial e propaga. O operacional é aberto só para
    leitura e não é alterado. Operacional ausente → `FileNotFoundError` (ver I7).
    """
    prazo = time.monotonic() + _validar_prazo_s(prazo_s)
    operacional = Path(settings.banco_operacional)
    final = caminho_backup(settings, execucao_id)
    if not operacional.is_file():
        raise FileNotFoundError(f"banco operacional ausente: {operacional}")
    if final.exists():
        raise FileExistsError(f"o backup desta execução já existe e não é sobrescrito: {final}")

    Path(settings.backups_dir).mkdir(parents=True, exist_ok=True)
    parcial = final.with_name(final.name + ".parcial")
    _remover_parcial(parcial)
    try:
        copiar_banco(operacional, parcial, prazo=prazo)
        with closing(_abrir_somente_leitura(parcial)) as conn, \
                _consultas_com_prazo(conn, prazo, "integrity_check do backup"):
            if not _integro(conn):
                raise BackupReprovado(f"a cópia do operacional falhou no integrity_check: {parcial}")
        digest = sha256_arquivo(parcial, prazo)
        os.replace(parcial, final)
    except BaseException:
        try:
            _remover_parcial(parcial)
        except OSError as erro:
            logger.warning("não foi possível remover o backup parcial %s: %s", parcial, erro)
        raise
    return digest


def preparar_backup(trava, settings, *, prazo_s=PRAZO_PADRAO_S):
    """Etapa `backup → promocao` da execução `trava.referencia`. Devolve o `stat_referencia`.

    - operacional presente: `criar_backup` + `registrar_backup_verificado` (hash); devolve
      o `medir_stat` medido depois;
    - operacional AUSENTE: cria a reserva com exclusividade e registra a ausência com a
      identidade dela (`registrar_ausencia_verificada`); devolve None. Se o registro falhar,
      a reserva é removida e a exceção propaga;
    - auxiliares sem o operacional → `OperacionalInconsistente`, nada é feito.
    """
    from api.meta.execucoes import registrar_ausencia_verificada, registrar_backup_verificado

    operacional = Path(settings.banco_operacional)
    if medir_stat(operacional) is not None:
        registrar_backup_verificado(trava, backup_sha256=criar_backup(settings, trava.referencia, prazo_s=prazo_s))
        return medir_stat(operacional)

    reserva = caminho_reserva(settings, trava.referencia)
    descritor = os.open(reserva, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0))
    os.close(descritor)
    try:
        registrar_ausencia_verificada(trava, ausencia_reserva=_identidade(os.lstat(reserva)))
    except BaseException:
        try:
            _remover_parcial(reserva)
        except OSError as erro:
            logger.warning("não foi possível remover a reserva %s: %s", reserva, erro)
        raise
    logger.info("execução %s: operacional ausente; ausência registrada e reserva criada", trava.referencia)
    return None


def _sem_leitores(caminho, prazo):
    """Prova, dentro do prazo, que nenhuma conexão SQLite usa o arquivo: obtém o lock
    EXCLUSIVE (só possível sem leitores nem escritores) e o solta sem escrever nada.
    Abre com `mode=rw`: nunca cria o arquivo."""
    uri = Path(caminho).resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=TIMEOUT_CONEXAO_S, autocommit=True)) as conn:
        while True:
            try:
                conn.execute("BEGIN EXCLUSIVE")
                break
            except sqlite3.OperationalError as erro:
                if (getattr(erro, "sqlite_errorcode", 0) or 0) & 0xFF not in (sqlite3.SQLITE_BUSY,
                                                                               sqlite3.SQLITE_LOCKED):
                    raise
                _verificar_prazo(prazo, f"há leitores no {Path(caminho).name}")
                time.sleep(ESPERA_OCUPADO_S)
        conn.execute("ROLLBACK")


# --- restaurador ------------------------------------------------------------------------------

class RestauradorOperacional:
    """Restaurador real do operacional (contrato `Restaurador` de `api/meta/execucoes.py`).

    A recuperação chama `verificar_backup` imediatamente antes de `restaurar` (I6), dentro
    do BEGIN IMMEDIATE do app_meta: duas instâncias nunca restauram ao mesmo tempo.
    Os dois métodos devolvem True só em caso de sucesso e explicam qualquer falha com uma
    exceção (que a recuperação registra e trata como falha). Ambos podem ser repetidos
    quantas vezes for preciso, inclusive depois de um processo morto no meio. Cada chamada
    tem o próprio prazo de `prazo_s`.

    `restaurar` escreve no operacional e por isso segura o lock exclusivo de coordenação
    (espera de até `prazo_lock_s`; o `prazo_s` só começa com o lock em mãos). Lock não obtido
    ou coordenação inválida → exceção, nada tocado. `verificar_backup` só lê o backup: sem lock.
    """

    def __init__(self, settings, *, prazo_s=PRAZO_PADRAO_S, prazo_lock_s=PRAZO_LOCK_ESCRITA_S):
        self._settings = settings
        self.prazo_s = _validar_prazo_s(prazo_s)
        self.prazo_lock_s = _validar_prazo_s(prazo_lock_s)

    def _conferir_hash(self, execucao, caminho, prazo):
        if execucao.backup_sha256 is None:
            raise BackupReprovado(f"a execução {execucao.id} não tem o hash do backup registrado "
                                  "(anterior ao esquema v2): o backup não pode ser conferido")
        if not caminho.is_file():
            raise BackupReprovado(f"o arquivo de backup não existe: {caminho}")
        atual = sha256_arquivo(caminho, prazo)
        if atual != execucao.backup_sha256:
            raise BackupReprovado(f"o SHA-256 do backup não confere com o registrado "
                                  f"({atual} ≠ {execucao.backup_sha256}): {caminho}")

    def verificar_backup(self, execucao):
        """Hash registrado + `integrity_check`, só com leitura: nunca altera o backup.
        Com a ausência registrada (v3), confere o registro: não há arquivo de backup."""
        return self._verificar(execucao, time.monotonic() + self.prazo_s)

    def restaurar(self, execucao):
        """Copia o backup sobre o operacional (prazo efetivo) e confirma o resultado.

        Confirmação: o hash do backup continua o registrado (antes e depois da cópia), o
        operacional passa no `integrity_check` e tem a mesma assinatura lógica do backup.
        Tudo com o lock exclusivo de coordenação (ver o docstring da classe).
        """
        with escrita_exclusiva(self._settings, prazo_s=self.prazo_lock_s):
            return self._restaurar(execucao, time.monotonic() + self.prazo_s)

    def _verificar(self, execucao, prazo):
        if execucao.ausencia_reserva is not None:
            if execucao.backup_sha256 is not None:
                raise BackupReprovado(f"a execução {execucao.id} tem hash E ausência registrados")
            _verificar_prazo(prazo, "verificação do registro de ausência")
            return True
        caminho = caminho_backup(self._settings, execucao.id)
        self._conferir_hash(execucao, caminho, prazo)
        with closing(_abrir_somente_leitura(caminho)) as conn, \
                _consultas_com_prazo(conn, prazo, "integrity_check do backup"):
            if not _integro(conn):
                raise BackupReprovado(f"o backup falhou no integrity_check: {caminho}")
        return True

    def _restaurar(self, execucao, prazo):
        if execucao.ausencia_reserva is not None:
            return self._restaurar_ausencia(execucao, prazo)
        caminho = caminho_backup(self._settings, execucao.id)
        operacional = Path(self._settings.banco_operacional)

        self._conferir_hash(execucao, caminho, prazo)
        with closing(_abrir_somente_leitura(caminho)) as conn, \
                _consultas_com_prazo(conn, prazo, "assinatura do backup"):
            esperada = assinatura_logica(conn)
        copiar_banco(caminho, operacional, prazo=prazo)
        self._conferir_hash(execucao, caminho, prazo)
        _conferir_destino(operacional, esperada, prazo, RestauracaoNaoConfirmada)
        logger.info("operacional restaurado a partir do backup da execução %s", execucao.id)
        return True

    def _restaurar_ausencia(self, execucao, prazo):
        """Volta à condição "operacional ausente" removendo só o que é da tentativa."""
        operacional = Path(self._settings.banco_operacional)
        reserva = caminho_reserva(self._settings, execucao.id)
        descarte = caminho_descarte(self._settings, execucao.id)
        identidade = execucao.ausencia_reserva
        _verificar_prazo(prazo, "restauração da ausência")

        if os.path.lexists(descarte) and not _arquivo_com_identidade(descarte, identidade):
            raise RestauracaoNaoConfirmada(f"{descarte.name} não é o arquivo desta tentativa: nada foi removido")
        if os.path.lexists(operacional):
            if not _arquivo_com_identidade(operacional, identidade):
                raise RestauracaoNaoConfirmada(
                    f"o operacional existente não foi criado por esta tentativa (identidade diferente da "
                    f"registrada): nada foi removido; intervenção manual necessária: {operacional}")
            if _auxiliares(operacional):
                raise RestauracaoNaoConfirmada(
                    f"o operacional da tentativa tem arquivos auxiliares {_auxiliares(operacional)}: foi "
                    "usado por alguém depois da promoção; nada foi removido")
            if os.path.lexists(descarte):
                raise RestauracaoNaoConfirmada(f"{descarte.name} e o operacional existem ao mesmo tempo")
            _sem_leitores(operacional, prazo)
            _marco("ausencia_sem_leitores")
            os.rename(operacional, descarte)   # Windows: recusado se ainda houver handle aberto
            _marco("ausencia_descarte_renomeado")
        elif _auxiliares(operacional):
            raise RestauracaoNaoConfirmada(
                f"arquivos auxiliares do operacional sem o arquivo principal {_auxiliares(operacional)}: "
                "estado ambíguo; nada foi removido")

        if os.path.lexists(descarte):
            descarte.unlink()
            _marco("ausencia_descarte_removido")
        _remover_parcial(reserva)   # a reserva (e o journal de uma cópia interrompida)

        sobras = [c for c in (operacional, descarte, reserva) if os.path.lexists(c)]
        sobras += _auxiliares(operacional) + _auxiliares(descarte) + _auxiliares(reserva)
        if sobras:
            raise RestauracaoNaoConfirmada(f"a ausência não pôde ser confirmada; ainda existem: {sobras}")
        logger.info("execução %s: condição de operacional ausente restaurada", execucao.id)
        return True


# --- promoção ---------------------------------------------------------------------------------

class SecaoDePromocao:
    """Os callbacks de UMA seção crítica de promoção, com um único prazo para a seção.

    Cumpre ao mesmo tempo os contratos de `promover_execucao`: `medir_stat()`, `Promotor`
    (`promover`) e `Restaurador` (`verificar_backup`, `restaurar`). O relógio começa na
    primeira chamada (a medição do `stat`, já dentro da seção) e vale para todas as
    seguintes. Uso único: uma seção nova para cada promoção.

    `staging` é o banco carregado e já validado pela execução (o caminho vem de quem chama:
    o fluxo de execução, fora da P4.5). Ele é aberto só para leitura e precisa continuar
    idêntico durante a cópia.

    Quem usa a seção precisa estar segurando o lock exclusivo de coordenação
    (`promover_staging` faz isso): `restaurar` aqui NÃO pede o lock de novo, porque ele não
    é reentrante e a restauração dentro da promoção esperaria por si mesma.
    """

    def __init__(self, settings, staging, *, prazo_s=PRAZO_PADRAO_S):
        self._settings = settings
        self.staging = Path(staging)
        self.prazo_s = _validar_prazo_s(prazo_s)
        self.prazo = None
        self._restaurador = RestauradorOperacional(settings, prazo_s=self.prazo_s)

    def _relogio(self):
        if self.prazo is None:
            self.prazo = time.monotonic() + self.prazo_s
        return self.prazo

    def medir_stat(self):
        self._relogio()
        return medir_stat(self._settings.banco_operacional)

    def _conferir_staging(self, prazo):
        if not self.staging.is_file():
            raise PromocaoNaoConfirmada(f"o staging não existe: {self.staging}")
        hash_staging = sha256_arquivo(self.staging, prazo)
        with closing(_abrir_somente_leitura(self.staging)) as conn, \
                _consultas_com_prazo(conn, prazo, "conferência do staging"):
            if not _integro(conn):
                raise PromocaoNaoConfirmada(f"o staging falhou no integrity_check: {self.staging}")
            esperada = assinatura_logica(conn)
        return hash_staging, esperada

    def promover(self, execucao):
        """Copia o staging sobre o operacional e confirma: True só se tudo conferiu."""
        prazo = self._relogio()
        if execucao.ausencia_reserva is not None:
            return self._promover_na_ausencia(execucao, prazo)
        operacional = Path(self._settings.banco_operacional)
        hash_staging, esperada = self._conferir_staging(prazo)
        copiar_banco(self.staging, operacional, prazo=prazo)
        if sha256_arquivo(self.staging, prazo) != hash_staging:
            raise PromocaoNaoConfirmada(f"o staging mudou durante a promoção: {self.staging}")
        _conferir_destino(operacional, esperada, prazo, PromocaoNaoConfirmada)
        logger.info("staging da execução %s promovido para o operacional", execucao.id)
        return True

    def _promover_na_ausencia(self, execucao, prazo):
        """Staging → reserva (conferida) → rename para o operacional, que não pode existir."""
        operacional = Path(self._settings.banco_operacional)
        reserva = caminho_reserva(self._settings, execucao.id)
        identidade = execucao.ausencia_reserva

        def operacional_livre(momento):
            if os.path.lexists(operacional) or _auxiliares(operacional):
                raise PromocaoNaoConfirmada(f"o operacional apareceu {momento}: a promoção na ausência "
                                            "não sobrescreve nada")

        try:
            reservada = _arquivo_com_identidade(reserva, identidade)
        except FileNotFoundError:
            reservada = False
        if not reservada:
            raise PromocaoNaoConfirmada(f"a reserva da promoção não existe ou não é a registrada: {reserva}")
        operacional_livre("antes da cópia")
        hash_staging, esperada = self._conferir_staging(prazo)
        copiar_banco(self.staging, reserva, prazo=prazo)
        if sha256_arquivo(self.staging, prazo) != hash_staging:
            raise PromocaoNaoConfirmada(f"o staging mudou durante a promoção: {self.staging}")
        _conferir_destino(reserva, esperada, prazo, PromocaoNaoConfirmada)
        if _auxiliares(reserva) or not _arquivo_com_identidade(reserva, identidade):
            raise PromocaoNaoConfirmada(f"a reserva mudou durante a promoção: {reserva}")
        _marco("ausencia_reserva_conferida")
        operacional_livre("durante a promoção")
        _verificar_prazo(prazo, "antes de publicar o operacional")
        os.rename(reserva, operacional)          # não sobrescreve: falha se algo apareceu
        _marco("ausencia_renomeado")
        if not _arquivo_com_identidade(operacional, identidade) or os.path.lexists(reserva):
            raise PromocaoNaoConfirmada("o operacional publicado não é a reserva conferida")
        logger.info("staging da execução %s promovido para o operacional (primeira execução)", execucao.id)
        return True

    def verificar_backup(self, execucao):
        return self._restaurador._verificar(execucao, self._relogio())

    def restaurar(self, execucao):
        return self._restaurador._restaurar(execucao, self._relogio())


def promover_staging(trava, settings, staging, *, stat_referencia, prazo_s=PRAZO_PADRAO_S,
                     prazo_lock_s=PRAZO_LOCK_ESCRITA_S):
    """Promove o `staging` da execução `trava.referencia` dentro da seção crítica.

    `stat_referencia` é o `medir_stat(settings.banco_operacional)` medido DEPOIS do backup
    verificado. Antes da seção crítica, espera até `prazo_lock_s` pelo lock exclusivo de
    coordenação e o segura até depois do COMMIT do app_meta (o `prazo_s` da seção só começa
    com o lock em mãos).

    Devolve o `ResultadoPromocao` de `promover_execucao` ou, se o lock não veio no orçamento,
    o de `falhar_por_operacional_em_uso` (nada tocado). As exceções propagam:
    `RestauracaoFalhou` quando nem promoveu nem restaurou, `TravaPerdida`,
    `CoordenacaoIndisponivel` (arquivo de coordenação ausente ou inválido: nada tocado)...
    """
    from api.meta.promocao import falhar_por_operacional_em_uso, promover_execucao

    prazo_lock_s = _validar_prazo_s(prazo_lock_s)
    secao = SecaoDePromocao(settings, staging, prazo_s=prazo_s)
    with ExitStack() as pilha:
        try:
            pilha.enter_context(escrita_exclusiva(settings, prazo_s=prazo_lock_s))
        except LockIndisponivel as erro:
            logger.warning("execução %s: lock exclusivo do operacional não obtido em %s s; promoção não "
                           "realizada", trava.referencia, prazo_lock_s)
            resultado = falhar_por_operacional_em_uso(
                trava, detalhe=f"o lock exclusivo de coordenação não foi obtido em {prazo_lock_s} s", causa=erro)
        else:
            resultado = promover_execucao(trava, stat_referencia=stat_referencia, medir_stat=secao.medir_stat,
                                          promotor=secao, restaurador=secao)
        if stat_referencia is None and resultado.motivo in ("escrita_externa", "operacional_em_uso"):
            # na ausência, nada foi copiado para a reserva (ou o operacional apareceu por
            # fora e não é tocado): só a reserva desta execução sai
            reserva = caminho_reserva(settings, trava.referencia)
            try:
                _remover_parcial(reserva)
            except OSError as erro:
                logger.warning("não foi possível remover a reserva %s: %s", reserva, erro)
    return resultado
