"""Execução do ETL com Uvicorn real (P5.5): encerramento (E), ponta a ponta (A) e duas
instâncias (I).

Cada servidor é um `python -m uvicorn` de verdade (fábrica de teste, restaurador REAL), com
SALESFLOW_DATA_DIR no tmp_path. Uploads enviados e pré-validados por HTTP; o ETL roda no
processo do servidor sobre CSVs sintéticos. As pausas e o gatilho de sinal existem SÓ na
fábrica de teste (ver tests/aplicacao_uvicorn_teste.py).

Encerramento (H1 do plano): os cenários E2/E3 REGISTRAM o comportamento observado no log do
teste (`OBSERVADO ...`) e só afirmam os invariantes aprovados: a trava nunca é liberada nem
abandonada com o ETL rodando; o operacional não é tocado fora da promoção; a recuperação
trata a órfã. O que acontece com o processo depois do limite é exatamente o que a H1 investiga.
"""
import json
import signal
import threading
import time
import uuid
from pathlib import Path

import pytest

import auxiliares_uvicorn_execucao as aux
from auxiliares_uvicorn_execucao import ambiente  # noqa: F401 (fixture)
from test_uvicorn_meta import data_real_intocado, servidores  # noqa: F401 (fixtures)


def observar(rotulo, **dados):
    print(f"OBSERVADO {rotulo}: " + ", ".join(f"{k}={v!r}" for k, v in dados.items()), flush=True)


def renovacoes(ambiente, vezes=2):
    """A trava avança `vezes` vezes com o mesmo token (renovação viva). Devolve o token."""
    primeira = aux.trava(ambiente)
    assert primeira is not None
    anterior = primeira["expira_em"]
    for _ in range(vezes):
        assert aux.esperar(lambda: (t := aux.trava(ambiente)) is not None and t["expira_em"] > anterior, 20)
        atual = aux.trava(ambiente)
        assert atual["token"] == primeira["token"]
        anterior = atual["expira_em"]
    return primeira["token"]


def iniciar_e_pausar(servidor, ambiente, ponto, marca=0):
    upload_id = aux.enviar_pre_validado(servidor, ambiente, marca=marca)
    status, headers, corpo = aux.executar(servidor, ambiente, upload_id)
    assert status == 202, corpo
    aux.esperar_pausa(ambiente, ponto, servidor)
    return upload_id, corpo["id"]


def recuperar_numa_nova_subida(servidores, ambiente, nome, execucao_id):
    """Espera a trava expirar e sobe outro servidor: a recuperação da subida trata a órfã."""
    assert aux.esperar(lambda: aux.trava(ambiente) is None
                       or aux.trava(ambiente)["expira_em"] < _agora_utc(), 30)
    novo = aux.subir(servidores, ambiente, nome)
    assert aux.vivo(novo), novo.saida()
    return novo, aux.execucao(ambiente, execucao_id)


def _agora_utc():
    from api.meta.conexao import agora_utc

    return agora_utc()


# --- E1: encerramento SEM sinal (--limit-max-requests): a Q1-A ------------------------------------

def test_e1_limite_de_requisicoes_encerra_o_lifespan_e_o_processo_espera_o_etl(servidores, ambiente):
    # 1 ping + upload + pré-validação + POST = 4 requisições; a 5ª (ping) aciona o encerramento
    servidor = aux.subir(servidores, ambiente, "e1", pausa="carga", limite_encerramento=1, requisicoes=5)
    upload_id, execucao_id = iniciar_e_pausar(servidor, ambiente, "carga")
    aux.requisitar(servidor, "GET", "/api/ping")
    assert aux.esperar(lambda: "Application shutdown complete" in servidor.saida(), 30), servidor.saida()
    saida = servidor.saida()
    assert "encerramento: o limite de 1.0 s passou" in saida
    assert "Finished server process" in saida
    # o lifespan acabou, a porta fechou, mas o processo segue vivo com a trava renovada
    assert not aux.porta_aberta(servidor.porta)
    assert aux.vivo(servidor)
    token = renovacoes(ambiente)
    assert aux.trava(ambiente)["referencia"] == execucao_id
    assert aux.execucao(ambiente, execucao_id)["estado"] == "processando"
    aux.soltar(ambiente, "carga")
    codigo = servidor.processo.wait(timeout=aux.ESPERA)
    observar("E1", codigo_saida=codigo, token=token[:8])
    assert codigo == 0, servidor.saida()
    assert aux.execucao(ambiente, execucao_id)["estado"] == "concluida"
    assert aux.trava(ambiente) is None


