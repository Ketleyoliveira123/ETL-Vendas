"""Uploads com Uvicorn real, sockets HTTP e processos independentes (P4.3.5).

Reaproveita a infraestrutura da Etapa 9.4 (tests/test_uvicorn_meta.py): a sentinela por
teste (`data_real_intocado`), o `ambiente` em tmp_path, o registro de processos que
garante que nenhum fica órfão (`servidores`), `porta_livre`, `esperar_ping` e
`esperar_fim`. O invariante é o da P4.3.4 (tests/test_upload_concorrencia.py).

Cada servidor sobe com `--limit-max-requests` alto e é encerrado de forma limpa no fim:
o teste faz pings até o limite ser atingido; o Uvicorn então para de aceitar conexões,
termina o lifespan e sai com código 0. (Encerrar por sinal não serve: no Windows o
código de saída seria 3 mesmo num shutdown limpo — ver a Etapa 9.4.)

Requisições normais usam `http.client`; os cenários que precisam controlar os bytes na
rede (Content-Length sem corpo, chunked aos poucos, Content-Length falso, desconexão)
usam socket cru.
"""
import http.client
import json
import os
import select
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

import pytest

import auxiliares_upload as aux
from api.config import ENV_DATA_DIR
from test_upload_api import CSV, multipart
from test_upload_concorrencia import conferir_invariante, conteudo_confere
from test_uvicorn_meta import (RAIZ_PROJETO, Servidor, ambiente, data_real_intocado,  # noqa: F401 (fixtures)
                               esperar_fim, esperar_ping, porta_livre, servidores)

ESPERA = 30.0
LIMITE_REQUISICOES = 200
LIMITE_CORPO = 8000
LIMITE_ARQUIVO = 4000
FRONTEIRA = "FRONTEIRA"
TIPO_MULTIPART = f"multipart/form-data; boundary={FRONTEIRA}"


# --- servidor --------------------------------------------------------------------------------

def subir(servidores, ambiente, nome, *, app="fabrica", limites=True, preparar=None):
    """Sobe um Uvicorn real e espera o ping. Repete com outra porta se a escolhida for
    tomada entre a reserva e o bind (a janela de `porta_livre`)."""
    if preparar is not None:
        preparar(ambiente)
    for tentativa in range(3):
        porta = porta_livre()
        variaveis = {k: v for k, v in os.environ.items()
                     if k != ENV_DATA_DIR and not k.startswith("SALESFLOW_TESTE_")}
        variaveis.update({ENV_DATA_DIR: str(ambiente["dados"]), "PYTHONUTF8": "1"})
        if app == "fabrica" and limites:
            variaveis.update({"SALESFLOW_TESTE_LIMITE_CORPO": str(LIMITE_CORPO),
                              "SALESFLOW_TESTE_LIMITE_ARQUIVO": str(LIMITE_ARQUIVO)})
        alvo = (["api.main:app"] if app == "padrao"
                else ["aplicacao_uvicorn_teste:criar", "--factory", "--app-dir", "tests"])
        log = ambiente["logs"] / f"uvicorn_{nome}_{tentativa}.log"
        arquivo_log = open(log, "w", encoding="utf-8")
        processo = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", *alvo, "--host", "127.0.0.1", "--port", str(porta),
             "--limit-max-requests", str(LIMITE_REQUISICOES)],
            cwd=RAIZ_PROJETO, env=variaveis, stdout=arquivo_log, stderr=subprocess.STDOUT,
        )
        servidor = Servidor(nome, processo, porta, log, arquivo_log)
        servidores.append(servidor)
        if _esperar_subida(servidor):
            return servidor
    pytest.fail(f"{nome}: não foi possível subir em 3 portas:\n{servidor.saida()}")


def _esperar_subida(servidor):
    def conferir():
        """True: subiu; False: porta tomada (tentar outra); None: ainda subindo."""
        if servidor.processo.poll() is not None:
            saida = servidor.saida()
            if "10048" in saida or "address already in use" in saida.lower():
                return False                                  # porta tomada: tenta outra
            pytest.fail(f"{servidor.nome} terminou na subida ({servidor.processo.returncode}):\n{saida}")
        if "Application startup complete" in servidor.saida():
            esperar_ping(servidor)
            return True
        return None

    fim = time.monotonic() + ESPERA
    while time.monotonic() < fim:
        if (subiu := conferir()) is not None:
            return subiu
        time.sleep(0.05)
    # consulta final: o prazo pode ter vencido com tudo congelado (Modern Standby)
    if (subiu := conferir()) is not None:
        return subiu
    pytest.fail(f"{servidor.nome} não subiu em {ESPERA} s:\n{servidor.saida()}")


