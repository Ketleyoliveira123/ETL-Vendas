"""Consultas analíticas (P6.1): catálogo, `GET /api/consultas[/{slug}|/painel]`.

Tudo em `tmp_path`. O operacional é gerado pelo ETL REAL (clean → merge → load) sobre CSVs
sintéticos e gravado direto em `settings.banco_operacional`; num teste ele vem de uma execução
real pelo POST. A referência de cada consulta é o SQL de `src/queries.sql` rodado direto no
banco (somente leitura), lido por um caminho independente da API.

Critérios cobertos: 1 (cada slug = SQL do arquivo), 2 (total e faturamento vazios = 0),
4 (nenhuma rota cria o operacional nem o app_meta), 5 (sem caminho, repr ou traceback) e a
condição da P6 (painel numa única leitura coordenada e numa única transação).
"""
import hashlib
import re
import sqlite3
import time
import types
import uuid
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import consultas as catalogo_mod
from api import disponibilidade
from api.banco_operacional import RestauradorOperacional
from api.consultas import (
    COLUNAS_NECESSARIAS,
    CatalogoInvalido,
    Consulta,
    ResultadoInesperado,
    carregar_catalogo,
    executar,
)
from api.coordenacao_operacional import escrita_exclusiva, preparar_coordenacao
from api.main import create_app
from api.meta.esquema import inicializar_banco_meta
from api.meta.execucoes import SituacaoOperacional
from api.routers import consultas as rotas
from src import clean_data, load_data, merge_data
from test_execucao_post import seguro
from test_execucao_servico import CLIENTES, HV, PRODUTOS, pre_validado, remocao_rapida  # noqa: F401

SLUGS = ("total-vendas", "faturamento-total", "faturamento-por-cidade", "produtos-mais-vendidos")
TITULOS = ("Total de vendas", "Faturamento total", "Faturamento por cidade", "Produtos mais vendidos")
RAIZ = Path(__file__).resolve().parent.parent
QUERIES = RAIZ / "src" / "queries.sql"

# totais distintos por cidade e por produto: a ordem do ORDER BY é determinística
VENDAS = (HV + "1,10,100,2,5.50,2024-01-01\n2,11,101,3,3.00,2024-01-02\n"
          "3,10,101,1,3.00,2024-01-03\n4,11,100,7,2.50,2024-01-04\n5,10,100,1,1.25,2024-01-05\n")


# --- infraestrutura ------------------------------------------------------------------------------