# --- E2: CTRL_BREAK real (SIGBREAK) -----------------------------------------------------------------

def test_e2_ctrl_break_real_com_execucao_alem_do_limite(servidores, ambiente):
    servidor = aux.subir(servidores, ambiente, "e2", pausa="carga", limite_encerramento=2, grupo=True)
    upload_id, execucao_id = iniciar_e_pausar(servidor, ambiente, "carga")
    antes = aux.assinatura_operacional(ambiente)
    token = aux.trava(ambiente)["token"]
    try:
        import os

        os.kill(servidor.processo.pid, signal.CTRL_BREAK_EVENT)   # só o grupo do filho
    except OSError as erro:
        pytest.skip(f"CTRL_BREAK não pôde ser enviado (sem console?): {erro}")
    t0 = time.monotonic()
    assert aux.esperar(lambda: "Shutting down" in servidor.saida(), 30), servidor.saida()
    morreu_antes_de_soltar = aux.esperar(lambda: not aux.vivo(servidor), 15)
    saida = servidor.saida()
    observar("E2", processo_saiu_sem_soltar_a_pausa=morreu_antes_de_soltar,
             codigo_saida=servidor.processo.poll(), segundos=round(time.monotonic() - t0, 1),
             log_do_limite="encerramento: o limite de 2.0 s passou" in saida,
             shutdown_completo="Application shutdown complete" in saida,
             finished="Finished server process" in saida)
    # invariantes (qualquer que seja o comportamento do processo)
    linha = aux.trava(ambiente)
    if morreu_antes_de_soltar:
        # a trava NÃO foi liberada nem abandonada: continua com o mesmo token até expirar
        assert linha is not None and linha["token"] == token, linha
        assert aux.execucao(ambiente, execucao_id)["estado"] == "processando"
        assert aux.assinatura_operacional(ambiente) == antes
        novo, depois = recuperar_numa_nova_subida(servidores, ambiente, "e2-recupera", execucao_id)
        observar("E2-recuperacao", estado=depois["estado"], tipo_erro=depois["tipo_erro"], etapa=depois["etapa"])
        assert (depois["estado"], depois["tipo_erro"]) == ("falhou", "tecnico")
        assert aux.assinatura_operacional(ambiente) == antes
        aux.matar(novo)
    else:
        assert linha is not None and linha["token"] == token
        aux.soltar(ambiente, "carga")
        servidor.processo.wait(timeout=aux.ESPERA)
        assert aux.execucao(ambiente, execucao_id)["estado"] == "concluida"


# --- E3: SIGINT (entrega simulada dentro do processo; tratamento real do Uvicorn) ----------------------