def encerrar_limpo(servidor):
    """Pings até o `--limit-max-requests`; o servidor deve sair sozinho com código 0."""
    fim = time.monotonic() + ESPERA
    while servidor.processo.poll() is None and time.monotonic() < fim:
        try:
            conexao = http.client.HTTPConnection("127.0.0.1", servidor.porta, timeout=2)
            conexao.request("GET", "/api/ping")
            conexao.getresponse().read()
            conexao.close()
        except OSError:
            time.sleep(0.02)
    codigo = esperar_fim(servidor)
    saida = servidor.saida()
    assert codigo == 0, saida
    assert "Application shutdown complete" in saida and "Finished server process" in saida, saida
    return saida


# --- cliente -------------------------------------------------------------------------------------

def requisitar(servidor, metodo, caminho, corpo=None, headers=None, timeout=ESPERA):
    conexao = http.client.HTTPConnection("127.0.0.1", servidor.porta, timeout=timeout)
    try:
        conexao.request(metodo, caminho, body=corpo, headers=headers or {})
        resposta = conexao.getresponse()
        return resposta.status, {k.lower(): v for k, v in resposta.getheaders()}, resposta.read()
    finally:
        conexao.close()


def postar(servidor, corpo, tipo=TIPO_MULTIPART, **kwargs):
    return requisitar(servidor, "POST", "/api/uploads", corpo, {"Content-Type": tipo}, **kwargs)


def corpo_valido(marca=None):
    conteudos = aux.conteudos(marca) if marca else CSV
    return multipart([(t, f"{t}.csv", c) for t, c in conteudos.items()])


def socket_cru(servidor):
    s = socket.create_connection(("127.0.0.1", servidor.porta), timeout=ESPERA)
    s.settimeout(ESPERA)
    return s


def cabecalho(extras, metodo="POST", caminho="/api/uploads"):
    linhas = [f"{metodo} {caminho} HTTP/1.1", "Host: 127.0.0.1"] + extras
    return ("\r\n".join(linhas) + "\r\n\r\n").encode()


def ler_resposta(s):
    resposta = http.client.HTTPResponse(s)
    resposta.begin()
    return resposta.status, {k.lower(): v for k, v in resposta.getheaders()}, resposta.read()


def legivel(s, espera):
    return bool(select.select([s], [], [], espera)[0])


def enviar_chunked_ate_resposta(s, dados, pedaco=500):
    """Envia em chunks e, antes de cada um, vê se o servidor já respondeu. Devolve os bytes enviados."""
    enviados = 0
    for i in range(0, len(dados), pedaco):
        if legivel(s, 0.05):
            return enviados
        parte = dados[i:i + pedaco]
        s.sendall(f"{len(parte):X}\r\n".encode() + parte + b"\r\n")
        enviados += len(parte)
    if not legivel(s, 2):
        s.sendall(b"0\r\n\r\n")
    return enviados


def detalhe(corpo):
    dados = json.loads(corpo)
    assert set(dados) == {"detail"} and set(dados["detail"]) == {"codigo", "mensagem"}, dados
    return dados["detail"]


def sem_vazamento(corpo, ambiente):
    texto = corpo.decode("utf-8", errors="replace")
    for proibido in (str(ambiente["dados"]), str(ambiente["dados"]).replace("\\", "\\\\"),
                     "Traceback", "Errno", "sqlite3", "OperationalError", ".parcial-", "runs"):
        assert proibido not in texto, f"vazou {proibido!r}: {texto}"


def nada_gravado(ambiente):
    assert conferir_invariante(ambiente["settings"]) == (set(), [], [])


# --- 1, 2, 3: POST válido, GET pela Location, GET inexistente -----------------------------------

def test_post_valido_get_pela_location_e_get_inexistente(servidores, ambiente):
    servidor = subir(servidores, ambiente, "valido")

    status, headers, corpo = postar(servidor, corpo_valido())
    assert status == 201, corpo
    criado = json.loads(corpo)
    assert headers["location"] == f"/api/uploads/{criado['id']}"
    assert [a["tipo"] for a in criado["arquivos"]] == ["clientes", "produtos", "vendas"]

    status, _, corpo = requisitar(servidor, "GET", headers["location"])
    assert status == 200 and json.loads(corpo) == criado
    for tipo, conteudo in CSV.items():
        assert (ambiente["settings"].runs_dir / criado["id"] / "raw" / f"{tipo}.csv").read_bytes() == conteudo

    for upload_id in (str(uuid.uuid4()), "nao-e-uuid", str(uuid.uuid4()).upper()):
        status, _, corpo = requisitar(servidor, "GET", f"/api/uploads/{upload_id}")
        assert status == 404 and detalhe(corpo)["codigo"] == "upload_nao_encontrado"

    assert conferir_invariante(ambiente["settings"]) == ({criado["id"]}, [], [])
    encerrar_limpo(servidor)


