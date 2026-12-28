"""Rotas de consulta de execuções (P5.1): `GET /api/execucoes/{id}` e
`GET /api/uploads/{id}/execucao`.

TestClient com a subida real (lifespan) em `tmp_path`. Execuções reais no app_meta.
O texto de `mensagem_erro` gravado nos testes carrega caminho, `repr` e traceback falsos:
nenhum deles pode aparecer em resposta alguma (D6).
"""
import sqlite3
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import auxiliares_operacional as aux
from api.main import create_app
from api.meta.esquema import inicializar_banco_meta
from api.meta.execucoes import (
    adquirir_com_recuperacao,
    buscar_execucao,
    concluir_execucao,
    criar_execucao,
    declarar_restauracao_manual,
    falhar_execucao,
    registrar_backup_verificado,
    registrar_contagens,
)
from api.routers import execucoes as rotas

HASH_SINTETICO = "ab" * 32
SEGREDOS = ("C:\\segredo\\interno\\app_meta.db", "Traceback (most recent call last)",
            "PromocaoNaoConfirmada('o staging", "Fulana Responsavel", "RESOLUÇÃO MANUAL")
MENSAGEM_VAZADA = (f"falhou em {SEGREDOS[0]}: {SEGREDOS[2]} não existe')\n{SEGREDOS[1]}:\n"
                   '  File "C:\\segredo\\x.py", line 1')
CAMPOS_INTERNOS = ("mensagem_erro", "backup_sha256", "ausencia_reserva", "backup_verificado_em",
                   "backup_removido_em")

# mensagens fixas aprovadas (literais: trocar uma no código tem de falhar aqui)
MENSAGENS = {
    "falha_dados": "os dados do upload foram recusados durante a execução",
    "falha_tecnica": "a execução falhou por um problema técnico; não há confirmação de restauração "
                     "do banco operacional",
    "falha_tecnica_banco_restaurado":
        "a execução falhou por um problema técnico; o banco operacional consta como restaurado ao "
        "estado anterior, por restauração automática ou por resolução manual registrada (a consulta "
        "não distingue as duas)",
    "falha_tecnica_intervencao_manual":
        "a execução falhou por um problema técnico e o banco operacional não foi restaurado; é "
        "necessária verificação manual",
}


@pytest.fixture
def travas():
    lista = []
    yield lista
    for trava in lista:
        trava.abandonar()


def nova_execucao(settings, travas):
    upload_id = aux.upload_pre_validado(settings)
    trava = adquirir_com_recuperacao(settings, "execucao", str(uuid.uuid4()), instancia=str(uuid.uuid4()))
    travas.append(trava)
    criar_execucao(trava, upload_id)
    return trava, upload_id


def em_promocao(settings, travas):
    upload_id = aux.upload_pre_validado(settings)
    trava = aux.execucao_em_backup(settings, upload_id)
    travas.append(trava)
    registrar_backup_verificado(trava, backup_sha256=HASH_SINTETICO)
    return trava, upload_id


def obter(client, execucao_id, upload_id):
    """As duas rotas para a mesma execução; precisam responder o mesmo corpo."""
    por_id = client.get(f"/api/execucoes/{execucao_id}")
    por_upload = client.get(f"/api/uploads/{upload_id}/execucao")
    assert por_id.status_code == por_upload.status_code == 200
    assert por_id.json() == por_upload.json()
    for resposta in (por_id, por_upload):
        assert not any(segredo in resposta.text for segredo in SEGREDOS)
        assert not any(campo in resposta.json() for campo in CAMPOS_INTERNOS)
    return por_id.json()


def data(valor):
    return None if valor is None else valor.strftime("%Y-%m-%dT%H:%M:%S") + f".{valor.microsecond // 1000:03d}Z"


def esperado(settings, execucao_id, **extra):
    """Corpo esperado, montado do banco: campos None ficam de fora."""
    e = buscar_execucao(settings, execucao_id)
    corpo = {"id": e.id, "upload_id": e.upload_id, "estado": e.estado, "etapa": e.etapa,
             "iniciado_em": data(e.iniciado_em), "atualizado_em": data(e.atualizado_em),
             "finalizado_em": data(e.finalizado_em), "lidas": e.lidas, "aprovadas": e.aprovadas,
             "rejeitadas": e.rejeitadas, "integradas": e.integradas, "carregadas": e.carregadas,
             "tipo_erro": e.tipo_erro, "interrompida": False, **extra}
    return {chave: valor for chave, valor in corpo.items() if valor is not None}


