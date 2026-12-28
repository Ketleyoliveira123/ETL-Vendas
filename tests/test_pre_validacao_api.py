"""Testes do endpoint de pré-validação (P4.4.4): `POST /api/uploads/{id}/pre-validacao`.

TestClient com lifespan em `tmp_path` (settings_tmp): banco de metadados e `runs/`
temporários, uploads enviados pela rota real da P4.3. O ETL roda de verdade no ensaio;
falhas de infraestrutura são simuladas com monkeypatch. Uvicorn real fica em
tests/test_uvicorn_pre_validacao.py.
"""
import asyncio
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import pre_validacao as servico
from api import pre_validacao_upload as orquestrador
from api.main import create_app
from api.meta.execucoes import RecuperacaoPendente
from api.meta.trava import ConfigTrava, TravaPerdida, adquirir
from api.pre_validacao import FalhaInterna
from api.routers import uploads as rota

HV = "id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda\n"
CSV = {
    "vendas": (HV + "1,10,100,2,5.50,2024-01-01\n2,11,101,três,3.00,2024-01-02\n"
               "3,10,101,0,3.00,2024-01-03\n").encode(),
    "clientes": "id_cliente,nome,cidade,estado\n10,ana,recife,pe\n11,bruno,natal,rn\n".encode(),
    "produtos": b"id_produto,nome_produto,categoria,preco_referencia\n100,Caneta,Papelaria,2.0\n101,Caderno,Papelaria,15.0\n",
}
TIPOS = ("vendas", "clientes", "produtos")
CAMPOS_P43 = {"id", "estado", "criado_em", "arquivos"}
CAMPOS_PRE = {"pre_validado_em", "pre_lidas", "pre_aprovadas", "pre_rejeitadas"}
CAMPOS_DESCARTE = {"descartado_em", "motivo_descarte", "mensagem"}


# --- infraestrutura ------------------------------------------------------------------------

@pytest.fixture
def cliente(settings_tmp):
    with TestClient(create_app(settings_tmp)) as c:
        yield c


@pytest.fixture
def cru(cliente, settings_tmp):
    conn = sqlite3.connect(settings_tmp.banco_meta, autocommit=True, timeout=5)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


def enviar(cliente, **conteudos):
    arquivos = [(t, (f"{t}.csv", conteudos.get(t, CSV[t]), "text/csv")) for t in TIPOS]
    resposta = cliente.post("/api/uploads", files=arquivos)
    assert resposta.status_code == 201, resposta.text
    return resposta.json()["id"]


def pre_validar(cliente, upload_id):
    return cliente.post(f"/api/uploads/{upload_id}/pre-validacao")


def linha(cru, upload_id):
    return dict(cru.execute("SELECT * FROM uploads WHERE id = ?", (upload_id,)).fetchone())


def travas(cru):
    return cru.execute("SELECT count(*) FROM trava").fetchone()[0]


def sem_vazamento(resposta, settings):
    texto = resposta.text
    for proibido in (str(settings.data_dir), str(settings.data_dir).replace("\\", "\\\\"), "Traceback",
                     "Errno", "sqlite3", "OperationalError", "KeyError", "MemoryError", "RuntimeError",
                     ".pre-", "runs/", "runs\\\\", "ensaio.db"):
        assert proibido not in texto, f"vazou {proibido!r}: {texto}"


def erro(resposta, status, codigo, settings, extras=frozenset()):
    """Formato aprovado: {"detail": {"codigo", "mensagem", ...extras}} e nada interno."""
    assert resposta.status_code == status, resposta.text
    corpo = resposta.json()
    assert set(corpo) == {"detail"}
    assert set(corpo["detail"]) == {"codigo", "mensagem", *extras}
    assert corpo["detail"]["codigo"] == codigo
    assert corpo["detail"]["mensagem"]
    sem_vazamento(resposta, settings)
    return corpo["detail"]


def intacto(cru, upload_id):
    atual = linha(cru, upload_id)
    assert atual["estado"] == "recebida"
    assert atual["pre_lidas"] is None and atual["motivo_descarte"] is None
    assert travas(cru) == 0