@pytest.mark.parametrize("nome_sinal", ["SIGINT", "SIGBREAK"])
def test_e3_sinal_interno_com_execucao_alem_do_limite(servidores, ambiente, nome_sinal):
    servidor = aux.subir(servidores, ambiente, f"e3-{nome_sinal}", pausa="carga", limite_encerramento=2,
                         sinal=nome_sinal)
    upload_id, execucao_id = iniciar_e_pausar(servidor, ambiente, "carga")
    antes = aux.assinatura_operacional(ambiente)
    token = aux.trava(ambiente)["token"]
    aux.disparar_sinal_interno(ambiente)
    assert aux.esperar(lambda: "Shutting down" in servidor.saida(), 30), servidor.saida()
    morreu_antes_de_soltar = aux.esperar(lambda: not aux.vivo(servidor), 15)
    saida = servidor.saida()
    vivo_e_renovando = None
    if not morreu_antes_de_soltar:
        vivo_e_renovando = renovacoes(ambiente) == token
    observar(f"E3-{nome_sinal}", processo_saiu_sem_soltar_a_pausa=morreu_antes_de_soltar,
             codigo_saida=servidor.processo.poll(), log_do_limite="encerramento: o limite de 2.0 s passou" in saida,
             shutdown_completo="Application shutdown complete" in saida, vivo_e_renovando=vivo_e_renovando,
             keyboard_interrupt="KeyboardInterrupt" in saida)
    linha = aux.trava(ambiente)
    assert linha is not None and linha["token"] == token       # nunca solta com o ETL parado no meio
    if morreu_antes_de_soltar:
        assert aux.execucao(ambiente, execucao_id)["estado"] == "processando"
        assert aux.assinatura_operacional(ambiente) == antes
        novo, depois = recuperar_numa_nova_subida(servidores, ambiente, f"e3-{nome_sinal}-recupera", execucao_id)
        assert (depois["estado"], depois["tipo_erro"]) == ("falhou", "tecnico")
        aux.matar(novo)
    else:
        aux.soltar(ambiente, "carga")
        codigo = servidor.processo.wait(timeout=aux.ESPERA)
        observar(f"E3-{nome_sinal}-fim", codigo_saida=codigo)
        assert aux.execucao(ambiente, execucao_id)["estado"] == "concluida"
        assert aux.trava(ambiente) is None


# --- E4/E5: sinal com execução que termina no limite, e sem execução ----------------------------------

def test_e4_sinal_com_execucao_que_termina_dentro_do_limite(servidores, ambiente):
    servidor = aux.subir(servidores, ambiente, "e4", pausa="carga", limite_encerramento=30, sinal="SIGBREAK")
    upload_id, execucao_id = iniciar_e_pausar(servidor, ambiente, "carga")
    aux.disparar_sinal_interno(ambiente)
    assert aux.esperar(lambda: "Shutting down" in servidor.saida(), 30), servidor.saida()
    time.sleep(0.5)
    aux.soltar(ambiente, "carga")
    servidor.processo.wait(timeout=aux.ESPERA)
    observar("E4", codigo_saida=servidor.processo.returncode,
             shutdown_completo="Application shutdown complete" in servidor.saida())
    assert aux.execucao(ambiente, execucao_id)["estado"] == "concluida"
    assert aux.trava(ambiente) is None
    assert "encerramento: o limite" not in servidor.saida()


@pytest.mark.parametrize("nome_sinal", ["SIGINT", "SIGBREAK"])
def test_e5_sinal_sem_execucao_encerra_logo(servidores, ambiente, nome_sinal):
    servidor = aux.subir(servidores, ambiente, f"e5-{nome_sinal}", sinal=nome_sinal)
    t0 = time.monotonic()
    aux.disparar_sinal_interno(ambiente)
    servidor.processo.wait(timeout=aux.ESPERA)
    observar(f"E5-{nome_sinal}", codigo_saida=servidor.processo.returncode,
             segundos=round(time.monotonic() - t0, 1),
             shutdown_completo="Application shutdown complete" in servidor.saida())
    assert time.monotonic() - t0 < 15
    assert "Application shutdown complete" in servidor.saida()


# --- E7: POST novo durante o encerramento (H2) --------------------------------------------------------