# --- 4, 5: Content-Type e Content-Length --------------------------------------------------------

def test_content_type_incorreto_responde_415(servidores, ambiente):
    servidor = subir(servidores, ambiente, "tipo")
    for tipo in ("application/json", "text/csv", "application/x-www-form-urlencoded"):
        status, _, corpo = postar(servidor, b"{}", tipo=tipo)
        assert status == 415 and detalhe(corpo)["codigo"] == "tipo_de_midia_nao_suportado"
    nada_gravado(ambiente)
    encerrar_limpo(servidor)


@pytest.mark.parametrize("app", ["padrao", "fabrica"])
def test_content_length_acima_do_limite_responde_413_sem_esperar_o_corpo(servidores, ambiente, app):
    """Só os cabeçalhos são enviados: se o servidor esperasse o corpo, a resposta não viria."""
    servidor = subir(servidores, ambiente, f"cl_{app}", app=app)
    limite = 160 * 1024 * 1024 if app == "padrao" else LIMITE_CORPO

    s = socket_cru(servidor)
    try:
        inicio = time.monotonic()
        s.sendall(cabecalho([f"Content-Type: {TIPO_MULTIPART}", f"Content-Length: {limite + 1}"]))
        assert legivel(s, 5), "o servidor ficou esperando o corpo"
        status, headers, corpo = ler_resposta(s)
        assert time.monotonic() - inicio < 5
    finally:
        s.close()
    assert status == 413 and detalhe(corpo)["codigo"] == "corpo_grande_demais"
    assert headers.get("connection") == "close"
    nada_gravado(ambiente)
    encerrar_limpo(servidor)


# --- 6, 7: chunked, Content-Length falso e ausente ------------------------------------------------

def test_chunked_acima_do_limite_responde_413(servidores, ambiente):
    servidor = subir(servidores, ambiente, "chunked")
    # Multipart estruturalmente válido (para o parser não recusar antes por malformação),
    # com um arquivo enorme: só o limite do corpo, contado durante a leitura, pode barrá-lo.
    dados = multipart([("vendas", "vendas.csv", b"x" * (LIMITE_CORPO * 3))])

    s = socket_cru(servidor)
    try:
        s.sendall(cabecalho([f"Content-Type: {TIPO_MULTIPART}", "Transfer-Encoding: chunked"]))
        enviados = enviar_chunked_ate_resposta(s, dados)
        status, _, corpo = ler_resposta(s)
    finally:
        s.close()
    assert status == 413 and detalhe(corpo)["codigo"] == "corpo_grande_demais"
    assert enviados < len(dados)                       # a resposta veio antes do fim do envio
    nada_gravado(ambiente)
    esperar_ping(servidor)                             # continua atendendo
    encerrar_limpo(servidor)


def test_sem_content_length_os_bytes_reais_sao_contados(servidores, ambiente):
    """Chunked: dentro do limite → 201; multipart válido com cada arquivo dentro do limite
    individual, mas o total real acima do limite do corpo → 413 do corpo (não do arquivo)."""
    servidor = subir(servidores, ambiente, "sem_cl")

    def chunked(dados):
        s = socket_cru(servidor)
        try:
            s.sendall(cabecalho([f"Content-Type: {TIPO_MULTIPART}", "Transfer-Encoding: chunked"]))
            enviar_chunked_ate_resposta(s, dados)
            return ler_resposta(s)
        finally:
            s.close()

    status, _, corpo = chunked(corpo_valido())
    assert status == 201, corpo
    aceito = json.loads(corpo)["id"]

    grande = multipart([(t, f"{t}.csv", b"a" * 3000) for t in CSV])     # 3 × 3000 < 4000, total > 8000
    assert len(grande) > LIMITE_CORPO
    status, _, corpo = chunked(grande)
    assert status == 413 and detalhe(corpo)["codigo"] == "corpo_grande_demais"

    assert conferir_invariante(ambiente["settings"]) == ({aceito}, [], [])
    encerrar_limpo(servidor)


