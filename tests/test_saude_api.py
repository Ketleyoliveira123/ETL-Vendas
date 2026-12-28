"""Health check de prontidão `GET /api/saude` (P6.2; decisão 4 da P4.1).

Tudo em `tmp_path`; o operacional vem do ETL real sobre CSVs sintéticos (o mesmo gerador dos
testes da P6.1). Cada verificação falha isoladamente; as condições da P6.2 têm teste próprio:
(1) 4, 5 e 6 na MESMA leitura, conexão, transação e posse do lock; (2) a revalidação dentro
da leitura conta como `situacao_operacional`; (3) nada de caminho, exceção, repr ou
traceback; (4) não cria bancos nem recupera; (5) `/api/ping` inalterado.
"""
import sqlite3
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import disponibilidade
from api.coordenacao_operacional import CoordenacaoIndisponivel, escrita_exclusiva
from api.meta import execucoes as meta_execucoes
from api.meta.execucoes import SituacaoOperacional
from api.routers import sistema
from test_consultas_api import erro as erro_padrao  # noqa: F401
from test_consultas_api import gerar_operacional, meta, nova_app  # noqa: F401 — fixtures
from test_execucao_post import seguro

NOMES = ("aplicacao", "metadados", "situacao_operacional", "conexao_operacional", "tabela_vendas", "colunas_vendas")


# --- infraestrutura -----------------------------------------------------------------------------

@pytest.fixture
def client(meta):
    with TestClient(nova_app(meta)) as cliente:
        yield cliente


def saude(cliente, settings):
    resposta = seguro(cliente.get("/api/saude"), settings)
    assert resposta.headers["cache-control"] == "no-store"
    return resposta


def falhou_em(resposta, nome, codigo, *, retry=None):
    """503 no envelope padrão; antes de `nome` tudo ok, `nome` falhou, depois nao_verificado."""
    assert resposta.status_code == 503, resposta.text
    detalhe = resposta.json()["detail"]
    assert set(detalhe) == {"codigo", "mensagem", "verificacoes"}
    assert detalhe["codigo"] == codigo
    i = NOMES.index(nome)
    esperado = ([{"nome": n, "status": "ok"} for n in NOMES[:i]]
                + [{"nome": nome, "status": "falhou", "codigo": codigo}]
                + [{"nome": n, "status": "nao_verificado"} for n in NOMES[i + 1:]])
    assert detalhe["verificacoes"] == esperado
    if retry is not None:
        assert ("retry-after" in resposta.headers) is retry
    return detalhe


def situacao(nome):
    def falsa(*_, **__):
        return SituacaoOperacional(nome, str(uuid.uuid4()))
    return falsa


def ocupado(*_, **__):
    erro = sqlite3.OperationalError("database is locked")
    erro.sqlite_errorcode = sqlite3.SQLITE_BUSY
    raise erro


def quebrado(*_, **__):
    raise sqlite3.DatabaseError("C:\\segredo\\app_meta.db: file is not a database <x>")


# --- tudo ok ------------------------------------------------------------------------------------

def test_tudo_ok(meta, client, tmp_path):
    gerar_operacional(meta, tmp_path)
    resposta = saude(client, meta)
    assert resposta.status_code == 200
    assert resposta.json() == {"status": "ok", "verificacoes": [{"nome": n, "status": "ok"} for n in NOMES]}


# --- 1. aplicação --------------------------------------------------------------------------------

def test_antes_da_subida(meta):
    falhou_em(saude(TestClient(nova_app(meta, inicializar_meta=False)), meta),
              "aplicacao", "servico_indisponivel", retry=True)


def test_catalogo_nao_publicado(meta, tmp_path):
    gerar_operacional(meta, tmp_path)
    app = nova_app(meta)
    with TestClient(app) as cliente:
        app.state.consultas = None
        falhou_em(saude(cliente, meta), "aplicacao", "servico_indisponivel")


# --- 2. metadados -----------------------------------------------------------------------------

@pytest.mark.parametrize(("falsa", "codigo"), [(ocupado, "banco_ocupado"), (quebrado, "servico_indisponivel")])
def test_metadados(meta, client, tmp_path, monkeypatch, falsa, codigo):
    gerar_operacional(meta, tmp_path)
    monkeypatch.setattr(disponibilidade, "situacao_do_operacional", falsa)
    falhou_em(saude(client, meta), "metadados", codigo, retry=True)


# --- 3. situação do operacional ---------------------------------------------------------------

@pytest.mark.parametrize(("nome", "codigo", "retry"), [("promocao_em_andamento", "promocao_em_andamento", True),
                                                        ("recuperacao_pendente", "recuperacao_pendente", False),
                                                        ("desconhecida", "servico_indisponivel", True)])
def test_porta_fechada_sem_pedir_o_lock(meta, client, tmp_path, monkeypatch, nome, codigo, retry):
    gerar_operacional(meta, tmp_path)
    pedidos = []
    real = disponibilidade.leitura_compartilhada

    def espiar(*args, **kwargs):
        pedidos.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(disponibilidade, "situacao_do_operacional", situacao(nome))
    monkeypatch.setattr(disponibilidade, "leitura_compartilhada", espiar)
    falhou_em(saude(client, meta), "situacao_operacional", codigo, retry=retry)
    assert pedidos == []


