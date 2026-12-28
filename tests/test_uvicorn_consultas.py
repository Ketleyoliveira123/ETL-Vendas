"""Consultas e saúde com Uvicorn real (P6.3, cenários U).

Servidores reais (fábrica de teste, restaurador real), execuções REAIS do ETL. As rotas são as
de produção (`/api/consultas`, `/api/consultas/painel`, `/api/consultas/{slug}`, `/api/saude`);
a fábrica só ANOTA a posse do lock de leitura (`lockleitura_<pid>`) e a do lock exclusivo
(`escritas_<pid>`), com `time.monotonic` (o mesmo relógio em todos os processos).

O painel esperado de cada upload é calculado FORA da API: o ETL real rodado à parte sobre o
mesmo CSV sintético (`marca`), com o SQL de `src/queries.sql` lido por um parser independente.

Critérios: 0 sobreposições entre leituras e escritas; todo painel 200 é EXATAMENTE o de um
único upload (as quatro consultas viram a mesma versão); recusas só com códigos seguros e na
verificação certa; a saúde não recupera; nenhum banco criado; catálogo inválido não sobe.
"""
import json
import threading
import time
import uuid
from pathlib import Path

import pytest

import auxiliares_uvicorn_execucao as aux
from auxiliares_uvicorn_execucao import ambiente  # noqa: F401 (fixture)
from src import clean_data, load_data, merge_data
from test_consultas_api import SLUGS, TITULOS, esperado, referencia
from test_uvicorn_execucao_morte import com_operacional, expirou, iniciar_ate_a_pausa, morto_no_ponto
from test_uvicorn_meta import data_real_intocado, servidores  # noqa: F401 (fixtures)

EXECUCOES = 20
LEITORAS_POR_SERVIDOR = 4
CAMINHOS = ("/api/consultas/painel", *(f"/api/consultas/{s}" for s in SLUGS), "/api/saude")


# --- auxiliares ----------------------------------------------------------------------------------

@pytest.fixture
def painel_de(tmp_path):
    """`painel_de(marca)`: o corpo exato do painel para o upload sintético dessa marca."""
    cache = {}

    def calcular(marca):
        if marca not in cache:
            base = tmp_path / f"ref-{marca}-{uuid.uuid4()}"
            raw = base / "raw"
            raw.mkdir(parents=True)
            for tipo, texto in aux.conteudos(30, marca).items():
                (raw / f"{tipo}.csv").write_text(texto, encoding="utf-8")
            clean_data.limpar_dados(raw, base / "processed")
            merge_data.integrar_dados(base / "processed")
            load_data.carregar_dados(base / "processed", base / "ref.db")
            ref = referencia(base / "ref.db")
            cache[marca] = {"consultas": [{"slug": s, "titulo": t, "dados": esperado(s, ref[s])}
                                          for s, t in zip(SLUGS, TITULOS)]}
        return cache[marca]

    return calcular


def get(servidor, ambiente, caminho, timeout=60):
    status, headers, corpo = aux.requisitar(servidor, "GET", caminho, timeout=timeout)
    aux.sem_vazamento(corpo, ambiente)
    return status, headers, json.loads(corpo)


def falha_da_saude(corpo):
    """(nome, codigo) da verificação que falhou num 503 da saúde."""
    falhas = [(v["nome"], v["codigo"]) for v in corpo["detail"]["verificacoes"] if v["status"] == "falhou"]
    assert len(falhas) == 1, corpo
    return falhas[0]


def saude_falhou(servidor, ambiente, nome, codigo):
    status, headers, corpo = get(servidor, ambiente, "/api/saude")
    assert status == 503, corpo
    assert falha_da_saude(corpo) == (nome, codigo)
    assert corpo["detail"]["codigo"] == codigo
    assert headers["cache-control"] == "no-store"
    return headers


def sobreposicoes(ambiente):
    leituras = aux.registros(ambiente, "lockleitura")
    escritas = aux.registros(ambiente, "escritas")
    conflitos = [(l, e) for l in leituras for e in escritas if l["ti"] < e["tf"] and e["ti"] < l["tf"]]
    return leituras, escritas, conflitos


# --- U1: leitoras reais durante execuções reais ------------------------------------------------------