def test_e7_post_novo_durante_o_encerramento_nao_e_atendido(servidores, ambiente):
    servidor = aux.subir(servidores, ambiente, "e7", pausa="carga", limite_encerramento=5, sinal="SIGINT")
    outro = aux.enviar_pre_validado(servidor, ambiente, marca=1)   # antes: a execução segura a trava global
    _, execucao_id = iniciar_e_pausar(servidor, ambiente, "carga")
    aux.disparar_sinal_interno(ambiente)
    assert aux.esperar(lambda: "Shutting down" in servidor.saida(), 30)
    try:
        status, _, corpo = aux.requisitar(servidor, "POST", f"/api/uploads/{outro}/execucao", timeout=5)
        resultado = (status, corpo[:200])
    except OSError as erro:
        resultado = ("conexao_recusada", type(erro).__name__)
    observar("E7", resultado=resultado)
    assert resultado[0] in ("conexao_recusada", 503)
    assert aux.execucoes_do_upload(ambiente, outro) == []
    aux.soltar(ambiente, "carga")
    servidor.processo.wait(timeout=aux.ESPERA)
    assert aux.execucao(ambiente, execucao_id)["estado"] in ("concluida", "processando")


# --- A: ponta a ponta ------------------------------------------------------------------------------

def _referencia(tmp_path, marca):
    from test_execucao_servico import assinatura_independente

    return assinatura_independente(tmp_path, **aux.conteudos(marca=marca))


def test_a1_ponta_a_ponta_sem_e_com_operacional(servidores, ambiente, tmp_path):
    servidor = aux.subir(servidores, ambiente, "a1")
    for marca in (0, 1):                          # 1ª: sem operacional; 2ª: troca o existente
        upload_id = aux.enviar_pre_validado(servidor, ambiente, marca=marca)
        status, headers, corpo = aux.executar(servidor, ambiente, upload_id)
        assert status == 202, corpo
        assert set(corpo) == {"id", "upload_id", "estado"} and corpo["estado"] == "processando"
        assert headers["location"] == f"/api/execucoes/{corpo['id']}"
        final = aux.esperar_desfecho(servidor, ambiente, corpo["id"])
        assert final["estado"] == "concluida", final
        assert all(final[c] == 30 for c in ("lidas", "aprovadas", "integradas", "carregadas"))
        assert final["rejeitadas"] == 0
        assert aux.assinatura_operacional(ambiente)[1] == _referencia(tmp_path, marca)
        assert aux.esperar(lambda: not (Path(ambiente["settings"].runs_dir) / upload_id
                                        / f".exec-{corpo['id']}").exists())
        assert aux.trava(ambiente) is None
    assert aux.execucao(ambiente, corpo["id"])["backup_sha256"] is not None
    aux.matar(servidor)


def test_a2_contrato_pelo_http_real(servidores, ambiente):
    servidor = aux.subir(servidores, ambiente, "a2", pausa="carga")
    status, _, corpo = aux.executar(servidor, ambiente, str(uuid.uuid4()))
    assert (status, corpo["detail"]["codigo"]) == (404, "upload_nao_encontrado")

    from test_upload_api import multipart

    corpo_upload = multipart([(t, f"{t}.csv", c.encode()) for t, c in aux.conteudos().items()])
    _, _, r = aux.requisitar(servidor, "POST", "/api/uploads", corpo_upload, {"Content-Type": aux.TIPO_MULTIPART})
    recebida = json.loads(r)["id"]
    status, _, corpo = aux.executar(servidor, ambiente, recebida)
    assert (status, corpo["detail"]["codigo"]) == (409, "estado_invalido")

    alterado = aux.enviar_pre_validado(servidor, ambiente, marca=3)
    (Path(ambiente["settings"].runs_dir) / alterado / "raw" / "vendas.csv").write_text("x", encoding="utf-8")
    status, _, corpo = aux.executar(servidor, ambiente, alterado)
    assert (status, corpo["detail"]["codigo"]) == (409, "arquivos_alterados")

    outro = aux.enviar_pre_validado(servidor, ambiente, marca=4)
    upload_id = aux.enviar_pre_validado(servidor, ambiente, marca=1)
    status, _, aceita = aux.executar(servidor, ambiente, upload_id)
    assert status == 202
    aux.esperar_pausa(ambiente, "carga", servidor)
    status, headers, corpo = aux.executar(servidor, ambiente, outro)
    assert (status, corpo["detail"]["codigo"], headers["retry-after"]) == (409, "operacao_em_andamento", "5")
    status, headers, corpo = aux.executar(servidor, ambiente, upload_id)
    assert (status, corpo["detail"]["codigo"]) == (409, "execucao_existente")
    assert corpo["detail"]["execucao_id"] == aceita["id"]
    assert headers["location"] == f"/api/execucoes/{aceita['id']}"
    aux.soltar(ambiente, "carga")
    assert aux.esperar_desfecho(servidor, ambiente, aceita["id"])["estado"] == "concluida"
    for upload in (recebida, alterado, outro):
        assert aux.execucoes_do_upload(ambiente, upload) == []
    aux.matar(servidor)


