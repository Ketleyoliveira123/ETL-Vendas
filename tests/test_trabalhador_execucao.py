"""Gerenciador do trabalhador das execuções (P5.4): `api/trabalhador_execucao.py`.

Sem HTTP. As execuções são criadas pelo `iniciar_execucao` real sobre uploads pré-validados
de verdade (tudo em `tmp_path`); o executor é trocado por um falso controlado por `Event`
quando o teste precisa segurar o trabalhador, e chama o `executar_execucao` REAL ao ser solto.

Condições da P5 verificadas aqui:
  - 1: a thread do trabalhador NÃO é daemon e o ciclo de vida dela é controlado (G1, G8);
  - 2: o limite do encerramento nunca libera nem abandona a trava; a renovação continua e o
    processo não sai antes do ETL terminar (G5, G8).
"""
import logging
import os
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from api import trabalhador_execucao as trabalhador
from api.execucao import executar_execucao
from api.trabalhador_execucao import Encerrando, GerenciadorExecucoes, TrabalhadorNaoIniciado
from test_execucao_servico import (  # noqa: F401 — fixtures
    CURTA,
    cru,
    esperar_ate,
    iniciar,
    linha_execucao,
    meta,
    pre_validado,
    recuperar_por_aquisicao,
    remocao_rapida,
    travas,
    travas_no_banco,
)

RAIZ = Path(__file__).resolve().parent.parent


class Bloqueio:
    """Executor falso: avisa que começou, espera ser solto e então roda o executor REAL."""

    def __init__(self, settings):
        self.settings = settings
        self.comecou = threading.Event()
        self.soltar = threading.Event()
        self.iniciadas = []

    def __call__(self, iniciada, settings):
        self.iniciadas.append(iniciada)
        self.comecou.set()
        assert self.soltar.wait(60), "o teste não soltou o trabalhador"
        return executar_execucao(iniciada, settings)


@pytest.fixture
def gerenciador(meta):
    g = GerenciadorExecucoes(meta)
    yield g
    # nenhum teste pode deixar trabalhador vivo para o próximo
    for execucao_id in g.ativas():
        pytest.fail(f"trabalhador ainda ativo no fim do teste: {execucao_id}")


def threads_do_trabalhador():
    return [t for t in threading.enumerate() if t.name.startswith(trabalhador.PREFIXO_THREAD)]


def esperar_sem_ativas(g):
    assert esperar_ate(lambda: not g.ativas()), g.ativas()


def lancar(g, iniciada):
    with g.admitir():
        g.lancar(iniciada)


# --- G1: thread não daemon ---------------------------------------------------------------------

def test_g1_trabalhador_e_thread_nao_daemon_com_nome_proprio(meta, cru, travas, gerenciador, monkeypatch):
    bloqueio = Bloqueio(meta)
    monkeypatch.setattr(trabalhador, "executar_execucao", bloqueio)
    iniciada = iniciar(meta, travas, pre_validado(meta))
    lancar(gerenciador, iniciada)
    assert bloqueio.comecou.wait(10)
    vivas = threads_do_trabalhador()
    assert len(vivas) == 1
    assert vivas[0].daemon is False
    assert vivas[0].name == f"execucao-{iniciada.execucao_id[:8]}"
    assert gerenciador.ativas() == (iniciada.execucao_id,)
    bloqueio.soltar.set()
    esperar_sem_ativas(gerenciador)
    assert linha_execucao(cru, iniciada.execucao_id)["estado"] == "concluida"
    assert travas_no_banco(cru) == 0
    assert esperar_ate(lambda: not threads_do_trabalhador())


# --- G2/G3/G4: admissão e encerramento ------------------------------------------------------------

def test_g2_encerramento_recusa_novas_admissoes(gerenciador):
    chamadas = []
    assert gerenciador.encerrar(0, lambda: chamadas.append(1)) == ()
    assert chamadas == [1]
    assert gerenciador.encerrando
    with pytest.raises(Encerrando):
        with gerenciador.admitir():
            pytest.fail("não podia admitir durante o encerramento")
    assert chamadas == [1]   # o callback roda uma vez só


