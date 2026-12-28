"""Leitura coordenada do operacional (P4.6.3): `api.disponibilidade.leitura_coordenada`.

Três níveis: a função com uma requisição mínima; uma rota real (TestClient, aplicação real
com lifespan); e o Uvicorn real com a fábrica de teste. Tudo em diretório temporário: nada
toca o data/ real.
"""
import os
import sqlite3
import sys
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Depends, HTTPException, Request
from fastapi.testclient import TestClient

import auxiliares_operacional as aux
from api import disponibilidade
from api.coordenacao_operacional import (
    CoordenacaoIndisponivel,
    caminho_coordenacao,
    escrita_exclusiva,
    leitura_compartilhada,
    preparar_coordenacao,
)
from api.main import create_app
from api.meta.esquema import inicializar_banco_meta
from api.meta.execucoes import SituacaoOperacional
from test_coordenacao_operacional import (criar_wal, iniciar_segurador, processos,  # noqa: F401 (fixture)
                                          retrato, soltar_e_juntar, tentar_em_processo)
from test_uvicorn_meta import ambiente, data_real_intocado, servidores  # noqa: F401 (fixtures)

ROTA = "/api/teste/operacional"
MARGEM_S = 0.5
# ~4-5 s sem interrupção (medido): com o prazo de leitura em 0,3 s, só termina se o prazo não
# valer, e aí o teste FALHA em segundos em vez de travar a suíte
CONSULTA_LENTA = ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 20000000) "
                  "SELECT count(*) FROM c")


# --- infraestrutura ---------------------------------------------------------------------------

@pytest.fixture
def pronto(settings_tmp):
    """app_meta e coordenação prontos (como depois da subida) e o operacional com 50 linhas."""
    inicializar_banco_meta(settings_tmp)
    preparar_coordenacao(settings_tmp)
    aux.gravar_operacional(settings_tmp.banco_operacional, "A", n=50)
    return settings_tmp


def requisicao(settings, meta="subiu"):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(meta=meta, settings=settings)))


def recusa(settings, *, meta="subiu"):
    """Executa a leitura esperando a recusa; devolve (HTTPException, segundos gastos)."""
    inicio = time.monotonic()
    with pytest.raises(HTTPException) as erro:
        with disponibilidade.leitura_coordenada(requisicao(settings, meta)):
            pytest.fail("a leitura não podia começar")
    return erro.value, time.monotonic() - inicio


def codigo(erro):
    return erro.detail["codigo"]


def nomes(settings):
    return sorted(os.listdir(settings.data_dir))


def montar(settings):
    """Aplicação real (lifespan) com uma rota de teste: pré-checagem + leitura coordenada."""
    app = create_app(settings)

    def ler(request: Request):
        with disponibilidade.leitura_coordenada(request) as conn:
            return {"linhas": conn.execute("SELECT count(*) FROM t").fetchone()[0]}

    app.add_api_route(ROTA, ler, methods=["GET"],
                      dependencies=[Depends(disponibilidade.exigir_operacional_disponivel)])
    return app


# --- leitura disponível ----------------------------------------------------------------------

def test_entrega_conexao_somente_leitura_numa_transacao_unica(pronto):
    with disponibilidade.leitura_coordenada(requisicao(pronto)) as conn:
        assert conn.in_transaction
        assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == 50
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("CREATE TABLE intrusa (x)")
    with pytest.raises(sqlite3.ProgrammingError):        # fechada ao sair
        conn.execute("SELECT 1")


def test_segura_o_lock_de_leitura_do_comeco_ao_fim(pronto, processos):
    with disponibilidade.leitura_coordenada(requisicao(pronto)):
        assert tentar_em_processo(processos, pronto, "escrita", 0.5)[0] == "indisponivel"
        assert tentar_em_processo(processos, pronto, "leitura", 0.5)[0] == "obteve"   # leituras convivem
    assert tentar_em_processo(processos, pronto, "escrita", 0.5)[0] == "obteve"


