"""Upload sob concorrência e falhas reais (P4.3.4).

Tudo em `tmp_path`. Os testes de processo usam `spawn` (tests/auxiliares_upload.py).
O invariante conferido no fim de cada teste:
  - toda linha em `uploads` tem `runs/<id>/raw/` com os três arquivos completos, e
    tamanhos e hashes conferem;
  - nada fora disso é apresentado como upload: pastas sem linha (parciais ou
    órfãs) respondem 404 no GET.
"""
import asyncio
import functools
import hashlib
import io
import multiprocessing
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

import auxiliares_upload as aux
from api import upload as servico
from api.main import create_app
from api.meta.esquema import inicializar_banco_meta
from api.meta.repositorio import NaoEncontrado, buscar_upload
from api.routers import uploads as rota
from api.routers.uploads import LimitesUpload
from api.upload import ArquivoRecebido, ArquivoVazio, gravar_upload

ESPERA = 30.0
TIPOS = ("vendas", "clientes", "produtos")


# --- infraestrutura ------------------------------------------------------------------

@pytest.fixture
def meta(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    return settings_tmp


def linhas(settings):
    conn = sqlite3.connect(settings.banco_meta)
    try:
        uploads = [r[0] for r in conn.execute("SELECT id FROM uploads")]
        arquivos = conn.execute("SELECT upload_id, tipo, tamanho_bytes, sha256 FROM arquivos_upload").fetchall()
    finally:
        conn.close()
    return uploads, arquivos


def conferir_invariante(settings):
    """Linha ⇒ pasta completa e íntegra. Devolve (confirmados, orfas, parciais)."""
    uploads, arquivos = linhas(settings)
    por_upload = {}
    for upload_id, tipo, tamanho, sha in arquivos:
        por_upload.setdefault(upload_id, {})[tipo] = (tamanho, sha)
    for upload_id in uploads:
        raw = settings.runs_dir / upload_id / "raw"
        assert sorted(p.name for p in raw.iterdir()) == ["clientes.csv", "produtos.csv", "vendas.csv"]
        assert set(por_upload[upload_id]) == set(TIPOS)
        for tipo, (tamanho, sha) in por_upload[upload_id].items():
            dados = (raw / f"{tipo}.csv").read_bytes()
            assert (len(dados), hashlib.sha256(dados).hexdigest()) == (tamanho, sha)
    pastas = [p.name for p in settings.runs_dir.iterdir()] if settings.runs_dir.exists() else []
    parciais = [p for p in pastas if p.startswith(".parcial-")]
    orfas = [p for p in pastas if not p.startswith(".parcial-") and p not in uploads]
    return set(uploads), orfas, parciais


def conteudo_confere(settings, upload_id, marca):
    raw = settings.runs_dir / upload_id / "raw"
    return all((raw / f"{t}.csv").read_bytes() == c for t, c in aux.conteudos(marca).items())


def em_threads(funcao, quantidade):
    """Roda `funcao(i, largada)` em N threads com largada simultânea; devolve resultados ou exceções."""
    largada = threading.Barrier(quantidade)
    resultados = [None] * quantidade

    def alvo(i):
        try:
            resultados[i] = funcao(i, largada)
        except BaseException as erro:  # noqa: BLE001
            resultados[i] = erro

    threads = [threading.Thread(target=alvo, args=(i,)) for i in range(quantidade)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=ESPERA)
    assert not any(t.is_alive() for t in threads), "thread presa"
    return resultados


def arquivos_http(marca):
    return [(t, (f"{t}.csv", c, "text/csv")) for t, c in aux.conteudos(marca).items()]


def sem_vazamento(resposta, settings):
    texto = resposta.text
    for proibido in (str(settings.data_dir).replace("\\", "\\\\"), "Traceback", "Errno", "sqlite3",
                     "OperationalError", ".parcial-", "runs/"):
        assert proibido not in texto, f"vazou {proibido!r}: {texto}"


class LeitorBloqueante:
    """Entrega o 1º bloco, avisa `chegou` e só continua depois de `liberar`."""

    def __init__(self, dados, chegou, liberar):
        self._dados = io.BytesIO(dados)
        self._chegou, self._liberar = chegou, liberar
        self._primeiro = True

    def read(self, n):
        if not self._primeiro:
            self._chegou.set()
            assert self._liberar.wait(ESPERA), "liberação não veio"
        self._primeiro = False
        return self._dados.read(n)


# --- concorrência no serviço (threads) ---------------------------------------------------

def test_uploads_simultaneos_em_threads_tem_ids_e_pastas_independentes(meta):
    def gravar(i, largada):
        largada.wait(ESPERA)
        return gravar_upload(meta, aux.recebidos(f"t{i}")).upload.id

    ids = em_threads(gravar, 12)
    assert all(isinstance(i, str) for i in ids), ids
    assert len(set(ids)) == 12
    for i, upload_id in enumerate(ids):
        assert conteudo_confere(meta, upload_id, f"t{i}")      # ninguém sobrescreveu ninguém
    confirmados, orfas, parciais = conferir_invariante(meta)
    assert confirmados == set(ids) and orfas == [] and parciais == []


def test_falhas_de_outras_requisicoes_nao_removem_a_parcial_de_uma_em_andamento(meta):
    """A pausa no ÚLTIMO arquivo (vendas): clientes.csv e produtos.csv de A já estão fechados
    e poderiam ser apagados. (Pausar no primeiro deixaria o arquivo aberto, e o bloqueio do
    Windows esconderia uma limpeza indevida: foi o que a mutação revelou.)"""
    confirmado = gravar_upload(meta, aux.recebidos("ja-confirmado")).upload.id
    alheia = meta.runs_dir / f".parcial-{'0' * 8}-0000-4000-8000-{'0' * 12}"
    (alheia / "raw").mkdir(parents=True)
    (alheia / "raw" / "clientes.csv").write_bytes(b"de outra instancia")

    chegou, liberar = threading.Event(), threading.Event()
    marca_a = "em-andamento"
    arquivos_a = aux.recebidos(marca_a)
    arquivos_a[0] = ArquivoRecebido("vendas", "vendas.csv",
                                    LeitorBloqueante(aux.conteudos(marca_a)["vendas"], chegou, liberar))
    resultado_a = {}

    def gravar_a():
        resultado_a["upload"] = gravar_upload(meta, arquivos_a, tamanho_bloco=16)

    thread_a = threading.Thread(target=gravar_a)
    thread_a.start()
    try:
        assert chegou.wait(ESPERA)
        parcial_a = next(p for p in meta.runs_dir.iterdir()
                         if p.name.startswith(".parcial-") and p != alheia)
        fechados = {n: (parcial_a / "raw" / n).read_bytes() for n in ("clientes.csv", "produtos.csv")}
        antes = sorted(p.name for p in (parcial_a / "raw").iterdir())

        # Três requisições falham enquanto A está no meio da cópia
        with pytest.raises(ArquivoVazio):
            gravar_upload(meta, aux.recebidos("b") [:2] + [ArquivoRecebido("produtos", "p.csv", io.BytesIO(b""))])
        leitor_ruim = aux.recebidos("c")
        leitor_ruim[0] = ArquivoRecebido("vendas", "v.csv", aux.recebidos("c")[0].conteudo)
        with pytest.raises(servico.ArquivoGrandeDemais):
            gravar_upload(meta, leitor_ruim, limite_arquivo=10)
        with pytest.raises(servico.ExtensaoInvalida):
            gravar_upload(meta, [ArquivoRecebido(t, "x.txt", io.BytesIO(b"a")) for t in TIPOS])

        assert parcial_a.is_dir()
        assert sorted(p.name for p in (parcial_a / "raw").iterdir()) == antes
        assert {n: (parcial_a / "raw" / n).read_bytes() for n in fechados} == fechados
        assert conteudo_confere(meta, confirmado, "ja-confirmado")
        assert (alheia / "raw" / "clientes.csv").read_bytes() == b"de outra instancia"
    finally:
        liberar.set()
        thread_a.join(ESPERA)

    upload_id = resultado_a["upload"].upload.id
    assert conteudo_confere(meta, upload_id, marca_a)
    confirmados, orfas, parciais = conferir_invariante(meta)
    assert confirmados == {confirmado, upload_id} and orfas == [] and parciais == [alheia.name]


def test_banco_ocupado_por_pouco_tempo_todas_esperam_e_passam(meta):
    trava = sqlite3.connect(meta.banco_meta, autocommit=True, check_same_thread=False)
    trava.execute("BEGIN IMMEDIATE")
    liberador = threading.Timer(0.5, lambda: trava.execute("ROLLBACK"))
    liberador.start()
    try:
        def gravar(i, largada):
            largada.wait(ESPERA)
            return gravar_upload(meta, aux.recebidos(f"espera{i}")).upload.id

        ids = em_threads(gravar, 4)
    finally:
        liberador.join(ESPERA)
        trava.close()
    assert all(isinstance(i, str) for i in ids), ids
    assert conferir_invariante(meta)[0] == set(ids)


def test_banco_ocupado_alem_do_timeout_todas_falham_sem_deixar_resto(meta):
    trava = sqlite3.connect(meta.banco_meta, autocommit=True)
    trava.execute("BEGIN IMMEDIATE")
    try:
        def gravar(i, largada):
            largada.wait(ESPERA)
            return gravar_upload(meta, aux.recebidos(f"timeout{i}"), timeout=0.2)

        resultados = em_threads(gravar, 4)
    finally:
        trava.execute("ROLLBACK")
        trava.close()
    assert all(isinstance(r, sqlite3.OperationalError) for r in resultados), resultados
    assert conferir_invariante(meta) == (set(), [], [])
    # Sem lock preso: o próximo upload passa
    assert gravar_upload(meta, aux.recebidos("depois"), timeout=2).upload.estado == "recebida"


# --- concorrência entre processos -------------------------------------------------------

@pytest.fixture
def processos():
    criados = []
    yield criados
    for p in criados:
        if p.is_alive():
            p.kill()
        p.join(timeout=10)
    assert not any(p.is_alive() for p in criados)


def test_processos_simultaneos_gravam_sem_conflito(meta, processos):
    ctx = multiprocessing.get_context("spawn")
    largada = ctx.Barrier(4)
    filas = {}
    for n in range(4):
        nome = f"P{n}"
        filas[nome] = ctx.Queue()
        p = ctx.Process(target=aux.filho_grava_varios, args=(nome, str(meta.data_dir), filas[nome], largada, 5))
        processos.append(p)
        p.start()

    mensagens = {nome: fila.get(timeout=60) for nome, fila in filas.items()}
    for p in processos:
        p.join(timeout=ESPERA)
        assert p.exitcode == 0

    assert all(m["erro"] is None for m in mensagens.values()), mensagens
    resultados = [r for m in mensagens.values() for r in m["resultados"]]
    assert len(resultados) == 20
    assert len({r["id"] for r in resultados}) == 20
    for r in resultados:
        assert conteudo_confere(meta, r["id"], r["marca"])
        assert r["sha"] == {t: hashlib.sha256(c).hexdigest() for t, c in aux.conteudos(r["marca"]).items()}
    confirmados, orfas, parciais = conferir_invariante(meta)
    assert confirmados == {r["id"] for r in resultados} and orfas == [] and parciais == []


# Ponto de morte → (linha existe?, sobra esperada no disco)
MORTES = {
    "copia": (False, "parcial"),
    "fsync": (False, "parcial"),
    "na_remocao": (False, "parcial"),
    "antes_do_registro": (False, "orfa"),
    "dentro_da_transacao": (False, "orfa"),
    "depois_do_commit": (True, "confirmada"),
}


@pytest.mark.parametrize("ponto", list(MORTES))
def test_processo_morto_em_cada_fase_nunca_deixa_upload_incompleto_valido(meta, processos, ponto):
    ctx = multiprocessing.get_context("spawn")
    fila = ctx.Queue()
    p = ctx.Process(target=aux.filho_morre_em, args=(str(meta.data_dir), ponto, fila))
    processos.append(p)
    p.start()
    mensagem = fila.get(timeout=60)
    p.join(timeout=ESPERA)

    assert mensagem["evento"] == "morrendo", mensagem
    assert p.exitcode == aux.CODIGO_MORTE
    confirmados, orfas, parciais = conferir_invariante(meta)
    tem_linha, sobra = MORTES[ponto]

    if sobra == "parcial":
        assert confirmados == set() and orfas == [] and len(parciais) == 1
    elif sobra == "orfa":
        assert confirmados == set() and parciais == [] and orfas == [mensagem["upload_id"]]
    else:
        assert confirmados == {mensagem["upload_id"]} and orfas == [] and parciais == []

    # Pela API, só o upload confirmado aparece
    with TestClient(create_app(meta)) as cliente:
        for nome in orfas + parciais:
            resposta = cliente.get(f"/api/uploads/{nome}")
            assert resposta.status_code == 404
            sem_vazamento(resposta, meta)
        for upload_id in confirmados:
            assert cliente.get(f"/api/uploads/{upload_id}").status_code == 200
        # O banco não ficou travado nem corrompido pela morte
        assert cliente.post("/api/uploads", files=arquivos_http("depois")).status_code == 201

    conn = sqlite3.connect(meta.banco_meta)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()
    assert conferir_invariante(meta)[0] >= confirmados


# --- concorrência pela API -------------------------------------------------------------------

@pytest.fixture
def cliente(meta):
    with TestClient(create_app(meta)) as c:
        yield c


def test_posts_simultaneos_pela_api(cliente, meta):
    def postar(i, largada):
        largada.wait(ESPERA)
        return cliente.post("/api/uploads", files=arquivos_http(f"api{i}"))

    respostas = em_threads(postar, 8)
    assert all(getattr(r, "status_code", None) == 201 for r in respostas), respostas
    ids = [r.json()["id"] for r in respostas]
    assert len(set(ids)) == 8
    for i, upload_id in enumerate(ids):
        assert cliente.get(f"/api/uploads/{upload_id}").json() == respostas[i].json()
        assert conteudo_confere(meta, upload_id, f"api{i}")
    assert conferir_invariante(meta)[0] == set(ids)


def test_get_durante_upload_em_andamento_nao_mostra_o_upload_incompleto(cliente, meta, monkeypatch):
    """A pasta já foi renomeada para runs/<id>, mas o commit ainda não aconteceu: GET responde 404."""
    existente = cliente.post("/api/uploads", files=arquivos_http("antes")).json()["id"]
    chegou, liberar = threading.Event(), threading.Event()
    visto = {}
    registrar_real = servico.registrar_upload

    def registrar_pausado(s, a, *, upload_id, timeout):
        visto["id"] = upload_id
        chegou.set()
        assert liberar.wait(ESPERA)
        return registrar_real(s, a, upload_id=upload_id, timeout=timeout)

    monkeypatch.setattr(servico, "registrar_upload", registrar_pausado)
    resposta = {}
    thread = threading.Thread(target=lambda: resposta.update(
        r=cliente.post("/api/uploads", files=arquivos_http("pausado"))))
    thread.start()
    try:
        assert chegou.wait(ESPERA)
        em_andamento = visto["id"]
        assert (meta.runs_dir / em_andamento / "raw" / "vendas.csv").is_file()
        durante = cliente.get(f"/api/uploads/{em_andamento}")
        assert durante.status_code == 404
        sem_vazamento(durante, meta)
        assert cliente.get(f"/api/uploads/{existente}").status_code == 200
        assert cliente.get("/api/ping").status_code == 200        # o event loop não ficou preso
    finally:
        liberar.set()
        thread.join(ESPERA)

    assert resposta["r"].status_code == 201
    assert cliente.get(f"/api/uploads/{em_andamento}").status_code == 200
    assert conferir_invariante(meta)[0] == {existente, em_andamento}


def test_gets_em_massa_durante_uploads_so_veem_uploads_completos(cliente, meta):
    """Leitores consultam ids que ainda estão sendo gravados: só 404 ou 200 com o corpo completo."""
    ids_vistos, problemas = [], []
    parar = threading.Event()

    def candidatos():
        nomes = list(ids_vistos)
        try:
            nomes += [p.name for p in meta.runs_dir.iterdir()]   # inclui pastas ainda sem linha
        except FileNotFoundError:
            pass
        return nomes

    def leitor():
        try:
            while not parar.is_set():
                for upload_id in candidatos():
                    r = cliente.get(f"/api/uploads/{upload_id}")
                    if r.status_code == 200:
                        corpo = r.json()
                        if len(corpo["arquivos"]) != 3 or not (meta.runs_dir / upload_id / "raw").is_dir():
                            problemas.append(r.text)
                    elif r.status_code != 404:
                        problemas.append((r.status_code, r.text))
        except BaseException as erro:  # noqa: BLE001
            problemas.append(repr(erro))

    leitores = [threading.Thread(target=leitor) for _ in range(3)]
    for t in leitores:
        t.start()
    try:
        def postar(i, largada):
            largada.wait(ESPERA)
            r = cliente.post("/api/uploads", files=arquivos_http(f"massa{i}"))
            ids_vistos.append(r.json()["id"])
            return r.status_code

        status = em_threads(postar, 6)
    finally:
        parar.set()
        for t in leitores:
            t.join(ESPERA)
    assert status == [201] * 6
    assert problemas == []
    assert conferir_invariante(meta)[0] == set(ids_vistos)


def test_banco_ocupado_com_posts_simultaneos_responde_503_a_todos_sem_resto(cliente, meta, monkeypatch):
    monkeypatch.setattr(rota, "gravar_upload", functools.partial(rota.gravar_upload, timeout=0.2))
    trava = sqlite3.connect(meta.banco_meta, autocommit=True)
    trava.execute("BEGIN IMMEDIATE")
    try:
        def postar(i, largada):
            largada.wait(ESPERA)
            return cliente.post("/api/uploads", files=arquivos_http(f"ocupado{i}"))

        respostas = em_threads(postar, 4)
    finally:
        trava.execute("ROLLBACK")
        trava.close()
    assert [r.status_code for r in respostas] == [503] * 4
    for r in respostas:
        assert r.json()["detail"]["codigo"] == "banco_ocupado"
        sem_vazamento(r, meta)
    assert conferir_invariante(meta) == (set(), [], [])


# --- várias instâncias --------------------------------------------------------------------------

def test_instancias_com_diretorios_diferentes_sao_isoladas(settings_tmp, tmp_path):
    from api.config import Settings

    outro = Settings.para_diretorio(tmp_path / "outra_instancia")
    with TestClient(create_app(settings_tmp)) as a, TestClient(create_app(outro)) as b:
        upload_id = a.post("/api/uploads", files=arquivos_http("a")).json()["id"]
        assert a.get(f"/api/uploads/{upload_id}").status_code == 200
        assert b.get(f"/api/uploads/{upload_id}").status_code == 404
    assert not outro.runs_dir.exists()
    assert (settings_tmp.runs_dir / upload_id).is_dir()


def test_duas_instancias_no_mesmo_diretorio_gravam_ao_mesmo_tempo(meta):
    with TestClient(create_app(meta)) as a, TestClient(create_app(meta)) as b:
        def postar(i, largada):
            largada.wait(ESPERA)
            return (a if i % 2 else b).post("/api/uploads", files=arquivos_http(f"inst{i}"))

        respostas = em_threads(postar, 8)
        assert [r.status_code for r in respostas] == [201] * 8
        ids = {r.json()["id"] for r in respostas}
        assert len(ids) == 8
        for upload_id in ids:
            assert a.get(f"/api/uploads/{upload_id}").status_code == 200
            assert b.get(f"/api/uploads/{upload_id}").status_code == 200
    assert conferir_invariante(meta)[0] == ids


def test_limites_sao_por_instancia(meta):
    pequeno = LimitesUpload(corpo_total=100_000, por_arquivo=50, margem_disco=0)
    with TestClient(create_app(meta, limites=pequeno)) as a, TestClient(create_app(meta)) as b:
        assert a.post("/api/uploads", files=arquivos_http("lim")).status_code == 413
        assert b.post("/api/uploads", files=arquivos_http("lim")).status_code == 201


# --- falhas reais no caminho HTTP -----------------------------------------------------------------

def chamar_app(app, pedacos, *, desconectar=False, receive_falha=None):
    """Executa a aplicação inteira como ASGI, com um corpo entregue aos pedaços."""
    fronteira = "F"
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
             "scheme": "http", "path": "/api/uploads", "raw_path": b"/api/uploads", "root_path": "",
             "query_string": b"", "server": ("teste", 80), "client": ("teste", 1),
             "headers": [(b"host", b"teste"), (b"content-type", f"multipart/form-data; boundary={fronteira}".encode())]}
    fila = [{"type": "http.request", "body": p, "more_body": True} for p in pedacos]
    enviadas = []

    async def receive():
        if fila:
            return fila.pop(0)
        if receive_falha is not None:
            raise receive_falha
        if desconectar:
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(mensagem):
        enviadas.append(mensagem)

    try:
        asyncio.run(app(scope, receive, send))
        excecao = None
    except BaseException as erro:  # noqa: BLE001
        excecao = erro
    inicio = next((m for m in enviadas if m["type"] == "http.response.start"), None)
    corpo = b"".join(m.get("body", b"") for m in enviadas if m["type"] == "http.response.body")
    return (inicio["status"] if inicio else None), corpo, excecao