def test_g3_inicio_em_andamento_e_esperado_e_lanca_mesmo_encerrando(meta, cru, travas, gerenciador):
    upload_id = pre_validado(meta)
    dentro, continuar, resultado, erros = threading.Event(), threading.Event(), {}, []

    def requisicao():
        try:
            with gerenciador.admitir():
                dentro.set()
                assert continuar.wait(30)
                gerenciador.lancar(iniciar(meta, travas, upload_id))
        except BaseException as erro:  # noqa: BLE001
            erros.append(erro)

    def encerrar():
        resultado["restantes"] = gerenciador.encerrar(30, lambda: resultado.setdefault("callback", time.monotonic()))
        resultado["fim"] = time.monotonic()

    pedido = threading.Thread(target=requisicao)
    pedido.start()
    assert dentro.wait(10)
    encerramento = threading.Thread(target=encerrar)
    encerramento.start()
    assert esperar_ate(lambda: gerenciador.encerrando)
    time.sleep(0.3)
    assert encerramento.is_alive(), "o encerramento não esperou o início em andamento"
    continuar.set()
    pedido.join(30)
    encerramento.join(60)
    assert not erros, erros
    assert resultado["restantes"] == ()
    assert "callback" in resultado
    execucao = cru.execute("SELECT estado FROM execucoes WHERE upload_id = ?", (upload_id,)).fetchone()
    assert execucao["estado"] == "concluida"   # o trabalhador rodou mesmo com o encerramento em curso
    assert travas_no_banco(cru) == 0


def test_g4_execucao_que_termina_no_limite_esvazia_e_chama_o_callback(meta, cru, travas, gerenciador, monkeypatch):
    bloqueio = Bloqueio(meta)
    monkeypatch.setattr(trabalhador, "executar_execucao", bloqueio)
    lancar(gerenciador, iniciar(meta, travas, pre_validado(meta)))
    assert bloqueio.comecou.wait(10)
    chamadas = []
    threading.Timer(0.3, bloqueio.soltar.set).start()
    assert gerenciador.encerrar(60, lambda: chamadas.append(threading.current_thread().name)) == ()
    assert len(chamadas) == 1
    assert gerenciador.ativas() == ()
    assert travas_no_banco(cru) == 0


# --- G5: limite estourado (condição 2) -------------------------------------------------------------

def test_g5_limite_estourado_nao_toca_na_trava_e_a_renovacao_continua(meta, cru, travas, gerenciador, monkeypatch):
    bloqueio = Bloqueio(meta)
    monkeypatch.setattr(trabalhador, "executar_execucao", bloqueio)
    iniciada = iniciar(meta, travas, pre_validado(meta), config_trava=CURTA)
    trava = iniciada.trava
    chamadas = []
    for nome in ("liberar", "abandonar"):
        original = getattr(trava, nome)
        monkeypatch.setattr(trava, nome, lambda *a, _n=nome, _o=original, **k: (chamadas.append(_n), _o(*a, **k))[1])
    lancar(gerenciador, iniciada)
    assert bloqueio.comecou.wait(10)

    callback = []
    inicio = time.monotonic()
    restantes = gerenciador.encerrar(0.3, lambda: callback.append(1))
    duracao = time.monotonic() - inicio
    assert restantes == (iniciada.execucao_id,)
    assert duracao < 5
    assert callback == []                      # sem esvaziar, o estado não é limpo
    assert chamadas == []                      # nem liberar nem abandonar

    def expira():
        return cru.execute("SELECT token, expira_em FROM trava").fetchone()

    linha = expira()
    assert linha["token"] == trava.token
    assert trava._thread.is_alive()
    # a renovação continua: o prazo avança duas vezes (CURTA: renova a cada 0,5 s, prazo 2 s)
    primeiro = linha["expira_em"]
    assert esperar_ate(lambda: expira()["expira_em"] > primeiro)
    segundo = expira()["expira_em"]
    assert esperar_ate(lambda: expira()["expira_em"] > segundo)
    assert expira()["token"] == trava.token
    assert linha_execucao(cru, iniciada.execucao_id)["estado"] == "processando"
    assert chamadas == []

    bloqueio.soltar.set()
    esperar_sem_ativas(gerenciador)
    assert callback == [1]                     # chamado no fim do último trabalhador
    assert linha_execucao(cru, iniciada.execucao_id)["estado"] == "concluida"
    assert travas_no_banco(cru) == 0