def test_u1_rotas_reais_durante_20_execucoes(servidores, ambiente, painel_de):
    a = aux.subir(servidores, ambiente, "a", registrar_leituras=True)
    b = aux.subir(servidores, ambiente, "b", registrar_leituras=True)
    parar, resultados, erros = threading.Event(), [], []

    def leitora(servidor, deslocamento):
        i = deslocamento
        while not parar.is_set():
            caminho = CAMINHOS[i % len(CAMINHOS)]
            i += 1
            try:
                status, headers, corpo = get(servidor, ambiente, caminho)
                resultados.append((caminho, status, headers, corpo))
            except Exception as erro:  # noqa: BLE001
                erros.append(repr(erro))

    threads = [threading.Thread(target=leitora, args=(s, k)) for s in (a, b) for k in range(LEITORAS_POR_SERVIDOR)]
    for t in threads:
        t.start()
    try:
        for marca in range(EXECUCOES):
            painel_de(marca)                                        # referência pronta antes de publicar
            servidor = (a, b)[marca % 2]
            upload_id = aux.enviar_pre_validado(servidor, ambiente, marca=marca)
            status, _, corpo = aux.executar(servidor, ambiente, upload_id)
            assert status == 202, corpo
            assert aux.esperar_desfecho(servidor, ambiente, corpo["id"])["estado"] == "concluida"
            assert aux.esperar(lambda: aux.trava(ambiente) is None)
    finally:
        parar.set()
        for t in threads:
            t.join(60)
    assert not erros, erros[:5]

    paineis = [painel_de(m) for m in range(EXECUCOES)]
    por_slug = {s: [p["consultas"][i]["dados"] for p in paineis] for i, s in enumerate(SLUGS)}
    contagem, recusas = {}, {}
    for caminho, status, headers, corpo in resultados:
        contagem[(caminho, status)] = contagem.get((caminho, status), 0) + 1
        if status == 200:
            if caminho == "/api/consultas/painel":
                assert corpo in paineis, corpo                     # um único upload, nunca uma mistura
            elif caminho == "/api/saude":
                assert corpo["status"] == "ok" and headers["cache-control"] == "no-store"
            else:
                slug = caminho.rsplit("/", 1)[1]
                assert corpo["dados"] in por_slug[slug], (slug, corpo)
            continue
        assert status == 503, (caminho, status, corpo)
        codigo = corpo["detail"]["codigo"]
        recusas[codigo] = recusas.get(codigo, 0) + 1
        assert codigo in {"promocao_em_andamento", "operacional_ausente"}, corpo
        if caminho == "/api/saude":
            esperado_nome = "situacao_operacional" if codigo == "promocao_em_andamento" else "conexao_operacional"
            assert falha_da_saude(corpo) == (esperado_nome, codigo)
        if codigo == "promocao_em_andamento":
            assert headers["retry-after"] == "5"

    leituras, escritas, conflitos = sobreposicoes(ambiente)
    print(f"OBSERVADO U1: respostas={len(resultados)} por_rota_status={sorted(contagem.items())} "
          f"recusas={recusas} posses_de_leitura={len(leituras)} escritas={len(escritas)} "
          f"sobreposicoes={len(conflitos)}", flush=True)
    assert len(escritas) == EXECUCOES                    # uma posse do exclusivo por promoção
    assert len(leituras) >= 200                          # o "0 sobreposições" tem dados por trás
    assert recusas.get("promocao_em_andamento", 0) > 0   # a porta fechada foi exercitada
    assert all(contagem.get((c, 200), 0) > 0 for c in CAMINHOS)
    assert conflitos == []
    aux.matar(a)
    aux.matar(b)


# --- U2: saúde e painel durante uma promoção (pausada com o lock exclusivo) ------------------------

def test_u2_promocao_em_curso(servidores, ambiente, painel_de):
    base, _ = com_operacional(servidores, ambiente)           # marca 0 publicada; `base` segue viva
    pausado, upload_id, execucao_id = iniciar_ate_a_pausa(servidores, ambiente, "copia_operacional")
    inicio = time.monotonic()
    headers = saude_falhou(base, ambiente, "situacao_operacional", "promocao_em_andamento")
    assert time.monotonic() - inicio < 3                       # a porta recusa sem esperar o lock
    assert headers["retry-after"] == "5"
    status, _, corpo = get(base, ambiente, "/api/consultas/painel")
    assert (status, corpo["detail"]["codigo"]) == (503, "promocao_em_andamento")
    aux.soltar(ambiente, "copia_operacional")
    assert aux.esperar_desfecho(base, ambiente, execucao_id)["estado"] == "concluida"
    status, _, corpo = get(base, ambiente, "/api/saude")
    assert status == 200, corpo
    assert get(base, ambiente, "/api/consultas/painel")[2] == painel_de(1)
    aux.matar(pausado)
    aux.matar(base)