@pytest.fixture
def meta(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    preparar_coordenacao(settings_tmp)
    return settings_tmp


def gerar_operacional(settings, tmp_path, vendas=VENDAS, *, destino=None):
    """O ETL real sobre CSVs sintéticos, gravado no operacional (ou em `destino`)."""
    base = tmp_path / f"etl-{uuid.uuid4()}"
    raw = base / "raw"
    raw.mkdir(parents=True)
    for nome, texto in (("vendas", vendas), ("clientes", CLIENTES), ("produtos", PRODUTOS)):
        (raw / f"{nome}.csv").write_text(texto, encoding="utf-8")
    clean_data.limpar_dados(raw, base / "processed")
    merge_data.integrar_dados(base / "processed")
    destino = Path(destino or settings.banco_operacional)
    destino.parent.mkdir(parents=True, exist_ok=True)
    load_data.carregar_dados(base / "processed", destino)
    return destino


def referencia(banco):
    """O SQL de src/queries.sql (lido aqui por um parser independente) direto no banco, `mode=ro`."""
    blocos = re.split(r"^-- (.+)$", QUERIES.read_text(encoding="utf-8"), flags=re.M)[1:]
    sqls = dict(zip(blocos[0::2], blocos[1::2]))
    uri = Path(banco).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        return {slug: conn.execute(sqls[titulo]).fetchall() for slug, titulo in zip(SLUGS, TITULOS)}


def esperado(slug, linhas):
    """A resposta que a API deve dar para as linhas cruas do SQL (decisão 5: NULL → 0)."""
    if slug == "total-vendas":
        return linhas[0][0] or 0
    if slug == "faturamento-total":
        return float(linhas[0][0] or 0)
    chaves = ("cidade", "faturamento_total") if slug == "faturamento-por-cidade" else ("nome_produto", "total_vendido")
    return [dict(zip(chaves, linha)) for linha in linhas]


def nova_app(settings, **extra):
    extra.setdefault("restaurador", RestauradorOperacional(settings))
    extra.setdefault("limite_encerramento_s", 10)
    return create_app(settings, **extra)


@pytest.fixture
def client(meta):
    with TestClient(nova_app(meta)) as cliente:
        yield cliente


def get(cliente, caminho, settings):
    return seguro(cliente.get(caminho), settings)


def erro(resposta, status, codigo):
    assert resposta.status_code == status, resposta.text
    detalhe = resposta.json()["detail"]
    assert set(detalhe) == {"codigo", "mensagem"}
    assert detalhe["codigo"] == codigo
    return detalhe


def sha(caminho):
    return hashlib.sha256(Path(caminho).read_bytes()).hexdigest()


def situacao(nome):
    def falsa(*_, **__):
        return SituacaoOperacional(nome, str(uuid.uuid4()))
    return falsa


# --- catálogo -----------------------------------------------------------------------------------

def test_catalogo_real_tem_os_quatro_slugs_com_o_sql_do_arquivo():
    from src.run_queries import carregar_consultas

    catalogo = carregar_catalogo(QUERIES)
    assert tuple(catalogo) == SLUGS
    assert tuple(c.titulo for c in catalogo.values()) == TITULOS
    originais = carregar_consultas(QUERIES)
    for consulta in catalogo.values():
        assert consulta.sql == originais[consulta.titulo].strip()


@pytest.mark.parametrize("defeito", ["sem_um_titulo", "titulo_a_mais", "sql_vazio", "titulo_trocado", "ausente"])
def test_catalogo_invalido(tmp_path, defeito):
    texto = QUERIES.read_text(encoding="utf-8")
    arquivo = tmp_path / "queries.sql"
    if defeito == "sem_um_titulo":
        texto = texto.split("-- Produtos mais vendidos")[0]
    elif defeito == "titulo_a_mais":
        texto += "\n-- Ticket medio\nSELECT 1;\n"
    elif defeito == "sql_vazio":
        texto = texto.split("-- Produtos mais vendidos")[0] + "-- Produtos mais vendidos\n\n"
    elif defeito == "titulo_trocado":
        texto = texto.replace("-- Faturamento total", "-- Faturamento Total")
    if defeito != "ausente":
        arquivo.write_text(texto, encoding="utf-8")
    with pytest.raises(CatalogoInvalido):
        carregar_catalogo(arquivo)


def test_subida_com_catalogo_invalido_nao_sobe_e_nao_cria_banco(settings_tmp, tmp_path):
    ruim = tmp_path / "ruim.sql"
    ruim.write_text("-- Total de vendas\nSELECT 1;\n", encoding="utf-8")
    settings = replace(settings_tmp, queries_sql=ruim)
    with pytest.raises(CatalogoInvalido):
        with TestClient(nova_app(settings)):
            pass
    assert not Path(settings.banco_meta).exists()
    assert not Path(settings.banco_operacional).exists()


def test_get_catalogo_lista_slugs_sem_tocar_no_operacional(client, meta):
    resposta = get(client, "/api/consultas", meta)
    assert resposta.status_code == 200
    assert resposta.json() == {"consultas": [{"slug": s, "titulo": t} for s, t in zip(SLUGS, TITULOS)]}
    assert not Path(meta.banco_operacional).exists()


def test_antes_da_subida_tudo_e_503(meta):
    cliente = TestClient(nova_app(meta, inicializar_meta=False))
    for caminho in ("/api/consultas", "/api/consultas/painel", "/api/consultas/total-vendas"):
        erro(get(cliente, caminho, meta), 503, "servico_indisponivel")


# --- critério 1: cada slug = o SQL do arquivo -------------------------------------------------------

@pytest.mark.parametrize("slug", SLUGS)
def test_cada_slug_devolve_o_sql_do_arquivo(meta, client, tmp_path, slug):
    banco = gerar_operacional(meta, tmp_path)
    antes = sha(banco)
    resposta = get(client, f"/api/consultas/{slug}", meta)
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert set(corpo) == {"slug", "titulo", "dados"}
    assert (corpo["slug"], corpo["titulo"]) == (slug, TITULOS[SLUGS.index(slug)])
    assert corpo["dados"] == esperado(slug, referencia(banco)[slug])
    assert sha(banco) == antes                                   # só leitura


def test_valores_conhecidos_e_tipos(meta, client, tmp_path):
    """Conta feita à mão sobre VENDAS (nenhuma venda rejeitada)."""
    gerar_operacional(meta, tmp_path)
    painel = {c["slug"]: c["dados"] for c in get(client, "/api/consultas/painel", meta).json()["consultas"]}
    assert painel["total-vendas"] == 5 and isinstance(painel["total-vendas"], int)
    assert painel["faturamento-total"] == pytest.approx(2 * 5.5 + 3 * 3 + 1 * 3 + 7 * 2.5 + 1 * 1.25)
    assert [p["nome_produto"] for p in painel["produtos-mais-vendidos"]] == ["Caneta", "Caderno"]
    assert [p["total_vendido"] for p in painel["produtos-mais-vendidos"]] == [10, 4]
    assert all(isinstance(p["total_vendido"], int) for p in painel["produtos-mais-vendidos"])
    cidades = painel["faturamento-por-cidade"]
    assert [c["faturamento_total"] for c in cidades] == sorted((c["faturamento_total"] for c in cidades), reverse=True)


# --- critério 2: sem vendas → 0 ----------------------------------------------------------------------

def test_sem_vendas_total_e_faturamento_sao_zero(meta, client, tmp_path):
    banco = gerar_operacional(meta, tmp_path)
    with closing(sqlite3.connect(banco)) as conn, conn:
        conn.execute("DELETE FROM vendas")
    assert referencia(banco)["faturamento-total"] == [(None,)]    # o SQL devolve NULL...
    painel = {c["slug"]: c["dados"] for c in get(client, "/api/consultas/painel", meta).json()["consultas"]}
    assert painel == {"total-vendas": 0, "faturamento-total": 0, "faturamento-por-cidade": [],
                      "produtos-mais-vendidos": []}               # ...a API devolve 0 (decisão 5)
    texto = client.get("/api/consultas/faturamento-total").text
    assert '"dados":0.0' in texto                                 # número, não null nem texto


# --- painel: uma leitura, uma transação ------------------------------------------------------------

def test_painel_igual_as_quatro_consultas_numa_unica_leitura(meta, client, tmp_path, monkeypatch):
    banco = gerar_operacional(meta, tmp_path)
    leituras, conexoes = [], []
    real_leitura, real_executar = rotas.leitura_coordenada, rotas.executar

    def espiar_leitura(request):
        leituras.append(1)
        return real_leitura(request)

    def espiar_executar(conn, consulta):
        conexoes.append((id(conn), conn.in_transaction))
        return real_executar(conn, consulta)

    monkeypatch.setattr(rotas, "leitura_coordenada", espiar_leitura)
    monkeypatch.setattr(rotas, "executar", espiar_executar)
    corpo = get(client, "/api/consultas/painel", meta).json()
    assert len(leituras) == 1
    assert len(conexoes) == 4 and len({c for c, _ in conexoes}) == 1 and all(t for _, t in conexoes)
    ref = referencia(banco)
    assert corpo == {"consultas": [{"slug": s, "titulo": t, "dados": esperado(s, ref[s])}
                                   for s, t in zip(SLUGS, TITULOS)]}


def test_painel_nao_mistura_versoes_com_escrita_entre_as_consultas(meta, client, tmp_path, monkeypatch):
    """Uma escrita SEM coordenação, feita entre a 1ª e a 2ª consulta, não aparece no painel:
    as quatro consultas estão na mesma transação de leitura (o snapshot é o do começo)."""
    banco = gerar_operacional(meta, tmp_path)
    real_executar = rotas.executar
    feitas = []

    def executar_e_escrever(conn, consulta):
        resultado = real_executar(conn, consulta)
        if not feitas:
            with closing(sqlite3.connect(banco, timeout=0)) as outra:
                try:
                    outra.execute("DELETE FROM vendas")
                    outra.commit()
                    feitas.append("escreveu")
                except sqlite3.OperationalError:
                    feitas.append("bloqueada")         # o SHARED da leitura impede o commit
        return resultado

    monkeypatch.setattr(rotas, "executar", executar_e_escrever)
    painel = {c["slug"]: c["dados"] for c in get(client, "/api/consultas/painel", meta).json()["consultas"]}
    assert feitas == ["bloqueada"]
    assert painel["total-vendas"] == 5 and painel["faturamento-total"] > 0


# --- slug desconhecido ---------------------------------------------------------------------------

@pytest.mark.parametrize("slug", ["ticket-medio", "TOTAL-VENDAS", "total_vendas", "x" * 300, "%3Cscript%3E"])
def test_slug_desconhecido_404_sem_ecoar(meta, client, slug):
    resposta = get(client, f"/api/consultas/{slug}", meta)
    detalhe = erro(resposta, 404, "consulta_nao_encontrada")
    assert slug.lower() not in resposta.text.lower() and "script" not in resposta.text


def test_slug_desconhecido_e_404_mesmo_com_a_porta_fechada(meta, client, monkeypatch):
    monkeypatch.setattr(disponibilidade, "situacao_do_operacional", situacao("promocao_em_andamento"))
    erro(get(client, "/api/consultas/ticket-medio", meta), 404, "consulta_nao_encontrada")
    erro(get(client, "/api/consultas/total-vendas", meta), 503, "promocao_em_andamento")


# --- porta e leitura coordenada (P4.6) -----------------------------------------------------------

@pytest.mark.parametrize("caminho", ["/api/consultas/total-vendas", "/api/consultas/painel"])
def test_operacional_ausente_nao_cria_nada(meta, client, caminho):
    erro(get(client, caminho, meta), 503, "operacional_ausente")
    assert not Path(meta.banco_operacional).exists()


@pytest.mark.parametrize(("nome", "codigo", "retry"), [("promocao_em_andamento", "promocao_em_andamento", True),
                                                        ("recuperacao_pendente", "recuperacao_pendente", False)])
@pytest.mark.parametrize("caminho", ["/api/consultas/faturamento-total", "/api/consultas/painel"])
def test_porta_fechada(meta, client, tmp_path, monkeypatch, nome, codigo, retry, caminho):
    gerar_operacional(meta, tmp_path)
    pedidos = []
    real = disponibilidade.leitura_compartilhada

    def espiar(*args, **kwargs):
        pedidos.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(disponibilidade, "situacao_do_operacional", situacao(nome))
    monkeypatch.setattr(disponibilidade, "leitura_compartilhada", espiar)
    resposta = get(client, caminho, meta)
    erro(resposta, 503, codigo)
    assert ("retry-after" in resposta.headers) is retry
    assert pedidos == []          # a porta recusa SEM pedir o lock (deixa a escrita obtê-lo, P4.6)


def test_app_meta_ocupado(meta, client, tmp_path, monkeypatch):
    gerar_operacional(meta, tmp_path)

    falha = sqlite3.OperationalError("database is locked")
    falha.sqlite_errorcode = sqlite3.SQLITE_BUSY

    def ocupado(*_, **__):
        raise falha

    monkeypatch.setattr(disponibilidade, "situacao_do_operacional", ocupado)
    resposta = get(client, "/api/consultas/painel", meta)
    erro(resposta, 503, "banco_ocupado")
    assert resposta.headers["retry-after"] == "5"


def test_escrita_com_o_lock_recusa_a_leitura(meta, client, tmp_path):
    gerar_operacional(meta, tmp_path)
    with escrita_exclusiva(meta, prazo_s=5):
        resposta = get(client, "/api/consultas/painel", meta)
    erro(resposta, 503, "promocao_em_andamento")
    assert get(client, "/api/consultas/painel", meta).status_code == 200    # soltou: volta


def test_leitura_alem_do_prazo_e_interrompida(meta, client, tmp_path, monkeypatch):
    gerar_operacional(meta, tmp_path)
    monkeypatch.setattr(disponibilidade, "PRAZO_LEITURA_S", 0.0)
    monkeypatch.setattr(disponibilidade, "INSTRUCOES_POR_CONFERENCIA", 1)
    erro(get(client, "/api/consultas/produtos-mais-vendidos", meta), 503, "servico_indisponivel")


def test_a_leitura_solta_o_lock_em_todos_os_desfechos(meta, client, tmp_path, monkeypatch):
    """Depois de sucesso, esquema inválido e erro interno, a escrita consegue o lock na hora."""
    banco = gerar_operacional(meta, tmp_path)
    assert get(client, "/api/consultas/painel", meta).status_code == 200
    with escrita_exclusiva(meta, prazo_s=0.5):
        pass
    monkeypatch.setattr(rotas, "executar", lambda *_: (_ for _ in ()).throw(RuntimeError("x")))
    assert get(client, "/api/consultas/painel", meta).status_code == 500
    with escrita_exclusiva(meta, prazo_s=0.5):
        pass
    monkeypatch.undo()
    with closing(sqlite3.connect(banco)) as conn, conn:
        conn.execute("DROP INDEX idx_vendas_cidade")
        conn.execute("ALTER TABLE vendas DROP COLUMN cidade")
    assert get(client, "/api/consultas/painel", meta).status_code == 503
    with escrita_exclusiva(meta, prazo_s=0.5):
        pass


# --- esquema e erros ---------------------------------------------------------------------------

@pytest.mark.parametrize("defeito", ["sem_tabela", *COLUNAS_NECESSARIAS])
@pytest.mark.parametrize("caminho", ["/api/consultas/total-vendas", "/api/consultas/painel"])
def test_esquema_invalido(meta, client, tmp_path, defeito, caminho, caplog):
    """Mesmo a consulta que não usa a coluna faltante é recusada: o esquema é conferido antes."""
    banco = gerar_operacional(meta, tmp_path)
    with closing(sqlite3.connect(banco)) as conn, conn:
        if defeito == "sem_tabela":
            conn.execute("DROP TABLE vendas")
        else:
            conn.execute("DROP INDEX IF EXISTS idx_vendas_cidade")
            conn.execute(f"ALTER TABLE vendas DROP COLUMN {defeito}")
    erro(get(client, caminho, meta), 503, "esquema_invalido")
    # o log diz ao operador o que falta (a resposta, não)
    diagnostico = "a tabela vendas não existe" if defeito == "sem_tabela" else f"faltam colunas em vendas: ['{defeito}']"
    assert diagnostico in caplog.text


def test_erro_inesperado_vira_500_sem_detalhes(meta, client, tmp_path, monkeypatch):
    gerar_operacional(meta, tmp_path)

    def quebrar(*_):
        raise RuntimeError(f"falha em {meta.banco_operacional} <objeto>")

    monkeypatch.setattr(rotas, "executar", quebrar)
    for caminho in ("/api/consultas/total-vendas", "/api/consultas/painel"):
        erro(get(client, caminho, meta), 500, "erro_interno")


def test_colunas_diferentes_das_esperadas_sao_erro():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE vendas (quantidade, preco_unitario, cidade, nome_produto)")
        trocada = Consulta("faturamento-por-cidade", "x", "SELECT cidade AS local, 1 AS faturamento_total FROM vendas",
                           ("cidade", "faturamento_total"), "lista")
        with pytest.raises(ResultadoInesperado):
            executar(conn, trocada)
        duas = Consulta("total-vendas", "x", "SELECT 1 AS total_vendas UNION ALL SELECT 2", ("total_vendas",),
                        "escalar_int")
        with pytest.raises(ResultadoInesperado):
            executar(conn, duas)


# --- integração: execução real pelo POST, depois o painel -------------------------------------------

def test_execucao_real_e_depois_o_painel(meta, tmp_path):
    upload_id = pre_validado(meta)
    with TestClient(nova_app(meta)) as cliente:
        resposta = cliente.post(f"/api/uploads/{upload_id}/execucao")
        assert resposta.status_code == 202, resposta.text
        execucao_id = resposta.json()["id"]
        fim = time.monotonic() + 60
        while time.monotonic() < fim and cliente.get(f"/api/execucoes/{execucao_id}").json()["estado"] == "processando":
            time.sleep(0.05)
        assert cliente.get(f"/api/execucoes/{execucao_id}").json()["estado"] == "concluida"
        antes = sha(meta.banco_operacional)
        corpo = seguro(cliente.get("/api/consultas/painel"), meta).json()
    ref = referencia(meta.banco_operacional)
    assert corpo == {"consultas": [{"slug": s, "titulo": t, "dados": esperado(s, ref[s])}
                                   for s, t in zip(SLUGS, TITULOS)]}
    assert sha(meta.banco_operacional) == antes


# --- contrato -------------------------------------------------------------------------------------

def test_rotas_no_openapi(client):
    caminhos = client.get("/openapi.json").json()["paths"]
    for caminho in ("/api/consultas", "/api/consultas/painel", "/api/consultas/{slug}"):
        assert set(caminhos[caminho]) == {"get"}


def test_montar_a_aplicacao_nao_le_o_catalogo(settings_tmp, monkeypatch):
    chamadas = []
    monkeypatch.setattr("api.main.carregar_catalogo", lambda *a: chamadas.append(a))
    nova_app(settings_tmp)
    assert chamadas == []