def substituir(monkeypatch, modulo, nome, erro_):
    def falhar(*_, **__):
        raise erro_
    monkeypatch.setattr(modulo, nome, falhar)


def erro_ocupado():
    erro_ = sqlite3.OperationalError("database is locked")
    erro_.sqlite_errorcode = 5  # SQLITE_BUSY
    return erro_


# --- 200 -----------------------------------------------------------------------------------

def test_200_devolve_o_upload_pre_validado_com_contagens_e_motivos(cliente, cru, settings_tmp):
    upload_id = enviar(cliente)

    resposta = pre_validar(cliente, upload_id)

    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert set(corpo) == {"upload", "rejeicoes_por_motivo", "avisos"}
    upload = corpo["upload"]
    assert set(upload) == CAMPOS_P43 | CAMPOS_PRE
    assert upload["id"] == upload_id and upload["estado"] == "pre_validada"
    assert (upload["pre_lidas"], upload["pre_aprovadas"], upload["pre_rejeitadas"]) == (3, 2, 1)
    assert upload["pre_validado_em"].endswith("Z") and len(upload["pre_validado_em"]) == 24
    assert [a["tipo"] for a in upload["arquivos"]] == sorted(TIPOS)
    assert corpo["rejeicoes_por_motivo"] == {"quantidade inválida": 1}
    assert corpo["avisos"] == []
    # o mesmo upload que o GET devolve
    assert cliente.get(f"/api/uploads/{upload_id}").json() == upload
    assert linha(cru, upload_id)["estado"] == "pre_validada" and travas(cru) == 0
    sem_vazamento(resposta, settings_tmp)


def test_200_traz_os_avisos(cliente):
    upload_id = enviar(cliente, clientes=CSV["clientes"].replace(b"bruno", b"bru\x00no"))

    resposta = pre_validar(cliente, upload_id)

    assert resposta.status_code == 200
    [aviso] = resposta.json()["avisos"]
    assert aviso == {"codigo": "byte_nulo", "mensagem": aviso["mensagem"], "arquivo": "clientes", "linha": 3}


# --- 422 -----------------------------------------------------------------------------------

@pytest.mark.parametrize("conteudos, codigo_erro, arquivo", [
    ({"vendas": b"\n  \n"}, "arquivo_vazio", "vendas"),
    ({"clientes": CSV["clientes"].replace(b",", b";")}, "separador_invalido", "clientes"),
    ({"vendas": CSV["vendas"] + b"9,99,100,1,1.0,2024-01-05\n"}, "cliente_inexistente", "vendas"),
    ({"vendas": HV.encode()}, "sem_vendas_aprovadas", "vendas"),
])
def test_422_descarta_e_detalha_os_erros(cliente, cru, settings_tmp, conteudos, codigo_erro, arquivo):
    upload_id = enviar(cliente, **conteudos)

    resposta = pre_validar(cliente, upload_id)

    detalhe = erro(resposta, 422, "pre_validacao_falhou", settings_tmp, extras={"erros", "avisos"})
    assert resposta.headers["location"] == f"/api/uploads/{upload_id}"
    [ocorrencia] = detalhe["erros"]
    assert ocorrencia["codigo"] == codigo_erro and ocorrencia["arquivo"] == arquivo
    assert set(ocorrencia) <= {"codigo", "mensagem", "arquivo", "linha"}
    assert detalhe["mensagem"] == ocorrencia["mensagem"] and len(detalhe["mensagem"]) <= 500

    atual = linha(cru, upload_id)
    assert (atual["estado"], atual["motivo_descarte"], atual["mensagem"]) == (
        "descartada", "pre_validacao_falhou", detalhe["mensagem"])
    consulta = cliente.get(f"/api/uploads/{upload_id}").json()
    assert set(consulta) == CAMPOS_P43 | CAMPOS_DESCARTE
    assert consulta["motivo_descarte"] == "pre_validacao_falhou"
    assert travas(cru) == 0


# --- 404 e 409 -----------------------------------------------------------------------------

