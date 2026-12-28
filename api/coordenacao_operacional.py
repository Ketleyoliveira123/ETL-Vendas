"""Coordenação entre leituras e escritas do banco operacional (P4.6.2).

Problema (P4.6): a porta `exigir_operacional_disponivel` consulta o app_meta e não segura
nada; entre ela e a leitura, uma promoção ou uma restauração pode começar. Este módulo é o
lock de leitura/escrita que fecha essa janela; quem o usa (porta, promoção, restauração)
vem nas etapas seguintes.

Mecanismo (provado na P4.6.1): um SQLite SEPARADO, `<data>/coordenacao_operacional.db`,
usado só como lock entre processos e threads:
- `leitura_compartilhada`: `BEGIN` + `SELECT` → lock SHARED do SQLite, mantido até o fim do
  bloco. Várias leituras convivem;
- `escrita_exclusiva`: `BEGIN EXCLUSIVE` → lock EXCLUSIVE, sem escrever nada. Exclui
  leituras e outras escritas, inclusive de outra conexão do MESMO processo: quem já segura
  a exclusiva não pode pedi-la de novo (esperaria por si mesmo até o prazo).
Cada bloco usa a própria conexão, fechada ao sair (com ou sem erro).

Garantias:
- o lock é do sistema operacional, via SQLite: morte abrupta do processo o libera na hora.
  Não há lease nem relógio de parede;
- prazo só pelo relógio monotônico: tentativa a cada `ESPERA_ENTRE_TENTATIVAS_S` e UMA
  tentativa final depois do prazo (um processo congelado, ex.: Modern Standby do Windows,
  não acusa falsa falha). A recusa pode passar do prazo em algumas dezenas de ms;
- o arquivo nunca recebe escrita depois de criado, e este módulo nunca o remove;
- journal DELETE obrigatório: WAL é recusado pelo cabeçalho ANTES de conectar (em WAL,
  leitores não bloqueiam o EXCLUSIVE e a exclusão deixaria de valer: medido na P4.6.1);
- adquirir nunca cria o arquivo (`mode=rw`) e, com o lock em mãos, confere o esquema exato,
  a linha única e o journal: ausente ou inválido → `CoordenacaoIndisponivel` (falha fechada). Quem cria é `preparar_coordenacao`, idempotente, que monta o arquivo num
  temporário `<nome>.criando-<uuid4>` e o publica com um link físico (atômico; falha se o
  destino já existir): o caminho final nunca existe pela metade. O temporário é removido
  em seguida; se o processo morrer antes disso, ele fica para trás (inofensivo, sem
  limpeza automática).

Limite conhecido: não há preferência pelo escritor. Leituras contínuas e sobrepostas
impedem a exclusiva indefinidamente (medido na P4.6.1); quem usa a exclusiva precisa antes
fechar a porta para leituras novas (no fluxo da P4.6, a etapa `promocao` no app_meta).

Validação: só no Windows 11 (Python 3.13.5, SQLite 3.49.1), em sistema de arquivos local.
Este módulo não conhece o banco operacional nem o app_meta: só `settings.data_dir`.
"""
import contextlib
import logging
import math
import os
import sqlite3
import time
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = [
    "ESPERA_ENTRE_TENTATIVAS_S",
    "NOME_ARQUIVO",
    "PRAZO_PREPARO_S",
    "CoordenacaoIndisponivel",
    "LockIndisponivel",
    "caminho_coordenacao",
    "escrita_exclusiva",
    "leitura_compartilhada",
    "preparar_coordenacao",
]

NOME_ARQUIVO = "coordenacao_operacional.db"
ESPERA_ENTRE_TENTATIVAS_S = 0.01
PRAZO_PREPARO_S = 5.0          # espera máxima pelo lock ao conferir o arquivo em `preparar_coordenacao`

_DDL = "CREATE TABLE coordenacao (id INTEGER PRIMARY KEY CHECK (id = 1)) STRICT"
_ESQUEMA = [("table", "coordenacao", "coordenacao", _DDL)]
_ASSINATURA = b"SQLite format 3\x00"
_SUFIXO_TEMPORARIO = ".criando-"


class CoordenacaoIndisponivel(Exception):
    """O arquivo de coordenação não existe ou não é válido: nenhum lock pode ser dado."""


class LockIndisponivel(TimeoutError):
    """O lock não foi obtido dentro do prazo (nem na tentativa final)."""


def caminho_coordenacao(settings):
    return Path(settings.data_dir) / NOME_ARQUIVO


def _validar_prazo_s(prazo_s):
    if isinstance(prazo_s, bool) or not isinstance(prazo_s, (int, float)):
        raise TypeError(f"prazo_s deve ser numérico; recebido {prazo_s!r}")
    if not math.isfinite(prazo_s) or prazo_s <= 0:
        raise ValueError(f"prazo_s deve ser finito e positivo; recebido {prazo_s!r}")
    return float(prazo_s)


def _dormir(segundos):
    """Espera entre tentativas (gancho dos testes de congelamento)."""
    time.sleep(segundos)


