"""`POST /api/uploads/{id}/execucao` (P5.4, D1) e o encerramento pela aplicação (D3).

TestClient com a subida real (lifespan) em `tmp_path`; uploads enviados e pré-validados de
verdade; o ETL real roda sobre CSVs sintéticos pequenos. Quando o teste precisa segurar o
trabalhador, o executor é trocado por um falso que espera um `Event` e depois chama o REAL.

Critérios da P5 cobertos aqui: 1 (via HTTP), 2 (disputas: 3 × 24 requisições pelo mesmo
upload e 20 disputas entre duas aplicações), 5 (nenhuma resposta com caminho, repr ou
traceback) e o cuidado 2 da P5.4 (`app.state.meta` só é limpo sem trabalhador ativo).
"""
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import execucao as modulo
from api import trabalhador_execucao as trabalhador
from api.banco_operacional import RestauradorOperacional
from api.execucao import executar_execucao, falhar_sem_iniciar
from api.main import create_app
from api.meta.execucoes import RecuperacaoPendente
from api.meta.repositorio import descartar_upload
from api.meta.trava import adquirir
from api.routers import execucoes as rotas
from test_execucao_servico import (  # noqa: F401 — fixtures
    CONFIG,
    PADRAO,
    VENDAS_B,
    area_de,
    assinatura,
    assinatura_independente,
    cru,
    diretorio_upload,
    enviar,
    esperar_ate,
    linha_execucao,
    meta,
    pre_validado,
    recuperar_por_aquisicao,
    remocao_rapida,
    travas_no_banco,
)

ESPERA = 60.0
CORPO_202 = {"id", "upload_id", "estado"}


# --- infraestrutura ------------------------------------------------------------------------------

def nova_app(settings, **extra):
    extra.setdefault("restaurador", RestauradorOperacional(settings))
    extra.setdefault("limite_encerramento_s", 10)
    return create_app(settings, **extra)


@pytest.fixture
def app(meta):
    return nova_app(meta)


@pytest.fixture
def client(app):
    with TestClient(app) as cliente:
        yield cliente
    assert app.state.execucoes.ativas() == ()


class Bloqueio:
    def __init__(self):
        self.comecou = threading.Event()
        self.soltar = threading.Event()
        self.iniciadas = []

    def __call__(self, iniciada, settings):
        self.iniciadas.append(iniciada)
        self.comecou.set()
        assert self.soltar.wait(ESPERA), "o teste não soltou o trabalhador"
        return executar_execucao(iniciada, settings)


def seguro(resposta, settings):
    """Critério 5: nada de caminho, repr, traceback ou nome de exceção em resposta alguma."""
    texto = resposta.text + " ".join(f"{k}: {v}" for k, v in resposta.headers.items())
    base = str(Path(settings.banco_meta).parent)
    for proibido in (base, base.replace("\\", "/"), "\\", "Traceback", "Error", "Exception", "<", "File \""):
        assert proibido not in texto, (proibido, texto)
    return resposta


def postar(cliente, upload_id, settings):
    return seguro(cliente.post(f"/api/uploads/{upload_id}/execucao"), settings)


def erro(resposta, status, codigo, extras=()):
    assert resposta.status_code == status, resposta.text
    detalhe = resposta.json()["detail"]
    assert set(detalhe) == {"codigo", "mensagem", *extras}
    assert detalhe["codigo"] == codigo
    return detalhe


def aceita(resposta, upload_id):
    assert resposta.status_code == 202, resposta.text
    corpo = resposta.json()
    assert set(corpo) == CORPO_202
    assert (corpo["upload_id"], corpo["estado"]) == (upload_id, "processando")
    uuid.UUID(corpo["id"], version=4)
    assert resposta.headers["location"] == f"/api/execucoes/{corpo['id']}"
    return corpo["id"]


