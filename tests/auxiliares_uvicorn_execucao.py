"""Auxiliares dos testes de execução com Uvicorn real (P5.5).

Sobe a fábrica de teste (`aplicacao_uvicorn_teste:criar`) num subprocesso, SEMPRE com
SALESFLOW_DATA_DIR no tmp_path, com as opções de execução da P5.5 (trava curta, limite de
encerramento, pausa num ponto exato, gatilho de sinal, registros). Os processos entram na
lista `servidores` (fixture de test_uvicorn_meta): ao fim do teste, nenhum fica vivo, e só
são mortos os PIDs que o próprio teste criou.
"""
import http.client
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from api.banco_operacional import assinatura_logica
from api.config import ENV_DATA_DIR
from test_upload_api import multipart
from test_uvicorn_meta import RAIZ_PROJETO, Servidor, esperar_ping, porta_aberta, porta_livre  # noqa: F401

ESPERA = 60.0
TRAVA_CURTA = "3,0.5"            # prazo 3 s, renovação a cada 0,5 s (Q-C)
TIPO_MULTIPART = "multipart/form-data; boundary=FRONTEIRA"

HV = "id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda\n"
CLIENTES = "id_cliente,nome,cidade,estado\n" + "".join(f"{i},cliente {i},cidade {i % 7},sp\n" for i in range(1, 51))
PRODUTOS = "id_produto,nome_produto,categoria,preco_referencia\n" + "".join(
    f"{i},produto {i},categoria {i % 5},{i}.5\n" for i in range(1, 21))


def vendas(linhas, marca=0):
    """Vendas válidas e sem duplicatas de conteúdo; `marca` muda as quantidades (conteúdo
    diferente de uma execução para outra)."""
    return HV + "".join(
        f"{i},{i % 50 + 1},{i % 20 + 1},{(i + marca) % 4 + 1},{i % 90 + 1}.{i % 97:02d},2024-0{i % 9 + 1}-1{i % 9}\n"
        for i in range(1, linhas + 1))


def conteudos(linhas=30, marca=0):
    return {"vendas": vendas(linhas, marca), "clientes": CLIENTES, "produtos": PRODUTOS}


@pytest.fixture
def ambiente(tmp_path, monkeypatch):
    """Tudo no tmp_path: dados, logs e o diretório de sinais entre o teste e os servidores."""
    from api.config import Settings

    monkeypatch.delenv(ENV_DATA_DIR, raising=False)
    dados = tmp_path / "dados"
    return {"settings": Settings.para_diretorio(dados), "dados": dados, "logs": tmp_path,
            "sinais": tmp_path / "sinais"}


# --- servidor ----------------------------------------------------------------------------------