def test_content_length_menor_que_o_corpo_real_nunca_grava(servidores, ambiente):
    """O servidor HTTP (h11) entrega à aplicação só os bytes declarados e trata o excesso
    como uma requisição seguinte inválida. Respostas legítimas: o 400 do próprio Uvicorn
    ("Invalid HTTP request received.") ou o 400/422 da aplicação para o multipart truncado.
    Em nenhum caso o excesso vira parte do upload, e nada é gravado."""
    servidor = subir(servidores, ambiente, "cl_falso")
    dados = corpo_valido()

    s = socket_cru(servidor)
    try:
        s.sendall(cabecalho([f"Content-Type: {TIPO_MULTIPART}", "Content-Length: 200"]) + dados)
        status, _, corpo = ler_resposta(s)
    finally:
        s.close()
    assert status in (400, 422), corpo
    if corpo.startswith(b"{"):
        assert detalhe(corpo)["codigo"] in ("multipart_invalido", "campos_invalidos")
    else:
        assert corpo == b"Invalid HTTP request received."
    sem_vazamento(corpo, ambiente)
    time.sleep(0.5)
    nada_gravado(ambiente)
    esperar_ping(servidor)
    encerrar_limpo(servidor)


# --- 8: quarto arquivo e multipart malformado --------------------------------------------------

def test_quarto_arquivo_e_multipart_malformado_respondem_400(servidores, ambiente):
    servidor = subir(servidores, ambiente, "malformado")
    casos = [
        (multipart([(t, f"{t}.csv", c) for t, c in CSV.items()] + [("vendas", "x.csv", b"a\n")]), TIPO_MULTIPART),
        (corpo_valido(), "multipart/form-data"),                                    # sem boundary
        (f"--{FRONTEIRA}\r\nContent-Disposition: form-data; filename=\"v.csv\"\r\n\r\nx\r\n--{FRONTEIRA}--\r\n".encode(),
         TIPO_MULTIPART),                                                            # parte sem name
        (multipart([("comentario", None, b"oi")] + [(t, f"{t}.csv", c) for t, c in CSV.items()]),
         TIPO_MULTIPART),                                                            # campo de texto
    ]
    for dados, tipo in casos:
        status, _, corpo = postar(servidor, dados, tipo=tipo)
        assert status == 400 and detalhe(corpo)["codigo"] == "multipart_invalido", corpo
        sem_vazamento(corpo, ambiente)
    nada_gravado(ambiente)
    encerrar_limpo(servidor)


# --- 9: desconexão do cliente -----------------------------------------------------------------------