def test_a3_cliente_que_desconecta_logo_apos_o_post(servidores, ambiente):
    import socket

    servidor = aux.subir(servidores, ambiente, "a3")
    upload_id = aux.enviar_pre_validado(servidor, ambiente)
    with socket.create_connection(("127.0.0.1", servidor.porta), timeout=5) as s:
        s.sendall(f"POST /api/uploads/{upload_id}/execucao HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n"
                  .encode())
    assert aux.esperar(lambda: len(aux.execucoes_do_upload(ambiente, upload_id)) == 1)
    execucao_id = aux.execucoes_do_upload(ambiente, upload_id)[0]["id"]
    assert aux.esperar_desfecho(servidor, ambiente, execucao_id)["estado"] == "concluida"
    assert len(aux.execucoes_do_upload(ambiente, upload_id)) == 1
    aux.matar(servidor)


# --- I: duas instâncias reais ------------------------------------------------------------------------

def sem_sobreposicao_de_execucoes(ambiente):
    """I3: intervalos [inicio, fim] de executar_execucao, de todos os processos, disjuntos."""
    intervalos = {}
    for r in aux.registros(ambiente, "execucoes"):
        intervalos.setdefault(r["id"], {})[r["evento"]] = (r["t"], r["pid"])
    completos = sorted((v["inicio"][0], v["fim"][0], v["inicio"][1], k) for k, v in intervalos.items()
                       if "inicio" in v and "fim" in v)
    for (i0, f0, p0, a), (i1, f1, p1, b) in zip(completos, completos[1:]):
        assert i1 >= f0, f"execuções sobrepostas: {a} (pid {p0}) e {b} (pid {p1})"
    return completos