INICIO_MULTIPART = (b'--F\r\nContent-Disposition: form-data; name="vendas"; filename="vendas.csv"\r\n\r\n'
                    b"id_venda,valor\n1,2\n")


@pytest.mark.parametrize("modo", ["desconexao", "receive_falha"])
def test_leitura_do_corpo_interrompida_nao_grava_nada_nem_vaza(meta, modo):
    app = create_app(meta, inicializar_meta=False)
    falha = OSError(f"conexão perdida em {meta.data_dir}") if modo == "receive_falha" else None
    status, corpo, excecao = chamar_app(app, [INICIO_MULTIPART, b"2,3\n"],
                                        desconectar=modo == "desconexao", receive_falha=falha)
    assert status != 201
    if corpo:
        assert str(meta.data_dir).encode() not in corpo and b"Traceback" not in corpo
    assert conferir_invariante(meta) == (set(), [], [])


def test_fsync_falhando_pela_api_responde_500_sem_resto(cliente, meta, monkeypatch):
    def fsync_falha(fd):
        raise OSError(5, f"I/O error em {meta.data_dir}")

    monkeypatch.setattr(servico.os, "fsync", fsync_falha)
    r = cliente.post("/api/uploads", files=arquivos_http("fsync"))
    assert (r.status_code, r.json()["detail"]["codigo"]) == (500, "falha_armazenamento")
    sem_vazamento(r, meta)
    assert conferir_invariante(meta) == (set(), [], [])


