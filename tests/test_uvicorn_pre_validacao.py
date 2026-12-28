"""Pré-validação com Uvicorn real, sockets HTTP e processos independentes (P4.4.4).

Reaproveita a infraestrutura da Etapa 9.4 e da P4.3.5: a sentinela por teste
(`data_real_intocado`), o `ambiente` em tmp_path, o registro de processos que garante
que nenhum fica órfão (`servidores`), `subir`, `requisitar` e `encerrar_limpo`.

Os cenários de sobreposição usam uma `vendas.csv` maior (ensaio de alguns segundos) e
esperam a trava aparecer no app_meta.db temporário, em vez de depender de `sleep`.
"""
import hashlib
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import pytest

from test_upload_api import multipart
from test_uvicorn_meta import ambiente, data_real_intocado, servidores  # noqa: F401 (fixtures)
from test_uvicorn_upload import ESPERA, TIPO_MULTIPART, cabecalho, encerrar_limpo, requisitar, socket_cru, subir

HV = "id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda\n"
CLIENTES = "id_cliente,nome,cidade,estado\n" + "".join(f"{i},cliente {i},cidade {i % 7},sp\n" for i in range(1, 51))
PRODUTOS = "id_produto,nome_produto,categoria,preco_referencia\n" + "".join(
    f"{i},produto {i},categoria {i % 5},{i}.5\n" for i in range(1, 21))
PASSADO = ("2020-01-01T00:00:00.000Z", "2020-01-01T00:00:00.000Z", "2020-01-01T00:01:00.000Z")


def vendas(linhas):
    return HV + "".join(f"{i},{i % 50 + 1},{i % 20 + 1},{i % 4 + 1},{i % 90 + 1}.25,2024-0{i % 9 + 1}-1{i % 9}\n"
                        for i in range(1, linhas + 1))


PEQUENO = {"vendas": vendas(30), "clientes": CLIENTES, "produtos": PRODUTOS}
GRANDE = {"vendas": vendas(200_000), "clientes": CLIENTES, "produtos": PRODUTOS}  # ~6 MB: ensaio de alguns segundos


# --- auxiliares ----------------------------------------------------------------------------

def enviar(servidor, conteudos):
    corpo = multipart([(t, f"{t}.csv", c.encode()) for t, c in conteudos.items()])
    status, headers, resposta = requisitar(servidor, "POST", "/api/uploads", corpo, {"Content-Type": TIPO_MULTIPART})
    assert status == 201, resposta
    return json.loads(resposta)["id"]


def pre_validar(servidor, upload_id, timeout=ESPERA * 2):
    return requisitar(servidor, "POST", f"/api/uploads/{upload_id}/pre-validacao", timeout=timeout)


def consultar(servidor, upload_id):
    status, _, corpo = requisitar(servidor, "GET", f"/api/uploads/{upload_id}")
    assert status == 200, corpo
    return json.loads(corpo)


def detalhe(corpo):
    return json.loads(corpo)["detail"]


def sem_vazamento(corpo, ambiente):
    texto = corpo.decode("utf-8", errors="replace")
    for proibido in (str(ambiente["dados"]), str(ambiente["dados"]).replace("\\", "\\\\"), "Traceback",
                     "Errno", "sqlite3", ".pre-", "runs", "ensaio.db"):
        assert proibido not in texto, f"vazou {proibido!r}: {texto}"


@pytest.fixture
def cru(ambiente):
    conexoes = []

    def abrir():
        conn = sqlite3.connect(ambiente["settings"].banco_meta, autocommit=True, timeout=5)
        conn.row_factory = sqlite3.Row
        conexoes.append(conn)
        return conn

    yield abrir
    for conn in conexoes:
        conn.close()


def esperar(condicao, limite=ESPERA, passo=0.05):
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(passo)
    # consulta final: se o processo ficou congelado (ex.: Modern Standby) e o prazo
    # venceu sem nova consulta, quem decide é a condição, não o relógio (P4.5.7)
    return condicao()


def trava(conn):
    linha = conn.execute("SELECT operacao, referencia, expira_em FROM trava WHERE id = 1").fetchone()
    return None if linha is None else dict(linha)


def estado(conn, upload_id):
    return conn.execute("SELECT estado FROM uploads WHERE id = ?", (upload_id,)).fetchone()[0]


def areas(ambiente, upload_id):
    pasta = Path(ambiente["settings"].runs_dir) / upload_id
    return [p for p in pasta.iterdir() if p.name.startswith(".pre-")]


