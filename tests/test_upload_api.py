"""Testes dos endpoints de upload e do limitador ASGI (api/routers/uploads.py) — P4.3.3.

Tudo em `tmp_path` (settings_tmp). Os testes de ponta a ponta usam o TestClient com o
lifespan (o banco de metadados temporário é criado na subida). O limitador também é
testado chamando o middleware diretamente, com um `receive` controlado: assim dá para
provar que o corpo não foi lido, que o Content-Length falso não engana a contagem e
que as mensagens passam sem serem acumuladas.
"""
import asyncio
import functools
import hashlib
import sqlite3
import threading
import uuid
from collections import namedtuple

import pytest
from fastapi.testclient import TestClient

from api.main import create_app
from api.routers import uploads as rota
from api.routers.uploads import LimitadorCorpoUpload, LimitesUpload
from api.upload import EspacoInsuficiente, FalhaNoArmazenamento, RegistroIndeterminado

CSV = {
    "vendas": b"id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda\n1,1,101,2,250.0,2026-11-01\n",
    "clientes": b"id_cliente,nome,cidade,estado\n1,Ana,Rio,RJ\n",
    "produtos": b"id_produto,nome_produto,categoria,preco_referencia\n101,Teclado,Perifericos,250.0\n",
}
TIPOS = ("vendas", "clientes", "produtos")
LIMITES_TESTE = LimitesUpload(corpo_total=8000, por_arquivo=2000, margem_disco=0)
Uso = namedtuple("Uso", "total used free")


# --- infraestrutura ------------------------------------------------------------------

@pytest.fixture
def app(settings_tmp):
    return create_app(settings_tmp, limites=LIMITES_TESTE)