# --- G6: exceção que escapa do orquestrador ---------------------------------------------------------

def test_g6_excecao_que_escapa_abandona_a_posse_e_a_recuperacao_marca(meta, cru, travas, gerenciador, monkeypatch,
                                                                       caplog):
    def com_defeito(iniciada, settings):
        raise RuntimeError("defeito no orquestrador")

    monkeypatch.setattr(trabalhador, "executar_execucao", com_defeito)
    iniciada = iniciar(meta, travas, pre_validado(meta))
    with caplog.at_level(logging.CRITICAL, logger="api.trabalhador_execucao"):
        lancar(gerenciador, iniciada)
        esperar_sem_ativas(gerenciador)
    assert any(r.levelno == logging.CRITICAL and iniciada.execucao_id in r.getMessage() for r in caplog.records)
    assert iniciada.trava.abandonada
    assert travas_no_banco(cru) == 0           # abandono com invalidação: a órfã é tratada já
    assert linha_execucao(cru, iniciada.execucao_id)["estado"] == "processando"
    recuperar_por_aquisicao(meta)
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["tipo_erro"]) == ("falhou", "tecnico")


def test_g6b_rede_final_nao_abandona_trava_ja_liberada(meta, cru, travas, gerenciador, monkeypatch):
    def libera_e_quebra(iniciada, settings):
        iniciada.trava.liberar()
        raise RuntimeError("depois de liberar")

    monkeypatch.setattr(trabalhador, "executar_execucao", libera_e_quebra)
    iniciada = iniciar(meta, travas, pre_validado(meta))
    abandonos = []
    monkeypatch.setattr(iniciada.trava, "abandonar", lambda **k: abandonos.append(k))
    lancar(gerenciador, iniciada)
    esperar_sem_ativas(gerenciador)
    assert abandonos == []


# --- G7: registro do desfecho -----------------------------------------------------------------------

@pytest.mark.parametrize(("alteracao", "nivel"), [
    ({"situacao_posse": "critica"}, logging.CRITICAL),
    ({"area_pendente": True}, logging.ERROR),
    ({"pendente": True}, logging.ERROR),
    ({}, logging.INFO),
])
def test_g7_desfecho_e_registrado_no_nivel_certo(meta, cru, travas, gerenciador, monkeypatch, caplog, alteracao,
                                                  nivel):
    from dataclasses import replace

    def real_alterado(iniciada, settings):
        return replace(executar_execucao(iniciada, settings), **alteracao)

    monkeypatch.setattr(trabalhador, "executar_execucao", real_alterado)
    iniciada = iniciar(meta, travas, pre_validado(meta))
    with caplog.at_level(logging.INFO, logger="api.trabalhador_execucao"):
        lancar(gerenciador, iniciada)
        esperar_sem_ativas(gerenciador)
    registros = [r for r in caplog.records if "desfecho" in r.getMessage() and iniciada.execucao_id in r.getMessage()]
    assert [r.levelno for r in registros] == [nivel]


# --- thread que não sobe (cuidado 1) -------------------------------------------------------------------

class _ThreadQueNaoSobe(threading.Thread):
    def start(self):
        raise RuntimeError("can't start new thread")


def _sem_threads(monkeypatch):
    falso = type("ThreadingFalso", (), {"Thread": _ThreadQueNaoSobe})
    monkeypatch.setattr(trabalhador, "threading", falso)