@pytest.mark.parametrize("upload_id", [str(uuid.uuid4()), "nao-e-uuid", "a..b", str(uuid.uuid4()).upper()])
def test_404_para_upload_inexistente_ou_id_invalido(cliente, cru, settings_tmp, upload_id):
    erro(pre_validar(cliente, upload_id), 404, "upload_nao_encontrado", settings_tmp)
    assert travas(cru) == 0


@pytest.mark.parametrize("anterior", ["aprovado", "reprovado"])
def test_409_estado_invalido_depois_do_desfecho(cliente, cru, settings_tmp, anterior):
    upload_id = enviar(cliente) if anterior == "aprovado" else enviar(cliente, vendas=HV.encode())
    pre_validar(cliente, upload_id)
    antes = linha(cru, upload_id)

    erro(pre_validar(cliente, upload_id), 409, "estado_invalido", settings_tmp)

    assert linha(cru, upload_id) == antes


@pytest.mark.parametrize("operacao", ["execucao", "pre_validacao", "retencao"])
def test_409_operacao_em_andamento_com_retry_after(cliente, cru, settings_tmp, operacao):
    upload_id = enviar(cliente)
    referencia = None if operacao == "retencao" else str(uuid.uuid4())
    outra = adquirir(settings_tmp, operacao, referencia, instancia=str(uuid.uuid4()),
                     config=ConfigTrava(prazo_s=30, renovacao_s=10, timeout_aquisicao_s=0.3))
    try:
        resposta = pre_validar(cliente, upload_id)
        erro(resposta, 409, "operacao_em_andamento", settings_tmp)
        assert resposta.headers["retry-after"] == "5"
    finally:
        outra.liberar()
    intacto(cru, upload_id)


def test_409_arquivos_alterados_preserva_o_upload(cliente, cru, settings_tmp):
    upload_id = enviar(cliente)
    caminho = Path(settings_tmp.runs_dir) / upload_id / "raw" / "clientes.csv"
    caminho.write_bytes(caminho.read_bytes().replace(b"ana", b"ANA"))

    erro(pre_validar(cliente, upload_id), 409, "arquivos_alterados", settings_tmp)
    intacto(cru, upload_id)


# --- 503, 507 e 500: infraestrutura nunca descarta ------------------------------------------

def test_503_banco_ocupado_com_retry_after(cliente, cru, settings_tmp, monkeypatch):
    upload_id = enviar(cliente)
    substituir(monkeypatch, orquestrador, "listar_arquivos", erro_ocupado())

    resposta = pre_validar(cliente, upload_id)

    erro(resposta, 503, "banco_ocupado", settings_tmp)
    assert resposta.headers["retry-after"] == "5"
    intacto(cru, upload_id)


def test_503_recuperacao_pendente(cliente, cru, settings_tmp, monkeypatch):
    upload_id = enviar(cliente)
    substituir(monkeypatch, orquestrador, "adquirir_com_recuperacao", RecuperacaoPendente(str(uuid.uuid4())))

    erro(pre_validar(cliente, upload_id), 503, "recuperacao_pendente", settings_tmp)
    intacto(cru, upload_id)


def test_503_quando_a_aplicacao_nao_subiu(settings_tmp):
    app = create_app(settings_tmp, inicializar_meta=False)
    resposta = TestClient(app).post(f"/api/uploads/{uuid.uuid4()}/pre-validacao")

    erro(resposta, 503, "servico_indisponivel", settings_tmp)
    assert resposta.headers["retry-after"] == "5"
    assert not Path(settings_tmp.banco_meta).exists()


def test_507_espaco_insuficiente_preserva_o_upload(cliente, cru, settings_tmp, monkeypatch):
    upload_id = enviar(cliente)
    uso = servico.shutil.disk_usage(settings_tmp.runs_dir)
    monkeypatch.setattr(servico.shutil, "disk_usage", lambda _: uso._replace(free=0))

    erro(pre_validar(cliente, upload_id), 507, "espaco_insuficiente", settings_tmp)
    intacto(cru, upload_id)


def _falha_no_etl(monkeypatch):
    from src import clean_data
    substituir(monkeypatch, clean_data, "limpar_dados", KeyError("coluna_interna"))