def test_transacao_unica_impede_qualquer_escrita_no_operacional_durante_a_leitura(pronto):
    """O SHARED do operacional fica preso a leitura inteira: todas as consultas veem o mesmo
    conteúdo, nem um escritor sem coordenação consegue confirmar."""
    externo = sqlite3.connect(pronto.banco_operacional, timeout=0.3, autocommit=True)
    try:
        with disponibilidade.leitura_coordenada(requisicao(pronto)) as conn:
            primeira = conn.execute("SELECT count(*) FROM t").fetchone()[0]
            externo.execute("BEGIN IMMEDIATE")
            externo.execute("DELETE FROM t")
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                externo.execute("COMMIT")
            assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == primeira == 50
        externo.execute("COMMIT")                        # depois da leitura, confirma
        assert externo.execute("SELECT count(*) FROM t").fetchone()[0] == 0
    finally:
        externo.close()


def test_fecha_a_conexao_antes_de_soltar_o_lock(pronto, monkeypatch):
    entregue, ao_soltar = {}, {}
    original = disponibilidade.leitura_compartilhada

    @contextmanager
    def espiao(settings, *, prazo_s):
        with original(settings, prazo_s=prazo_s):
            yield
            try:
                entregue["conn"].execute("SELECT 1")
                ao_soltar["fechada"] = False
            except sqlite3.ProgrammingError:
                ao_soltar["fechada"] = True
    monkeypatch.setattr(disponibilidade, "leitura_compartilhada", espiao)

    with disponibilidade.leitura_coordenada(requisicao(pronto)) as conn:
        entregue["conn"] = conn
    assert ao_soltar == {"fechada": True}


@pytest.mark.parametrize("com_erro", [ValueError, HTTPException], ids=["erro_qualquer", "http"])
def test_excecao_do_bloco_propaga_e_solta_tudo(pronto, processos, com_erro):
    with pytest.raises(com_erro):
        with disponibilidade.leitura_coordenada(requisicao(pronto)):
            raise com_erro(418) if com_erro is HTTPException else com_erro("falha da rota")
    assert tentar_em_processo(processos, pronto, "escrita", 0.5)[0] == "obteve"
    if sys.platform == "win32":                          # nenhum handle no operacional
        movido = Path(str(pronto.banco_operacional) + ".movido")
        os.rename(pronto.banco_operacional, movido)
        os.rename(movido, pronto.banco_operacional)


def test_leitura_alem_do_prazo_e_interrompida_e_solta_tudo(pronto, processos, monkeypatch):
    monkeypatch.setattr(disponibilidade, "PRAZO_LEITURA_S", 0.3)
    inicio = time.monotonic()
    with pytest.raises(HTTPException) as erro:
        with disponibilidade.leitura_coordenada(requisicao(pronto)) as conn:
            conn.execute(CONSULTA_LENTA).fetchone()
    assert time.monotonic() - inicio < 0.3 + MARGEM_S
    assert codigo(erro.value) == "servico_indisponivel"
    assert erro.value.headers == {"Retry-After": "5"}
    assert tentar_em_processo(processos, pronto, "escrita", 0.5)[0] == "obteve"


# --- recusas -----------------------------------------------------------------------------------