def esperar_fim(cliente, app, execucao_id):
    """Espera o desfecho pelo GET e o trabalhador sair (a área é limpa depois do commit)."""
    def terminou():
        return cliente.get(f"/api/execucoes/{execucao_id}").json()["estado"] != "processando"

    assert esperar_ate(terminou, ESPERA)
    assert esperar_ate(lambda: execucao_id not in app.state.execucoes.ativas(), ESPERA)
    return cliente.get(f"/api/execucoes/{execucao_id}").json()


def sem_execucao(cru, upload_id, estado="pre_validada"):
    assert cru.execute("SELECT count(*) FROM execucoes WHERE upload_id = ?", (upload_id,)).fetchone()[0] == 0
    assert cru.execute("SELECT estado FROM uploads WHERE id = ?", (upload_id,)).fetchone()[0] == estado
    assert travas_no_banco(cru) == 0


# --- P1: caminho feliz real (critério 1 via HTTP) ---------------------------------------------------

def test_p1_primeira_execucao_sem_operacional_conclui_pelo_http(meta, cru, app, client, tmp_path):
    upload_id = pre_validado(meta)
    execucao_id = aceita(postar(client, upload_id, meta), upload_id)
    corpo = esperar_fim(client, app, execucao_id)
    assert corpo["estado"] == "concluida"
    assert (corpo["lidas"], corpo["aprovadas"], corpo["rejeitadas"], corpo["integradas"], corpo["carregadas"]) == (
        4, 3, 1, 3, 3)
    assert assinatura(meta.banco_operacional) == assinatura_independente(tmp_path)
    assert not area_de(meta, upload_id, execucao_id).exists()
    assert travas_no_banco(cru) == 0


def test_p1b_segunda_execucao_troca_o_operacional_pelo_http(meta, cru, app, client, tmp_path):
    primeiro = pre_validado(meta)
    esperar_fim(client, app, aceita(postar(client, primeiro, meta), primeiro))
    segundo = pre_validado(meta, vendas=VENDAS_B)
    execucao_id = aceita(postar(client, segundo, meta), segundo)
    corpo = esperar_fim(client, app, execucao_id)
    assert corpo["estado"] == "concluida"
    assert assinatura(meta.banco_operacional) == assinatura_independente(tmp_path, vendas=VENDAS_B)
    assert linha_execucao(cru, execucao_id)["backup_sha256"] is not None
    assert not area_de(meta, segundo, execucao_id).exists()
    assert travas_no_banco(cru) == 0


def test_p1c_rota_usa_a_instancia_e_o_restaurador_da_aplicacao(meta, app, client, monkeypatch):
    vistos = []
    original = rotas.iniciar_execucao

    def espiao(settings, upload_id, **kw):
        vistos.append(kw)
        return original(settings, upload_id, **kw)

    monkeypatch.setattr(rotas, "iniciar_execucao", espiao)
    upload_id = pre_validado(meta)
    esperar_fim(client, app, aceita(postar(client, upload_id, meta), upload_id))
    assert vistos == [{"instancia": app.state.meta.instancia, "restaurador": app.state.restaurador}]


# --- P2: um caso por linha do contrato -------------------------------------------------------------

@pytest.mark.parametrize("upload_id", [str(uuid.uuid4()), "nao-e-uuid", "' OR 1=1 --"])
def test_p2_upload_inexistente(meta, cru, client, upload_id):
    detalhe = erro(postar(client, upload_id, meta), 404, "upload_nao_encontrado")
    assert detalhe["mensagem"] == "upload não encontrado"
    assert cru.execute("SELECT count(*) FROM execucoes").fetchone()[0] == 0


def test_p2_upload_recebida_e_descartada_sao_estado_invalido(meta, cru, client):
    recebida = enviar(meta)
    erro(postar(client, recebida, meta), 409, "estado_invalido")
    sem_execucao(cru, recebida, "recebida")
    descartada = enviar(meta)
    descartar_upload(meta, descartada, motivo="usuario")
    erro(postar(client, descartada, meta), 409, "estado_invalido")
    sem_execucao(cru, descartada, "descartada")