# --- U3: dono morto na promoção; a saúde não recupera -------------------------------------------------

def test_u3_dono_morto_na_promocao(servidores, ambiente, painel_de):
    base, antes = com_operacional(servidores, ambiente)       # marca 0; `base` é a instância viva
    a, upload_id, execucao_id = iniciar_ate_a_pausa(servidores, ambiente, "copia_operacional", nome="a")
    morto_no_ponto(ambiente, a, execucao_id, "promocao")
    if not expirou(ambiente):                                 # enquanto a trava vale
        status, _, corpo = get(base, ambiente, "/api/saude")
        assert status == 503 and falha_da_saude(corpo)[0] == "situacao_operacional", corpo
    assert aux.esperar(lambda: expirou(ambiente), 30)
    for _ in range(5):                                         # várias chamadas: nenhuma recupera
        saude_falhou(base, ambiente, "situacao_operacional", "recuperacao_pendente")
        status, _, corpo = get(base, ambiente, "/api/consultas/painel")
        assert (status, corpo["detail"]["codigo"]) == (503, "recuperacao_pendente")
    assert aux.execucao(ambiente, execucao_id)["estado"] == "processando"
    aux.enviar_pre_validado(base, ambiente, marca=2)          # a aquisição da trava recupera e restaura
    linha = aux.execucao(ambiente, execucao_id)
    assert (linha["estado"], linha["banco_restaurado"]) == ("falhou", 1)
    status, _, corpo = get(base, ambiente, "/api/saude")
    assert status == 200, corpo
    assert get(base, ambiente, "/api/consultas/painel")[2] == painel_de(0)   # o estado restaurado
    assert aux.assinatura_operacional(ambiente)[1] == antes[1]
    aux.matar(base)


# --- U4: instalação nova --------------------------------------------------------------------------

def test_u4_sem_operacional_e_depois_da_primeira_execucao(servidores, ambiente, painel_de):
    servidor = aux.subir(servidores, ambiente, "novo")
    operacional = Path(ambiente["settings"].banco_operacional)
    for _ in range(3):
        saude_falhou(servidor, ambiente, "conexao_operacional", "operacional_ausente")
        for caminho in CAMINHOS[:-1]:
            status, _, corpo = get(servidor, ambiente, caminho)
            assert (status, corpo["detail"]["codigo"]) == (503, "operacional_ausente")
    assert not operacional.exists()
    status, _, corpo = get(servidor, ambiente, "/api/consultas")
    assert status == 200 and [c["slug"] for c in corpo["consultas"]] == list(SLUGS)
    upload_id = aux.enviar_pre_validado(servidor, ambiente, marca=0)
    status, _, corpo = aux.executar(servidor, ambiente, upload_id)
    assert aux.esperar_desfecho(servidor, ambiente, corpo["id"])["estado"] == "concluida"
    assert get(servidor, ambiente, "/api/saude")[0] == 200
    assert get(servidor, ambiente, "/api/consultas/painel")[2] == painel_de(0)
    aux.matar(servidor)


# --- U5: catálogo inválido não sobe ----------------------------------------------------------------

def test_u5_catalogo_invalido_nao_sobe(servidores, ambiente, tmp_path):
    ruim = tmp_path / "queries_ruim.sql"
    ruim.write_text("-- Total de vendas\nSELECT COUNT(*) AS total_vendas FROM vendas;\n", encoding="utf-8")
    servidor = aux.subir(servidores, ambiente, "catalogo", queries_sql=ruim)
    assert aux.esperar(lambda: not aux.vivo(servidor), 30)
    assert "CatalogoInvalido" in servidor.saida()
    assert not Path(ambiente["settings"].banco_meta).exists()
    assert not Path(ambiente["settings"].banco_operacional).exists()
