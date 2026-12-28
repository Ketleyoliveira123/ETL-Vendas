"""Testes da trava global (api/meta/trava.py) — P4.2, Etapa 5.

Bancos só em `tmp_path`. Concorrência real com threads, cada uma com as próprias
conexões. Os cenários com processos independentes (P1–P9) ficam para a Etapa 8.
Prazos curtos (décimos de segundo) para os testes de expiração e renovação.
"""
import math
import os
import sqlite3
import threading
import time
import uuid
from datetime import timedelta

import pytest

from api.meta import conexao
from api.meta.conexao import agora_utc, ler_data
from api.meta.esquema import inicializar_banco_meta
from api.meta.trava import ConfigTrava, Trava, TravaOcupada, TravaPerdida, adquirir

INST_A = str(uuid.uuid4())
INST_B = str(uuid.uuid4())
RAPIDA = ConfigTrava(prazo_s=0.6, renovacao_s=0.15, timeout_aquisicao_s=0.3)
SEM_EXPIRAR = ConfigTrava(prazo_s=30, renovacao_s=10, timeout_aquisicao_s=0.3)


# --- infraestrutura ------------------------------------------------------------------

@pytest.fixture
def meta(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    return settings_tmp


@pytest.fixture
def cru(meta):
    conn = sqlite3.connect(meta.banco_meta, autocommit=True, timeout=5)
    conn.row_factory = sqlite3.Row
    yield conn
    if conn.in_transaction:
        conn.execute("ROLLBACK")
    conn.close()


@pytest.fixture
def pegar(meta):
    """`adquirir` que registra as travas para encerrar a renovação ao fim do teste."""
    criadas = []

    def _pegar(operacao="execucao", referencia=None, *, instancia=INST_A, config=SEM_EXPIRAR, **extra):
        if referencia is None and operacao != "retencao":
            referencia = str(uuid.uuid4())
        trava = adquirir(meta, operacao, referencia, instancia=instancia, config=config, **extra)
        criadas.append(trava)
        return trava

    yield _pegar
    for trava in criadas:
        trava._encerrar_renovacao()


@pytest.fixture(autouse=True)
def sem_threads_de_renovacao_sobrando():
    yield
    vivas = [t.name for t in threading.enumerate() if t.name.startswith("renovacao-trava") and t.is_alive()]
    assert vivas == [], f"threads de renovação ainda vivas: {vivas}"


def linha_trava(cru):
    linha = cru.execute("SELECT * FROM trava WHERE id = 1").fetchone()
    return None if linha is None else dict(linha)


def contagem(cru, tabela):
    return cru.execute(f"SELECT count(*) FROM {tabela}").fetchone()[0]


def inserir_upload(conn):
    uid, agora = str(uuid.uuid4()), agora_utc()
    conn.execute("INSERT INTO uploads (id, estado, criado_em, atualizado_em) VALUES (?, 'recebida', ?, ?)",
                 (uid, agora, agora))
    return uid


def esperar(condicao, limite=5.0, passo=0.02):
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(passo)
    return condicao()


def silenciar_renovacao(trava):
    """O dono acha que renova, mas não renova: simula uma instância congelada sem saber."""
    trava._renovar = lambda: None


def tomar_depois_de_expirar(trava_antiga, pegar):
    esperar(lambda: trava_antiga.expira_em <= agora_utc(), limite=trava_antiga.config.prazo_s + 2)
    time.sleep(0.01)
    return pegar(instancia=INST_B, config=SEM_EXPIRAR)


# --- ConfigTrava ---------------------------------------------------------------------

def test_config_padrao_aprovada():
    config = ConfigTrava()
    assert (config.prazo_s, config.renovacao_s, config.timeout_aquisicao_s) == (60, 15, 1.0)


@pytest.mark.parametrize("campos, erro", [
    ({"prazo_s": 0}, ValueError),
    ({"prazo_s": -1}, ValueError),
    ({"prazo_s": math.inf}, ValueError),
    ({"prazo_s": math.nan}, ValueError),
    ({"prazo_s": 0.0005, "renovacao_s": 0.0001}, ValueError),
    ({"renovacao_s": 60}, ValueError),
    ({"renovacao_s": 61}, ValueError),
    ({"renovacao_s": 0}, ValueError),
    ({"timeout_aquisicao_s": 0}, ValueError),
    ({"timeout_aquisicao_s": -0.5}, ValueError),
    ({"prazo_s": "60"}, TypeError),
    ({"prazo_s": True}, TypeError),
    ({"timeout_aquisicao_s": None}, TypeError),
])
def test_config_invalida_e_recusada(campos, erro):
    with pytest.raises(erro):
        ConfigTrava(**campos)


def test_config_e_imutavel():
    with pytest.raises(AttributeError):
        ConfigTrava().prazo_s = 1


# --- aquisição ---------------------------------------------------------------------------

def test_aquisicao_grava_a_linha_completa(pegar, cru):
    referencia = str(uuid.uuid4())
    trava = pegar("execucao", referencia)

    linha = linha_trava(cru)
    assert linha["token"] == trava.token and str(uuid.UUID(trava.token)) == trava.token
    assert uuid.UUID(trava.token).version == 4
    assert (linha["operacao"], linha["referencia"]) == ("execucao", referencia)
    assert (linha["instancia"], linha["pid"]) == (INST_A, os.getpid())
    assert linha["adquirida_em"] == linha["renovada_em"] == trava.adquirida_em
    assert ler_data(linha["expira_em"]) - ler_data(linha["adquirida_em"]) == timedelta(seconds=SEM_EXPIRAR.prazo_s)
    assert not trava.perdida.is_set() and not trava.liberada
    trava.liberar()


def test_cada_aquisicao_gera_token_novo(pegar):
    tokens = set()
    for _ in range(3):
        trava = pegar()
        tokens.add(trava.token)
        trava.liberar()
    assert len(tokens) == 3


def test_retencao_nao_exige_referencia(pegar, cru):
    trava = pegar("retencao", None)
    assert linha_trava(cru)["referencia"] is None
    trava.liberar()


def test_segunda_aquisicao_com_trava_viva_e_recusada_na_hora(pegar, cru):
    primeira = pegar("pre_validacao")
    antes = linha_trava(cru)

    inicio = time.monotonic()
    with pytest.raises(TravaOcupada) as info:
        pegar(instancia=INST_B)
    assert time.monotonic() - inicio < 0.5, "a pré-checagem por leitura deve recusar sem esperar lock"

    assert info.value.ocupante["operacao"] == "pre_validacao"
    assert info.value.ocupante["referencia"] == primeira.referencia
    assert linha_trava(cru) == antes
    primeira.liberar()


def test_trava_viva_e_recusada_sem_pedir_lock_mesmo_com_escritor_ativo(pegar, cru):
    """§6.2: a pré-checagem é só leitura (WAL): não espera o lock de escrita de ninguém."""
    trava = pegar()
    cru.execute("BEGIN IMMEDIATE")  # outro escritor segura o lock (ex.: um upload em gravação)
    try:
        inicio = time.monotonic()
        with pytest.raises(TravaOcupada) as info:
            pegar(instancia=INST_B, config=ConfigTrava(prazo_s=30, renovacao_s=10, timeout_aquisicao_s=1.0))
        decorrido = time.monotonic() - inicio
    finally:
        cru.execute("ROLLBACK")

    assert decorrido < 0.5
    assert info.value.ocupante is not None and info.value.ocupante["referencia"] == trava.referencia
    trava.liberar()


def test_depois_de_liberar_outra_instancia_adquire(pegar, cru):
    pegar().liberar()
    segunda = pegar(instancia=INST_B)
    assert linha_trava(cru)["instancia"] == INST_B
    segunda.liberar()


def test_lock_de_escrita_ocupado_gera_409_no_timeout_de_1s(meta, cru):
    """Timeout aprovado (1 s, config padrão): alguém segura o lock de escrita do app_meta."""
    cru.execute("BEGIN IMMEDIATE")
    inicio = time.monotonic()
    with pytest.raises(TravaOcupada) as info:
        adquirir(meta, "execucao", str(uuid.uuid4()), instancia=INST_A)
    decorrido = time.monotonic() - inicio
    cru.execute("ROLLBACK")

    assert 0.9 <= decorrido < 2.5
    assert info.value.ocupante is None
    assert isinstance(info.value.__cause__, sqlite3.OperationalError)
    assert linha_trava(cru) is None


def test_trava_expirada_de_outra_instancia_e_substituida(pegar, cru):
    velha = str(uuid.uuid4())
    cru.execute(
        "INSERT INTO trava VALUES (1, ?, 'pre_validacao', 'x', ?, 99, "
        "'2020-01-01T00:00:00.000Z', '2020-01-01T00:00:00.000Z', '2020-01-01T00:01:00.000Z')",
        (velha, INST_B),
    )
    trava = pegar()
    linha = linha_trava(cru)
    assert linha["token"] == trava.token != velha
    assert contagem(cru, "trava") == 1
    trava.liberar()


@pytest.mark.parametrize("operacao, referencia, instancia", [
    pytest.param("deploy", "x", INST_A, id="operacao_desconhecida"),
    pytest.param("execucao", None, INST_A, id="execucao_sem_referencia"),
    pytest.param("retencao", None, "instancia-invalida", id="instancia_nao_uuid"),
    pytest.param("retencao", None, INST_A.upper(), id="instancia_maiuscula"),
])
def test_dados_invalidos_sao_barrados_pelos_checks(meta, cru, operacao, referencia, instancia):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        adquirir(meta, operacao, referencia, instancia=instancia, config=SEM_EXPIRAR)
    assert linha_trava(cru) is None


def test_ao_adquirir_roda_na_mesma_transacao(pegar, cru):
    vistos = []

    def ao_adquirir(conn):
        vistos.append(conn.execute("SELECT token FROM trava").fetchone()[0])
        vistos.append(conn.in_transaction)
        inserir_upload(conn)

    trava = pegar(ao_adquirir=ao_adquirir)
    assert vistos == [trava.token, True]
    assert contagem(cru, "uploads") == 1
    trava.liberar()


def test_erro_no_ao_adquirir_desfaz_tudo_e_preserva_a_excecao(meta, cru):
    class Falhou(Exception):
        pass

    def ao_adquirir(conn):
        inserir_upload(conn)
        raise Falhou("callback falhou")

    with pytest.raises(Falhou, match="callback falhou"):
        adquirir(meta, "retencao", None, instancia=INST_A, config=SEM_EXPIRAR, ao_adquirir=ao_adquirir)

    assert linha_trava(cru) is None
    assert contagem(cru, "uploads") == 0


def test_erro_na_aquisicao_nao_substitui_trava_expirada_existente(meta, cru):
    """A trava expirada só é apagada se a nova for gravada (mesma transação)."""
    cru.execute(
        "INSERT INTO trava VALUES (1, ?, 'retencao', NULL, ?, 99, "
        "'2020-01-01T00:00:00.000Z', '2020-01-01T00:00:00.000Z', '2020-01-01T00:01:00.000Z')",
        (str(uuid.uuid4()), INST_B),
    )
    antes = linha_trava(cru)
    with pytest.raises(sqlite3.IntegrityError):
        adquirir(meta, "deploy", "x", instancia=INST_A, config=SEM_EXPIRAR)
    assert linha_trava(cru) == antes


def test_concorrencia_8_threads_exatamente_uma_adquire(meta, cru):
    barreira = threading.Barrier(8)
    resultados = []
    config = ConfigTrava(prazo_s=10, renovacao_s=2, timeout_aquisicao_s=1.0)

    def disputar(i):
        instancia = str(uuid.uuid4())
        barreira.wait()
        try:
            resultados.append(adquirir(meta, "execucao", str(uuid.uuid4()), instancia=instancia, config=config))
        except TravaOcupada as erro:
            resultados.append(erro)

    threads = [threading.Thread(target=disputar, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    vencedoras = [r for r in resultados if isinstance(r, Trava)]
    assert len(resultados) == 8
    assert len(vencedoras) == 1
    assert all(isinstance(r, TravaOcupada) for r in resultados if r not in vencedoras)
    assert linha_trava(cru)["token"] == vencedoras[0].token
    vencedoras[0].liberar()


# --- renovação ------------------------------------------------------------------------------

def test_renovacao_automatica_mantem_a_trava_por_3_prazos(pegar, cru):
    trava = pegar(config=RAPIDA)
    primeira_expiracao = linha_trava(cru)["expira_em"]

    fim = time.monotonic() + 3 * RAPIDA.prazo_s
    while time.monotonic() < fim:
        with pytest.raises(TravaOcupada):
            pegar(instancia=INST_B, config=RAPIDA)
        time.sleep(0.1)

    trava.verificar()
    assert not trava.perdida.is_set()
    assert linha_trava(cru)["expira_em"] > primeira_expiracao
    assert linha_trava(cru)["token"] == trava.token
    trava.liberar()


def test_renovar_agora_estende_o_prazo(pegar, cru):
    trava = pegar()
    antes = linha_trava(cru)
    time.sleep(0.02)
    trava.renovar_agora()
    depois = linha_trava(cru)
    assert depois["expira_em"] > antes["expira_em"]
    assert depois["renovada_em"] > antes["renovada_em"]
    assert depois["adquirida_em"] == antes["adquirida_em"]
    assert trava.expira_em == depois["expira_em"]
    trava.liberar()


def test_trava_tomada_por_fora_e_sinalizada_pelo_event(pegar, cru):
    trava = pegar(config=RAPIDA)
    cru.execute("UPDATE trava SET token = ? WHERE id = 1", (str(uuid.uuid4()),))

    assert trava.perdida.wait(timeout=3 * RAPIDA.renovacao_s + 1)
    assert esperar(lambda: not trava._thread.is_alive())
    with pytest.raises(TravaPerdida):
        trava.verificar()
    with pytest.raises(TravaPerdida):
        trava.renovar_agora()


def test_trava_removida_por_fora_e_sinalizada(pegar, cru):
    trava = pegar(config=RAPIDA)
    cru.execute("DELETE FROM trava")
    assert trava.perdida.wait(timeout=3 * RAPIDA.renovacao_s + 1)


def test_erro_persistente_na_renovacao_leva_a_perda_quando_o_prazo_acaba(pegar, cru):
    trava = pegar(config=RAPIDA)

    def falhar():
        raise sqlite3.OperationalError("disk I/O error simulado")

    trava._renovar = falhar
    assert not trava.perdida.wait(timeout=RAPIDA.renovacao_s * 1.5), "não pode desistir antes do prazo"
    assert trava.perdida.wait(timeout=RAPIDA.prazo_s + 1)
    assert isinstance(trava.ultimo_erro_renovacao, sqlite3.OperationalError)
    assert esperar(lambda: not trava._thread.is_alive())
    with pytest.raises(TravaPerdida):
        trava.verificar()


def test_erro_transitorio_na_renovacao_nao_perde_a_trava(pegar, cru):
    trava = pegar(config=RAPIDA)
    original = trava._renovar
    falhas = []

    def falhar_uma_vez():
        if not falhas:
            falhas.append(1)
            raise sqlite3.OperationalError("database is locked")
        return original()

    trava._renovar = falhar_uma_vez
    time.sleep(2 * RAPIDA.prazo_s)

    assert falhas == [1]
    assert not trava.perdida.is_set()
    trava.verificar()
    trava.liberar()


def test_renovacao_nao_ressuscita_trava_expirada(pegar, cru):
    trava = pegar(config=RAPIDA)
    silenciar_renovacao(trava)
    esperar(lambda: linha_trava(cru)["expira_em"] <= agora_utc(), limite=2)
    with pytest.raises(TravaPerdida, match="renovar"):
        Trava._renovar(trava)
    assert trava.perdida.is_set()


# --- token incorreto e fencing --------------------------------------------------------------

def test_transacao_do_dono_grava_quando_e_dono(pegar, cru):
    trava = pegar()
    with trava.transacao_do_dono() as conn:
        assert conn.in_transaction
        uid = inserir_upload(conn)
    assert cru.execute("SELECT id FROM uploads").fetchone()[0] == uid
    trava.liberar()


def test_erro_na_transacao_do_dono_desfaz_e_preserva_a_excecao(pegar, cru):
    trava = pegar()
    antes = linha_trava(cru)
    with pytest.raises(ZeroDivisionError):
        with trava.transacao_do_dono() as conn:
            inserir_upload(conn)
            1 / 0
    assert contagem(cru, "uploads") == 0
    assert linha_trava(cru) == antes
    trava.verificar()
    trava.liberar()


def test_token_incorreto_nao_escreve_nada(pegar, cru):
    trava = pegar()
    cru.execute("UPDATE trava SET token = ? WHERE id = 1", (str(uuid.uuid4()),))
    antes = linha_trava(cru)
    executou = []

    with pytest.raises(TravaPerdida):
        with trava.transacao_do_dono() as conn:
            executou.append(1)
            inserir_upload(conn)

    assert executou == []
    assert contagem(cru, "uploads") == 0
    assert linha_trava(cru) == antes
    assert trava.perdida.is_set()


def test_dono_antigo_apos_expiracao_sem_substituto_nao_opera(pegar, cru):
    trava = pegar(config=RAPIDA)
    silenciar_renovacao(trava)
    esperar(lambda: linha_trava(cru)["expira_em"] <= agora_utc(), limite=2)
    chamadas = []

    with pytest.raises(TravaPerdida, match="expirou"):
        with trava.transacao_do_dono():
            chamadas.append("transacao")
    with pytest.raises(TravaPerdida, match="expirou"):
        trava.secao_critica(lambda conn: chamadas.append("secao"))

    assert chamadas == []
    assert trava.perdida.is_set()


def test_fencing_dono_antigo_substituido_por_outra_instancia(pegar, cru):
    """A (renovação silenciada, não sabe que perdeu) × B, instâncias independentes."""
    a = pegar(config=RAPIDA, instancia=INST_A)
    silenciar_renovacao(a)
    b = tomar_depois_de_expirar(a, pegar)
    linha_b = linha_trava(cru)
    assert linha_b["instancia"] == INST_B
    chamadas = []

    with pytest.raises(TravaPerdida):
        with a.transacao_do_dono():
            chamadas.append("transacao")
    with pytest.raises(TravaPerdida):
        a.secao_critica(lambda conn: chamadas.append("secao"))
    with pytest.raises(TravaPerdida):
        a.liberar(ao_liberar=lambda conn: chamadas.append("finalizacao"))
    with pytest.raises(TravaPerdida):
        a.verificar()
    assert a.liberar() is False, "liberar sem callback não pode apagar a trava de B"

    assert chamadas == []
    assert linha_trava(cru) == linha_b
    b.verificar()
    with b.transacao_do_dono() as conn:
        inserir_upload(conn)
    assert b.liberar() is True


def test_fencing_com_threads_dono_antigo_espera_lock_e_ve_o_token_novo(pegar, cru):
    """A tenta escrever enquanto B (já dono) segura o lock: quando A entra, o token já é de B."""
    a = pegar(config=RAPIDA, instancia=INST_A)
    silenciar_renovacao(a)
    b = tomar_depois_de_expirar(a, pegar)
    dentro, soltar, resultado_a = threading.Event(), threading.Event(), []

    def operacao_b(conn):
        dentro.set()
        soltar.wait(timeout=5)
        inserir_upload(conn)

    def tentar_a():
        try:
            with a.transacao_do_dono() as conn:
                inserir_upload(conn)
            resultado_a.append("escreveu")
        except TravaPerdida:
            resultado_a.append("perdida")

    tb = threading.Thread(target=lambda: b.secao_critica(operacao_b))
    tb.start()
    assert dentro.wait(timeout=5)
    ta = threading.Thread(target=tentar_a)
    ta.start()
    time.sleep(0.3)  # A está esperando o lock de escrita
    soltar.set()
    tb.join(timeout=10)
    ta.join(timeout=10)

    assert resultado_a == ["perdida"]
    assert contagem(cru, "uploads") == 1  # só a escrita de B
    assert linha_trava(cru)["token"] == b.token
    b.liberar()


# --- seção crítica ----------------------------------------------------------------------------

def test_secao_critica_roda_a_operacao_na_transacao_e_estende_o_prazo(pegar, cru):
    trava = pegar()
    antes = linha_trava(cru)

    def operacao(conn):
        assert conn.in_transaction
        return inserir_upload(conn)

    uid = trava.secao_critica(operacao)

    assert cru.execute("SELECT id FROM uploads").fetchone()[0] == uid
    depois = linha_trava(cru)
    assert depois["token"] == trava.token
    assert depois["expira_em"] > antes["expira_em"]
    assert trava.expira_em == depois["expira_em"]
    trava.verificar()
    trava.liberar()


def test_erro_na_secao_critica_desfaz_a_operacao_e_mantem_a_trava(pegar, cru):
    trava = pegar()

    def operacao(conn):
        inserir_upload(conn)
        raise RuntimeError("promoção falhou")

    with pytest.raises(RuntimeError, match="promoção falhou"):
        trava.secao_critica(operacao, liberar_ao_final=True)

    assert contagem(cru, "uploads") == 0
    assert linha_trava(cru)["token"] == trava.token
    assert not trava.liberada and not trava.perdida.is_set()
    assert trava._thread.is_alive(), "a renovação continua: a trava ainda é minha"
    trava.verificar()
    trava.liberar()


def test_secao_critica_com_liberacao_no_mesmo_commit(pegar, cru):
    trava = pegar()
    vistos = []

    def operacao(conn):
        vistos.append(conn.execute("SELECT count(*) FROM trava").fetchone()[0])
        inserir_upload(conn)

    trava.secao_critica(operacao, liberar_ao_final=True)

    assert vistos == [1]
    assert linha_trava(cru) is None and contagem(cru, "uploads") == 1
    assert trava.liberada and not trava.perdida.is_set()
    assert not trava._thread.is_alive()
    assert trava.liberar() is False


def test_renovacao_suspensa_durante_a_secao_critica(pegar, cru):
    trava = pegar(config=RAPIDA)
    original = trava._renovar
    dentro = threading.Event()
    chamadas = []

    def contar():
        chamadas.append((threading.current_thread() is trava._thread, dentro.is_set()))
        return original()

    trava._renovar = contar
    renovada = []

    def operacao(conn):
        dentro.set()
        renovada.append(linha_trava(cru)["renovada_em"])
        time.sleep(4 * RAPIDA.renovacao_s)  # 4 ciclos de renovação
        renovada.append(linha_trava(cru)["renovada_em"])
        dentro.clear()

    trava.secao_critica(operacao)

    assert (True, True) not in chamadas, "a thread de renovação tentou escrever durante a seção"
    assert renovada[0] == renovada[1]
    assert esperar(lambda: (True, False) in chamadas, limite=3 * RAPIDA.renovacao_s + 1), \
        "a renovação deve ser retomada depois da seção"
    trava.liberar()


def test_pausa_cooperativa_prolongada_na_secao_critica(pegar, cru):
    """Cenário F1 com threads: A pausa 3 prazos dentro da seção; B nunca toma a trava."""
    a = pegar(config=RAPIDA, instancia=INST_A)
    entrou, retomar, resultado_a = threading.Event(), threading.Event(), []

    def operacao_a(conn):
        entrou.set()
        retomar.wait(timeout=10)
        return inserir_upload(conn)

    ta = threading.Thread(target=lambda: resultado_a.append(a.secao_critica(operacao_a, liberar_ao_final=True)))
    ta.start()
    assert entrou.wait(timeout=5)

    tentativas, duracoes = [], []
    fim = time.monotonic() + 3 * RAPIDA.prazo_s
    while time.monotonic() < fim:
        inicio = time.monotonic()
        try:
            tomada = pegar(instancia=INST_B, config=RAPIDA)
            tentativas.append(tomada)
        except TravaOcupada as erro:
            tentativas.append(erro)
        duracoes.append(time.monotonic() - inicio)
        time.sleep(0.05)

    assert linha_trava(cru)["expira_em"] <= agora_utc(), "o prazo de A venceu durante a pausa"
    assert tentativas and all(isinstance(t, TravaOcupada) for t in tentativas), "B nunca pode tomar a trava"
    assert any(t.ocupante is None for t in tentativas), "depois do prazo, quem barra B é o lock de escrita"
    assert max(duracoes) < RAPIDA.timeout_aquisicao_s + 1.0

    retomar.set()
    ta.join(timeout=10)
    assert len(resultado_a) == 1 and a.liberada
    assert cru.execute("SELECT id FROM uploads").fetchone()[0] == resultado_a[0]
    assert linha_trava(cru) is None

    b = pegar(instancia=INST_B)
    assert linha_trava(cru)["token"] == b.token
    b.liberar()


# --- liberação --------------------------------------------------------------------------------

def test_liberacao_idempotente(pegar, cru):
    trava = pegar()
    assert trava.liberar() is True
    assert linha_trava(cru) is None
    assert trava.liberada and not trava.perdida.is_set()
    assert not trava._thread.is_alive()
    assert trava.liberar() is False
    assert trava.liberar(ao_liberar=lambda conn: pytest.fail("não deve rodar")) is False


def test_operacoes_depois_de_liberar_sao_recusadas_sem_sinalizar_perda(pegar, cru):
    trava = pegar()
    trava.liberar()
    with pytest.raises(TravaPerdida, match="liberada"):
        with trava.transacao_do_dono():
            pass
    with pytest.raises(TravaPerdida, match="liberada"):
        trava.renovar_agora()
    assert not trava.perdida.is_set()


def test_liberar_com_callback_na_mesma_transacao(pegar, cru):
    """Ordem I11: o callback (finalização) vê a trava; trava e escrita somem/aparecem juntas."""
    trava = pegar()
    vistos = []

    def finalizar(conn):
        vistos.append(conn.execute("SELECT token FROM trava").fetchone()[0])
        inserir_upload(conn)

    assert trava.liberar(ao_liberar=finalizar) is True
    assert vistos == [trava.token]
    assert linha_trava(cru) is None and contagem(cru, "uploads") == 1


def test_erro_no_callback_de_liberacao_desfaz_e_permite_nova_tentativa(pegar, cru):
    trava = pegar()
    antes = linha_trava(cru)

    def finalizar_com_erro(conn):
        inserir_upload(conn)
        raise RuntimeError("finalização falhou")

    with pytest.raises(RuntimeError, match="finalização falhou"):
        trava.liberar(ao_liberar=finalizar_com_erro)

    assert linha_trava(cru) == antes and contagem(cru, "uploads") == 0
    assert not trava.liberada and trava._thread.is_alive()
    assert trava.liberar() is True
    assert linha_trava(cru) is None


def test_with_libera_ao_sair_normalmente_e_com_excecao(pegar, cru):
    with pegar() as trava:
        assert linha_trava(cru)["token"] == trava.token
    assert linha_trava(cru) is None and trava.liberada

    with pytest.raises(KeyError, match="original"):
        with pegar() as outra:
            raise KeyError("original")
    assert linha_trava(cru) is None and outra.liberada


def test_falha_ao_liberar_no_with_preserva_a_excecao_original(pegar, cru):
    trava = pegar()

    def liberar_quebrado(ao_liberar=None):
        raise sqlite3.OperationalError("disk I/O error simulado")

    trava.liberar = liberar_quebrado
    with pytest.raises(ValueError, match="erro do corpo") as info:
        with trava:
            raise ValueError("erro do corpo")

    assert any("liberação da trava falhou" in nota for nota in info.value.__notes__)
    assert not trava._thread.is_alive(), "sem liberar, a renovação para e a trava expira sozinha"
    assert linha_trava(cru)["token"] == trava.token
    del trava.liberar
    assert trava.liberar() is True


def test_falha_ao_liberar_no_with_sem_excecao_propaga_o_erro(pegar, cru):
    trava = pegar()

    def liberar_quebrado(ao_liberar=None):
        raise sqlite3.OperationalError("disk I/O error simulado")

    trava.liberar = liberar_quebrado
    with pytest.raises(sqlite3.OperationalError, match="simulado"):
        with trava:
            pass
    assert not trava._thread.is_alive()
    del trava.liberar
    trava.liberar()


# --- conexões e transações encerradas ------------------------------------------------------------

@pytest.fixture
def conexoes(cru, monkeypatch):
    """Registra as conexões abertas depois do `cru` (todas da camada de trava)."""
    registradas = []
    original = conexao.sqlite3.connect

    def registrar(*args, **kwargs):
        conn = original(*args, **kwargs)
        registradas.append(conn)
        return conn

    monkeypatch.setattr(conexao.sqlite3, "connect", registrar)
    return registradas


def fechada(conn):
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def test_todas_as_conexoes_sao_fechadas_em_sucesso_e_erro(pegar, cru, conexoes):
    trava = pegar(config=RAPIDA)
    with pytest.raises(TravaOcupada):
        pegar(instancia=INST_B)
    trava.renovar_agora()
    trava.verificar()
    with trava.transacao_do_dono() as conn:
        inserir_upload(conn)
    with pytest.raises(RuntimeError):
        with trava.transacao_do_dono():
            raise RuntimeError
    with pytest.raises(RuntimeError):
        trava.secao_critica(lambda conn: (_ for _ in ()).throw(RuntimeError()))
    trava.secao_critica(inserir_upload)
    time.sleep(2 * RAPIDA.renovacao_s)  # deixa a thread renovar algumas vezes
    trava.liberar()

    cru.execute("BEGIN IMMEDIATE")
    with pytest.raises(TravaOcupada):
        pegar(instancia=INST_B)
    cru.execute("ROLLBACK")

    assert len(conexoes) >= 10
    assert all(fechada(c) for c in conexoes)
    # e nenhuma transação ficou pendurada: o lock de escrita está livre
    cru.execute("BEGIN IMMEDIATE")
    cru.execute("ROLLBACK")


def test_trava_perdida_nao_deixa_transacao_aberta(pegar, cru, conexoes):
    trava = pegar()
    cru.execute("UPDATE trava SET token = ? WHERE id = 1", (str(uuid.uuid4()),))
    with pytest.raises(TravaPerdida):
        with trava.transacao_do_dono():
            pass
    with pytest.raises(TravaPerdida):
        trava.secao_critica(lambda conn: None)
    assert all(fechada(c) for c in conexoes)
    cru.execute("BEGIN IMMEDIATE")
    cru.execute("ROLLBACK")


# --- Etapa 7: liberação pela operação, liberar_na_transacao e abandonar -------------------------

def mesma_posse(depois, antes):
    """Mesma trava (token, dono, aquisição) e ainda viva; o prazo pode ter sido renovado."""
    campos = ("token", "operacao", "referencia", "instancia", "pid", "adquirida_em")
    return (depois is not None and all(depois[c] == antes[c] for c in campos)
            and depois["expira_em"] >= antes["expira_em"] and depois["expira_em"] > agora_utc())


def test_operacao_pode_liberar_a_trava_dentro_da_secao(pegar, cru):
    trava = pegar()

    def operacao(conn):
        inserir_upload(conn)
        trava.liberar_na_transacao(conn)
        assert conn.execute("SELECT count(*) FROM trava").fetchone()[0] == 0
        return "ok"

    assert trava.secao_critica(operacao) == "ok"
    assert linha_trava(cru) is None and contagem(cru, "uploads") == 1
    assert trava.liberada and not trava.perdida.is_set()
    assert not trava._thread.is_alive()
    assert trava.liberar() is False


def test_liberacao_pela_operacao_e_desfeita_se_a_operacao_falhar(pegar, cru):
    trava = pegar()
    antes = linha_trava(cru)

    def operacao(conn):
        trava.liberar_na_transacao(conn)
        raise RuntimeError("falhou depois de liberar")

    with pytest.raises(RuntimeError, match="depois de liberar"):
        trava.secao_critica(operacao)

    # a renovação da entrada é confirmada à parte; o DELETE da operação foi desfeito
    assert mesma_posse(linha_trava(cru), antes)
    assert not trava.liberada and trava._thread.is_alive()
    trava.verificar()
    trava.liberar()


def test_savepoint_desfeito_devolve_a_trava_e_a_secao_estende_o_prazo(pegar, cru):
    """O estado no banco decide: se um ROLLBACK TO trouxe a linha de volta, a trava continua minha."""
    trava = pegar()
    antes = linha_trava(cru)

    def operacao(conn):
        conn.execute("SAVEPOINT s")
        trava.liberar_na_transacao(conn)
        conn.execute("ROLLBACK TO s")
        conn.execute("RELEASE s")

    trava.secao_critica(operacao)

    depois = linha_trava(cru)
    assert depois["token"] == trava.token and depois["expira_em"] > antes["expira_em"]
    assert not trava.liberada and trava._thread.is_alive()
    trava.liberar()


def test_liberar_na_transacao_fora_da_secao_e_recusado(pegar, cru):
    trava = pegar()
    antes = linha_trava(cru)
    with trava.transacao_do_dono() as conn:
        with pytest.raises(RuntimeError, match="secao_critica"):
            trava.liberar_na_transacao(conn)
    with pytest.raises(RuntimeError):
        trava.liberar_na_transacao(None)
    assert linha_trava(cru) == antes
    trava.liberar()


def test_liberar_na_transacao_duas_vezes_e_recusado_e_desfeito(pegar, cru):
    trava = pegar()
    antes = linha_trava(cru)

    def operacao(conn):
        trava.liberar_na_transacao(conn)
        trava.liberar_na_transacao(conn)

    with pytest.raises(TravaPerdida):
        trava.secao_critica(operacao)
    assert mesma_posse(linha_trava(cru), antes)
    trava.liberar()


def test_abandonar_para_a_renovacao_sem_escrever_no_banco(pegar, cru):
    trava = pegar(config=RAPIDA)
    antes = linha_trava(cru)

    trava.abandonar()
    trava.abandonar()  # idempotente

    assert trava.abandonada and not trava._thread.is_alive()
    time.sleep(2 * RAPIDA.renovacao_s)
    assert linha_trava(cru) == antes, "abandonar não escreve nada (nem renova, nem apaga)"
    assert trava.liberar() is False and linha_trava(cru) == antes
    with pytest.raises(TravaPerdida, match="abandonada"):
        trava.renovar_agora()
    with pytest.raises(TravaPerdida, match="abandonada"):
        with trava.transacao_do_dono():
            pass
    with pytest.raises(TravaPerdida, match="abandonada"):
        trava.secao_critica(lambda conn: None)
    assert esperar(lambda: linha_trava(cru)["expira_em"] <= agora_utc(), limite=RAPIDA.prazo_s + 1)
    b = pegar(instancia=INST_B)  # depois de expirar, outra instância adquire normalmente
    b.liberar()


def test_with_depois_de_abandonar_nao_toca_no_banco(pegar, cru):
    with pegar() as trava:
        trava.abandonar()
        antes = linha_trava(cru)
    assert linha_trava(cru) == antes


# --- G1: abandonar com invalidação ------------------------------------------------------------

def test_abandonar_com_invalidacao_apaga_a_propria_trava(pegar, cru):
    trava = pegar(config=RAPIDA)

    assert trava.abandonar(invalidar=True) is True

    assert linha_trava(cru) is None
    assert trava.abandonada and not trava._thread.is_alive()
    assert trava.ultimo_erro_invalidacao is None
    b = pegar(instancia=INST_B)  # disponível na hora, sem esperar o prazo
    b.liberar()


def test_abandonar_com_invalidacao_e_idempotente(pegar, cru):
    trava = pegar(config=RAPIDA)
    assert trava.abandonar(invalidar=True) is True
    b = pegar(instancia=INST_B, config=SEM_EXPIRAR)

    assert trava.abandonar(invalidar=True) is False  # não tenta de novo
    assert trava.abandonar() is False
    assert linha_trava(cru)["token"] == b.token
    b.liberar()


def test_liberar_depois_da_invalidacao_devolve_false(pegar, cru):
    trava = pegar(config=RAPIDA)
    trava.abandonar(invalidar=True)

    assert trava.liberar() is False
    with pytest.raises(TravaPerdida, match="abandonada"):
        trava.renovar_agora()
    with pytest.raises(TravaPerdida, match="abandonada"):
        trava.secao_critica(lambda conn: None)


def test_invalidacao_nunca_apaga_a_trava_de_outro_dono(pegar, cru):
    a = pegar(config=RAPIDA, instancia=INST_A)
    silenciar_renovacao(a)
    b = tomar_depois_de_expirar(a, pegar)
    antes = linha_trava(cru)

    assert a.abandonar(invalidar=True) is False

    assert linha_trava(cru) == antes and antes["token"] == b.token
    assert a.ultimo_erro_invalidacao is None  # não houve erro: o token simplesmente não é o de A
    b.liberar()


def test_invalidacao_que_falha_nao_lanca_e_a_trava_continua_protegida(pegar, cru):
    trava = pegar(config=RAPIDA)
    antes = linha_trava(cru)
    cru.execute("BEGIN IMMEDIATE")  # outra conexão segura o lock de escrita
    try:
        inicio = time.monotonic()
        assert trava.abandonar(invalidar=True) is False  # sem exceção
        assert time.monotonic() - inicio < RAPIDA.timeout_aquisicao_s + 2
    finally:
        cru.execute("ROLLBACK")

    assert isinstance(trava.ultimo_erro_invalidacao, sqlite3.OperationalError)
    assert linha_trava(cru) == antes  # continua lá: só o prazo a libera
    assert trava.abandonada and not trava._thread.is_alive()
    with pytest.raises(TravaOcupada):
        pegar(instancia=INST_B)


def test_abandonar_sem_invalidar_continua_sem_escrever(pegar, cru):
    trava = pegar(config=RAPIDA)
    antes = linha_trava(cru)

    assert trava.abandonar() is False

    assert linha_trava(cru) == antes
