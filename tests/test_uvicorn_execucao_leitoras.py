"""Leitoras concorrentes durante execuções REAIS do ETL (P5.5, cenários L).

Dois Uvicorn reais (fábrica de teste, restaurador real) com a rota de leitura coordenada na
variante `etl` (lê `vendas` duas vezes na mesma transação e anota `t0`/`ti`/`tf`). O lock
exclusivo vem de `promover_staging` real; a fábrica anota a posse dele (`escritas_<pid>`). Os
instantes são de `time.monotonic` (QueryPerformanceCounter: o mesmo relógio em todos os
processos, como na P4.6.5).

Critérios: 0 sobreposições entre leituras e escritas; toda leitura 200 vê um estado
completo e válido (as duas leituras da transação iguais); sem 200 com a porta fechada (a
promoção em andamento responde 503); leitura presa além do orçamento → `operacional_em_uso`,
operacional idêntico, sem restauração; servidor morto segurando a leitura não prende a
promoção seguinte.
"""
import json
import threading
import time

import auxiliares_uvicorn_execucao as aux
from auxiliares_uvicorn_execucao import ambiente  # noqa: F401 (fixture)
from test_uvicorn_meta import data_real_intocado, servidores  # noqa: F401 (fixtures)

ROTA = "/api/teste/operacional"
EXECUCOES = 40
LEITORAS_POR_SERVIDOR = 4


def total_quantidade(marca, linhas=30):
    return float(sum((i + marca) % 4 + 1 for i in range(1, linhas + 1)))


def ler(servidor, segurar=None, timeout=60):
    caminho = ROTA + (f"?segurar={segurar}" if segurar else "")
    status, _, corpo = aux.requisitar(servidor, "GET", caminho, timeout=timeout)
    return status, json.loads(corpo)


def sobreposicoes(ambiente):
    leituras = aux.registros(ambiente, "leituras")
    escritas = aux.registros(ambiente, "escritas")
    conflitos = [(l, e) for l in leituras for e in escritas if l["ti"] < e["tf"] and e["ti"] < l["tf"]]
    return leituras, escritas, conflitos


def test_l1_leitoras_em_dois_servidores_durante_40_execucoes(servidores, ambiente):
    a = aux.subir(servidores, ambiente, "a", rota="etl")
    b = aux.subir(servidores, ambiente, "b", rota="etl")
    parar, resultados, erros = threading.Event(), [], []

    def leitora(servidor):
        while not parar.is_set():
            try:
                status, corpo = ler(servidor)
                resultados.append((status, corpo))
                aux.sem_vazamento(json.dumps(corpo), ambiente)
            except Exception as erro:  # noqa: BLE001
                erros.append(repr(erro))

    threads = [threading.Thread(target=leitora, args=(s,)) for s in (a, b) for _ in range(LEITORAS_POR_SERVIDOR)]
    for t in threads:
        t.start()
    try:
        validos = set()
        for marca in range(EXECUCOES):
            servidor = (a, b)[marca % 2]
            upload_id = aux.enviar_pre_validado(servidor, ambiente, marca=marca)
            status, _, corpo = aux.executar(servidor, ambiente, upload_id)
            assert status == 202, corpo
            validos.add((30, total_quantidade(marca)))
            assert aux.esperar_desfecho(servidor, ambiente, corpo["id"])["estado"] == "concluida"
            assert aux.esperar(lambda: aux.trava(ambiente) is None)
    finally:
        parar.set()
        for t in threads:
            t.join(60)
    assert not erros, erros[:5]

    leituras_ok = [c for s, c in resultados if s == 200]
    recusas = {}
    for s, c in resultados:
        if s != 200:
            assert s == 503, (s, c)
            recusas[c["detail"]["codigo"]] = recusas.get(c["detail"]["codigo"], 0) + 1
    assert set(recusas) <= {"promocao_em_andamento", "operacional_ausente"}, recusas
    for c in leituras_ok:
        assert (c["linhas"], c["marcas"]) == (c["linhas2"], c["marcas2"]), c      # estado estável na transação
        assert (c["linhas"], c["marcas"]) in validos, c                          # sempre um estado completo

    leituras, escritas, conflitos = sobreposicoes(ambiente)
    print(f"OBSERVADO L1: leituras_200={len(leituras_ok)} recusas={recusas} escritas={len(escritas)} "
          f"intervalos_de_leitura={len(leituras)} sobreposicoes={len(conflitos)}", flush=True)
    assert len(escritas) == EXECUCOES                    # uma posse do exclusivo por promoção, nenhuma restauração
    assert len(leituras) >= 200
    assert recusas.get("promocao_em_andamento", 0) > 0   # a porta fechada foi exercitada
    assert conflitos == []
    aux.matar(a)
    aux.matar(b)