def retrato_raw(ambiente, upload_id):
    """Originais do upload: nome → (tamanho, mtime_ns, sha256). Critério 3 da P4.4."""
    pasta = Path(ambiente["settings"].runs_dir) / upload_id / "raw"
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(pasta.iterdir())}


def em_segundo_plano(funcao):
    saida = {}

    def rodar():
        try:
            saida["r"] = funcao()
        except BaseException as erro:  # noqa: BLE001
            saida["r"] = erro

    thread = threading.Thread(target=rodar)
    thread.start()
    return thread, saida


# --- 1. ponta a ponta ----------------------------------------------------------------------

def test_ponta_a_ponta_aprovado_consulta_e_repeticao(servidores, ambiente, cru):
    servidor = subir(servidores, ambiente, "aprovado")
    upload_id = enviar(servidor, PEQUENO)

    status, _, corpo = pre_validar(servidor, upload_id)

    assert status == 200, corpo
    resposta = json.loads(corpo)
    assert resposta["upload"]["estado"] == "pre_validada"
    assert resposta["upload"]["pre_lidas"] == 30 == resposta["upload"]["pre_aprovadas"]
    assert consultar(servidor, upload_id) == resposta["upload"]
    status, _, corpo = pre_validar(servidor, upload_id)
    assert status == 409 and detalhe(corpo)["codigo"] == "estado_invalido"
    assert trava(cru()) is None and areas(ambiente, upload_id) == []
    encerrar_limpo(servidor)


def test_conteudo_invalido_responde_422_e_descarta(servidores, ambiente, cru):
    servidor = subir(servidores, ambiente, "reprovado")
    upload_id = enviar(servidor, {**PEQUENO, "vendas": HV})

    status, headers, corpo = pre_validar(servidor, upload_id)

    assert status == 422, corpo
    assert headers["location"] == f"/api/uploads/{upload_id}"
    info = detalhe(corpo)
    assert info["codigo"] == "pre_validacao_falhou"
    assert [e["codigo"] for e in info["erros"]] == ["sem_vendas_aprovadas"]
    sem_vazamento(corpo, ambiente)
    consulta = consultar(servidor, upload_id)
    assert (consulta["estado"], consulta["motivo_descarte"]) == ("descartada", "pre_validacao_falhou")
    assert trava(cru()) is None
    encerrar_limpo(servidor)


def test_404_e_arquivos_alterados_por_http_real(servidores, ambiente, cru):
    servidor = subir(servidores, ambiente, "erros")
    status, _, corpo = pre_validar(servidor, str(uuid.uuid4()))
    assert status == 404 and detalhe(corpo)["codigo"] == "upload_nao_encontrado"

    upload_id = enviar(servidor, PEQUENO)
    arquivo = Path(ambiente["settings"].runs_dir) / upload_id / "raw" / "produtos.csv"
    arquivo.write_bytes(arquivo.read_bytes().replace(b"produto 1,", b"PRODUTO 1,"))

    status, _, corpo = pre_validar(servidor, upload_id)

    assert status == 409 and detalhe(corpo)["codigo"] == "arquivos_alterados"
    sem_vazamento(corpo, ambiente)
    assert estado(cru(), upload_id) == "recebida" and trava(cru()) is None
    encerrar_limpo(servidor)


# --- 2. processos concorrentes no mesmo diretório de dados ---------------------------------