def erro(resposta, status, codigo):
    assert resposta.status_code == status
    corpo = resposta.json()
    assert set(corpo) == {"detail"} and set(corpo["detail"]) == {"codigo", "mensagem"}
    assert corpo["detail"]["codigo"] == codigo
    return corpo["detail"]


# --- 200 -------------------------------------------------------------------------------------

def test_processando_recem_criada(client, settings_tmp, travas):
    trava, upload_id = nova_execucao(settings_tmp, travas)
    corpo = obter(client, trava.referencia, upload_id)
    assert corpo == esperado(settings_tmp, trava.referencia)
    assert set(corpo) == {"id", "upload_id", "estado", "etapa", "iniciado_em", "atualizado_em", "interrompida"}
    assert (corpo["estado"], corpo["etapa"], corpo["interrompida"]) == ("processando", "limpeza", False)


def test_contagens_aparecem_quando_registradas(client, settings_tmp, travas):
    trava, upload_id = nova_execucao(settings_tmp, travas)
    registrar_contagens(trava, lidas=10, aprovadas=8, rejeitadas=2)
    corpo = obter(client, trava.referencia, upload_id)
    assert corpo == esperado(settings_tmp, trava.referencia)
    assert (corpo["lidas"], corpo["aprovadas"], corpo["rejeitadas"]) == (10, 8, 2)
    assert "integradas" not in corpo and "carregadas" not in corpo


def test_interrompida_sem_trava_valida(client, settings_tmp, travas):
    trava, upload_id = nova_execucao(settings_tmp, travas)
    trava.abandonar(invalidar=True)
    corpo = obter(client, trava.referencia, upload_id)
    assert corpo == esperado(settings_tmp, trava.referencia, interrompida=True)
    assert "codigo_erro" not in corpo and "mensagem" not in corpo


def test_em_promocao_interrompida_mostra_a_pendencia(client, settings_tmp, travas):
    trava, upload_id = em_promocao(settings_tmp, travas)
    trava.abandonar(invalidar=True)
    corpo = obter(client, trava.referencia, upload_id)
    assert (corpo["estado"], corpo["etapa"], corpo["interrompida"]) == ("processando", "promocao", True)
    assert "codigo_erro" not in corpo


def test_concluida(client, settings_tmp, travas):
    trava, upload_id = em_promocao(settings_tmp, travas)
    concluir_execucao(trava)
    corpo = obter(client, trava.referencia, upload_id)
    assert corpo == esperado(settings_tmp, trava.referencia)
    assert corpo["estado"] == "concluida" and "finalizado_em" in corpo
    assert not {"codigo_erro", "mensagem", "banco_restaurado", "tipo_erro"} & set(corpo)


@pytest.mark.parametrize("tipo_erro, restaurado, codigo, banco_restaurado", [
    ("dados", None, "falha_dados", None),
    ("tecnico", None, "falha_tecnica", None),
    ("tecnico", 1, "falha_tecnica_banco_restaurado", True),
    ("tecnico", 0, "falha_tecnica_intervencao_manual", False),
    ("dados", 1, "falha_tecnica_banco_restaurado", True),   # a restauração tem precedência
])
def test_falhou_expoe_so_codigo_seguro(client, settings_tmp, travas, tipo_erro, restaurado, codigo,
                                       banco_restaurado):
    trava, upload_id = nova_execucao(settings_tmp, travas)
    falhar_execucao(trava, tipo_erro=tipo_erro, mensagem=MENSAGEM_VAZADA, banco_restaurado=restaurado)
    corpo = obter(client, trava.referencia, upload_id)
    extra = {"codigo_erro": codigo, "mensagem": MENSAGENS[codigo]}
    if banco_restaurado is not None:
        extra["banco_restaurado"] = banco_restaurado
    assert corpo == esperado(settings_tmp, trava.referencia, **extra)
    assert corpo["estado"] == "falhou" and corpo["tipo_erro"] == tipo_erro


def test_resolucao_manual_nao_vaza_a_declaracao(client, settings_tmp, travas):
    trava, upload_id = em_promocao(settings_tmp, travas)
    trava.abandonar(invalidar=True)
    declarar_restauracao_manual(settings_tmp, trava.referencia, responsavel=SEGREDOS[3],
                                descricao=f"restaurado de {SEGREDOS[0]}")
    corpo = obter(client, trava.referencia, upload_id)
    assert corpo["codigo_erro"] == "falha_tecnica_banco_restaurado"
    assert corpo["mensagem"] == MENSAGENS["falha_tecnica_banco_restaurado"]
    assert corpo["banco_restaurado"] is True and corpo["interrompida"] is False


