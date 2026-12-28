"""Bloqueio R4 com Uvicorn real e o restaurador REAL (P4.5.5).

Cada servidor é um subprocesso (`aplicacao_uvicorn_teste:criar` ou `api.main:app`) com
SALESFLOW_DATA_DIR no tmp_path. A pendência é criada de verdade pelo processo do teste: uma
promoção real cuja restauração não conclui porque um leitor segura o operacional. Nada
toca o data/ real (fixture `data_real_intocado` e sentinela da sessão).
"""
import json
import os
import sqlite3
import subprocess
import sys
import time

import pytest

import auxiliares_operacional as aux
from api.config import ENV_DATA_DIR
from api.meta.esquema import inicializar_banco_meta
from api.meta.execucoes import RestauracaoFalhou, buscar_execucao
from auxiliares_operacional import conteudo, gravar_operacional
from test_promocao_operacional import Cenario
from test_uvicorn_meta import (RAIZ_PROJETO, Servidor, ambiente, data_real_intocado,  # noqa: F401 (fixtures)
                               esperar_fim, porta_livre, servidores)
from test_uvicorn_pre_validacao import PEQUENO, detalhe, enviar, pre_validar, sem_vazamento
from test_uvicorn_upload import ESPERA, LIMITE_REQUISICOES, _esperar_subida, encerrar_limpo, requisitar

ROTA = "/api/teste/operacional"
PRAZO_S = 1.0   # prazo do restaurador nos servidores de teste: a falha aparece em ~1 s


# --- infraestrutura ----------------------------------------------------------------------------

def lancar(servidores, ambiente, nome, *, app="fabrica"):
    """Inicia o Uvicorn sem esperar a subida. Fábrica: restaurador real (prazo curto) e rota
    de teste protegida; `app="padrao"`: o `api.main:app` de produção."""
    porta = porta_livre()
    variaveis = {k: v for k, v in os.environ.items()
                 if k != ENV_DATA_DIR and not k.startswith("SALESFLOW_TESTE_")}
    variaveis.update({ENV_DATA_DIR: str(ambiente["dados"]), "PYTHONUTF8": "1"})
    if app == "fabrica":
        variaveis.update({"SALESFLOW_TESTE_RESTAURACAO": "real", "SALESFLOW_TESTE_PRAZO_S": str(PRAZO_S),
                          "SALESFLOW_TESTE_ROTA_OPERACIONAL": "1"})
    alvo = (["api.main:app"] if app == "padrao"
            else ["aplicacao_uvicorn_teste:criar", "--factory", "--app-dir", "tests"])
    log = ambiente["logs"] / f"uvicorn_{nome}_{len(servidores)}.log"
    arquivo_log = open(log, "w", encoding="utf-8")
    processo = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", *alvo, "--host", "127.0.0.1", "--port", str(porta),
         "--limit-max-requests", str(LIMITE_REQUISICOES)],
        cwd=RAIZ_PROJETO, env=variaveis, stdout=arquivo_log, stderr=subprocess.STDOUT,
    )
    servidor = Servidor(nome, processo, porta, log, arquivo_log)
    servidores.append(servidor)
    return servidor


def subir_real(servidores, ambiente, nome, *, app="fabrica"):
    for _ in range(3):   # porta tomada entre a reserva e o bind: tenta outra
        servidor = lancar(servidores, ambiente, nome, app=app)
        if _esperar_subida(servidor):
            return servidor
    pytest.fail(f"{nome}: não foi possível subir em 3 portas:\n{servidor.saida()}")


@pytest.fixture
def leitor():
    abertas = []

    def _abrir(caminho):
        conn = sqlite3.connect(caminho)
        conn.execute("BEGIN")
        conn.execute("SELECT count(*) FROM t").fetchone()
        abertas.append(conn)
        return conn

    yield _abrir
    for conn in abertas:
        conn.close()


@pytest.fixture
def cenario(ambiente, tmp_path):
    """Operacional 'A', staging 'S' e upload pré-validado; a execução é criada pelo teste."""
    from api.coordenacao_operacional import preparar_coordenacao

    settings = ambiente["settings"]
    inicializar_banco_meta(settings)
    preparar_coordenacao(settings)   # P4.6.4: restaurar exige a coordenação; como a subida, depois do app_meta
    criado = Cenario(settings, tmp_path, preparar_execucao=False)
    criado.trava = None
    yield criado
    if criado.trava is not None:
        criado.trava.abandonar()


def criar_pendencia(cenario, leitor):
    """Promoção real que falha e não consegue restaurar (R4). Devolve o leitor, aberto."""
    cenario.trava, cenario.stat = aux.execucao_em_promocao(cenario.settings, cenario.upload_id)
    conn = leitor(cenario.operacional)
    with pytest.raises(RestauracaoFalhou):
        cenario.promover(prazo_s=0.5)
    return conn


def ler(servidor):
    status, headers, corpo = requisitar(servidor, "GET", ROTA)
    return status, headers, json.loads(corpo)


