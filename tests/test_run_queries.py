"""`src/run_queries.py` (P4.6.6): somente leitura, transação única e conexão fechada.

O script fica FORA da coordenação da API (importá-la inverteria as camadas): a restrição
operacional é não rodá-lo com a API ou o ETL ativos. Mesmo assim ele não pode criar o
banco, misturar versões entre consultas nem deixar o arquivo aberto.

Sempre com `db_path` num diretório temporário: o data/ real nunca é usado.
"""
import hashlib
import os
import sqlite3
from contextlib import closing

import pytest

from src import run_queries

CONSULTAS = {"Primeira": "SELECT count(*) FROM t\n", "Segunda": "SELECT sum(n) FROM t\n"}


@pytest.fixture
def banco(tmp_path):
    caminho = tmp_path / "salesflow.db"
    with closing(sqlite3.connect(caminho)) as conn, conn:
        conn.execute("CREATE TABLE t (n INTEGER)")
        conn.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(10)])
    return caminho


@pytest.fixture(autouse=True)
def consultas_de_teste(monkeypatch):
    monkeypatch.setattr(run_queries, "carregar_consultas", lambda: dict(CONSULTAS))


def test_imprime_o_resultado_de_cada_consulta(banco, capsys):
    run_queries.executar_consultas(banco)
    assert capsys.readouterr().out == "\n--- Primeira ---\n(10,)\n\n--- Segunda ---\n(45,)\n"


def test_banco_ausente_falha_sem_criar_o_arquivo(tmp_path):
    ausente = tmp_path / "salesflow.db"
    with pytest.raises(sqlite3.OperationalError):
        run_queries.executar_consultas(ausente)
    assert os.listdir(tmp_path) == []


def test_nao_altera_o_banco_e_fecha_a_conexao(banco):
    antes = hashlib.sha256(banco.read_bytes()).hexdigest()
    run_queries.executar_consultas(banco)
    assert hashlib.sha256(banco.read_bytes()).hexdigest() == antes
    assert sorted(p.name for p in banco.parent.iterdir()) == ["salesflow.db"]   # sem -journal
    banco.rename(banco.with_name("renomeado.db"))   # Windows: recusado com a conexão aberta


def test_conexao_fechada_mesmo_com_erro_na_consulta(banco, monkeypatch):
    monkeypatch.setattr(run_queries, "carregar_consultas", lambda: {"Quebrada": "SELECT * FROM nao_existe\n"})
    with pytest.raises(sqlite3.OperationalError):
        run_queries.executar_consultas(banco)
    banco.rename(banco.with_name("renomeado.db"))


def test_todas_as_consultas_leem_a_mesma_versao(banco, monkeypatch):
    """Entre a primeira e a segunda consulta, uma escrita externa não consegue confirmar:
    a leitura segura um único retrato do banco (transação única) até o fim."""
    tentativas = []
    imprimir = print

    def imprimir_e_escrever(*argumentos, **opcoes):
        if argumentos and argumentos[0] == "\n--- Segunda ---":
            with closing(sqlite3.connect(banco, timeout=0)) as escritor:
                try:
                    with escritor:
                        escritor.execute("INSERT INTO t VALUES (1000)")
                    tentativas.append("confirmou")
                except sqlite3.OperationalError as erro:
                    tentativas.append(str(erro))
        imprimir(*argumentos, **opcoes)

    monkeypatch.setattr(run_queries, "print", imprimir_e_escrever, raising=False)
    run_queries.executar_consultas(banco)

    assert tentativas == ["database is locked"]
    with closing(sqlite3.connect(banco)) as conn:
        assert conn.execute("SELECT count(*), sum(n) FROM t").fetchone() == (10, 45)