@pytest.mark.parametrize("desfecho", ["concluida", "falhou"])
def test_p2_execucao_existente_devolve_o_id_e_o_location(meta, cru, app, client, monkeypatch, desfecho):
    if desfecho == "falhou":
        monkeypatch.setattr(trabalhador, "executar_execucao",
                            lambda iniciada, settings: falhar_sem_iniciar(iniciada, settings, RuntimeError("x")))
    upload_id = pre_validado(meta)
    execucao_id = aceita(postar(client, upload_id, meta), upload_id)
    assert esperar_fim(client, app, execucao_id)["estado"] == desfecho
    resposta = postar(client, upload_id, meta)
    detalhe = erro(resposta, 409, "execucao_existente", extras=("execucao_id",))
    assert detalhe["execucao_id"] == execucao_id
    assert resposta.headers["location"] == f"/api/execucoes/{execucao_id}"
    assert cru.execute("SELECT count(*) FROM execucoes").fetchone()[0] == 1
    assert travas_no_banco(cru) == 0


def test_p2_trava_ocupada_e_operacao_em_andamento(meta, cru, client):
    upload_id = pre_validado(meta)
    trava = adquirir(meta, "pre_validacao", str(uuid.uuid4()), instancia=str(uuid.uuid4()), config=CONFIG)
    try:
        resposta = postar(client, upload_id, meta)
        erro(resposta, 409, "operacao_em_andamento")
        assert resposta.headers["retry-after"] == "5"
        assert cru.execute("SELECT count(*) FROM execucoes").fetchone()[0] == 0
    finally:
        trava.liberar()
    sem_execucao(cru, upload_id)


def test_p2_arquivo_alterado(meta, cru, client):
    upload_id = pre_validado(meta)
    (diretorio_upload(meta, upload_id) / "raw" / "vendas.csv").write_text("outro", encoding="utf-8")
    erro(postar(client, upload_id, meta), 409, "arquivos_alterados")
    sem_execucao(cru, upload_id)


def test_p2_servico_encerrando(meta, cru, app, client):
    upload_id = pre_validado(meta)
    assert app.state.execucoes.encerrar(0) == ()
    resposta = postar(client, upload_id, meta)
    erro(resposta, 503, "servico_encerrando")
    assert resposta.headers["retry-after"] == "5"
    sem_execucao(cru, upload_id)


@pytest.mark.parametrize(("falha", "status", "codigo"), [
    (RecuperacaoPendente(str(uuid.uuid4())), 503, "recuperacao_pendente"),
    ("ocupado", 503, "banco_ocupado"),
    (sqlite3.DatabaseError("C:\\segredo\\app_meta.db: database disk image is malformed"), 500, "erro_interno"),
    (RuntimeError("Traceback C:\\segredo\\x.py <object at 0x1>"), 500, "erro_interno"),
])
def test_p2_falhas_do_inicio_sem_consumir_o_upload(meta, cru, client, monkeypatch, falha, status, codigo):
    if falha == "ocupado":
        falha = sqlite3.OperationalError("database is locked")
        falha.sqlite_errorcode = sqlite3.SQLITE_BUSY

    def falhar(*_, **__):
        raise falha

    monkeypatch.setattr(rotas, "iniciar_execucao", falhar)
    upload_id = pre_validado(meta)
    resposta = postar(client, upload_id, meta)
    erro(resposta, status, codigo)
    if codigo == "banco_ocupado":
        assert resposta.headers["retry-after"] == "5"
    sem_execucao(cru, upload_id)


def test_p2_disco_insuficiente(meta, cru, client, monkeypatch):
    upload_id = pre_validado(meta)
    monkeypatch.setattr(modulo.shutil, "disk_usage", lambda caminho: type("U", (), {"free": 1024})())
    erro(postar(client, upload_id, meta), 507, "espaco_insuficiente")
    monkeypatch.undo()
    sem_execucao(cru, upload_id)