def test_dois_processos_pre_validando_o_mesmo_upload_tem_um_unico_200(servidores, ambiente, cru):
    a = subir(servidores, ambiente, "a", limites=False)
    b = subir(servidores, ambiente, "b", limites=False)
    upload_id = enviar(a, GRANDE)
    largada = threading.Barrier(2)
    resultados = {}

    def pedir(nome, servidor):
        largada.wait(ESPERA)
        resultados[nome] = pre_validar(servidor, upload_id)

    threads = [threading.Thread(target=pedir, args=(n, s)) for n, s in (("a", a), ("b", b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(ESPERA * 2)
    assert not any(t.is_alive() for t in threads)

    codigos = sorted(r[0] for r in resultados.values())
    assert codigos == [200, 409], resultados
    recusado = next(r for r in resultados.values() if r[0] == 409)
    assert detalhe(recusado[2])["codigo"] in {"operacao_em_andamento", "estado_invalido"}
    assert estado(cru(), upload_id) == "pre_validada" and trava(cru()) is None
    encerrar_limpo(a)
    encerrar_limpo(b)


def test_ensaio_em_um_processo_bloqueia_a_pre_validacao_no_outro(servidores, ambiente, cru):
    a = subir(servidores, ambiente, "a", limites=False)
    b = subir(servidores, ambiente, "b", limites=False)
    grande, pequeno = enviar(a, GRANDE), enviar(b, PEQUENO)
    conn = cru()

    thread, saida = em_segundo_plano(lambda: pre_validar(a, grande))
    assert esperar(lambda: (trava(conn) or {}).get("referencia") == grande), "o ensaio não começou"
    assert trava(conn)["operacao"] == "pre_validacao"

    status, headers, corpo = pre_validar(b, pequeno)
    assert status == 409 and detalhe(corpo)["codigo"] == "operacao_em_andamento"
    assert headers["retry-after"] == "5"
    # o servidor do outro processo continua atendendo consultas e RECEBENDO uploads (L2)
    assert consultar(b, grande)["estado"] == "recebida"
    inicio = time.monotonic()
    novo = enviar(b, PEQUENO)
    assert time.monotonic() - inicio < 5
    assert (trava(conn) or {}).get("referencia") == grande  # o ensaio ainda estava em curso
    assert estado(conn, novo) == "recebida"

    thread.join(ESPERA * 2)
    assert saida["r"][0] == 200, saida
    assert pre_validar(b, pequeno)[0] == 200
    encerrar_limpo(a)
    encerrar_limpo(b)


# --- 3. falhas reais no meio do ensaio ------------------------------------------------------

def test_cliente_que_desconecta_durante_o_ensaio_nao_interrompe_o_desfecho(servidores, ambiente, cru):
    servidor = subir(servidores, ambiente, "desconexao", limites=False)
    upload_id = enviar(servidor, GRANDE)
    antes = retrato_raw(ambiente, upload_id)
    conn = cru()

    s = socket_cru(servidor)
    s.sendall(cabecalho(["Content-Length: 0"], caminho=f"/api/uploads/{upload_id}/pre-validacao"))
    assert esperar(lambda: trava(conn) is not None), "o ensaio não começou"
    s.close()  # o cliente desiste no meio

    # o ensaio segue na thread do servidor e confirma o desfecho normalmente
    assert esperar(lambda: estado(conn, upload_id) == "pre_validada", limite=ESPERA * 2)
    assert esperar(lambda: trava(conn) is None)
    assert esperar(lambda: areas(ambiente, upload_id) == [])
    assert retrato_raw(ambiente, upload_id) == antes
    assert requisitar(servidor, "GET", "/api/ping")[0] == 200
    encerrar_limpo(servidor)


def test_processo_morto_no_meio_do_ensaio_preserva_recebida(servidores, ambiente, cru):
    a = subir(servidores, ambiente, "morre", limites=False)
    b = subir(servidores, ambiente, "sobrevive", limites=False)
    upload_id = enviar(a, GRANDE)
    antes = retrato_raw(ambiente, upload_id)
    conn = cru()

    thread, saida = em_segundo_plano(lambda: pre_validar(a, upload_id))
    assert esperar(lambda: trava(conn) is not None and areas(ambiente, upload_id)), "o ensaio não começou"
    a.processo.kill()
    a.processo.wait(timeout=ESPERA)
    thread.join(ESPERA)
    assert isinstance(saida["r"], OSError) or saida["r"][0] >= 500, saida  # conexão caiu

    # nada foi confirmado: upload intacto; a trava do morto continua até expirar
    assert estado(conn, upload_id) == "recebida"
    assert conn.execute("SELECT pre_lidas, motivo_descarte FROM uploads WHERE id = ?",
                        (upload_id,)).fetchone()[:] == (None, None)
    assert trava(conn)["referencia"] == upload_id
    assert retrato_raw(ambiente, upload_id) == antes  # originais intactos depois do kill
    sobra = areas(ambiente, upload_id)
    assert sobra  # a área do morto fica como lixo inofensivo (retenção, fora desta etapa)

    status, _, corpo = pre_validar(b, upload_id)
    assert status == 409 and detalhe(corpo)["codigo"] == "operacao_em_andamento"

    # o prazo (60 s) vence: simulado no banco temporário, para o teste não esperar
    conn.execute("UPDATE trava SET adquirida_em = ?, renovada_em = ?, expira_em = ?", PASSADO)
    status, _, corpo = pre_validar(b, upload_id)
    assert status == 200, corpo
    assert estado(conn, upload_id) == "pre_validada" and trava(conn) is None
    assert areas(ambiente, upload_id) == sobra  # a nova tentativa usou e removeu a própria área
    assert retrato_raw(ambiente, upload_id) == antes
    encerrar_limpo(b)