def test_escrita_segurando_o_lock_conta_como_situacao(meta, client, tmp_path):
    gerar_operacional(meta, tmp_path)
    with escrita_exclusiva(meta, prazo_s=5):
        falhou_em(saude(client, meta), "situacao_operacional", "promocao_em_andamento", retry=True)
    assert saude(client, meta).status_code == 200


@pytest.mark.parametrize(("depois", "codigo"), [(situacao("promocao_em_andamento"), "promocao_em_andamento"),
                                                 (situacao("recuperacao_pendente"), "recuperacao_pendente"),
                                                 (ocupado, "banco_ocupado"),
                                                 (quebrado, "servico_indisponivel")])
def test_revalidacao_dentro_da_leitura_conta_como_situacao(meta, client, tmp_path, monkeypatch, depois, codigo):
    """Condição 2: a porta passou; a situação muda antes da revalidação COM o lock."""
    gerar_operacional(meta, tmp_path)
    real = disponibilidade.situacao_do_operacional
    chamadas = []

    def muda(*args, **kwargs):
        chamadas.append(1)
        return real(*args, **kwargs) if len(chamadas) == 1 else depois(*args, **kwargs)

    monkeypatch.setattr(disponibilidade, "situacao_do_operacional", muda)
    falhou_em(saude(client, meta), "situacao_operacional", codigo)
    assert len(chamadas) == 2                                    # porta + revalidação


# --- 4. conexão com o operacional --------------------------------------------------------------

def test_operacional_ausente_nao_cria_nada(meta, client):
    falhou_em(saude(client, meta), "conexao_operacional", "operacional_ausente", retry=False)
    assert not Path(meta.banco_operacional).exists()


def test_coordenacao_indisponivel(meta, client, tmp_path, monkeypatch):
    gerar_operacional(meta, tmp_path)

    @contextmanager
    def invalida(*_, **__):
        raise CoordenacaoIndisponivel("C:\\segredo\\coordenacao.db inválido")
        yield

    monkeypatch.setattr(disponibilidade, "leitura_compartilhada", invalida)
    falhou_em(saude(client, meta), "conexao_operacional", "servico_indisponivel", retry=True)


def test_operacional_que_nao_e_banco(meta, client):
    Path(meta.banco_operacional).parent.mkdir(parents=True, exist_ok=True)
    Path(meta.banco_operacional).write_bytes(b"isto nao e um banco sqlite" * 100)
    falhou_em(saude(client, meta), "conexao_operacional", "servico_indisponivel")


def test_select_1_que_falha(meta, client, tmp_path, monkeypatch):
    gerar_operacional(meta, tmp_path)
    real = disponibilidade.leitura_coordenada

    class Conexao:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, sql, *args):
            if sql == "SELECT 1":
                raise sqlite3.OperationalError("disk I/O error em C:\\segredo")
            return self.conn.execute(sql, *args)

    @contextmanager
    def leitura(request):
        with real(request) as conn:
            yield Conexao(conn)

    monkeypatch.setattr(disponibilidade, "leitura_coordenada", leitura)
    falhou_em(saude(client, meta), "conexao_operacional", "servico_indisponivel", retry=True)


# --- 5 e 6. esquema -----------------------------------------------------------------------------

def test_sem_tabela_vendas(meta, client, tmp_path, caplog):
    banco = gerar_operacional(meta, tmp_path)
    with closing(sqlite3.connect(banco)) as conn, conn:
        conn.execute("DROP TABLE vendas")
    falhou_em(saude(client, meta), "tabela_vendas", "esquema_invalido", retry=False)
    assert "a tabela vendas não existe" in caplog.text


@pytest.mark.parametrize("coluna", ["quantidade", "preco_unitario", "cidade", "nome_produto"])
def test_coluna_faltando(meta, client, tmp_path, caplog, coluna):
    banco = gerar_operacional(meta, tmp_path)
    with closing(sqlite3.connect(banco)) as conn, conn:
        conn.execute("DROP INDEX IF EXISTS idx_vendas_cidade")
        conn.execute(f"ALTER TABLE vendas DROP COLUMN {coluna}")
    falhou_em(saude(client, meta), "colunas_vendas", "esquema_invalido", retry=False)
    assert f"faltam colunas em vendas: ['{coluna}']" in caplog.text


def test_leitura_alem_do_prazo_cai_na_etapa_em_curso(meta, client, tmp_path, monkeypatch):
    gerar_operacional(meta, tmp_path)
    monkeypatch.setattr(disponibilidade, "PRAZO_LEITURA_S", 0.0)
    monkeypatch.setattr(disponibilidade, "INSTRUCOES_POR_CONFERENCIA", 1)
    detalhe = falhou_em(saude(client, meta), "conexao_operacional", "servico_indisponivel", retry=True)
    assert detalhe["mensagem"]