def test_renomeacao_falhando_pela_api_responde_500_sem_resto(cliente, meta, monkeypatch):
    def rename_falha(a, b):
        raise OSError(5, f"rename falhou: {a} -> {b}")

    monkeypatch.setattr(servico.os, "rename", rename_falha)
    r = cliente.post("/api/uploads", files=arquivos_http("rename"))
    assert (r.status_code, r.json()["detail"]["codigo"]) == (500, "falha_armazenamento")
    sem_vazamento(r, meta)
    assert conferir_invariante(meta) == (set(), [], [])


def test_remocao_falhando_pela_api_mantem_o_erro_e_a_sobra_nunca_vira_upload(cliente, meta, monkeypatch):
    monkeypatch.setattr(servico, "ESPERA_DISCO", 0)

    def rmtree_preso(caminho):
        raise PermissionError(13, f"em uso: {caminho}")

    monkeypatch.setattr(servico.shutil, "rmtree", rmtree_preso)
    arquivos = arquivos_http("rm")
    arquivos[0] = ("vendas", ("vendas.csv", b"", "text/csv"))
    r = cliente.post("/api/uploads", files=arquivos)
    assert (r.status_code, r.json()["detail"]["codigo"]) == (422, "arquivo_vazio")
    sem_vazamento(r, meta)
    confirmados, orfas, parciais = conferir_invariante(meta)
    assert confirmados == set() and orfas == [] and len(parciais) == 1
    assert cliente.get(f"/api/uploads/{parciais[0]}").status_code == 404