FALHAS_500 = {
    "falha_interna_do_ensaio": _falha_no_etl,
    "falha_interna_direta": lambda mp: substituir(mp, orquestrador, "pre_validar_arquivos",
                                                  FalhaInterna("carga", "KeyError", "x")),
    "trava_perdida": lambda mp: substituir(mp, orquestrador, "pre_validar_arquivos", TravaPerdida("perdida")),
    "memoria": lambda mp: substituir(mp, orquestrador, "pre_validar_arquivos", MemoryError()),
    "erro_inesperado": lambda mp: substituir(mp, orquestrador, "pre_validar_arquivos", RuntimeError("bug")),
    "erro_de_banco_nao_ocupado": lambda mp: substituir(mp, orquestrador, "listar_arquivos",
                                                       sqlite3.DatabaseError("file is not a database")),
}


@pytest.mark.parametrize("caso", sorted(FALHAS_500))
def test_500_sem_detalhes_internos_e_sem_descartar(cliente, cru, settings_tmp, monkeypatch, caso):
    upload_id = enviar(cliente)
    FALHAS_500[caso](monkeypatch)

    detalhe = erro(pre_validar(cliente, upload_id), 500, "erro_interno", settings_tmp)

    assert "não foi alterado" in detalhe["mensagem"]
    intacto(cru, upload_id)
    monkeypatch.undo()
    assert pre_validar(cliente, upload_id).status_code == 200  # nova tentativa funciona


def test_falha_interna_vai_para_o_log_e_nao_para_a_resposta(cliente, settings_tmp, monkeypatch, caplog):
    upload_id = enviar(cliente)
    _falha_no_etl(monkeypatch)

    resposta = pre_validar(cliente, upload_id)

    assert resposta.status_code == 500 and "coluna_interna" not in resposta.text
    assert "coluna_interna" in caplog.text and "KeyError" in caplog.text


# --- desfecho confirmado, releitura falhou --------------------------------------------------

def _falhar_releitura_da_orquestracao(monkeypatch):
    buscar = orquestrador.buscar_upload
    chamadas = []

    def buscar_falhando_na_terceira(*args, **kwargs):
        chamadas.append(1)
        if len(chamadas) == 3:
            raise erro_ocupado()
        return buscar(*args, **kwargs)

    monkeypatch.setattr(orquestrador, "buscar_upload", buscar_falhando_na_terceira)


@pytest.mark.parametrize("conteudos, estado", [({}, "pre_validada"), ({"vendas": HV.encode()}, "descartada")])
def test_503_desfecho_confirmado_sem_leitura_nao_desfaz_nada(cliente, cru, settings_tmp, monkeypatch,
                                                             conteudos, estado):
    upload_id = enviar(cliente, **conteudos)
    _falhar_releitura_da_orquestracao(monkeypatch)

    resposta = pre_validar(cliente, upload_id)

    detalhe = erro(resposta, 503, "desfecho_confirmado_sem_leitura", settings_tmp, extras={"estado"})
    assert detalhe["estado"] == estado
    assert resposta.headers["location"] == f"/api/uploads/{upload_id}"
    assert resposta.headers["retry-after"] == "5"
    assert linha(cru, upload_id)["estado"] == estado and travas(cru) == 0
    monkeypatch.undo()
    assert cliente.get(f"/api/uploads/{upload_id}").json()["estado"] == estado
    # repetir o pedido não refaz nada: o estado já mudou
    erro(pre_validar(cliente, upload_id), 409, "estado_invalido", settings_tmp)


def test_503_desfecho_confirmado_quando_a_lista_de_arquivos_falha_depois_do_commit(cliente, cru, settings_tmp,
                                                                                    monkeypatch):
    upload_id = enviar(cliente)
    substituir(monkeypatch, rota, "listar_arquivos", erro_ocupado())

    detalhe = erro(pre_validar(cliente, upload_id), 503, "desfecho_confirmado_sem_leitura", settings_tmp,
                   extras={"estado"})

    assert detalhe["estado"] == "pre_validada"
    assert linha(cru, upload_id)["estado"] == "pre_validada"