def subir(servidores, ambiente, nome, *, pausa=None, prazo_trava=TRAVA_CURTA, limite_encerramento=None,
          sinal=None, grupo=False, requisicoes=100_000, rota=None, esperar=True, app="fabrica",
          registrar_leituras=False, queries_sql=None):
    """Sobe um Uvicorn real e (por padrão) espera o ping. `grupo=True`: processo num grupo de
    console próprio (para receber CTRL_BREAK sem atingir o pytest)."""
    sinais = ambiente["sinais"]
    sinais.mkdir(exist_ok=True)
    for tentativa in range(3):
        porta = porta_livre()
        variaveis = {k: v for k, v in os.environ.items()
                     if k != ENV_DATA_DIR and not k.startswith("SALESFLOW_TESTE_")}
        variaveis.update({ENV_DATA_DIR: str(ambiente["dados"]), "PYTHONUTF8": "1",
                          "SALESFLOW_TESTE_RESTAURACAO": "real", "SALESFLOW_TESTE_SINAIS": str(sinais)})
        if prazo_trava:
            variaveis["SALESFLOW_TESTE_PRAZO_TRAVA"] = prazo_trava
        if pausa:
            variaveis["SALESFLOW_TESTE_PAUSA"] = pausa
        if limite_encerramento is not None:
            variaveis["SALESFLOW_TESTE_LIMITE_ENCERRAMENTO"] = str(limite_encerramento)
        if sinal:
            variaveis["SALESFLOW_TESTE_SINAL"] = sinal
        if registrar_leituras:
            variaveis["SALESFLOW_TESTE_REGISTRAR_LEITURAS"] = "1"
        if queries_sql:
            variaveis["SALESFLOW_TESTE_QUERIES_SQL"] = str(queries_sql)
        if rota:
            variaveis.update({"SALESFLOW_TESTE_ROTA_OPERACIONAL": rota,
                              "SALESFLOW_TESTE_REGISTRO_LEITURAS": str(sinais)})
        alvo = (["api.main:app"] if app == "padrao"
                else ["aplicacao_uvicorn_teste:criar", "--factory", "--app-dir", "tests"])
        log = ambiente["logs"] / f"uvicorn_{nome}_{tentativa}.log"
        arquivo_log = open(log, "w", encoding="utf-8")
        processo = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", *alvo, "--host", "127.0.0.1", "--port", str(porta),
             "--limit-max-requests", str(requisicoes)],
            cwd=RAIZ_PROJETO, env=variaveis, stdout=arquivo_log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if grupo else 0,
        )
        servidor = Servidor(nome, processo, porta, log, arquivo_log)
        servidores.append(servidor)
        if not esperar:
            return servidor
        situacao = esperar_subida(servidor)
        if situacao is True:
            return servidor
        if situacao is None:
            return servidor   # terminou na subida: quem chamou confere (ex.: PromocaoComTravaViva)
    pytest.fail(f"{nome}: não foi possível subir em 3 portas:\n{servidor.saida()}")


def esperar_subida(servidor, limite=ESPERA):
    """True: subiu; False: porta tomada; None: o processo terminou na subida."""
    def conferir():
        if servidor.processo.poll() is not None:
            saida = servidor.saida()
            if "10048" in saida or "address already in use" in saida.lower():
                return False
            return None
        if "Application startup complete" in servidor.saida():
            esperar_ping(servidor)
            return True
        return "subindo"

    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if (situacao := conferir()) != "subindo":
            return situacao
        time.sleep(0.05)
    if (situacao := conferir()) != "subindo":
        return situacao
    pytest.fail(f"{servidor.nome} não subiu em {limite} s:\n{servidor.saida()}")


def pid_real(servidor, limite=ESPERA):
    """PID do interpretador do Uvicorn (no Windows, `Popen.pid` pode ser o do lançador do venv)."""
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if encontrado := re.search(r"Started server process \[(\d+)\]", servidor.saida()):
            return int(encontrado.group(1))
        time.sleep(0.05)
    pytest.fail(f"{servidor.nome}: PID não anunciado:\n{servidor.saida()}")


def matar(servidor):
    """Morte abrupta (TerminateProcess) do servidor criado pelo teste, e espera o fim."""
    os.kill(pid_real(servidor), signal.SIGTERM)
    try:
        servidor.processo.wait(timeout=ESPERA)
    except subprocess.TimeoutExpired:
        servidor.processo.kill()
        servidor.processo.wait(timeout=ESPERA)


def vivo(servidor):
    return servidor.processo.poll() is None


# --- pausas e sinais -----------------------------------------------------------------------------

def esperar_pausa(ambiente, ponto, servidor=None, limite=ESPERA):
    pronto = ambiente["sinais"] / f"{ponto}.pronto"

    def chegou():
        if servidor is not None and not vivo(servidor):
            pytest.fail(f"{servidor.nome} morreu antes da pausa {ponto}:\n{servidor.saida()}")
        return pronto.exists()

    assert esperar(chegou, limite), f"a pausa {ponto} não chegou" + (f":\n{servidor.saida()}" if servidor else "")


def soltar(ambiente, ponto):
    (ambiente["sinais"] / f"{ponto}.soltar").write_text("ok", encoding="utf-8")


def disparar_sinal_interno(ambiente):
    (ambiente["sinais"] / "sinal.disparar").write_text("ok", encoding="utf-8")


def registros(ambiente, prefixo):
    linhas = []
    for arquivo in sorted(ambiente["sinais"].glob(f"{prefixo}_*.jsonl")):
        linhas += [json.loads(l) for l in arquivo.read_text(encoding="utf-8").splitlines() if l.strip()]
    return linhas