@pytest.fixture
def cliente(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def cru(cliente, settings_tmp):
    conn = sqlite3.connect(settings_tmp.banco_meta, autocommit=True)
    yield conn
    conn.close()


def arquivos(conteudos=None, nomes=None, tipos_midia=None):
    conteudos = {**CSV, **(conteudos or {})}
    nomes = {**{t: f"{t}.csv" for t in TIPOS}, **(nomes or {})}
    tipos_midia = tipos_midia or {}
    return [(t, (nomes[t], conteudos[t], tipos_midia.get(t, "text/csv"))) for t in TIPOS]


def enviar(cliente, lista=None, **kwargs):
    return cliente.post("/api/uploads", files=arquivos() if lista is None else lista, **kwargs)


def multipart(partes, fronteira="FRONTEIRA"):
    """Corpo multipart montado à mão: partes = (campo, nome_arquivo | None, bytes)."""
    corpo = b""
    for campo, nome, dados in partes:
        disposicao = f'form-data; name="{campo}"' + (f'; filename="{nome}"' if nome is not None else "")
        corpo += f"--{fronteira}\r\nContent-Disposition: {disposicao}\r\n\r\n".encode() + dados + b"\r\n"
    return corpo + f"--{fronteira}--\r\n".encode()


def enviar_cru(cliente, corpo, tipo="multipart/form-data; boundary=FRONTEIRA", **kwargs):
    return cliente.post("/api/uploads", content=corpo, headers={"Content-Type": tipo}, **kwargs)


def nada_gravado(settings, cru):
    runs = settings.runs_dir
    assert not runs.exists() or list(runs.iterdir()) == []
    assert cru.execute("SELECT count(*) FROM uploads").fetchone()[0] == 0


def erro(resposta, status, codigo, tmp_path):
    """Formato aprovado e nada interno na resposta."""
    assert resposta.status_code == status, resposta.text
    corpo = resposta.json()
    assert set(corpo) == {"detail"}
    assert set(corpo["detail"]) == {"codigo", "mensagem"}
    assert corpo["detail"]["codigo"] == codigo
    texto = resposta.text
    for proibido in (str(tmp_path), str(tmp_path).replace("\\", "\\\\"), "Traceback", "Errno",
                     "sqlite3", "OperationalError", ".parcial-", "runs/", "runs\\\\"):
        assert proibido not in texto, f"vazou {proibido!r}: {texto}"
    return corpo["detail"]["mensagem"]


# --- POST válido e GET --------------------------------------------------------------------

def test_post_valido_responde_201_com_location_e_metadados(cliente, settings_tmp, cru):
    resposta = enviar(cliente, arquivos(nomes={"vendas": "C:\\Users\\ana\\Vendas Dez.csv"}))

    assert resposta.status_code == 201, resposta.text
    corpo = resposta.json()
    assert set(corpo) == {"id", "estado", "criado_em", "arquivos"}
    upload_id = corpo["id"]
    assert uuid.UUID(upload_id).version == 4
    assert resposta.headers["location"] == f"/api/uploads/{upload_id}"
    assert corpo["estado"] == "recebida"
    assert len(corpo["criado_em"]) == 24 and corpo["criado_em"].endswith("Z")
    assert corpo["arquivos"] == [
        {"tipo": t, "nome_original": "Vendas Dez.csv" if t == "vendas" else f"{t}.csv",
         "tamanho_bytes": len(CSV[t]), "sha256": hashlib.sha256(CSV[t]).hexdigest()}
        for t in sorted(TIPOS)
    ]
    for t in TIPOS:
        assert (settings_tmp.runs_dir / upload_id / "raw" / f"{t}.csv").read_bytes() == CSV[t]
    assert cru.execute("SELECT count(*) FROM uploads").fetchone()[0] == 1


def test_get_devolve_o_mesmo_corpo_do_post_pela_location(cliente):
    criado = enviar(cliente)
    resposta = cliente.get(criado.headers["location"])
    assert resposta.status_code == 200
    assert resposta.json() == criado.json()


@pytest.mark.parametrize("tipo_midia", ["application/vnd.ms-excel", "application/octet-stream",
                                        "image/png", "text/plain"])
def test_content_type_de_cada_parte_e_ignorado(cliente, tipo_midia):
    resposta = enviar(cliente, arquivos(tipos_midia={t: tipo_midia for t in TIPOS}))
    assert resposta.status_code == 201


def test_parte_sem_content_type_e_aceita(cliente):
    corpo = multipart([(t, f"{t}.csv", CSV[t]) for t in TIPOS])
    assert enviar_cru(cliente, corpo).status_code == 201


def test_nome_com_caminho_vira_so_o_nome_base(cliente, settings_tmp, tmp_path):
    resposta = enviar(cliente, arquivos(nomes={"produtos": "../../fora.csv"}))
    assert resposta.status_code == 201
    produtos = next(a for a in resposta.json()["arquivos"] if a["tipo"] == "produtos")
    assert produtos["nome_original"] == "fora.csv"
    assert not (tmp_path.parent / "fora.csv").exists()


@pytest.mark.parametrize("upload_id", [str(uuid.uuid4()), "nao-e-uuid", str(uuid.uuid4()).upper(),
                                       "a..b", "6ba7b810-9dad-11d1-80b4-00c04fd430c8"])
def test_get_inexistente_ou_invalido_responde_404_igual(cliente, tmp_path, upload_id):
    resposta = cliente.get(f"/api/uploads/{upload_id}")
    assert erro(resposta, 404, "upload_nao_encontrado", tmp_path) == "upload não encontrado"


def test_get_nao_expoe_caminho_nem_conteudo(cliente, settings_tmp):
    upload_id = enviar(cliente).json()["id"]
    texto = cliente.get(f"/api/uploads/{upload_id}").text
    assert str(settings_tmp.data_dir).replace("\\", "\\\\") not in texto
    assert "raw" not in texto and "runs" not in texto
    assert all(CSV[t].decode() not in texto for t in TIPOS)


def test_get_com_banco_ocupado_responde_503(cliente, tmp_path, monkeypatch):
    def ocupado(*a, **k):
        erro_sqlite = sqlite3.OperationalError("database is locked")
        erro_sqlite.sqlite_errorcode = 5
        raise erro_sqlite

    monkeypatch.setattr(rota, "buscar_upload", ocupado)
    resposta = cliente.get(f"/api/uploads/{uuid.uuid4()}")
    erro(resposta, 503, "banco_ocupado", tmp_path)
    assert resposta.headers["retry-after"] == "5"


# --- Content-Type e Content-Length (pelo TestClient) ---------------------------------------

@pytest.mark.parametrize("tipo", ["application/json", "text/plain", "application/x-www-form-urlencoded",
                                  "multipart/mixed; boundary=x", ""])
def test_corpo_que_nao_e_multipart_responde_415(cliente, settings_tmp, cru, tmp_path, tipo):
    resposta = cliente.post("/api/uploads", content=b"{}", headers={"Content-Type": tipo} if tipo else {})
    erro(resposta, 415, "tipo_de_midia_nao_suportado", tmp_path)
    nada_gravado(settings_tmp, cru)


def test_content_length_acima_do_limite_responde_413(cliente, settings_tmp, cru, tmp_path):
    resposta = enviar_cru(cliente, b"x" * (LIMITES_TESTE.corpo_total + 1))
    erro(resposta, 413, "corpo_grande_demais", tmp_path)
    assert resposta.headers.get("connection") == "close"
    nada_gravado(settings_tmp, cru)


def test_corpo_chunked_acima_do_limite_responde_413(cliente, settings_tmp, cru, tmp_path):
    """Sem Content-Length: os arquivos cabem no limite individual, mas o corpo não."""
    corpo = multipart([(t, f"{t}.csv", b"a" * 1900) for t in TIPOS]) + b"-" * 3000

    def em_pedacos():
        for i in range(0, len(corpo), 500):
            yield corpo[i:i + 500]

    resposta = cliente.post("/api/uploads", content=em_pedacos(),
                            headers={"Content-Type": "multipart/form-data; boundary=FRONTEIRA"})
    erro(resposta, 413, "corpo_grande_demais", tmp_path)
    nada_gravado(settings_tmp, cru)


def test_corpo_chunked_dentro_do_limite_e_aceito(cliente):
    corpo = multipart([(t, f"{t}.csv", CSV[t]) for t in TIPOS])
    resposta = cliente.post("/api/uploads", content=iter([corpo[:50], corpo[50:]]),
                            headers={"Content-Type": "multipart/form-data; boundary=FRONTEIRA"})
    assert resposta.status_code == 201


# --- limitador chamado diretamente (ASGI) -----------------------------------------------------

LIMITE_DIRETO = 3000


class Interno:
    """App interna: lê o corpo inteiro, guarda as mensagens recebidas e responde 200."""

    def __init__(self):
        self.chamado = False
        self.mensagens = []

    async def __call__(self, scope, receive, send):
        self.chamado = True
        while True:
            mensagem = await receive()
            self.mensagens.append(mensagem)
            if mensagem["type"] != "http.request" or not mensagem.get("more_body", False):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def escopo(metodo="POST", caminho="/api/uploads", tipo=b"multipart/form-data; boundary=x", tamanho=None):
    headers = [(b"content-type", tipo)] if tipo is not None else []
    if tamanho is not None:
        headers.append((b"content-length", str(tamanho).encode()))
    return {"type": "http", "method": metodo, "path": caminho, "headers": headers,
            "query_string": b"", "root_path": ""}


def chamar(app, scope, pedacos):
    """Executa o middleware; devolve (status, corpo, quantas vezes receive foi chamado)."""
    fila = [{"type": "http.request", "body": p, "more_body": i < len(pedacos) - 1}
            for i, p in enumerate(pedacos)]
    leituras = []
    enviadas = []

    async def receive():
        leituras.append(1)
        return fila.pop(0) if fila else {"type": "http.disconnect"}

    async def send(mensagem):
        enviadas.append(mensagem)

    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in enviadas if m["type"] == "http.response.start")
    corpo = b"".join(m.get("body", b"") for m in enviadas if m["type"] == "http.response.body")
    return status, corpo, len(leituras)


