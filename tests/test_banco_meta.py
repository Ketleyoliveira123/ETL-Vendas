"""Testes do banco de metadados (P4.2).

Etapa 1: camada de conexão (api/meta/conexao.py).
Todos os bancos ficam em tmp_path; nenhum teste toca em data/.
"""
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest

from api.meta import conexao
from api.meta.conexao import (
    ConfiguracaoBancoInvalida,
    DadoCorrompido,
    agora_utc,
    conectar,
    ler_data,
    transacao,
)

FORMATO_ESPERADO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")


@pytest.fixture
def caminho_db(tmp_path):
    return tmp_path / "meta_teste.db"


def esta_fechada(conn):
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


# --- conectar(): abertura e configuração -----------------------------------------

def test_conectar_abre_conexao_utilizavel(caminho_db):
    with conectar(caminho_db) as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    assert caminho_db.exists()


def test_conectar_usa_autocommit_explicito(caminho_db):
    with conectar(caminho_db) as conn:
        assert conn.autocommit is True


def test_conectar_configura_row_factory(caminho_db):
    with conectar(caminho_db) as conn:
        assert conn.row_factory is sqlite3.Row
        linha = conn.execute("SELECT 1 AS valor").fetchone()
        assert linha["valor"] == 1


def test_conectar_ativa_foreign_keys(caminho_db):
    with conectar(caminho_db) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_conectar_define_synchronous_full(caminho_db):
    with conectar(caminho_db) as conn:
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2


def test_configuracao_vale_para_cada_conexao_nova(caminho_db):
    """foreign_keys e synchronous são por conexão: cada abertura precisa aplicá-los."""
    for _ in range(3):
        with conectar(caminho_db) as conn:
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2


def test_conectar_fecha_a_conexao_ao_sair_do_bloco(caminho_db):
    with conectar(caminho_db) as conn:
        pass
    assert esta_fechada(conn)


def test_conectar_fecha_a_conexao_quando_o_bloco_falha(caminho_db):
    with pytest.raises(RuntimeError):
        with conectar(caminho_db) as conn:
            raise RuntimeError("falha do chamador")
    assert esta_fechada(conn)


def test_conectar_respeita_o_timeout(caminho_db):
    """Com outra conexão segurando o lock de escrita, BEGIN IMMEDIATE espera ~timeout."""
    bloqueadora = sqlite3.connect(caminho_db, autocommit=True)
    try:
        bloqueadora.execute("BEGIN IMMEDIATE")
        with conectar(caminho_db, timeout=0.3) as conn:
            inicio = time.monotonic()
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                conn.execute("BEGIN IMMEDIATE")
            decorrido = time.monotonic() - inicio
        assert 0.2 <= decorrido < 3.0
    finally:
        bloqueadora.execute("ROLLBACK")
        bloqueadora.close()


# --- conectar(): falhas de configuração ------------------------------------------