def test_thread_que_nao_sobe_registra_falhou_e_libera_a_trava(meta, cru, travas, gerenciador, monkeypatch):
    iniciada = iniciar(meta, travas, pre_validado(meta))
    _sem_threads(monkeypatch)
    with pytest.raises(TrabalhadorNaoIniciado) as capturado:
        lancar(gerenciador, iniciada)
    desfecho = capturado.value.desfecho
    assert (desfecho.estado, desfecho.motivo, desfecho.categoria, desfecho.pendente) == (
        "falhou", "falha_tecnica", "interno", False)
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["tipo_erro"], linha["banco_restaurado"]) == ("falhou", "tecnico", None)
    assert linha["mensagem_erro"].startswith("[interno] falha técnica na etapa limpeza: o trabalhador não pôde")
    assert travas_no_banco(cru) == 0
    assert iniciada.trava.liberada
    assert gerenciador.ativas() == ()


def test_thread_que_nao_sobe_e_registro_que_falha_fica_para_a_recuperacao(meta, cru, travas, gerenciador,
                                                                          monkeypatch):
    from api import execucao as modulo

    iniciada = iniciar(meta, travas, pre_validado(meta))
    _sem_threads(monkeypatch)

    def falhar_registro(*_, **__):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(modulo, "falhar_execucao", falhar_registro)
    with pytest.raises(TrabalhadorNaoIniciado) as capturado:
        lancar(gerenciador, iniciada)
    desfecho = capturado.value.desfecho
    assert desfecho.motivo == "falha_nao_registrada"
    assert desfecho.pendente is True
    assert desfecho.situacao_posse == "orfa_comprovada"
    assert linha_execucao(cru, iniciada.execucao_id)["estado"] == "processando"   # nada fingido
    assert iniciada.trava.abandonada
    monkeypatch.undo()
    recuperar_por_aquisicao(meta)
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["tipo_erro"]) == ("falhou", "tecnico")
    assert travas_no_banco(cru) == 0


def test_callback_com_erro_nao_derruba_o_trabalhador(meta, cru, travas, gerenciador, monkeypatch, caplog):
    bloqueio = Bloqueio(meta)
    monkeypatch.setattr(trabalhador, "executar_execucao", bloqueio)
    lancar(gerenciador, iniciar(meta, travas, pre_validado(meta)))
    assert bloqueio.comecou.wait(10)
    assert gerenciador.encerrar(0.05, lambda: 1 / 0) != ()
    bloqueio.soltar.set()
    esperar_sem_ativas(gerenciador)
    assert travas_no_banco(cru) == 0


# --- G8: o processo Python espera o trabalhador (subprocesso, sem uvicorn) ----------------------------