def test_limitador_recusa_content_length_grande_sem_ler_o_corpo():
    interno = Interno()
    status, corpo, leituras = chamar(LimitadorCorpoUpload(interno, limite_total=LIMITE_DIRETO),
                                     escopo(tamanho=LIMITE_DIRETO + 1), [b"x" * 10])
    assert status == 413 and b"corpo_grande_demais" in corpo
    assert leituras == 0
    assert not interno.chamado


def test_limitador_aceita_content_length_exatamente_no_limite():
    interno = Interno()
    status, _, _ = chamar(LimitadorCorpoUpload(interno, limite_total=LIMITE_DIRETO),
                          escopo(tamanho=LIMITE_DIRETO), [b"x" * 1000] * 3)
    assert status == 200


def test_limitador_conta_bytes_reais_quando_content_length_e_falso():
    """Content-Length declara 100, mas chegam 3 × 2000 bytes: para no 2º pedaço."""
    interno = Interno()
    status, corpo, leituras = chamar(LimitadorCorpoUpload(interno, limite_total=LIMITE_DIRETO),
                                     escopo(tamanho=100), [b"x" * 2000] * 3)
    assert status == 413 and b"corpo_grande_demais" in corpo
    assert leituras == 2
    assert len(interno.mensagens) == 1          # o 2º pedaço nunca chegou à aplicação