# --- cliente -------------------------------------------------------------------------------------

def requisitar(servidor, metodo, caminho, corpo=None, headers=None, timeout=ESPERA):
    conexao = http.client.HTTPConnection("127.0.0.1", servidor.porta, timeout=timeout)
    try:
        conexao.request(metodo, caminho, body=corpo, headers=headers or {})
        resposta = conexao.getresponse()
        return resposta.status, {k.lower(): v for k, v in resposta.getheaders()}, resposta.read()
    finally:
        conexao.close()


def sem_vazamento(corpo, ambiente):
    """Critério 5: nada de caminho, repr ou traceback."""
    texto = corpo.decode("utf-8", errors="replace") if isinstance(corpo, bytes) else corpo
    for proibido in (str(ambiente["dados"]), str(ambiente["dados"]).replace("\\", "\\\\"), "Traceback",
                     "Errno", "sqlite3", "Error", "Exception", ".exec-", "staging.db", "<"):
        assert proibido not in texto, f"vazou {proibido!r}: {texto}"
    return texto


def enviar_pre_validado(servidor, ambiente, linhas=30, marca=0):
    corpo = multipart([(t, f"{t}.csv", c.encode()) for t, c in conteudos(linhas, marca).items()])
    status, _, resposta = requisitar(servidor, "POST", "/api/uploads", corpo, {"Content-Type": TIPO_MULTIPART})
    assert status == 201, resposta
    upload_id = json.loads(resposta)["id"]
    status, _, resposta = requisitar(servidor, "POST", f"/api/uploads/{upload_id}/pre-validacao")
    assert status == 200, resposta
    return upload_id


def executar(servidor, ambiente, upload_id):
    """POST da execução: (status, headers, corpo json). Confere o critério 5 sempre."""
    status, headers, corpo = requisitar(servidor, "POST", f"/api/uploads/{upload_id}/execucao")
    sem_vazamento(corpo, ambiente)
    return status, headers, json.loads(corpo)


def consultar(servidor, ambiente, execucao_id):
    status, _, corpo = requisitar(servidor, "GET", f"/api/execucoes/{execucao_id}")
    sem_vazamento(corpo, ambiente)
    assert status == 200, corpo
    return json.loads(corpo)


# --- banco (somente leitura) ----------------------------------------------------------------------

def ler(ambiente, sql, parametros=()):
    caminho = Path(ambiente["settings"].banco_meta).resolve()
    with closing(sqlite3.connect(f"{caminho.as_uri()}?mode=ro", uri=True, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(l) for l in conn.execute(sql, parametros).fetchall()]


def execucao(ambiente, execucao_id):
    linhas = ler(ambiente, "SELECT * FROM execucoes WHERE id = ?", (execucao_id,))
    return linhas[0] if linhas else None


def trava(ambiente):
    linhas = ler(ambiente, "SELECT token, operacao, referencia, expira_em FROM trava")
    return linhas[0] if linhas else None


def execucoes_do_upload(ambiente, upload_id):
    return ler(ambiente, "SELECT id, estado FROM execucoes WHERE upload_id = ?", (upload_id,))


def assinatura_operacional(ambiente):
    """(sha256, assinatura lógica) do operacional, ou None se não existe. Só leitura."""
    import hashlib

    caminho = Path(ambiente["settings"].banco_operacional)
    if not caminho.exists():
        return None
    sha = hashlib.sha256(caminho.read_bytes()).hexdigest()
    with closing(sqlite3.connect(f"{caminho.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        return sha, assinatura_logica(conn)


def sobras_operacional(ambiente):
    caminho = Path(ambiente["settings"].banco_operacional)
    return sorted(p.name for p in caminho.parent.glob(caminho.name + "*") if p.name != caminho.name)


def esperar(condicao, limite=ESPERA, passo=0.05):
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(passo)
    return condicao()   # consulta final (Modern Standby)


def esperar_desfecho(servidor, ambiente, execucao_id, limite=ESPERA):
    assert esperar(lambda: consultar(servidor, ambiente, execucao_id)["estado"] != "processando", limite)
    return consultar(servidor, ambiente, execucao_id)
