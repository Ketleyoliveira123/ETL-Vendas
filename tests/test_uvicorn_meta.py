"""Uvicorn real em subprocesso (P4.2, Etapa 9.4).

Cada servidor é um `python -m uvicorn` de verdade (importação, lifespan, socket), com
`SALESFLOW_DATA_DIR` SEMPRE apontando para um diretório temporário do teste. Nenhum
servidor sobe contra o data/ real: a fábrica de teste recusa, e a aplicação padrão só é
iniciada com a variável definida para o tmp_path.

Encerramento: nos cenários de sucesso o servidor recebe `--limit-max-requests` e encerra
sozinho depois de atender o ping (shutdown limpo, código 0). Encerrar por sinal não
serve para verificar o código de saída: no Windows, depois do shutdown limpo o Uvicorn
dispara o sinal de novo e o processo termina com 3, o mesmo código da falha de subida.
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

from aplicacao_uvicorn_teste import ORIGINAL
from api.config import ENV_DATA_DIR, Settings
from api.meta.conexao import conectar, transacao
from api.meta.esquema import ETAPAS, inicializar_banco_meta
from api.meta.execucoes import (adquirir_com_recuperacao, avancar_etapa, criar_execucao,
                                registrar_backup_verificado, registrar_contagens)
from api.meta.repositorio import TIPOS_ARQUIVO, ArquivoUpload, marcar_pre_validada, registrar_upload
from api.meta.trava import ConfigTrava
from conftest import DATA_REAL, comparar_retratos, retratar_diretorio

RAIZ_PROJETO = Path(__file__).resolve().parent.parent
ESPERA = 30.0                 # nenhum processo pode passar disso (subida + resposta + encerramento)
STARTUP_FAILURE = 3           # uvicorn.config.STARTUP_FAILURE
PROMOVIDO = b"operacional-promovido-pela-execucao-que-morreu"
PASSADO = ("2020-01-01T00:00:00.000Z", "2020-01-01T00:00:00.000Z", "2020-01-01T00:01:00.000Z")


# --- isolamento --------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def data_real_intocado():
    """Além da sentinela da sessão: cada teste deste arquivo confere o data/ real."""
    antes = retratar_diretorio(DATA_REAL)
    yield
    assert comparar_retratos(antes, retratar_diretorio(DATA_REAL)) == []


@pytest.fixture
def ambiente(tmp_path, monkeypatch):
    """Settings do processo de teste e caminhos do cenário, tudo dentro do tmp_path."""
    monkeypatch.delenv(ENV_DATA_DIR, raising=False)
    dados = tmp_path / "dados"
    return {
        "settings": Settings.para_diretorio(dados),
        "dados": dados,
        "operacional": tmp_path / "operacional_simulado.bin",
        "registro": tmp_path / "chamadas_do_restaurador.jsonl",
        "logs": tmp_path,
    }


class Servidor:
    def __init__(self, nome, processo, porta, log, arquivo_log):
        self.nome, self.processo, self.porta, self.log, self.arquivo_log = nome, processo, porta, log, arquivo_log

    def saida(self):
        self.arquivo_log.flush()
        return self.log.read_text(encoding="utf-8", errors="replace")


@pytest.fixture
def servidores():
    """Registra os processos; ao fim, nenhum pode continuar vivo (órfão)."""
    criados = []
    yield criados
    vivos = [s for s in criados if s.processo.poll() is None]
    for servidor in vivos:
        servidor.processo.kill()
        servidor.processo.wait(timeout=10)
    for servidor in criados:
        servidor.arquivo_log.close()
    assert not vivos, f"processos Uvicorn ainda vivos ao fim do teste: {[(s.nome, s.processo.pid) for s in vivos]}"


def porta_livre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def porta_aberta(porta):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", porta)) == 0


def iniciar(servidores, ambiente, nome, *, app="fabrica", restauracao=None, requisicoes=1):
    """Sobe um Uvicorn real. `app="padrao"` usa `api.main:app` (produção), sempre com
    SALESFLOW_DATA_DIR no tmp_path; `app="fabrica"` usa a fábrica de teste com restaurador."""
    porta = porta_livre()
    variaveis = {k: v for k, v in os.environ.items()
                 if k != ENV_DATA_DIR and not k.startswith("SALESFLOW_TESTE_")}
    variaveis.update({ENV_DATA_DIR: str(ambiente["dados"]), "PYTHONUTF8": "1"})
    if restauracao is not None:
        variaveis.update({"SALESFLOW_TESTE_RESTAURACAO": restauracao,
                          "SALESFLOW_TESTE_OPERACIONAL": str(ambiente["operacional"]),
                          "SALESFLOW_TESTE_REGISTRO": str(ambiente["registro"])})
    alvo = (["api.main:app"] if app == "padrao"
            else ["aplicacao_uvicorn_teste:criar", "--factory", "--app-dir", "tests"])
    log = ambiente["logs"] / f"uvicorn_{nome}.log"
    arquivo_log = open(log, "w", encoding="utf-8")
    processo = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", *alvo, "--host", "127.0.0.1", "--port", str(porta),
         "--limit-max-requests", str(requisicoes)],
        cwd=RAIZ_PROJETO, env=variaveis, stdout=arquivo_log, stderr=subprocess.STDOUT,
    )
    servidor = Servidor(nome, processo, porta, log, arquivo_log)
    servidores.append(servidor)
    return servidor


def pid_do_servidor(servidor):
    """PID do interpretador que roda o Uvicorn, como ele mesmo o anuncia. No Windows o
    python.exe do venv é um lançador: `Popen.pid` pode ser o do lançador, não o do servidor."""
    import re

    encontrado = re.search(r"Started server process \[(\d+)\]", servidor.saida())
    assert encontrado, servidor.saida()
    return int(encontrado.group(1))


def esperar_fim(servidor, limite=ESPERA):
    try:
        return servidor.processo.wait(timeout=limite)
    except subprocess.TimeoutExpired:
        pytest.fail(f"{servidor.nome} não terminou em {limite} s:\n{servidor.saida()}")


def esperar_ping(servidor, limite=ESPERA):
    def pingar():
        if servidor.processo.poll() is not None:
            pytest.fail(f"{servidor.nome} terminou sem atender (código {servidor.processo.returncode}):\n"
                        f"{servidor.saida()}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{servidor.porta}/api/ping", timeout=2) as resposta:
                return resposta.status, json.loads(resposta.read())
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            return None

    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if (resultado := pingar()) is not None:
            return resultado
        time.sleep(0.05)
    # consulta final: o prazo pode ter vencido com tudo congelado (Modern Standby; o relógio
    # monotônico continua andando), sem o servidor ter tido a chance de responder
    if (resultado := pingar()) is not None:
        return resultado
    pytest.fail(f"{servidor.nome} não respondeu ao ping em {limite} s:\n{servidor.saida()}")


def nunca_aceita_conexoes(servidor, limite=ESPERA):
    """Enquanto o processo existir, a porta nunca aceita conexão."""
    fim = time.monotonic() + limite
    tentativas = 0
    while servidor.processo.poll() is None and time.monotonic() < fim:
        assert not porta_aberta(servidor.porta), f"{servidor.nome} aceitou conexão:\n{servidor.saida()}"
        tentativas += 1
        time.sleep(0.05)
    return tentativas


# --- preparação do banco temporário ---------------------------------------------------------------

def pendencia_em_promocao(settings):
    """Execução abandonada na promoção: dono morto e trava vencida. Exige restauração."""
    inicializar_banco_meta(settings)
    arquivos = [ArquivoUpload(t, f"{t}.csv", 10, uuid.uuid4().hex * 2) for t in TIPOS_ARQUIVO]
    upload = registrar_upload(settings, arquivos)
    marcar_pre_validada(settings, upload.id, lidas=10, aprovadas=8, rejeitadas=2)
    trava = adquirir_com_recuperacao(settings, "execucao", str(uuid.uuid4()), instancia=str(uuid.uuid4()),
                                     config=ConfigTrava(prazo_s=30, renovacao_s=10, timeout_aquisicao_s=0.3))
    try:
        criar_execucao(trava, upload.id)
        registrar_contagens(trava, lidas=10, aprovadas=8, rejeitadas=2, integradas=8, carregadas=8)
        for etapa in ETAPAS[1:-1]:
            avancar_etapa(trava, etapa)
        registrar_backup_verificado(trava, backup_sha256="b" * 64)
    finally:
        trava._encerrar_renovacao()
    with conectar(settings.banco_meta) as conn, transacao(conn):
        conn.execute("UPDATE trava SET adquirida_em = ?, renovada_em = ?, expira_em = ? WHERE token = ?",
                     (*PASSADO, trava.token))
    return trava.referencia


def estado(settings, execucao_id):
    with conectar(settings.banco_meta) as conn:
        execucao = conn.execute("SELECT estado, etapa, tipo_erro, banco_restaurado, mensagem_erro "
                                "FROM execucoes WHERE id = ?", (execucao_id,)).fetchone()
        trava = conn.execute("SELECT * FROM trava WHERE id = 1").fetchone()
    return dict(execucao), (dict(trava) if trava else None)


def chamadas(ambiente):
    if not ambiente["registro"].exists():
        return []
    linhas = ambiente["registro"].read_text(encoding="utf-8").splitlines()
    return [json.loads(linha) for linha in linhas]


def esquema(caminho):
    with conectar(caminho) as conn:
        return sorted(tuple(linha) for linha in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))


def verificar_banco(settings, tmp_path):
    """Integridade do banco temporário e esquema idêntico ao de um banco recém-criado."""
    referencia = Settings.para_diretorio(tmp_path / "referencia")
    inicializar_banco_meta(referencia)
    with conectar(settings.banco_meta) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("SELECT count(*) FROM execucoes WHERE estado = 'processando'").fetchone()[0] <= 1
        assert conn.execute("SELECT count(*) FROM trava").fetchone()[0] <= 1
    atual = esquema(settings.banco_meta)
    assert atual == esquema(referencia.banco_meta)  # nada a mais, nada a menos, nada duplicado
    assert sum(1 for tipo, *_ in atual if tipo == "trigger") == 12
    assert sum(1 for tipo, *_ in atual if tipo == "table") == 4


def sem_conexoes_presas(settings):
    """No Windows, arquivo com conexão aberta não pode ser apagado: removê-los prova que
    nenhum processo ficou segurando o banco."""
    for sufixo in ("", "-wal", "-shm"):
        caminho = Path(f"{settings.banco_meta}{sufixo}")
        if caminho.exists():
            os.remove(caminho)
    assert not settings.banco_meta.exists()


# --- A: falha real de subida -----------------------------------------------------------------------

@pytest.mark.parametrize("app, restauracao, excecao, esperadas", [
    ("fabrica", "falha_backup", "RestauracaoFalhou", ["verificar_backup"]),
    ("fabrica", "falha_restauracao", "RestauracaoFalhou", ["verificar_backup", "restaurar"]),
    # P4.5.5: o api.main:app tem o restaurador REAL; sem o arquivo de backup, ele reprova
    ("padrao", None, "RestauracaoFalhou", []),
], ids=["backup_reprovado", "restauracao_falha", "app_padrao_backup_ausente"])
def test_a_falha_real_de_startup(ambiente, servidores, tmp_path, app, restauracao, excecao, esperadas):
    settings = ambiente["settings"]
    execucao_id = pendencia_em_promocao(settings)
    ambiente["operacional"].write_bytes(PROMOVIDO)
    antes = estado(settings, execucao_id)

    servidor = iniciar(servidores, ambiente, "falha", app=app, restauracao=restauracao)
    tentativas = nunca_aceita_conexoes(servidor)
    codigo = esperar_fim(servidor)
    saida = servidor.saida()

    assert codigo == STARTUP_FAILURE, saida
    assert "Application startup failed. Exiting." in saida and excecao in saida, saida
    assert "Application startup complete" not in saida and "Uvicorn running on" not in saida
    assert not porta_aberta(servidor.porta)
    assert tentativas >= 1
    # a execução continua recuperável: nada foi gravado
    assert estado(settings, execucao_id) == antes
    assert antes[0]["estado"] == "processando" and antes[0]["etapa"] == "promocao"
    assert [(c["chamada"], c["execucao_id"]) for c in chamadas(ambiente)] == [(c, execucao_id) for c in esperadas]
    assert ambiente["operacional"].read_bytes() == PROMOVIDO
    verificar_banco(settings, tmp_path)


def test_a_fabrica_recusa_subir_sem_diretorio_temporario(ambiente, servidores, monkeypatch):
    """Defesa do isolamento: sem SALESFLOW_DATA_DIR, a fábrica de teste não monta a aplicação."""
    porta = porta_livre()
    variaveis = {k: v for k, v in os.environ.items() if k != ENV_DATA_DIR}
    # Fixa a codificação do filho e a da leitura: sem isso, um PYTHONIOENCODING herdado
    # do terminal faz o filho escrever UTF-8 enquanto o pai decodifica em cp1252.
    variaveis.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    resultado = subprocess.run(
        [sys.executable, "-m", "uvicorn", "aplicacao_uvicorn_teste:criar", "--factory", "--app-dir", "tests",
         "--host", "127.0.0.1", "--port", str(porta)],
        cwd=RAIZ_PROJETO, env=variaveis, capture_output=True, encoding="utf-8", timeout=ESPERA,
    )
    assert resultado.returncode != 0
    assert "SALESFLOW_DATA_DIR é obrigatória" in resultado.stdout + resultado.stderr


# --- C: recuperação depois de corrigida a causa ------------------------------------------------------

def test_c_recuperacao_depois_de_corrigida_a_causa(ambiente, servidores, tmp_path):
    settings = ambiente["settings"]
    execucao_id = pendencia_em_promocao(settings)
    ambiente["operacional"].write_bytes(PROMOVIDO)

    falho = iniciar(servidores, ambiente, "com_defeito", restauracao="falha_restauracao")
    assert esperar_fim(falho) == STARTUP_FAILURE
    assert estado(settings, execucao_id)[0]["estado"] == "processando"
    feitas_antes = len(chamadas(ambiente))

    # causa corrigida: o restaurador volta a funcionar
    corrigido = iniciar(servidores, ambiente, "corrigido", restauracao="ok")
    status, corpo = esperar_ping(corrigido)
    codigo = esperar_fim(corrigido)
    saida = corrigido.saida()

    assert (status, corpo["status"]) == (200, "ok")
    assert codigo == 0, saida
    for marco in ("Application startup complete", "Application shutdown complete", "Finished server process"):
        assert marco in saida, saida
    nesta_subida = [(c["chamada"], c["execucao_id"]) for c in chamadas(ambiente)[feitas_antes:]]
    assert nesta_subida == [("verificar_backup", execucao_id), ("restaurar", execucao_id)]  # verifica antes
    execucao, trava = estado(settings, execucao_id)
    assert (execucao["estado"], execucao["etapa"], execucao["tipo_erro"], execucao["banco_restaurado"]) == \
        ("falhou", "promocao", "tecnico", 1)
    assert "restaurado a partir do backup verificado" in execucao["mensagem_erro"]
    assert trava is None
    assert ambiente["operacional"].read_bytes() == ORIGINAL

    # a aplicação de PRODUÇÃO (sem restaurador) também sobe agora: não há mais pendência
    padrao = iniciar(servidores, ambiente, "padrao_depois", app="padrao")
    assert esperar_ping(padrao)[0] == 200
    assert esperar_fim(padrao) == 0
    verificar_banco(settings, tmp_path)
    sem_conexoes_presas(settings)


# --- B: duas subidas concorrentes no mesmo banco temporário -------------------------------------------

@pytest.mark.parametrize("com_pendencia", [False, True], ids=["banco_novo", "com_pendencia_em_promocao"])
def test_b_duas_subidas_concorrentes(ambiente, servidores, tmp_path, com_pendencia):
    settings = ambiente["settings"]
    execucao_id = pendencia_em_promocao(settings) if com_pendencia else None
    if com_pendencia:
        ambiente["operacional"].write_bytes(PROMOVIDO)
    else:
        assert not settings.banco_meta.exists()  # os dois processos criam o banco juntos

    inicio = time.monotonic()
    um = iniciar(servidores, ambiente, "um", restauracao="ok")
    dois = iniciar(servidores, ambiente, "dois", restauracao="ok")
    respostas = [esperar_ping(s)[0] for s in (um, dois)]
    codigos = [esperar_fim(s) for s in (um, dois)]
    duracao = time.monotonic() - inicio

    assert respostas == [200, 200]
    assert codigos == [0, 0], um.saida() + dois.saida()
    assert duracao < 2 * ESPERA
    for servidor in (um, dois):
        assert "Application startup complete" in servidor.saida()
        assert "database is locked" not in servidor.saida()
    verificar_banco(settings, tmp_path)

    feitas = chamadas(ambiente)
    if com_pendencia:
        # exatamente UMA restauração no total, feita por um único processo
        assert [(c["chamada"], c["execucao_id"]) for c in feitas] == \
            [("verificar_backup", execucao_id), ("restaurar", execucao_id)]
        assert len({c["pid"] for c in feitas}) == 1
        assert {c["pid"] for c in feitas} <= {pid_do_servidor(um), pid_do_servidor(dois)}
        execucao, trava = estado(settings, execucao_id)
        assert (execucao["estado"], execucao["banco_restaurado"]) == ("falhou", 1) and trava is None
        assert ambiente["operacional"].read_bytes() == ORIGINAL
    else:
        assert feitas == []
    sem_conexoes_presas(settings)