def test_limitador_conta_bytes_sem_content_length():
    interno = Interno()
    status, _, leituras = chamar(LimitadorCorpoUpload(interno, limite_total=LIMITE_DIRETO),
                                 escopo(), [b"x" * 1000] * 10)
    assert status == 413
    assert leituras == 4                        # 4000 > 3000: para no 4º pedaço


def test_limitador_repassa_cada_pedaco_sem_acumular():
    interno = Interno()
    pedacos = [b"a" * 700, b"b" * 700, b"c" * 700]
    status, _, _ = chamar(LimitadorCorpoUpload(interno, limite_total=LIMITE_DIRETO), escopo(), pedacos)
    assert status == 200
    assert [m["body"] for m in interno.mensagens] == pedacos


@pytest.mark.parametrize("valor", [
    b"abc", b"-1", b"1e3", b"",
    b"\xb2", b"1\xb2", b"\xb9\xb2\xb3",   # '²', '1²', '¹²³' (latin-1): isdigit() aceita, int() não (defeito B)
])
def test_limitador_recusa_content_length_invalido(valor):
    interno = Interno()
    scope = escopo()
    scope["headers"].append((b"content-length", valor))
    status, corpo, leituras = chamar(LimitadorCorpoUpload(interno, limite_total=LIMITE_DIRETO), scope, [b"x"])
    assert status == 400 and b"content_length_invalido" in corpo
    assert leituras == 0


def test_limitador_recusa_tipo_errado_sem_ler_o_corpo():
    interno = Interno()
    status, _, leituras = chamar(LimitadorCorpoUpload(interno, limite_total=LIMITE_DIRETO),
                                 escopo(tipo=b"application/json"), [b"{}"])
    assert status == 415 and leituras == 0 and not interno.chamado


@pytest.mark.parametrize("scope", [
    pytest.param(escopo(metodo="GET"), id="get_na_mesma_rota"),
    pytest.param(escopo(caminho="/api/ping", tipo=b"application/json"), id="post_em_outra_rota"),
    pytest.param(escopo(caminho="/api/uploads/123", tipo=b"application/json"), id="subrota"),
    pytest.param(escopo(caminho="/api/uploadsx", tipo=None), id="prefixo_parecido"),
])
def test_limitador_nao_age_nas_demais_rotas(scope):
    interno = Interno()
    status, _, _ = chamar(LimitadorCorpoUpload(interno, limite_total=10), scope, [b"x" * 1000])
    assert status == 200 and interno.chamado


def test_limitador_ignora_escopos_que_nao_sao_http():
    chamados = []

    async def interno(scope, receive, send):
        chamados.append(scope["type"])

    asyncio.run(LimitadorCorpoUpload(interno, limite_total=1)({"type": "lifespan"}, None, None))
    assert chamados == ["lifespan"]