ROTEIRO_G8 = textwrap.dedent('''
    import functools, io, sys, threading, time, uuid
    from pathlib import Path
    from fastapi.testclient import TestClient

    from api import trabalhador_execucao
    from api.config import Settings
    from api.execucao import executar_execucao, iniciar_execucao
    from api.main import create_app
    from api.banco_operacional import RestauradorOperacional
    from api.meta.trava import ConfigTrava
    from api.routers import execucoes as rotas
    from api.upload import ArquivoRecebido, gravar_upload
    from api.pre_validacao_upload import pre_validar_upload
    from api.meta.esquema import inicializar_banco_meta
    from api.coordenacao_operacional import preparar_coordenacao

    base, sinal = Path(sys.argv[1]), Path(sys.argv[2])
    base.mkdir(parents=True, exist_ok=True)
    settings = Settings.para_diretorio(base)
    inicializar_banco_meta(settings)
    preparar_coordenacao(settings)
    conteudos = {
        "vendas": "id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda\\n"
                  "1,10,100,2,5.50,2024-01-01\\n2,11,101,1,3.00,2024-01-02\\n",
        "clientes": "id_cliente,nome,cidade,estado\\n10,ana silva,recife,pe\\n11,bruno,natal,rn\\n",
        "produtos": "id_produto,nome_produto,categoria,preco_referencia\\n100,Caneta,Papelaria,2.0\\n"
                    "101,Caderno,Papelaria,15.0\\n",
    }
    arquivos = [ArquivoRecebido(t, f"{t}.csv", io.BytesIO(c.encode("utf-8"))) for t, c in conteudos.items()]
    upload_id = gravar_upload(settings, arquivos).upload.id
    pre_validar_upload(settings, upload_id, instancia=str(uuid.uuid4()))

    curta = ConfigTrava(prazo_s=3, renovacao_s=0.5, timeout_aquisicao_s=0.3)
    rotas.iniciar_execucao = functools.partial(iniciar_execucao, config_trava=curta)

    def bloqueado(iniciada, s):
        while not sinal.exists():
            time.sleep(0.05)
        return executar_execucao(iniciada, s)

    trabalhador_execucao.executar_execucao = bloqueado
    app = create_app(settings, restaurador=RestauradorOperacional(settings), limite_encerramento_s=0.5)
    with TestClient(app) as cliente:
        resposta = cliente.post(f"/api/uploads/{upload_id}/execucao")
        print("POST", resposta.status_code, resposta.json()["id"], flush=True)
    print("LIFESPAN_ENCERRADO", "META_MANTIDO" if app.state.meta is not None else "META_LIMPO", flush=True)
''')


def _ler(caminho):
    try:
        return Path(caminho).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""


def test_g8_processo_nao_sai_antes_do_trabalhador_e_a_trava_segue_renovada(tmp_path):
    base, sinal = tmp_path / "dados", tmp_path / "soltar"
    roteiro = tmp_path / "roteiro_g8.py"
    roteiro.write_text(ROTEIRO_G8, encoding="utf-8")
    saida, erros = tmp_path / "saida.txt", tmp_path / "erros.txt"
    ambiente = {**os.environ, "PYTHONPATH": str(RAIZ), "PYTHONUTF8": "1"}
    ambiente.pop("SALESFLOW_DATA_DIR", None)
    with open(saida, "w", encoding="utf-8") as out, open(erros, "w", encoding="utf-8") as err:
        processo = subprocess.Popen([sys.executable, "-X", "utf8", str(roteiro), str(base), str(sinal)],
                                    cwd=RAIZ, env=ambiente, stdout=out, stderr=err)
    try:
        assert esperar_ate(lambda: "LIFESPAN_ENCERRADO" in _ler(saida) or processo.poll() is not None, 120), \
            _ler(erros)
        texto = _ler(saida)
        assert "LIFESPAN_ENCERRADO META_MANTIDO" in texto, texto + _ler(erros)
        assert "POST 202" in texto
        execucao_id = texto.split("POST 202 ", 1)[1].split()[0]
        banco = base / "app_meta.db"

        def trava():
            with closing(sqlite3.connect(f"{banco.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
                return conn.execute("SELECT referencia, expira_em FROM trava").fetchone()

        primeira = trava()
        assert primeira is not None and primeira[0] == execucao_id
        # o lifespan acabou, mas o processo segue vivo e a renovação continua
        assert esperar_ate(lambda: trava() is not None and trava()[1] > primeira[1])
        segunda = trava()
        assert esperar_ate(lambda: trava() is not None and trava()[1] > segunda[1])
        assert processo.poll() is None, "o processo saiu com o trabalhador ainda rodando"

        sinal.write_text("ok", encoding="utf-8")
        processo.wait(120)
        assert processo.returncode == 0, _ler(erros)
        with closing(sqlite3.connect(f"{banco.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            assert conn.execute("SELECT estado FROM execucoes WHERE id = ?", (execucao_id,)).fetchone() == (
                "concluida",)
            assert conn.execute("SELECT count(*) FROM trava").fetchone() == (0,)
    finally:
        if processo.poll() is None:
            processo.kill()
            processo.wait(30)