def test_i1_vinte_rodadas_de_doze_requisicoes_em_duas_instancias(servidores, ambiente):
    a = aux.subir(servidores, ambiente, "a")
    b = aux.subir(servidores, ambiente, "b")
    codigos = {}
    for rodada in range(20):
        upload_id = aux.enviar_pre_validado(a, ambiente, marca=rodada)
        barreira = threading.Barrier(12, timeout=aux.ESPERA)
        respostas, erros = [None] * 12, []

        def alvo(i):
            try:
                barreira.wait()
                respostas[i] = aux.executar(a if i % 2 == 0 else b, ambiente, upload_id)
            except BaseException as erro:  # noqa: BLE001
                erros.append(erro)

        threads = [threading.Thread(target=alvo, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(aux.ESPERA)
        assert not erros, erros
        aceitas = [r for r in respostas if r[0] == 202]
        assert len(aceitas) == 1, [r[0] for r in respostas]
        for status, _, corpo in respostas:
            if status != 202:
                assert status == 409 and corpo["detail"]["codigo"] in {"execucao_existente", "operacao_em_andamento"}
                codigos[corpo["detail"]["codigo"]] = codigos.get(corpo["detail"]["codigo"], 0) + 1
        linhas = aux.execucoes_do_upload(ambiente, upload_id)
        assert [l["id"] for l in linhas] == [aceitas[0][2]["id"]]
        assert aux.esperar_desfecho(a, ambiente, aceitas[0][2]["id"])["estado"] == "concluida"
        assert aux.esperar(lambda: aux.trava(ambiente) is None)
    completos = sem_sobreposicao_de_execucoes(ambiente)
    pids = {p for _, _, p, _ in completos}
    observar("I1", execucoes=len(completos), processos=len(pids), recusas=codigos)
    assert len(completos) == 20 and len(pids) == 2       # as duas instâncias executaram
    aux.matar(a)
    aux.matar(b)


def test_i2_instancia_ocupada_bloqueia_a_outra(servidores, ambiente):
    a = aux.subir(servidores, ambiente, "a", pausa="carga")
    b = aux.subir(servidores, ambiente, "b")
    outro = aux.enviar_pre_validado(b, ambiente, marca=1)
    from test_upload_api import multipart

    corpo_upload = multipart([(t, f"{t}.csv", c.encode()) for t, c in aux.conteudos(marca=2).items()])
    _, _, r = aux.requisitar(b, "POST", "/api/uploads", corpo_upload, {"Content-Type": aux.TIPO_MULTIPART})
    recebida = json.loads(r)["id"]
    upload_id = aux.enviar_pre_validado(a, ambiente)
    status, _, aceita = aux.executar(a, ambiente, upload_id)
    assert status == 202
    aux.esperar_pausa(ambiente, "carga", a)
    status, _, corpo = aux.executar(b, ambiente, outro)
    assert (status, corpo["detail"]["codigo"]) == (409, "operacao_em_andamento")
    status, _, corpo = aux.requisitar(b, "POST", f"/api/uploads/{recebida}/pre-validacao")
    assert (status, json.loads(corpo)["detail"]["codigo"]) == (409, "operacao_em_andamento")
    assert aux.execucoes_do_upload(ambiente, outro) == []
    aux.soltar(ambiente, "carga")
    assert aux.esperar_desfecho(b, ambiente, aceita["id"])["estado"] == "concluida"
    status, _, nova = aux.executar(b, ambiente, outro)
    assert status == 202
    assert aux.esperar_desfecho(b, ambiente, nova["id"])["estado"] == "concluida"
    sem_sobreposicao_de_execucoes(ambiente)
    aux.matar(a)
    aux.matar(b)


@pytest.mark.parametrize(("ponto", "motivo"), [
    ("antes_lock", "PromocaoComTravaViva"),     # recuperação da subida: promoção com trava válida (G2)
    ("lock_exclusivo", "LockIndisponivel"),     # preparar_coordenacao: escrita segura além de 5 s (P4.6)
])
def test_i5_instancia_que_sobe_durante_a_promocao_da_outra_nao_sobe(servidores, ambiente, ponto, motivo):
    a = aux.subir(servidores, ambiente, "a", pausa=ponto)
    upload_id = aux.enviar_pre_validado(a, ambiente)
    status, _, aceita = aux.executar(a, ambiente, upload_id)
    assert status == 202
    aux.esperar_pausa(ambiente, ponto, a)
    antes = aux.assinatura_operacional(ambiente)
    b = aux.subir(servidores, ambiente, "b")
    assert not aux.vivo(b)
    assert motivo in b.saida(), b.saida()
    assert "Application startup failed" in b.saida()
    assert aux.execucao(ambiente, aceita["id"])["estado"] == "processando"   # nada foi alterado
    assert aux.assinatura_operacional(ambiente) == antes
    aux.soltar(ambiente, ponto)
    assert aux.esperar_desfecho(a, ambiente, aceita["id"])["estado"] == "concluida"
    b2 = aux.subir(servidores, ambiente, "b2")
    assert aux.vivo(b2)
    aux.matar(a)
    aux.matar(b2)