# --- condição 1: uma leitura, uma conexão, uma transação, o lock do começo ao fim -----------------

def test_4_5_6_na_mesma_leitura_com_o_lock(meta, client, tmp_path, monkeypatch):
    gerar_operacional(meta, tmp_path)
    eventos = []
    real_lock = disponibilidade.leitura_compartilhada
    real_leitura = disponibilidade.leitura_coordenada

    @contextmanager
    def lock(*args, **kwargs):
        with real_lock(*args, **kwargs):
            eventos.append("lock")
            yield
            eventos.append("solta")

    class Espia:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, sql, *args):
            eventos.append((sql.split()[0], id(self.conn), self.conn.in_transaction))
            return self.conn.execute(sql, *args)

    leituras = []

    @contextmanager
    def leitura(request):
        leituras.append(1)
        with real_leitura(request) as conn:
            yield Espia(conn)

    monkeypatch.setattr(disponibilidade, "leitura_compartilhada", lock)
    monkeypatch.setattr(disponibilidade, "leitura_coordenada", leitura)
    assert saude(client, meta).status_code == 200
    assert leituras == [1]
    assert eventos[0] == "lock" and eventos[-1] == "solta"
    meio = eventos[1:-1]
    assert [e[0] for e in meio] == ["SELECT", "PRAGMA"]           # SELECT 1; tabela e colunas: 1 PRAGMA
    assert len({e[1] for e in meio}) == 1 and all(e[2] for e in meio)


def test_o_lock_e_solto_em_todos_os_desfechos(meta, client, tmp_path):
    banco = gerar_operacional(meta, tmp_path)
    assert saude(client, meta).status_code == 200
    with escrita_exclusiva(meta, prazo_s=0.5):
        pass
    with closing(sqlite3.connect(banco)) as conn, conn:
        conn.execute("DROP INDEX idx_vendas_cidade")
        conn.execute("ALTER TABLE vendas DROP COLUMN cidade")
    assert saude(client, meta).status_code == 503
    with escrita_exclusiva(meta, prazo_s=0.5):
        pass


# --- condição 4: não cria nem recupera -----------------------------------------------------------

def test_nao_recupera_nem_restaura(meta, client, tmp_path, monkeypatch):
    gerar_operacional(meta, tmp_path)
    chamadas = []
    for nome in ("recuperar", "recuperar_abandonadas", "adquirir_com_recuperacao"):
        monkeypatch.setattr(meta_execucoes, nome, lambda *a, _n=nome, **k: chamadas.append(_n))
    monkeypatch.setattr(disponibilidade, "situacao_do_operacional", situacao("recuperacao_pendente"))
    falhou_em(saude(client, meta), "situacao_operacional", "recuperacao_pendente")
    monkeypatch.undo()
    assert saude(client, meta).status_code == 200
    assert chamadas == []


def test_sem_app_meta_nao_cria_banco(settings_tmp):
    cliente = TestClient(nova_app(settings_tmp, inicializar_meta=False))
    falhou_em(saude(cliente, settings_tmp), "aplicacao", "servico_indisponivel")
    assert not Path(settings_tmp.banco_meta).exists()
    assert not Path(settings_tmp.banco_operacional).exists()


# --- condição 3: erro inesperado ----------------------------------------------------------------

def test_erro_inesperado_na_leitura_nao_vaza(meta, client, tmp_path, monkeypatch):
    gerar_operacional(meta, tmp_path)

    def quebrar(conn):
        raise RuntimeError(f"falha em {meta.banco_operacional} <objeto at 0x1>")

    monkeypatch.setattr(sistema, "diagnosticar_esquema", quebrar)
    falhou_em(saude(client, meta), "tabela_vendas", "servico_indisponivel", retry=True)


# --- condição 5 e contrato ------------------------------------------------------------------------

def test_ping_inalterado(client):
    resposta = client.get("/api/ping")
    assert resposta.status_code == 200
    assert set(resposta.json()) == {"status", "versao"} and resposta.json()["status"] == "ok"
    assert "cache-control" not in resposta.headers


def test_saude_no_openapi(client):
    caminhos = client.get("/openapi.json").json()["paths"]
    assert set(caminhos["/api/saude"]) == {"get"}
    assert "503" in caminhos["/api/saude"]["get"]["responses"]


# --- a fase marcada por api.disponibilidade (contrato usado pela saúde) ----------------------------

@pytest.mark.parametrize(("falsa", "fase"), [(ocupado, "metadados"), (quebrado, "metadados"),
                                             (situacao("promocao_em_andamento"), "situacao"),
                                             (situacao("recuperacao_pendente"), "situacao"),
                                             (situacao("desconhecida"), "situacao")])
def test_a_porta_marca_a_fase(meta, monkeypatch, falsa, fase):
    from fastapi import HTTPException

    monkeypatch.setattr(disponibilidade, "situacao_do_operacional", falsa)
    with pytest.raises(HTTPException) as erro:
        disponibilidade._exigir_disponivel(meta)
    assert erro.value.fase == fase