# --- P8: o trabalhador não sobe (cuidado 1) ---------------------------------------------------------

class _ThreadQueNaoSobe(threading.Thread):
    def start(self):
        raise RuntimeError("can't start new thread")


def test_p8_thread_que_nao_sobe_registra_falhou_e_responde_500(meta, cru, app, client, monkeypatch):
    monkeypatch.setattr(trabalhador, "threading", type("T", (), {"Thread": _ThreadQueNaoSobe}))
    upload_id = pre_validado(meta)
    resposta = postar(client, upload_id, meta)
    detalhe = erro(resposta, 500, "execucao_nao_iniciada", extras=("execucao_id",))
    execucao_id = detalhe["execucao_id"]
    assert resposta.headers["location"] == f"/api/execucoes/{execucao_id}"
    linha = linha_execucao(cru, execucao_id)
    assert (linha["estado"], linha["tipo_erro"]) == ("falhou", "tecnico")
    assert linha["mensagem_erro"].startswith("[interno] ")
    assert travas_no_banco(cru) == 0
    assert app.state.execucoes.ativas() == ()
    monkeypatch.undo()
    corpo = client.get(f"/api/execucoes/{execucao_id}").json()
    assert (corpo["estado"], corpo["codigo_erro"], corpo["interrompida"]) == ("falhou", "falha_tecnica", False)


def test_p8b_registro_da_falha_tambem_falha_fica_pendente_sem_fingir(meta, cru, app, client, monkeypatch):
    monkeypatch.setattr(trabalhador, "threading", type("T", (), {"Thread": _ThreadQueNaoSobe}))

    def falhar_registro(*_, **__):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(modulo, "falhar_execucao", falhar_registro)
    upload_id = pre_validado(meta)
    resposta = postar(client, upload_id, meta)
    detalhe = erro(resposta, 500, "execucao_nao_iniciada_pendente", extras=("execucao_id",))
    execucao_id = detalhe["execucao_id"]
    assert "aguarda a recuperação" in detalhe["mensagem"]
    assert linha_execucao(cru, execucao_id)["estado"] == "processando"
    monkeypatch.undo()
    corpo = client.get(f"/api/execucoes/{execucao_id}").json()
    assert (corpo["estado"], corpo["interrompida"]) == ("processando", True)
    recuperar_por_aquisicao(meta)
    linha = linha_execucao(cru, execucao_id)
    assert (linha["estado"], linha["tipo_erro"]) == ("falhou", "tecnico")


# --- P3/P4/P5: duplicidade e corridas (critério 2) ----------------------------------------------------