def _instalar_conexao_falsa(monkeypatch, *, pragma_alvo, resultado=None, erro=None):
    """Faz sqlite3.connect devolver uma conexão cujo PRAGMA de leitura falha ou mente.

    Retorna a lista onde as conexões criadas são registradas, para conferir o fechamento.
    """
    conexoes = []
    connect_original = sqlite3.connect

    class ConexaoFalsa(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql.strip().upper() == pragma_alvo:
                if erro is not None:
                    raise erro
                return super().execute(f"SELECT {resultado}")
            return super().execute(sql, *args)

    def connect_falso(*args, **kwargs):
        conn = connect_original(*args, factory=ConexaoFalsa, **kwargs)
        conexoes.append(conn)
        return conn

    monkeypatch.setattr(conexao.sqlite3, "connect", connect_falso)
    return conexoes


@pytest.mark.parametrize(
    "pragma_alvo, resultado",
    [("PRAGMA SYNCHRONOUS", 1), ("PRAGMA FOREIGN_KEYS", 0)],
)
def test_valor_efetivo_diferente_gera_erro_e_fecha(monkeypatch, caminho_db, pragma_alvo, resultado):
    conexoes = _instalar_conexao_falsa(monkeypatch, pragma_alvo=pragma_alvo, resultado=resultado)

    with pytest.raises(ConfiguracaoBancoInvalida):
        with conectar(caminho_db):
            pytest.fail("o bloco não deveria executar")

    assert len(conexoes) == 1
    assert esta_fechada(conexoes[0])


def test_erro_sqlite_ao_configurar_gera_erro_e_fecha(monkeypatch, caminho_db):
    conexoes = _instalar_conexao_falsa(
        monkeypatch,
        pragma_alvo="PRAGMA SYNCHRONOUS = FULL",
        erro=sqlite3.OperationalError("falha simulada"),
    )

    with pytest.raises(ConfiguracaoBancoInvalida) as info:
        with conectar(caminho_db):
            pytest.fail("o bloco não deveria executar")

    assert isinstance(info.value.__cause__, sqlite3.OperationalError)
    assert esta_fechada(conexoes[0])


# --- transacao() -------------------------------------------------------------------

@pytest.fixture
def conn_tabela(caminho_db):
    with conectar(caminho_db) as conn:
        conn.execute("CREATE TABLE t (v INTEGER)")
        yield conn


def contar(conn):
    return conn.execute("SELECT COUNT(*) FROM t").fetchone()[0]


def test_transacao_confirma_em_caso_de_sucesso(conn_tabela, caminho_db):
    with transacao(conn_tabela):
        conn_tabela.execute("INSERT INTO t VALUES (1)")

    assert not conn_tabela.in_transaction
    with conectar(caminho_db) as outra:  # visível para outra conexão = confirmado
        assert contar(outra) == 1


def test_transacao_desfaz_em_caso_de_excecao(conn_tabela):
    with pytest.raises(ValueError, match="original"):
        with transacao(conn_tabela):
            conn_tabela.execute("INSERT INTO t VALUES (1)")
            raise ValueError("original")

    assert not conn_tabela.in_transaction
    assert contar(conn_tabela) == 0


def test_transacao_preserva_a_excecao_original(conn_tabela):
    erro = KeyError("x")
    with pytest.raises(KeyError) as info:
        with transacao(conn_tabela):
            raise erro
    assert info.value is erro


def test_transacao_nao_fecha_a_conexao(conn_tabela):
    with transacao(conn_tabela):
        pass
    with pytest.raises(RuntimeError):
        with transacao(conn_tabela):
            raise RuntimeError
    assert not esta_fechada(conn_tabela)


def test_transacao_usa_begin_immediate(conn_tabela, caminho_db):
    """IMMEDIATE reserva a escrita no início: outra conexão não consegue escrever."""
    with transacao(conn_tabela):
        with conectar(caminho_db, timeout=0.1) as outra:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                outra.execute("BEGIN IMMEDIATE")


def test_transacao_preserva_excecao_se_sqlite_ja_desfez(conn_tabela):
    """Se a transação já foi encerrada dentro do bloco, o ROLLBACK não mascara o erro."""
    with pytest.raises(ValueError, match="original"):
        with transacao(conn_tabela):
            conn_tabela.execute("ROLLBACK")
            raise ValueError("original")
    assert not conn_tabela.in_transaction


# --- agora_utc() -------------------------------------------------------------------

def test_agora_utc_tem_formato_exato():
    valor = agora_utc()
    assert len(valor) == 24
    assert FORMATO_ESPERADO.fullmatch(valor)


def test_agora_utc_esta_em_utc():
    lido = ler_data(agora_utc())
    assert abs(datetime.now(timezone.utc) - lido) < timedelta(seconds=5)


def test_agora_utc_ordena_como_texto():
    a = agora_utc()
    time.sleep(0.01)
    b = agora_utc()
    assert a < b


# --- ler_data() ----------------------------------------------------------------------

def test_ler_data_aceita_data_valida():
    lido = ler_data("2026-12-19T14:03:22.517Z")
    assert lido == datetime(2026, 12, 19, 14, 3, 22, 517000, tzinfo=timezone.utc)


def test_ler_data_aceita_29_de_fevereiro_em_ano_bissexto():
    assert ler_data("2028-02-29T00:00:00.000Z").day == 29


@pytest.mark.parametrize(
    "valor",
    ["2026-02-30T10:00:00.000Z", "2026-02-29T10:00:00.000Z", "2026-13-01T10:00:00.000Z",
     "2026-04-31T10:00:00.000Z", "2026-00-10T10:00:00.000Z"],
)
def test_ler_data_rejeita_data_impossivel(valor):
    with pytest.raises(DadoCorrompido):
        ler_data(valor)


@pytest.mark.parametrize(
    "valor",
    ["2026-12-19T25:00:00.000Z", "2026-12-19T10:60:00.000Z", "2026-12-19T10:00:61.000Z"],
)
def test_ler_data_rejeita_horario_impossivel(valor):
    with pytest.raises(DadoCorrompido):
        ler_data(valor)


@pytest.mark.parametrize(
    "valor",
    [
        "2026-12-19T14:03:22Z",             # sem milissegundos
        "2026-12-19T14:03:22.5Z",           # 1 casa decimal
        "2026-12-19T14:03:22.517000Z",      # microssegundos
        "2026-12-19T14:03:22.517",          # sem Z
        "2026-12-19T14:03:22.517+00:00",    # offset em vez de Z
        "2026-12-19 14:03:22.517Z",         # espaço em vez de T
        "2026-12-19t14:03:22.517z",         # minúsculas
        " 2026-12-19T14:03:22.517Z",        # espaço extra
        "2026-12-19T14:03:22.517Z\n",       # quebra de linha
        "２０２６-12-19T14:03:22.517Z",       # dígitos não ASCII
        "",
        "não é data",
    ],
)
def test_ler_data_rejeita_formatos_invalidos(valor):
    with pytest.raises(DadoCorrompido):
        ler_data(valor)


@pytest.mark.parametrize("valor", [None, 20261219, b"2026-12-19T14:03:22.517Z"])
def test_ler_data_rejeita_tipos_nao_texto(valor):
    with pytest.raises(DadoCorrompido):
        ler_data(valor)