def test_limitador_nao_responde_de_novo_se_a_resposta_ja_comecou():
    async def responde_e_le(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        while (await receive()).get("more_body"):
            pass

    with pytest.raises(rota._CorpoGrandeDemais):
        chamar(LimitadorCorpoUpload(responde_e_le, limite_total=LIMITE_DIRETO), escopo(), [b"x" * 2000] * 3)


# --- isolamento nas rotas reais ---------------------------------------------------------------

def test_ping_continua_funcionando(cliente):
    assert cliente.get("/api/ping").status_code == 200


def test_post_em_outra_rota_nao_passa_pelo_limitador(cliente):
    resposta = cliente.post("/api/ping", content=b"x" * 20000, headers={"Content-Type": "application/json"})
    assert resposta.status_code == 405


def test_get_de_upload_nao_passa_pelo_limitador(cliente):
    upload_id = enviar(cliente).json()["id"]
    assert cliente.get(f"/api/uploads/{upload_id}", headers={"Content-Type": "application/json"}).status_code == 200


# --- limite individual ---------------------------------------------------------------------------

def test_arquivo_no_limite_individual_e_aceito(cliente):
    resposta = enviar(cliente, arquivos(conteudos={"vendas": b"x" * LIMITES_TESTE.por_arquivo}))
    assert resposta.status_code == 201


@pytest.mark.parametrize("tipo", TIPOS)
def test_arquivo_acima_do_limite_individual_responde_413(cliente, settings_tmp, cru, tmp_path, tipo):
    resposta = enviar(cliente, arquivos(conteudos={tipo: b"x" * (LIMITES_TESTE.por_arquivo + 1)}))
    mensagem = erro(resposta, 413, "arquivo_grande_demais", tmp_path)
    assert tipo in mensagem
    nada_gravado(settings_tmp, cru)


def test_recusa_por_tamanho_vinda_do_servico_tambem_vira_413(cliente, settings_tmp, cru, tmp_path, monkeypatch):
    """A pré-checagem passa (150 < 2000), mas o serviço, com limite menor, barra durante a cópia."""
    original = rota.gravar_upload
    monkeypatch.setattr(rota, "gravar_upload",
                        lambda s, r, **k: original(s, r, **{**k, "limite_arquivo": 100}))
    resposta = enviar(cliente, arquivos(conteudos={"vendas": b"x" * 150}))
    assert "vendas" in erro(resposta, 413, "arquivo_grande_demais", tmp_path)
    nada_gravado(settings_tmp, cru)


# --- multipart e campos -------------------------------------------------------------------------

@pytest.mark.parametrize("corpo, tipo", [
    pytest.param(multipart([(t, f"{t}.csv", CSV[t]) for t in TIPOS]), "multipart/form-data",
                 id="sem_boundary"),
    pytest.param(b"--FRONTEIRA\r\nContent-Disposition: form-data; filename=\"v.csv\"\r\n\r\nx\r\n--FRONTEIRA--\r\n",
                 "multipart/form-data; boundary=FRONTEIRA", id="parte_sem_name"),
])
def test_multipart_malformado_responde_400(cliente, settings_tmp, cru, tmp_path, corpo, tipo):
    erro(enviar_cru(cliente, corpo, tipo=tipo), 400, "multipart_invalido", tmp_path)
    nada_gravado(settings_tmp, cru)


def test_quarto_arquivo_responde_400(cliente, settings_tmp, cru, tmp_path):
    lista = arquivos() + [("vendas", ("outro.csv", b"a\n", "text/csv"))]
    erro(enviar(cliente, lista), 400, "multipart_invalido", tmp_path)
    nada_gravado(settings_tmp, cru)


def test_campo_de_texto_junto_com_os_arquivos_responde_400(cliente, settings_tmp, cru, tmp_path):
    erro(enviar(cliente, data={"comentario": "oi"}), 400, "multipart_invalido", tmp_path)
    nada_gravado(settings_tmp, cru)


def test_arquivo_enviado_como_texto_responde_400(cliente, settings_tmp, cru, tmp_path):
    corpo = multipart([("vendas", None, CSV["vendas"]), ("clientes", "c.csv", CSV["clientes"]),
                       ("produtos", "p.csv", CSV["produtos"])])
    erro(enviar_cru(cliente, corpo), 400, "multipart_invalido", tmp_path)
    nada_gravado(settings_tmp, cru)


@pytest.mark.parametrize("campos, trecho", [
    pytest.param(["vendas", "clientes"], "ausentes: produtos", id="ausente"),
    pytest.param([], "ausentes: vendas, clientes, produtos", id="nenhum"),
    pytest.param(["vendas", "vendas", "clientes"], "duplicados: vendas", id="duplicado"),
    pytest.param(["vendas", "clientes", "pedidos"], "inesperados: pedidos", id="extra_no_lugar_de_outro"),
    pytest.param(["Vendas", "clientes", "produtos"], "inesperados: Vendas", id="caixa_diferente"),
])
def test_campos_errados_respondem_422(cliente, settings_tmp, cru, tmp_path, campos, trecho):
    corpo = multipart([(c, f"{c}.csv", b"a,b\n1,2\n") for c in campos])
    mensagem = erro(enviar_cru(cliente, corpo), 422, "campos_invalidos", tmp_path)
    assert trecho in mensagem
    nada_gravado(settings_tmp, cru)


# --- nomes e arquivos vazios ----------------------------------------------------------------------

@pytest.mark.parametrize("nome, codigo", [
    pytest.param("vendas.txt", "extensao_invalida", id="txt"),
    pytest.param("vendas", "extensao_invalida", id="sem_extensao"),
    pytest.param("vendas.csv.exe", "extensao_invalida", id="extensao_dupla"),
    pytest.param("", "nome_invalido", id="vazio"),
    pytest.param("a" * 300 + ".csv", "nome_invalido", id="longo"),
])
def test_nome_invalido_responde_422(cliente, settings_tmp, cru, tmp_path, nome, codigo):
    corpo = multipart([("vendas", nome, CSV["vendas"]), ("clientes", "c.csv", CSV["clientes"]),
                       ("produtos", "p.csv", CSV["produtos"])])
    erro(enviar_cru(cliente, corpo), 422, codigo, tmp_path)
    nada_gravado(settings_tmp, cru)


@pytest.mark.parametrize("tipo", TIPOS)
def test_arquivo_vazio_responde_422(cliente, settings_tmp, cru, tmp_path, tipo):
    mensagem = erro(enviar(cliente, arquivos(conteudos={tipo: b""})), 422, "arquivo_vazio", tmp_path)
    assert tipo in mensagem
    nada_gravado(settings_tmp, cru)


# --- espaço em disco --------------------------------------------------------------------------------

def total_csv():
    return sum(len(c) for c in CSV.values())


def test_espaco_insuficiente_responde_507_antes_de_gravar(settings_tmp, tmp_path, monkeypatch):
    limites = LimitesUpload(corpo_total=8000, por_arquivo=2000, margem_disco=1000)
    chamadas = []
    monkeypatch.setattr(rota, "gravar_upload", lambda *a, **k: chamadas.append(a))
    monkeypatch.setattr(rota.shutil, "disk_usage", lambda p: Uso(10**9, 0, total_csv() + 1000 - 1))
    with TestClient(create_app(settings_tmp, limites=limites)) as c:
        erro(enviar(c), 507, "espaco_insuficiente", tmp_path)
    assert chamadas == []


def test_espaco_exato_e_suficiente(settings_tmp, monkeypatch):
    limites = LimitesUpload(corpo_total=8000, por_arquivo=2000, margem_disco=1000)
    vistos = []

    def uso(caminho):
        vistos.append(caminho)
        return Uso(10**9, 0, total_csv() + 1000)

    monkeypatch.setattr(rota.shutil, "disk_usage", uso)
    with TestClient(create_app(settings_tmp, limites=limites)) as c:
        assert enviar(c).status_code == 201
    # runs/ ainda não existia: a checagem usa o ancestral existente mais próximo
    assert vistos == [settings_tmp.data_dir]


def test_disco_cheio_durante_a_gravacao_responde_507(cliente, tmp_path, monkeypatch):
    def cheio(*a, **k):
        raise EspacoInsuficiente(f"falha ao gravar o upload: [Errno 28] No space left: {tmp_path}")

    monkeypatch.setattr(rota, "gravar_upload", cheio)
    erro(enviar(cliente), 507, "espaco_insuficiente", tmp_path)


# --- falhas de armazenamento, banco e registro ------------------------------------------------------

def test_falha_de_armazenamento_responde_500_sem_detalhes(cliente, tmp_path, monkeypatch):
    def falha(*a, **k):
        raise FalhaNoArmazenamento(f"falha ao gravar o upload: [Errno 5] I/O error: '{tmp_path}\\runs'")

    monkeypatch.setattr(rota, "gravar_upload", falha)
    erro(enviar(cliente), 500, "falha_armazenamento", tmp_path)


def test_banco_ocupado_de_verdade_responde_503_e_nao_deixa_resto(cliente, settings_tmp, cru, tmp_path, monkeypatch):
    """Outra conexão segura o lock de escrita; o registro real falha por timeout."""
    monkeypatch.setattr(rota, "gravar_upload", functools.partial(rota.gravar_upload, timeout=0.2))
    cru.execute("BEGIN IMMEDIATE")
    try:
        resposta = enviar(cliente)
    finally:
        cru.execute("ROLLBACK")
    erro(resposta, 503, "banco_ocupado", tmp_path)
    assert resposta.headers["retry-after"] == "5"
    nada_gravado(settings_tmp, cru)


def test_registro_indeterminado_responde_500_com_o_id(cliente, tmp_path, monkeypatch):
    preso = str(uuid.uuid4())

    def indeterminado(*a, **k):
        raise RegistroIndeterminado(preso, sqlite3.OperationalError(f"disk I/O error em {tmp_path}"))

    monkeypatch.setattr(rota, "gravar_upload", indeterminado)
    mensagem = erro(enviar(cliente), 500, "registro_indeterminado", tmp_path)
    assert preso in mensagem


@pytest.mark.parametrize("excecao", [
    sqlite3.DatabaseError("file is not a database: C:\\dados\\app_meta.db"),
    RuntimeError("bug em C:\\dev\\SalesFlow-ETL\\api\\upload.py"),
], ids=["database_error", "runtime_error"])
def test_erro_inesperado_responde_500_generico(cliente, tmp_path, monkeypatch, excecao):
    def falha(*a, **k):
        raise excecao

    monkeypatch.setattr(rota, "gravar_upload", falha)
    resposta = enviar(cliente)
    erro(resposta, 500, "erro_interno", tmp_path)
    assert "dados" not in resposta.text and "SalesFlow-ETL" not in resposta.text


# --- thread e fechamento do formulário ----------------------------------------------------------------

def test_gravacao_roda_fora_do_event_loop(cliente, monkeypatch):
    original = rota.gravar_upload
    observado = {}

    def observando(*a, **k):
        try:
            asyncio.get_running_loop()
            observado["loop_nesta_thread"] = True
        except RuntimeError:
            observado["loop_nesta_thread"] = False
        observado["thread"] = threading.current_thread().name
        return original(*a, **k)

    monkeypatch.setattr(rota, "gravar_upload", observando)
    assert enviar(cliente).status_code == 201
    assert observado["loop_nesta_thread"] is False


def test_arquivos_temporarios_do_formulario_sao_fechados(cliente, monkeypatch):
    original = rota.gravar_upload
    vistos = []

    def guardando(settings, recebidos, **k):
        vistos.extend(r.conteudo for r in recebidos)
        return original(settings, recebidos, **k)

    monkeypatch.setattr(rota, "gravar_upload", guardando)
    assert enviar(cliente).status_code == 201
    assert len(vistos) == 3 and all(f.closed for f in vistos)


def test_formulario_e_fechado_tambem_quando_ha_erro(cliente, monkeypatch, tmp_path):
    from starlette.datastructures import FormData

    fechados = []
    original = FormData.close

    async def registrando(self):
        fechados.append(1)
        await original(self)

    monkeypatch.setattr(FormData, "close", registrando)
    erro(enviar(cliente, arquivos(conteudos={"vendas": b""})), 422, "arquivo_vazio", tmp_path)
    corpo = multipart([("vendas", "v.csv", b"x")])
    erro(enviar_cru(cliente, corpo), 422, "campos_invalidos", tmp_path)
    assert len(fechados) == 2


# --- create_app e limites --------------------------------------------------------------------------------

def test_limites_padrao_aprovados(settings_tmp):
    app = create_app(settings_tmp, inicializar_meta=False)
    assert app.state.limites == LimitesUpload()
    assert LimitesUpload().corpo_total == 160 * 1024 * 1024
    assert LimitesUpload().por_arquivo == 50 * 1024 * 1024


def test_limites_injetados_chegam_ao_middleware(settings_tmp):
    app = create_app(settings_tmp, inicializar_meta=False, limites=LIMITES_TESTE)
    assert app.state.limites is LIMITES_TESTE
    configurados = [m.kwargs for m in app.user_middleware if m.cls is LimitadorCorpoUpload]
    assert configurados == [{"limite_total": 8000, "caminho": "/api/uploads"}]


def test_create_app_recusa_limites_de_outro_tipo(settings_tmp):
    with pytest.raises(TypeError):
        create_app(settings_tmp, inicializar_meta=False, limites={"corpo_total": 1})


@pytest.mark.parametrize("campos", [
    {"corpo_total": 0}, {"por_arquivo": 0}, {"margem_disco": -1}, {"corpo_total": True}, {"por_arquivo": 1.5},
])
def test_limites_invalidos_sao_recusados(campos):
    with pytest.raises(ValueError):
        LimitesUpload(**campos)


def test_create_app_continua_sem_io(settings_tmp, tmp_path):
    create_app(settings_tmp, inicializar_meta=False)
    assert list(tmp_path.iterdir()) == []