def _disputar(clientes, upload_ids, settings):
    """Uma requisição por par (cliente, upload), todas soltas juntas por uma barreira."""
    pares = [(c, u) for c, u in zip(clientes, upload_ids)]
    barreira = threading.Barrier(len(pares), timeout=ESPERA)
    respostas, erros = [None] * len(pares), []

    def alvo(i, cliente, upload_id):
        try:
            barreira.wait()
            respostas[i] = postar(cliente, upload_id, settings)
        except BaseException as falha:  # noqa: BLE001
            erros.append(falha)

    threads = [threading.Thread(target=alvo, args=(i, c, u)) for i, (c, u) in enumerate(pares)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(ESPERA)
    assert not erros, erros
    return respostas


@pytest.mark.parametrize("rodada", range(3))
def test_p3_24_requisicoes_pelo_mesmo_upload_criam_uma_execucao(meta, cru, app, client, rodada):
    upload_id = pre_validado(meta)
    respostas = _disputar([client] * 24, [upload_id] * 24, meta)
    aceitas = [r for r in respostas if r.status_code == 202]
    assert len(aceitas) == 1, [r.status_code for r in respostas]
    for r in respostas:
        if r.status_code != 202:
            assert r.status_code == 409
            assert r.json()["detail"]["codigo"] in {"execucao_existente", "operacao_em_andamento"}
    execucao_id = aceita(aceitas[0], upload_id)
    ids = [tuple(r) for r in cru.execute("SELECT id FROM execucoes WHERE upload_id = ?", (upload_id,))]
    assert ids == [(execucao_id,)]
    assert esperar_fim(client, app, execucao_id)["estado"] == "concluida"
    assert travas_no_banco(cru) == 0


def test_p4_uploads_diferentes_em_corrida_um_espera_o_outro(meta, cru, app, client, monkeypatch):
    bloqueio = Bloqueio()
    monkeypatch.setattr(trabalhador, "executar_execucao", bloqueio)
    a, b = pre_validado(meta), pre_validado(meta, vendas=VENDAS_B)
    execucao_a = aceita(postar(client, a, meta), a)
    assert bloqueio.comecou.wait(ESPERA)
    resposta = postar(client, b, meta)
    erro(resposta, 409, "operacao_em_andamento")
    sem_execucao_b = cru.execute("SELECT count(*) FROM execucoes WHERE upload_id = ?", (b,)).fetchone()[0]
    assert sem_execucao_b == 0
    assert cru.execute("SELECT estado FROM uploads WHERE id = ?", (b,)).fetchone()[0] == "pre_validada"
    bloqueio.soltar.set()
    assert esperar_fim(client, app, execucao_a)["estado"] == "concluida"
    execucao_b = aceita(postar(client, b, meta), b)
    assert esperar_fim(client, app, execucao_b)["estado"] == "concluida"
    assert travas_no_banco(cru) == 0


def test_p4b_dois_uploads_soltos_juntos_dez_vezes(meta, cru, app, client):
    for _ in range(10):
        a, b = pre_validado(meta), pre_validado(meta, vendas=VENDAS_B)
        respostas = _disputar([client, client], [a, b], meta)
        codigos = sorted(r.status_code for r in respostas)
        assert codigos in ([202, 202], [202, 409]), codigos
        perdedores = []
        for r, upload_id in zip(respostas, (a, b)):
            if r.status_code == 202:
                esperar_fim(client, app, aceita(r, upload_id))
            else:
                assert r.json()["detail"]["codigo"] == "operacao_em_andamento"
                perdedores.append(upload_id)
        assert esperar_ate(lambda: not app.state.execucoes.ativas(), ESPERA)
        for upload_id in perdedores:   # o perdedor não foi consumido: continua executável
            sem_execucao(cru, upload_id)


def test_p5_duas_aplicacoes_no_mesmo_app_meta_disputam_20_vezes(meta, cru):
    app_a, app_b = nova_app(meta), nova_app(meta)
    with TestClient(app_a) as a, TestClient(app_b) as b:
        assert app_a.state.meta.instancia != app_b.state.meta.instancia
        for _ in range(20):
            upload_id = pre_validado(meta)
            respostas = _disputar([a, b], [upload_id, upload_id], meta)
            aceitas = [(r, app) for r, app in zip(respostas, (app_a, app_b)) if r.status_code == 202]
            assert len(aceitas) == 1, [r.status_code for r in respostas]
            for r in respostas:
                if r.status_code != 202:
                    assert r.json()["detail"]["codigo"] in {"execucao_existente", "operacao_em_andamento"}
            resposta, dona = aceitas[0]
            execucao_id = aceita(resposta, upload_id)
            assert esperar_ate(lambda: execucao_id not in dona.state.execucoes.ativas(), ESPERA)
            assert linha_execucao(cru, execucao_id)["estado"] == "concluida"
            assert cru.execute("SELECT count(*) FROM execucoes WHERE upload_id = ?", (upload_id,)).fetchone()[0] == 1
            assert travas_no_banco(cru) == 0


# --- P7: encerramento com execução em curso (D3, condição 2, cuidado 2) ----------------------------------

def test_p7_encerramento_com_limite_estourado_mantem_trava_e_estado(meta, cru, monkeypatch):
    bloqueio = Bloqueio()
    monkeypatch.setattr(trabalhador, "executar_execucao", bloqueio)
    app = nova_app(meta, limite_encerramento_s=0.3)
    cliente = TestClient(app)
    cliente.__enter__()
    upload_id = pre_validado(meta)
    execucao_id = aceita(postar(cliente, upload_id, meta), upload_id)
    assert bloqueio.comecou.wait(ESPERA)
    trava = bloqueio.iniciadas[0].trava
    chamadas = []
    for nome in ("liberar", "abandonar"):
        original = getattr(trava, nome)
        monkeypatch.setattr(trava, nome, lambda *a, _n=nome, _o=original, **k: (chamadas.append(_n), _o(*a, **k))[1])

    inicio = time.monotonic()
    cliente.__exit__(None, None, None)
    assert time.monotonic() - inicio < 10
    assert app.state.execucoes.encerrando
    assert app.state.meta is not None                    # cuidado 2: trabalhador ativo
    assert app.state.execucoes.ativas() == (execucao_id,)
    assert chamadas == []
    assert cru.execute("SELECT referencia FROM trava").fetchone()[0] == execucao_id
    assert trava._thread.is_alive()                      # a renovação continua
    assert linha_execucao(cru, execucao_id)["estado"] == "processando"

    bloqueio.soltar.set()
    assert esperar_ate(lambda: app.state.meta is None, ESPERA)   # limpo no fim do último trabalhador
    assert app.state.execucoes.ativas() == ()
    assert linha_execucao(cru, execucao_id)["estado"] == "concluida"
    assert travas_no_banco(cru) == 0


def test_p7b_encerramento_sem_execucao_limpa_o_estado_na_hora(meta):
    app = nova_app(meta)
    with TestClient(app):
        assert app.state.meta is not None
    assert app.state.meta is None
    assert app.state.execucoes.encerrando


def test_p7c_encerramento_espera_a_execucao_que_termina_dentro_do_limite(meta, cru, monkeypatch):
    bloqueio = Bloqueio()
    monkeypatch.setattr(trabalhador, "executar_execucao", bloqueio)
    app = nova_app(meta, limite_encerramento_s=30)
    with TestClient(app) as cliente:
        upload_id = pre_validado(meta)
        execucao_id = aceita(postar(cliente, upload_id, meta), upload_id)
        assert bloqueio.comecou.wait(ESPERA)
        threading.Timer(0.5, bloqueio.soltar.set).start()
    assert app.state.meta is None
    assert linha_execucao(cru, execucao_id)["estado"] == "concluida"
    assert travas_no_banco(cru) == 0


def test_p7d_falha_na_espera_do_encerramento_mantem_o_estado(meta, monkeypatch):
    app = nova_app(meta)
    with TestClient(app):
        monkeypatch.setattr(app.state.execucoes, "encerrar", lambda *a, **k: 1 / 0)
    assert app.state.meta is not None


# --- P10: sem subida ---------------------------------------------------------------------------------

def test_p10_sem_lifespan_responde_503_sem_criar_nada(settings_tmp):
    app = create_app(settings_tmp, inicializar_meta=False)
    resposta = seguro(TestClient(app).post(f"/api/uploads/{uuid.uuid4()}/execucao"), settings_tmp)
    erro(resposta, 503, "servico_indisponivel")
    assert not Path(settings_tmp.banco_meta).exists()
    assert not Path(settings_tmp.runs_dir).exists()


def test_p10b_limite_de_encerramento_invalido_e_recusado(settings_tmp):
    for invalido in (-1, float("nan"), float("inf"), True, "30", None):
        with pytest.raises(ValueError):
            create_app(settings_tmp, limite_encerramento_s=invalido)
    assert create_app(settings_tmp, limite_encerramento_s=0).state.limite_encerramento_s == 0