# --- contrato do GET e do POST de upload (D9) ----------------------------------------------

def test_upload_recebido_continua_com_os_campos_da_p43(cliente):
    resposta = cliente.post("/api/uploads", files=[(t, (f"{t}.csv", CSV[t], "text/csv")) for t in TIPOS])

    assert set(resposta.json()) == CAMPOS_P43
    assert set(cliente.get(resposta.headers["location"]).json()) == CAMPOS_P43


def test_get_de_upload_descartado_pelo_usuario_sem_mensagem_omite_a_mensagem(cliente, settings_tmp):
    from api.meta.repositorio import descartar_upload

    upload_id = enviar(cliente)
    descartar_upload(settings_tmp, upload_id, "usuario")

    corpo = cliente.get(f"/api/uploads/{upload_id}").json()
    assert set(corpo) == CAMPOS_P43 | {"descartado_em", "motivo_descarte"}


def test_rota_aparece_no_openapi(cliente):
    caminhos = cliente.get("/openapi.json").json()["paths"]
    assert "post" in caminhos["/api/uploads/{upload_id}/pre-validacao"]


# --- concorrência ----------------------------------------------------------------------------

def _em_paralelo(funcoes):
    barreira = threading.Barrier(len(funcoes))
    saidas = [None] * len(funcoes)

    def rodar(i, funcao):
        barreira.wait()
        try:
            saidas[i] = funcao()
        except BaseException as erro_:
            saidas[i] = erro_

    threads = [threading.Thread(target=rodar, args=(i, f)) for i, f in enumerate(funcoes)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    return saidas


def test_pedidos_simultaneos_do_mesmo_upload_tem_um_unico_200(cliente, cru):
    upload_id = enviar(cliente)

    respostas = _em_paralelo([lambda: pre_validar(cliente, upload_id) for _ in range(4)])

    codigos = sorted(r.status_code for r in respostas)
    assert codigos.count(200) == 1, [r.text for r in respostas]
    assert all(r.json()["detail"]["codigo"] in {"operacao_em_andamento", "estado_invalido"}
               for r in respostas if r.status_code != 200)
    assert all(r.status_code == 409 for r in respostas if r.status_code != 200)
    assert linha(cru, upload_id)["estado"] == "pre_validada" and travas(cru) == 0


def test_durante_um_ensaio_outro_pedido_recebe_409_e_o_servidor_segue_respondendo(cliente, cru, monkeypatch):
    primeiro, segundo = enviar(cliente), enviar(cliente)
    dentro, liberar = threading.Event(), threading.Event()
    original = orquestrador.pre_validar_arquivos

    def retido(*args, **kwargs):
        dentro.set()
        assert liberar.wait(timeout=30)
        return original(*args, **kwargs)

    monkeypatch.setattr(orquestrador, "pre_validar_arquivos", retido)
    saida = {}
    thread = threading.Thread(target=lambda: saida.setdefault("r", pre_validar(cliente, primeiro)))
    thread.start()
    try:
        assert dentro.wait(timeout=10)
        inicio = time.monotonic()
        assert pre_validar(cliente, segundo).status_code == 409
        consulta = cliente.get(f"/api/uploads/{primeiro}")
        assert consulta.status_code == 200 and consulta.json()["estado"] == "recebida"
        assert time.monotonic() - inicio < 3
    finally:
        liberar.set()
        thread.join(timeout=60)

    assert saida["r"].status_code == 200
    assert pre_validar(cliente, segundo).status_code == 200


def test_endpoint_roda_numa_thread_e_nao_no_event_loop(cliente, monkeypatch):
    upload_id = enviar(cliente)
    original = orquestrador.pre_validar_upload
    loops = []

    def registrar(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            loops.append("dentro do event loop")
        except RuntimeError:
            loops.append("thread sem event loop")
        return original(*args, **kwargs)

    monkeypatch.setattr(rota, "pre_validar_upload", registrar)
    assert pre_validar(cliente, upload_id).status_code == 200
    assert loops == ["thread sem event loop"]