@pytest.mark.parametrize("modo", ["fechamento", "reset"])
def test_desconexao_no_meio_do_envio_nao_grava_e_o_servidor_segue(servidores, ambiente, modo):
    servidor = subir(servidores, ambiente, f"desconexao_{modo}")
    dados = corpo_valido()

    s = socket_cru(servidor)
    if modo == "reset":   # RST em vez de FIN (linger ligado com tempo 0)
        import struct
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if os.name == "nt" else "ii", 1, 0))
    s.sendall(cabecalho([f"Content-Type: {TIPO_MULTIPART}", f"Content-Length: {len(dados)}"])
              + dados[: len(dados) // 2])
    time.sleep(0.3)
    s.close()

    time.sleep(0.5)
    nada_gravado(ambiente)
    status, _, corpo = postar(servidor, corpo_valido("depois"))
    assert status == 201
    assert conferir_invariante(ambiente["settings"]) == ({json.loads(corpo)["id"]}, [], [])
    encerrar_limpo(servidor)


def test_cliente_que_desconecta_depois_de_enviar_tudo_nao_deixa_upload_incompleto(servidores, ambiente):
    """O corpo chegou inteiro: o servidor conclui o upload mesmo sem ninguém para ler o 201.
    O que importa é o invariante: ou nada, ou o upload completo."""
    servidor = subir(servidores, ambiente, "desconexao_final")
    dados = corpo_valido()
    s = socket_cru(servidor)
    s.sendall(cabecalho([f"Content-Type: {TIPO_MULTIPART}", f"Content-Length: {len(dados)}"]) + dados)
    s.close()

    fim = time.monotonic() + 10
    while time.monotonic() < fim and not conferir_invariante(ambiente["settings"])[0]:
        time.sleep(0.05)
    confirmados, orfas, parciais = conferir_invariante(ambiente["settings"])
    assert len(confirmados) == 1 and orfas == [] and parciais == []
    encerrar_limpo(servidor)


# --- 10: uploads simultâneos por conexões reais ------------------------------------------------------

def test_uploads_simultaneos_por_conexoes_reais(servidores, ambiente):
    servidor = subir(servidores, ambiente, "simultaneos")
    quantidade = 8
    largada = threading.Barrier(quantidade)
    resultados = [None] * quantidade

    def enviar(i):
        try:
            largada.wait(ESPERA)
            resultados[i] = postar(servidor, corpo_valido(f"real{i}"))
        except BaseException as erro:  # noqa: BLE001
            resultados[i] = erro

    threads = [threading.Thread(target=enviar, args=(i,)) for i in range(quantidade)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(ESPERA)
    assert not any(t.is_alive() for t in threads)

    assert all(isinstance(r, tuple) and r[0] == 201 for r in resultados), resultados
    ids = [json.loads(r[2])["id"] for r in resultados]
    assert len(set(ids)) == quantidade
    for i, upload_id in enumerate(ids):
        assert conteudo_confere(ambiente["settings"], upload_id, f"real{i}")
    assert conferir_invariante(ambiente["settings"]) == (set(ids), [], [])
    encerrar_limpo(servidor)


# --- 11: banco ocupado --------------------------------------------------------------------------

def test_banco_ocupado_responde_503_com_retry_after(servidores, ambiente):
    """O processo do teste segura o lock de escrita do app_meta.db temporário; o servidor
    (outro processo) espera o timeout padrão do registro e responde 503."""
    servidor = subir(servidores, ambiente, "ocupado")
    trava = sqlite3.connect(ambiente["settings"].banco_meta, autocommit=True)
    try:
        trava.execute("BEGIN IMMEDIATE")
        inicio = time.monotonic()
        status, headers, corpo = postar(servidor, corpo_valido("ocupado"))
        duracao = time.monotonic() - inicio

        # Leitura continua possível com o lock de escrita segurado (WAL)
        status_get, _, _ = requisitar(servidor, "GET", f"/api/uploads/{uuid.uuid4()}", timeout=3)
    finally:
        trava.execute("ROLLBACK")
        trava.close()

    assert status == 503, corpo
    assert detalhe(corpo)["codigo"] == "banco_ocupado"
    assert headers["retry-after"] == "5"
    assert 4.0 <= duracao < 15, duracao                    # esperou o timeout de 5 s, não travou
    assert status_get == 404
    sem_vazamento(corpo, ambiente)
    nada_gravado(ambiente)

    status, _, corpo = postar(servidor, corpo_valido("liberado"))
    assert status == 201
    encerrar_limpo(servidor)


# --- 12: falha de armazenamento ------------------------------------------------------------------

def test_falha_real_de_armazenamento_responde_500_sem_vazar_e_registra_no_log(servidores, ambiente):
    """Falha real, sem injeção: `runs` é um ARQUIVO, então a pasta do upload não pode ser criada."""
    def bloquear_runs(amb):
        amb["dados"].mkdir(parents=True)
        (amb["dados"] / "runs").write_bytes(b"isto deveria ser uma pasta")

    servidor = subir(servidores, ambiente, "armazenamento", preparar=bloquear_runs)
    status, _, corpo = postar(servidor, corpo_valido())

    assert status == 500, corpo
    assert detalhe(corpo)["codigo"] == "falha_armazenamento"
    sem_vazamento(corpo, ambiente)
    with sqlite3.connect(ambiente["settings"].banco_meta) as conn:
        assert conn.execute("SELECT count(*) FROM uploads").fetchone()[0] == 0
    assert (ambiente["dados"] / "runs").read_bytes() == b"isto deveria ser uma pasta"
    saida = encerrar_limpo(servidor)
    assert "upload: falha de armazenamento" in saida       # o detalhe ficou no log do servidor


# --- 13: encerramento limpo e sem órfãos --------------------------------------------------------------

def test_encerramento_limpo_sem_processos_orfaos(servidores, ambiente):
    servidor = subir(servidores, ambiente, "encerramento")
    postar(servidor, corpo_valido())
    saida = encerrar_limpo(servidor)

    import re
    pid = int(re.search(r"Started server process \[(\d+)\]", saida).group(1))
    assert f"Finished server process [{pid}]" in saida
    lista = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True,
                           text=True, timeout=ESPERA).stdout
    assert str(pid) not in lista, lista                     # o interpretador (não só o lançador) saiu
    assert servidor.processo.poll() == 0