def test_sem_operacional_responde_operacional_ausente_e_nao_cria_nada(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    preparar_coordenacao(settings_tmp)
    antes = nomes(settings_tmp)

    erro, _ = recusa(settings_tmp)

    assert erro.status_code == 503 and codigo(erro) == "operacional_ausente"
    assert not erro.headers                              # sem Retry-After (decisão da P4.6.3)
    assert nomes(settings_tmp) == antes                  # nem salesflow.db, nem auxiliares


def test_auxiliar_sem_operacional_falha_fechado_sem_tocar_em_nada(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    preparar_coordenacao(settings_tmp)
    journal = Path(str(settings_tmp.banco_operacional) + "-journal")
    journal.write_bytes(b"journal orfao")
    antes = nomes(settings_tmp)

    erro, _ = recusa(settings_tmp)

    assert codigo(erro) == "servico_indisponivel"
    assert nomes(settings_tmp) == antes and journal.read_bytes() == b"journal orfao"


def test_operacional_que_nao_e_sqlite_falha_fechado(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    preparar_coordenacao(settings_tmp)
    Path(settings_tmp.banco_operacional).write_bytes(b"nao e banco" * 50)
    antes = retrato(settings_tmp.banco_operacional)

    erro, _ = recusa(settings_tmp)

    assert codigo(erro) == "servico_indisponivel"
    assert retrato(settings_tmp.banco_operacional) == antes


@pytest.mark.parametrize("estado", ["ausente", "wal"])
def test_coordenacao_ausente_ou_invalida_falha_fechado_sem_criar(pronto, estado):
    caminho = caminho_coordenacao(pronto)
    os.remove(caminho)
    if estado == "wal":
        criar_wal(caminho)
    antes = nomes(pronto)

    erro, _ = recusa(pronto)

    assert codigo(erro) == "servico_indisponivel"
    assert nomes(pronto) == antes


def test_antes_da_subida_responde_servico_indisponivel(pronto):
    erro, _ = recusa(pronto, meta=None)
    assert codigo(erro) == "servico_indisponivel"


def test_escrita_com_o_lock_responde_promocao_em_andamento_dentro_do_prazo(pronto, processos):
    segurador = iniciar_segurador(processos, pronto, "escrita")
    erro, gasto = recusa(pronto)
    soltar_e_juntar(*segurador)

    assert codigo(erro) == "promocao_em_andamento"
    assert erro.headers == {"Retry-After": "5"}
    assert disponibilidade.PRAZO_LOCK_LEITURA_S <= gasto < disponibilidade.PRAZO_LOCK_LEITURA_S + MARGEM_S


@pytest.mark.parametrize("situacao, esperado", [
    (SituacaoOperacional("recuperacao_pendente", "x"), "recuperacao_pendente"),
    (SituacaoOperacional("promocao_em_andamento", "x", "2099-01-01T00:00:00.000Z"), "promocao_em_andamento"),
    (SituacaoOperacional("disponivel"), "promocao_em_andamento"),
    (RuntimeError("app_meta ilegível"), "promocao_em_andamento"),
], ids=["pendente", "em_andamento", "disponivel", "erro"])
def test_escrita_com_o_lock_escolhe_o_codigo_pela_situacao(pronto, processos, monkeypatch, situacao, esperado):
    def situacao_fixa(settings, *, timeout=None):
        if isinstance(situacao, Exception):
            raise situacao
        return situacao
    segurador = iniciar_segurador(processos, pronto, "escrita")
    monkeypatch.setattr(disponibilidade, "situacao_do_operacional", situacao_fixa)
    erro, _ = recusa(pronto)
    soltar_e_juntar(*segurador)
    assert codigo(erro) == esperado


@pytest.mark.parametrize("situacao, esperado", [
    ("recuperacao_pendente", "recuperacao_pendente"),
    ("promocao_em_andamento", "promocao_em_andamento"),
    ("inventada", "servico_indisponivel"),
])
def test_revalidacao_sob_o_lock_recusa_sem_abrir_o_operacional(pronto, monkeypatch, situacao, esperado):
    """A situação mudou entre a porta e o lock: a revalidação recusa e o operacional nem é aberto."""
    monkeypatch.setattr(disponibilidade, "situacao_do_operacional",
                        lambda settings, *, timeout=None: SituacaoOperacional(situacao, "x", "2099-01-01T00:00:00.000Z"))
    aberturas = []
    original = disponibilidade._abrir_operacional
    monkeypatch.setattr(disponibilidade, "_abrir_operacional", lambda s: aberturas.append(s) or original(s))

    erro, _ = recusa(pronto)

    assert codigo(erro) == esperado and aberturas == []


def test_corrida_real_promocao_anunciada_entre_a_porta_e_o_lock(pronto, monkeypatch):
    """A corrida da P4.6 de verdade: a porta disse "disponível"; antes do lock, uma execução
    real entra em `promocao` (commit no app_meta). A revalidação sob o lock recusa."""
    upload_id = aux.upload_pre_validado(pronto)
    disponibilidade.exigir_operacional_disponivel(requisicao(pronto))       # a porta deixa passar
    travas = []
    original = disponibilidade.leitura_compartilhada

    @contextmanager
    def promocao_comeca_antes(settings, *, prazo_s):
        trava, _ = aux.execucao_em_promocao(settings, upload_id)
        travas.append(trava)
        with original(settings, prazo_s=prazo_s):
            yield
    monkeypatch.setattr(disponibilidade, "leitura_compartilhada", promocao_comeca_antes)
    try:
        erro, _ = recusa(pronto)
    finally:
        for trava in travas:
            trava.abandonar()
    assert codigo(erro) == "promocao_em_andamento"


# --- rota real (TestClient) ------------------------------------------------------------------------

def test_rota_real_le_e_a_subida_cria_a_coordenacao(settings_tmp):
    with TestClient(montar(settings_tmp)) as cliente:
        assert caminho_coordenacao(settings_tmp).exists()
        resposta = cliente.get(ROTA)
        assert resposta.status_code == 503 and resposta.json()["detail"]["codigo"] == "operacional_ausente"
        assert "retry-after" not in resposta.headers
        assert not Path(settings_tmp.banco_operacional).exists()

        aux.gravar_operacional(settings_tmp.banco_operacional, "A", n=7)
        resposta = cliente.get(ROTA)
        assert resposta.status_code == 200 and resposta.json() == {"linhas": 7}

        with escrita_exclusiva(settings_tmp, prazo_s=1):
            resposta = cliente.get(ROTA)
        assert resposta.status_code == 503
        assert resposta.json()["detail"]["codigo"] == "promocao_em_andamento"
        assert resposta.headers["retry-after"] == "5"


def test_subida_com_coordenacao_invalida_nao_sobe_e_nao_altera_nada(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    criar_wal(caminho_coordenacao(settings_tmp))
    antes = retrato(caminho_coordenacao(settings_tmp))
    app = montar(settings_tmp)

    with pytest.raises(CoordenacaoIndisponivel):
        with TestClient(app):
            pytest.fail("não podia subir")

    assert app.state.meta is None
    assert retrato(caminho_coordenacao(settings_tmp)) == antes


def test_leituras_simultaneas_pela_rota_convivem(pronto, monkeypatch):
    """Várias requisições ao mesmo tempo, cada uma com o lock de leitura (threadpool)."""
    dentro, liberar, maximo = [], threading.Event(), {"n": 0}
    original = disponibilidade.leitura_compartilhada

    @contextmanager
    def contando(settings, *, prazo_s):
        with original(settings, prazo_s=prazo_s):
            dentro.append(1)
            maximo["n"] = max(maximo["n"], len(dentro))
            liberar.wait(5)
            yield
            dentro.pop()
    monkeypatch.setattr(disponibilidade, "leitura_compartilhada", contando)

    with TestClient(montar(pronto)) as cliente:
        respostas = []
        threads = [threading.Thread(target=lambda: respostas.append(cliente.get(ROTA))) for _ in range(4)]
        for t in threads:
            t.start()
        prazo = time.monotonic() + 5
        while maximo["n"] < 4 and time.monotonic() < prazo:
            time.sleep(0.02)
        liberar.set()
        for t in threads:
            t.join(10)
    assert maximo["n"] == 4
    assert [r.status_code for r in respostas] == [200] * 4


# --- Uvicorn real ----------------------------------------------------------------------------------

def test_uvicorn_real_ausente_disponivel_e_escrita_com_o_lock(servidores, ambiente, data_real_intocado):
    from test_uvicorn_disponibilidade import bloqueado, ler, subir_real
    from test_uvicorn_upload import encerrar_limpo

    settings = ambiente["settings"]
    servidor = subir_real(servidores, ambiente, "leitura_coordenada")
    assert caminho_coordenacao(settings).exists()            # criado pela subida do servidor

    headers = bloqueado(servidor, ambiente, "operacional_ausente")
    assert "retry-after" not in headers
    assert not Path(settings.banco_operacional).exists()

    aux.gravar_operacional(settings.banco_operacional, "A", n=9)
    status, _, corpo = ler(servidor)
    assert (status, corpo) == (200, {"linhas": 9})

    with escrita_exclusiva(settings, prazo_s=1):              # outro processo segura a escrita
        inicio = time.monotonic()
        headers = bloqueado(servidor, ambiente, "promocao_em_andamento")
        gasto = time.monotonic() - inicio
    assert headers["retry-after"] == "5"
    assert gasto < disponibilidade.PRAZO_LOCK_LEITURA_S + 2.0

    status, _, corpo = ler(servidor)                          # solto o lock, volta a ler
    assert (status, corpo) == (200, {"linhas": 9})
    encerrar_limpo(servidor)