def test_rotas_no_openapi(client):
    caminhos = client.get("/openapi.json").json()["paths"]
    assert set(caminhos["/api/execucoes/{execucao_id}"]) == {"get"}
    # o POST (início assíncrono) entrou na P5.4, no mesmo caminho
    assert set(caminhos["/api/uploads/{upload_id}/execucao"]) == {"get", "post"}


# --- 404 -------------------------------------------------------------------------------------

@pytest.mark.parametrize("execucao_id", [str(uuid.uuid4()), "nao-e-uuid", "' OR 1=1 --"])
def test_execucao_inexistente(client, execucao_id):
    detalhe = erro(client.get(f"/api/execucoes/{execucao_id}"), 404, "execucao_nao_encontrada")
    assert detalhe["mensagem"] == "execução não encontrada"


@pytest.mark.parametrize("upload_id", [str(uuid.uuid4()), "nao-e-uuid"])
def test_upload_inexistente(client, upload_id):
    detalhe = erro(client.get(f"/api/uploads/{upload_id}/execucao"), 404, "upload_nao_encontrado")
    assert detalhe["mensagem"] == "upload não encontrado"


def test_upload_sem_execucao(client, settings_tmp):
    upload_id = aux.upload_pre_validado(settings_tmp)
    erro(client.get(f"/api/uploads/{upload_id}/execucao"), 404, "execucao_nao_encontrada")


# --- 503 e 500 -------------------------------------------------------------------------------

def _rotas(execucao_id, upload_id):
    return (f"/api/execucoes/{execucao_id}", f"/api/uploads/{upload_id}/execucao")


def test_sem_subida_responde_503_e_nao_cria_o_app_meta(settings_tmp):
    with TestClient(create_app(settings_tmp, inicializar_meta=False)) as cliente:
        for rota in _rotas(uuid.uuid4(), uuid.uuid4()):
            resposta = cliente.get(rota)
            erro(resposta, 503, "servico_indisponivel")
            assert resposta.headers["Retry-After"] == "5"
    assert not Path(settings_tmp.banco_meta).exists()
    assert list(Path(settings_tmp.data_dir).iterdir()) == []


def test_sem_subida_nao_consulta_nem_com_app_meta_existente(settings_tmp, monkeypatch):
    inicializar_banco_meta(settings_tmp)

    def proibido(*args, **kwargs):
        raise AssertionError("consultou o banco antes da subida")

    monkeypatch.setattr(rotas, "consultar_execucao", proibido)
    monkeypatch.setattr(rotas, "consultar_execucao_do_upload", proibido)
    with TestClient(create_app(settings_tmp, inicializar_meta=False)) as cliente:
        for rota in _rotas(uuid.uuid4(), uuid.uuid4()):
            erro(cliente.get(rota), 503, "servico_indisponivel")


def _falhar_com(monkeypatch, excecao):
    def falhar(*args, **kwargs):
        raise excecao

    monkeypatch.setattr(rotas, "consultar_execucao", falhar)
    monkeypatch.setattr(rotas, "consultar_execucao_do_upload", falhar)


def test_banco_ocupado_responde_503_com_retry_after(client, monkeypatch):
    ocupado = sqlite3.OperationalError("database is locked")
    ocupado.sqlite_errorcode = sqlite3.SQLITE_BUSY
    _falhar_com(monkeypatch, ocupado)
    for rota in _rotas(uuid.uuid4(), uuid.uuid4()):
        resposta = client.get(rota)
        erro(resposta, 503, "banco_ocupado")
        assert resposta.headers["Retry-After"] == "5"


@pytest.mark.parametrize("excecao", [
    sqlite3.OperationalError(f"disk I/O error em {SEGREDOS[0]}"),
    RuntimeError(f"{SEGREDOS[2]} em {SEGREDOS[0]}"),
])
def test_erro_inesperado_responde_500_sem_detalhes(client, monkeypatch, excecao):
    _falhar_com(monkeypatch, excecao)
    for rota in _rotas(uuid.uuid4(), uuid.uuid4()):
        resposta = client.get(rota)
        detalhe = erro(resposta, 500, "erro_interno")
        assert detalhe["mensagem"] == "erro interno ao consultar a execução"
        assert not any(segredo in resposta.text for segredo in SEGREDOS)