def test_l2_leitura_presa_alem_do_orcamento_falha_sem_tocar_no_operacional(servidores, ambiente):
    a = aux.subir(servidores, ambiente, "a", rota="etl")
    b = aux.subir(servidores, ambiente, "b", rota="etl")
    primeiro = aux.enviar_pre_validado(b, ambiente, marca=0)
    status, _, corpo = aux.executar(b, ambiente, primeiro)
    assert aux.esperar_desfecho(b, ambiente, corpo["id"])["estado"] == "concluida"
    segundo = aux.enviar_pre_validado(b, ambiente, marca=1)
    antes = aux.assinatura_operacional(ambiente)

    presa = {}
    leitora = threading.Thread(target=lambda: presa.update(r=ler(a, segurar=18)))
    leitora.start()
    time.sleep(1.0)                                         # a leitura já segura o lock compartilhado
    status, _, corpo = aux.executar(b, ambiente, segundo)
    assert status == 202, corpo
    final = aux.esperar_desfecho(b, ambiente, corpo["id"], limite=90)
    leitora.join(60)
    linha = aux.execucao(ambiente, corpo["id"])
    print(f"OBSERVADO L2: estado={linha['estado']} etapa={linha['etapa']} restaurado={linha['banco_restaurado']}",
          flush=True)
    assert (final["estado"], final["codigo_erro"]) == ("falhou", "falha_tecnica")
    assert (linha["etapa"], linha["banco_restaurado"]) == ("promocao", None)    # sem R1: nada restaurado
    assert "lock exclusivo" in linha["mensagem_erro"]
    assert aux.assinatura_operacional(ambiente) == antes                       # operacional idêntico
    assert presa["r"][0] == 200 and presa["r"][1]["linhas"] == presa["r"][1]["linhas2"]
    assert aux.registros(ambiente, "escritas") and len(aux.registros(ambiente, "escritas")) == 1   # só a 1ª
    assert aux.trava(ambiente) is None
    aux.matar(a)
    aux.matar(b)


def test_l3_servidor_morto_segurando_a_leitura_nao_prende_a_promocao(servidores, ambiente):
    a = aux.subir(servidores, ambiente, "a", rota="etl")
    b = aux.subir(servidores, ambiente, "b", rota="etl")
    primeiro = aux.enviar_pre_validado(b, ambiente, marca=0)
    status, _, corpo = aux.executar(b, ambiente, primeiro)
    assert aux.esperar_desfecho(b, ambiente, corpo["id"])["estado"] == "concluida"
    segundo = aux.enviar_pre_validado(b, ambiente, marca=1)

    def ler_e_ignorar():
        try:
            ler(a, segurar=60, timeout=90)
        except OSError:
            pass                                             # o servidor morre com a leitura aberta

    leitora = threading.Thread(target=ler_e_ignorar)
    leitora.start()
    time.sleep(1.0)
    aux.matar(a)
    inicio = time.monotonic()
    status, _, corpo = aux.executar(b, ambiente, segundo)
    assert status == 202
    assert aux.esperar_desfecho(b, ambiente, corpo["id"])["estado"] == "concluida"
    decorrido = time.monotonic() - inicio
    print(f"OBSERVADO L3: promocao_concluida_em={decorrido:.1f}s", flush=True)
    assert decorrido < 10
    leitora.join(60)
    aux.matar(b)
