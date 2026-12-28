"""P4.5.2: `carregar_dados` fecha a conexão SQLite de forma determinística.

Toda `sqlite3.Connection` do CPython forma um ciclo de referências com o próprio cache
de comandos: sem `close()` explícito, ela só é destruída quando o coletor de ciclos
rodar. No Windows, enquanto isso, o arquivo fica preso (WinError 32 ao renomear ou
apagar). Por isso estes testes rodam com o coletor DESLIGADO: se o arquivo ficar livre,
foi o fechamento explícito, não o `gc`.

Duas provas independentes:
- arquivo: renomear e apagar o banco logo depois da carga (só discrimina no Windows,
  onde um handle aberto impede a operação);
- conexão: a conexão criada pela carga está fechada ao final (vale em qualquer sistema).

Tudo em `tmp_path`; nunca usa os caminhos padrão de `data/`.
"""
import gc
import os
import sqlite3

import pytest

from src import load_data
from src.load_data import carregar_dados

CABECALHO = ("id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda,"
             "nome,cidade,estado,nome_produto,categoria,preco_referencia")


def _linha(i, quantidade=1, nome="Ana"):
    return f"{i},{i},{i},{quantidade},10.0,2024-01-0{1 + i % 9},{nome},Recife,PE,Caneta,Papelaria,10.0"


def _escrever(processed, linhas, cabecalho=CABECALHO):
    processed.mkdir(exist_ok=True)
    (processed / "vendas_integradas.csv").write_text(
        "\n".join([cabecalho, *linhas]) + "\n", encoding="utf-8")


# cada falha acontece DENTRO do bloco da conexão (depois do executescript)
FALHAS = {
    "check_quantidade": ([_linha(1), _linha(2, quantidade=0)], CABECALHO, sqlite3.IntegrityError),
    "not_null_nome": ([_linha(1), _linha(2, nome="")], CABECALHO, sqlite3.IntegrityError),
    "coluna_inexistente": ([_linha(1) + ",x"], CABECALHO + ",obs", sqlite3.OperationalError),
}


@pytest.fixture
def sem_gc():
    """Coleta o lixo anterior e desliga o coletor durante o teste."""
    gc.collect()
    estava_ligado = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if estava_ligado:
            gc.enable()


@pytest.fixture
def espiao_conexoes(monkeypatch):
    """Guarda as conexões abertas por `carregar_dados` (sem alterar o comportamento)."""
    abertas = []
    original = sqlite3.connect

    def conectar(*args, **kwargs):
        conn = original(*args, **kwargs)
        abertas.append(conn)
        return conn

    monkeypatch.setattr(load_data.sqlite3, "connect", conectar)
    return abertas


def _fechada(conn):
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def _contar(db):
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return conn.execute("SELECT COUNT(*) FROM vendas").fetchone()[0]
    finally:
        conn.close()


# --- arquivo livre logo depois da carga, com o gc desligado ---------------------------------

def test_carga_bem_sucedida_libera_o_arquivo_sem_gc(tmp_path, sem_gc):
    processed, db = tmp_path / "processed", tmp_path / "staging.db"
    _escrever(processed, [_linha(i) for i in range(1, 6)])

    total = carregar_dados(processed_dir=processed, db_path=db)

    destino = tmp_path / "promovido.db"
    os.replace(db, destino)          # WinError 32 se a conexão continuasse aberta
    assert total == 5
    assert _contar(destino) == 5     # dados confirmados antes do fechamento
    os.remove(destino)


def test_carga_repetida_no_mesmo_arquivo_libera_o_arquivo_sem_gc(tmp_path, sem_gc):
    processed, db = tmp_path / "processed", tmp_path / "staging.db"
    _escrever(processed, [_linha(i) for i in range(1, 4)])
    carregar_dados(processed_dir=processed, db_path=db)
    _escrever(processed, [_linha(i) for i in range(1, 8)])

    total = carregar_dados(processed_dir=processed, db_path=db)

    assert total == 7
    os.replace(db, tmp_path / "promovido.db")
    os.remove(tmp_path / "promovido.db")


@pytest.mark.parametrize("caso", FALHAS)
def test_carga_com_falha_libera_o_arquivo_sem_gc(tmp_path, sem_gc, caso):
    linhas, cabecalho, excecao = FALHAS[caso]
    processed, db = tmp_path / "processed", tmp_path / "staging.db"
    _escrever(processed, linhas, cabecalho)

    with pytest.raises(excecao) as capturada:
        carregar_dados(processed_dir=processed, db_path=db)

    # a exceção (e o traceback, com os frames da carga) continua viva aqui de propósito
    assert capturada.value is not None
    os.replace(db, tmp_path / "descartado.db")
    os.remove(tmp_path / "descartado.db")


@pytest.mark.parametrize("caso", FALHAS)
def test_carga_com_falha_continua_desfazendo_as_insercoes(tmp_path, sem_gc, caso):
    linhas, cabecalho, excecao = FALHAS[caso]
    processed, db = tmp_path / "processed", tmp_path / "staging.db"
    _escrever(processed, linhas, cabecalho)

    with pytest.raises(excecao):
        carregar_dados(processed_dir=processed, db_path=db)

    assert _contar(db) == 0          # mesmo comportamento de antes: nada inserido fica


# --- a conexão da carga termina fechada (independe do sistema operacional) -----------------

def test_conexao_da_carga_bem_sucedida_termina_fechada(tmp_path, sem_gc, espiao_conexoes):
    processed = tmp_path / "processed"
    _escrever(processed, [_linha(1)])

    carregar_dados(processed_dir=processed, db_path=tmp_path / "staging.db")

    assert len(espiao_conexoes) == 1
    assert _fechada(espiao_conexoes[0])


@pytest.mark.parametrize("caso", FALHAS)
def test_conexao_da_carga_com_falha_termina_fechada(tmp_path, sem_gc, espiao_conexoes, caso):
    linhas, cabecalho, excecao = FALHAS[caso]
    processed = tmp_path / "processed"
    _escrever(processed, linhas, cabecalho)

    with pytest.raises(excecao):
        carregar_dados(processed_dir=processed, db_path=tmp_path / "staging.db")

    assert len(espiao_conexoes) == 1
    assert _fechada(espiao_conexoes[0])