def bloqueado(servidor, ambiente, codigo="recuperacao_pendente"):
    status, headers, corpo = requisitar(servidor, "GET", ROTA)
    assert status == 503, corpo
    assert detalhe(corpo)["codigo"] == codigo
    sem_vazamento(corpo, ambiente)
    return headers


def resolvida(cenario):
    final = buscar_execucao(cenario.settings, cenario.trava.referencia)
    return final.estado, final.etapa, final.banco_restaurado


# --- runtime ------------------------------------------------------------------------------------

def test_pendencia_em_runtime_bloqueia_e_a_proxima_aquisicao_libera(servidores, ambiente, cenario, leitor,
                                                                    data_real_intocado):
    servidor = subir_real(servidores, ambiente, "runtime")
    assert ler(servidor)[0::2] == (200, {"linhas": aux.LINHAS})
    upload_id = enviar(servidor, PEQUENO)

    conn = criar_pendencia(cenario, leitor)
    headers = bloqueado(servidor, ambiente)
    assert "retry-after" not in headers

    # livres (decisão 3): ping, POST de upload e GET de metadados
    assert requisitar(servidor, "GET", "/api/ping")[0] == 200
    assert requisitar(servidor, "GET", f"/api/uploads/{upload_id}")[0] == 200
    outro = enviar(servidor, PEQUENO)

    # operação: a aquisição tenta recuperar, o leitor impede, 503 em ~PRAZO_S
    inicio = time.monotonic()
    status, _, corpo = pre_validar(servidor, upload_id)
    assert (status, detalhe(corpo)["codigo"]) == (503, "recuperacao_pendente")
    assert time.monotonic() - inicio < PRAZO_S + 5
    bloqueado(servidor, ambiente)
    assert resolvida(cenario) == ("processando", "promocao", None)

    # sem reiniciar: liberado o operacional, a próxima aquisição restaura e tudo volta
    conn.close()
    status, _, corpo = pre_validar(servidor, outro)
    assert status == 200, corpo
    assert ler(servidor)[0::2] == (200, {"linhas": aux.LINHAS})
    assert conteudo(cenario.operacional) == cenario.conteudo_a
    assert resolvida(cenario) == ("falhou", "promocao", 1)
    encerrar_limpo(servidor)


def test_duas_instancias_veem_a_mesma_pendencia(servidores, ambiente, cenario, leitor, data_real_intocado):
    """A situação vem do app_meta: a recuperação feita por uma instância libera a outra."""
    a = subir_real(servidores, ambiente, "a")
    b = subir_real(servidores, ambiente, "b")
    upload_id = enviar(a, PEQUENO)

    conn = criar_pendencia(cenario, leitor)
    for servidor in (a, b):
        bloqueado(servidor, ambiente)
    conn.close()

    status, _, corpo = pre_validar(b, upload_id)
    assert status == 200, corpo
    for servidor in (a, b):
        assert ler(servidor)[0::2] == (200, {"linhas": aux.LINHAS})
    assert resolvida(cenario) == ("falhou", "promocao", 1)
    for servidor in (a, b):
        encerrar_limpo(servidor)


def test_promocao_em_andamento_bloqueia_com_retry_after(servidores, ambiente, cenario, data_real_intocado):
    servidor = subir_real(servidores, ambiente, "andamento")
    cenario.trava, cenario.stat = aux.execucao_em_promocao(cenario.settings, cenario.upload_id)
    headers = bloqueado(servidor, ambiente, "promocao_em_andamento")
    assert headers["retry-after"] == "5"

    cenario.promover()
    assert ler(servidor)[0::2] == (200, {"linhas": aux.LINHAS + 91})   # o staging 'S'
    encerrar_limpo(servidor)


# --- subida ------------------------------------------------------------------------------------

def test_subida_com_pendencia_bloqueada_nao_sobe_e_a_padrao_restaura(servidores, ambiente, cenario, leitor,
                                                                    data_real_intocado):
    """Na subida a recuperação é obrigatória: com o operacional preso, o servidor não sobe;
    liberado, o `api.main:app` de PRODUÇÃO restaura com o restaurador real."""
    conn = criar_pendencia(cenario, leitor)

    falhou = lancar(servidores, ambiente, "subida_presa")
    codigo = esperar_fim(falhou, limite=ESPERA)
    saida = falhou.saida()
    assert codigo != 0, saida
    assert "recuperação pendente" in saida and "Application startup complete" not in saida
    assert resolvida(cenario) == ("processando", "promocao", None)

    conn.close()
    gravar_operacional(cenario.operacional, "LIXO", n=3)   # operacional inconsistente após a queda
    padrao = subir_real(servidores, ambiente, "padrao", app="padrao")
    assert conteudo(cenario.operacional) == cenario.conteudo_a
    assert resolvida(cenario) == ("falhou", "promocao", 1)
    assert "recuperada na subida" in padrao.saida()
    encerrar_limpo(padrao)