def _ocupado(erro):
    codigo = getattr(erro, "sqlite_errorcode", None)
    return codigo is not None and (codigo & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _conferir_cabecalho(caminho):
    """Recusa, sem conectar, o que não é um SQLite em journal de rollback."""
    try:
        with open(caminho, "rb") as arquivo:
            cabecalho = arquivo.read(100)
    except OSError as erro:
        raise CoordenacaoIndisponivel(f"arquivo de coordenação inacessível: {caminho} ({erro})") from erro
    if len(cabecalho) < 100 or not cabecalho.startswith(_ASSINATURA):
        raise CoordenacaoIndisponivel(f"{caminho} não é um banco SQLite de coordenação")
    versoes = (cabecalho[18], cabecalho[19])
    if versoes != (1, 1):
        raise CoordenacaoIndisponivel(f"{caminho} não está em journal de rollback (versões {versoes}): "
                                      "WAL não é aceito")


def _abrir(caminho):
    _conferir_cabecalho(caminho)
    uri = Path(caminho).resolve().as_uri() + "?mode=rw"
    try:
        return sqlite3.connect(uri, uri=True, timeout=0, autocommit=True)
    except sqlite3.Error as erro:
        raise CoordenacaoIndisponivel(f"não foi possível abrir {caminho}: {erro}") from erro


def _tentar(conn, comando):
    """Uma tentativa: True com o lock em mãos; False se ocupado (nada fica preso)."""
    try:
        conn.execute(comando)
    except sqlite3.Error as erro:
        if _ocupado(erro):
            return False
        raise CoordenacaoIndisponivel(f"falha ao pedir o lock ({comando}): {erro}") from erro
    try:
        # no BEGIN (sem EXCLUSIVE), é a primeira leitura que pega o SHARED
        esquema = conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY name").fetchall()
        linhas = conn.execute("SELECT id FROM coordenacao").fetchall() if esquema == _ESQUEMA else None
        modo = conn.execute("PRAGMA journal_mode").fetchone()[0]
    except sqlite3.Error as erro:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        if _ocupado(erro):
            return False
        raise CoordenacaoIndisponivel(f"arquivo de coordenação inválido: {erro}") from erro
    if esquema != _ESQUEMA or linhas != [(1,)] or modo != "delete":
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise CoordenacaoIndisponivel(f"não é o arquivo de coordenação (esquema {esquema!r}, linhas {linhas!r}, "
                                      f"journal {modo!r})")
    return True


def _adquirir(conn, comando, limite, prazo_s):
    tentativas = 0
    while time.monotonic() < limite:
        tentativas += 1
        if _tentar(conn, comando):
            return
        _dormir(ESPERA_ENTRE_TENTATIVAS_S)
    tentativas += 1
    if _tentar(conn, comando):                 # tentativa final, depois do prazo
        return
    raise LockIndisponivel(f"lock de coordenação ({comando}) não obtido em {prazo_s} s ({tentativas} tentativas)")


@contextlib.contextmanager
def _segurar(settings, comando, prazo_s):
    prazo_s = _validar_prazo_s(prazo_s)
    limite = time.monotonic() + prazo_s
    conn = _abrir(caminho_coordenacao(settings))
    try:
        _adquirir(conn, comando, limite, prazo_s)
        try:
            yield conn
        finally:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
    finally:
        conn.close()   # fechar também solta o lock, mesmo se o ROLLBACK falhou


@contextlib.contextmanager
def leitura_compartilhada(settings, *, prazo_s):
    """Lock de LEITURA: convive com outras leituras; exclui a escrita. `LockIndisponivel`
    se não vier em `prazo_s`; `CoordenacaoIndisponivel` se o arquivo faltar ou for inválido."""
    with _segurar(settings, "BEGIN", prazo_s):
        yield


@contextlib.contextmanager
def escrita_exclusiva(settings, *, prazo_s):
    """Lock de ESCRITA: exclui leituras e outras escritas (inclusive do mesmo processo).
    Não é reentrante. Mesmas exceções de `leitura_compartilhada`."""
    with _segurar(settings, "BEGIN EXCLUSIVE", prazo_s):
        yield


# --- criação -------------------------------------------------------------------------------

def _publicar(caminho):
    temporario = caminho.with_name(f"{caminho.name}{_SUFIXO_TEMPORARIO}{uuid.uuid4()}")
    try:
        try:
            with contextlib.closing(sqlite3.connect(temporario, autocommit=True)) as conn:
                modo = conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
                if modo != "delete":
                    raise CoordenacaoIndisponivel(f"journal_mode efetivo = {modo!r} ao criar {temporario}")
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(_DDL)
                conn.execute("INSERT INTO coordenacao (id) VALUES (1)")
                conn.execute("COMMIT")
            os.link(temporario, caminho)        # atômico; FileExistsError se outro publicou antes
        except FileExistsError:
            pass
        except (OSError, sqlite3.Error) as erro:
            raise CoordenacaoIndisponivel(f"não foi possível criar {caminho}: {erro}") from erro
    finally:
        try:
            os.unlink(temporario)               # só o temporário desta chamada
        except FileNotFoundError:
            pass
        except OSError as erro:
            logger.warning("não foi possível remover o temporário %s: %s", temporario, erro)


def preparar_coordenacao(settings, *, prazo_s=PRAZO_PREPARO_S):
    """Garante o arquivo de coordenação: cria se faltar e confere o que existe.

    Idempotente e seguro com várias instâncias ao mesmo tempo. Um arquivo existente nunca é
    alterado: se não for o de coordenação (outro conteúdo, WAL...), `CoordenacaoIndisponivel`.
    A conferência usa a leitura compartilhada; `LockIndisponivel` se uma escrita a segurar
    além de `prazo_s`.
    """
    caminho = caminho_coordenacao(settings)
    if not os.path.lexists(caminho):
        _publicar(caminho)
    with _segurar(settings, "BEGIN", prazo_s):   # a aquisição confere cabeçalho, esquema, linha e journal
        pass