def test_registro_ambiguo_com_consulta_impossivel_preserva_pasta_que_nunca_vira_upload(cliente, meta, monkeypatch):
    def registrar_falha(*a, **k):
        raise sqlite3.OperationalError(f"disk I/O error em {meta.banco_meta}")

    def buscar_falha(*a, **k):
        raise sqlite3.OperationalError("inacessível")

    monkeypatch.setattr(servico, "registrar_upload", registrar_falha)
    monkeypatch.setattr(servico, "buscar_upload", buscar_falha)
    r = cliente.post("/api/uploads", files=arquivos_http("ambiguo"))
    assert (r.status_code, r.json()["detail"]["codigo"]) == (500, "registro_indeterminado")
    sem_vazamento(r, meta)
    monkeypatch.undo()

    confirmados, orfas, parciais = conferir_invariante(meta)
    assert confirmados == set() and parciais == [] and len(orfas) == 1
    assert orfas[0] in r.json()["detail"]["mensagem"]                     # o cliente sabe o id
    assert sorted(p.name for p in (meta.runs_dir / orfas[0] / "raw").iterdir()) == [
        "clientes.csv", "produtos.csv", "vendas.csv"]                     # preservada, completa
    assert cliente.get(f"/api/uploads/{orfas[0]}").status_code == 404     # mas não é upload válido
    with pytest.raises(NaoEncontrado):
        buscar_upload(meta, orfas[0])


def test_registro_ambiguo_com_commit_feito_responde_201(cliente, meta, monkeypatch):
    registrar_real = servico.registrar_upload

    def commit_e_falha(s, a, *, upload_id, timeout):
        registrar_real(s, a, upload_id=upload_id, timeout=timeout)
        raise sqlite3.OperationalError("erro depois do commit (simulado)")

    monkeypatch.setattr(servico, "registrar_upload", commit_e_falha)
    r = cliente.post("/api/uploads", files=arquivos_http("commit"))
    assert r.status_code == 201
    assert cliente.get(r.headers["location"]).json() == r.json()
    assert conferir_invariante(meta)[0] == {r.json()["id"]}
