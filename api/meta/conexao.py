"""Conexões SQLite do banco de metadados.

Regras:
- toda conexão é aberta por `conectar()`, que aplica e VERIFICA `foreign_keys = ON`
  e `synchronous = FULL` (ambos valem por conexão, não ficam gravados no arquivo);
- `autocommit=True`: nenhuma transação implícita; transações só por `transacao()`;
- conexões curtas: `conectar()` é um gerenciador de contexto que sempre fecha.
"""
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

TIMEOUT_PADRAO = 5.0

# Contrato de datas: UTC, milissegundos e sufixo Z (ex.: 2026-12-19T14:03:22.517Z)
FORMATO_DATA = "%Y-%m-%dT%H:%M:%S.%fZ"
_ESTRUTURA_DATA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")

_SYNCHRONOUS_FULL = 2


class ConfiguracaoBancoInvalida(Exception):
    """A conexão não pôde ser configurada com os PRAGMAs exigidos."""


class DadoCorrompido(Exception):
    """Valor lido do banco não respeita o contrato esperado."""


def _configurar(conn):
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = FULL")

    foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    synchronous = conn.execute("PRAGMA synchronous").fetchone()[0]
    if foreign_keys != 1:
        raise ConfiguracaoBancoInvalida(f"foreign_keys efetivo = {foreign_keys!r}, esperado 1")
    if synchronous != _SYNCHRONOUS_FULL:
        raise ConfiguracaoBancoInvalida(f"synchronous efetivo = {synchronous!r}, esperado 2 (FULL)")


@contextmanager
def conectar(caminho, timeout=TIMEOUT_PADRAO):
    """Abre uma conexão configurada e a fecha ao sair do bloco, com ou sem erro.

    `timeout` é o tempo máximo (s) de espera por um lock do SQLite.
    Se a configuração falhar, a conexão é fechada antes de propagar o erro.
    """
    conn = sqlite3.connect(caminho, timeout=timeout, autocommit=True)
    try:
        try:
            _configurar(conn)
        except ConfiguracaoBancoInvalida:
            raise
        except sqlite3.Error as erro:
            raise ConfiguracaoBancoInvalida(f"falha ao configurar a conexão: {erro}") from erro
        yield conn
    finally:
        conn.close()


@contextmanager
def transacao(conn):
    """BEGIN IMMEDIATE → COMMIT, ou ROLLBACK em qualquer exceção (que é relançada).

    Não fecha a conexão: o ciclo de vida dela pertence a quem chamou.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        _desfazer(conn)
        raise
    try:
        conn.execute("COMMIT")
    except BaseException:
        _desfazer(conn)
        raise


def _desfazer(conn):
    """ROLLBACK sem mascarar a exceção original.

    Algumas falhas fazem o próprio SQLite encerrar a transação; nesse caso não
    há o que desfazer, e um erro do ROLLBACK não deve substituir o erro original.
    """
    if conn.in_transaction:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass


def agora_utc():
    """Data/hora atual em UTC no formato do contrato (24 caracteres, termina em Z)."""
    agora = datetime.now(timezone.utc)
    return agora.strftime("%Y-%m-%dT%H:%M:%S") + f".{agora.microsecond // 1000:03d}Z"


def ler_data(valor):
    """Converte uma data do contrato em `datetime` UTC; rejeita qualquer desvio.

    A estrutura é conferida antes (o `%f` do strptime aceitaria de 1 a 6 casas);
    o strptime rejeita datas e horários impossíveis.
    """
    if not isinstance(valor, str) or not _ESTRUTURA_DATA.fullmatch(valor):
        raise DadoCorrompido(f"data fora do formato AAAA-MM-DDTHH:MM:SS.mmmZ: {valor!r}")
    try:
        return datetime.strptime(valor, FORMATO_DATA).replace(tzinfo=timezone.utc)
    except ValueError as erro:
        raise DadoCorrompido(f"data impossível: {valor!r}") from erro
