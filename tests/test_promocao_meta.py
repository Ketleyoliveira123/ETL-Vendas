"""Testes da seção crítica da promoção (api/meta/promocao.py) — P4.2, Etapa 7.

Bancos só em `tmp_path`. O "operacional" é um ARQUIVO SIMULADO no `tmp_path` (não é o
salesflow.db nem um banco SQLite real): o promotor e o restaurador simulados escrevem
bytes nele, para o teste provar o que foi tocado e quando. Nada aqui valida uma
promoção ou restauração real — isso é da P4.5.

Prioridade: nenhuma falha na finalização ou liberação deixa o operacional alterado
sem um caminho seguro de recuperação.
"""
import os
import sqlite3
import threading
import time
import uuid

import pytest

from api.meta import conexao
from api.meta.conexao import agora_utc
from api.meta.esquema import ETAPAS, inicializar_banco_meta
from api.meta.execucoes import (
    PromocaoComTravaViva,
    RestauracaoFalhou,
    TransicaoInvalida,
    adquirir_com_recuperacao,
    avancar_etapa,
    criar_execucao,
    falhar_execucao,
    recuperar,
    registrar_backup_verificado,
    registrar_contagens,
)
from api.meta.promocao import ResultadoPromocao, promover_execucao
from api.meta.repositorio import ArquivoUpload, TIPOS_ARQUIVO, marcar_pre_validada, registrar_upload
from api.meta.trava import ConfigTrava, TravaOcupada, TravaPerdida

INST_A = str(uuid.uuid4())
INST_B = str(uuid.uuid4())
CONFIG = ConfigTrava(prazo_s=30, renovacao_s=10, timeout_aquisicao_s=0.3)
RAPIDA = ConfigTrava(prazo_s=0.6, renovacao_s=0.15, timeout_aquisicao_s=0.3)
CONTAGENS_OK = {"lidas": 10, "aprovadas": 8, "rejeitadas": 2, "integradas": 8, "carregadas": 8}
ORIGINAL = b"operacional-original"
PROMOVIDO = b"operacional-promovido-com-o-staging"
PASSADO = ("2020-01-01T00:00:00.000Z", "2020-01-01T00:00:00.000Z", "2020-01-01T00:01:00.000Z")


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
def operacional(tmp_path):
    caminho = tmp_path / "operacional_simulado.bin"
    caminho.write_bytes(ORIGINAL)
    return caminho


@pytest.fixture
def travas():
    criadas = []
    yield criadas
    for trava in criadas:
        trava._encerrar_renovacao()


@pytest.fixture(autouse=True)
def sem_threads_de_renovacao_sobrando():
    yield
    vivas = [t.name for t in threading.enumerate() if t.name.startswith("renovacao-trava") and t.is_alive()]
    assert vivas == []


@pytest.fixture
def pegar(meta, travas):
    def _pegar(operacao="execucao", referencia=None, *, instancia=INST_A, config=CONFIG, restaurador=None):
        if referencia is None and operacao != "retencao":
            referencia = str(uuid.uuid4())
        trava = adquirir_com_recuperacao(meta, operacao, referencia, instancia=instancia, config=config,
                                         restaurador=restaurador)
        travas.append(trava)
        return trava
    return _pegar


def medidor(caminho):
    def medir():
        estado = os.stat(caminho)
        return (estado.st_size, estado.st_mtime_ns)
    return medir


class PromotorSimulado:
    def __init__(self, caminho, resposta=True, escrever=True, ao_promover=None):
        self.caminho, self.resposta, self.escrever, self.ao_promover = caminho, resposta, escrever, ao_promover
        self.chamadas = []

    def promover(self, execucao):
        self.chamadas.append(execucao)
        if self.ao_promover:
            self.ao_promover()
        if self.escrever:
            self.caminho.write_bytes(PROMOVIDO)
        if isinstance(self.resposta, BaseException):
            raise self.resposta
        return self.resposta


class RestauradorSimulado:
    def __init__(self, caminho, backup_ok=True, restaurou=True):
        self.caminho, self.backup_ok, self.restaurou = caminho, backup_ok, restaurou
        self.chamadas = []

    def verificar_backup(self, execucao):
        self.chamadas.append("verificar_backup")
        if isinstance(self.backup_ok, BaseException):
            raise self.backup_ok
        return self.backup_ok

    def restaurar(self, execucao):
        self.chamadas.append("restaurar")
        if isinstance(self.restaurou, BaseException):
            raise self.restaurou
        if self.restaurou is True:
            self.caminho.write_bytes(ORIGINAL)
        return self.restaurou


def arquivos():
    return [ArquivoUpload(t, f"{t}.csv", 10, f"{i:064x}") for i, t in enumerate(TIPOS_ARQUIVO, start=1)]


def pronta(meta, pegar, *, contagens=True, etapa="promocao", **extra):
    """Execução em `promocao` com backup verificado (e contagens completas, por padrão)."""
    trava = pegar(**extra)
    upload = registrar_upload(meta, arquivos())
    marcar_pre_validada(meta, upload.id, lidas=10, aprovadas=8, rejeitadas=2)
    criar_execucao(trava, upload.id)
    if contagens:
        registrar_contagens(trava, **CONTAGENS_OK)
    for proxima in ETAPAS[1:ETAPAS.index(etapa) + 1]:
        if proxima == "promocao":
            registrar_backup_verificado(trava, backup_sha256="b" * 64)
        else:
            avancar_etapa(trava, proxima)
    return trava


def linha(cru, execucao_id):
    return dict(cru.execute("SELECT * FROM execucoes WHERE id = ?", (execucao_id,)).fetchone())


def linha_trava(cru):
    resultado = cru.execute("SELECT * FROM trava WHERE id = 1").fetchone()
    return None if resultado is None else dict(resultado)


def abandonar_por_sql(trava, cru):
    trava._encerrar_renovacao()
    cru.execute("UPDATE trava SET adquirida_em = ?, renovada_em = ?, expira_em = ? WHERE token = ?",
                (*PASSADO, trava.token))


def promover(trava, operacional, promotor=None, restaurador=None, stat=None, medir=None):
    return promover_execucao(
        trava,
        stat_referencia=stat if stat is not None else medidor(operacional)(),
        medir_stat=medir or medidor(operacional),
        promotor=promotor or PromotorSimulado(operacional),
        restaurador=restaurador or RestauradorSimulado(operacional),
    )


def assert_intocado(cru, trava, operacional):
    """Nada no operacional; execução ainda em andamento; trava ainda do dono e renovando."""
    assert operacional.read_bytes() == ORIGINAL
    gravada = linha(cru, trava.referencia)
    assert (gravada["estado"], gravada["etapa"]) == ("processando", "promocao")
    assert linha_trava(cru)["token"] == trava.token
    assert not trava.liberada and not trava.abandonada and trava._thread.is_alive()


# --- caminho A: promovida ------------------------------------------------------------------

def test_promocao_bem_sucedida(meta, cru, pegar, operacional):
    trava = pronta(meta, pegar)
    vistos_durante = []

    def observar():  # outra conexão, durante a promoção: nada confirmado ainda
        vistos_durante.append((linha(cru, trava.referencia)["estado"], linha_trava(cru) is not None))

    promotor = PromotorSimulado(operacional, ao_promover=observar)
    restaurador = RestauradorSimulado(operacional)

    resultado = promover(trava, operacional, promotor, restaurador)

    assert resultado == ResultadoPromocao(trava.referencia, "concluida", "promovida", None,
                                          "promoção concluída e trava liberada")
    assert vistos_durante == [("processando", True)]
    gravada = linha(cru, trava.referencia)
    assert (gravada["estado"], gravada["etapa"], gravada["banco_restaurado"]) == ("concluida", "promocao", None)
    assert linha_trava(cru) is None
    assert operacional.read_bytes() == PROMOVIDO
    assert [e.etapa for e in promotor.chamadas] == ["promocao"] and restaurador.chamadas == []
    assert trava.liberada and not trava._thread.is_alive()


def test_renovacao_imediata_na_entrada(meta, cru, pegar, operacional):
    trava = pronta(meta, pegar)
    antes = linha_trava(cru)
    origem = []
    original = trava._renovar

    def contar():
        origem.append(threading.current_thread() is trava._thread)
        return original()

    trava._renovar = contar
    renovada_durante = []
    time.sleep(0.01)
    promotor = PromotorSimulado(operacional, ao_promover=lambda: renovada_durante.append(linha_trava(cru)))

    promover(trava, operacional, promotor)

    assert origem[0] is False, "a primeira renovação é a da entrada da seção, não a da thread"
    assert renovada_durante[0]["renovada_em"] > antes["renovada_em"]
    assert renovada_durante[0]["expira_em"] > antes["expira_em"]


# --- falhas antes da entrada ------------------------------------------------------------------

def test_trava_perdida_antes_da_entrada(meta, cru, pegar, operacional):
    trava = pronta(meta, pegar)
    cru.execute("UPDATE trava SET token = ? WHERE id = 1", (str(uuid.uuid4()),))
    promotor, chamadas_medir = PromotorSimulado(operacional), []

    with pytest.raises(TravaPerdida):
        promover(trava, operacional, promotor, medir=lambda: chamadas_medir.append(1))

    assert promotor.chamadas == [] and chamadas_medir == []
    assert operacional.read_bytes() == ORIGINAL
    assert linha(cru, trava.referencia)["estado"] == "processando"
    assert trava.perdida.is_set() and not trava.abandonada


def test_falha_na_renovacao_de_entrada_preserva_a_excecao_e_a_posse(meta, cru, pegar, operacional):
    trava = pronta(meta, pegar)
    erro = sqlite3.OperationalError("database is locked (simulado)")

    def falhar():
        raise erro

    trava._renovar = falhar
    promotor = PromotorSimulado(operacional)
    with pytest.raises(sqlite3.OperationalError) as info:
        promover(trava, operacional, promotor)

    assert info.value is erro
    assert promotor.chamadas == []
    del trava._renovar
    assert_intocado(cru, trava, operacional)
    trava.verificar()
    trava.liberar()


def test_trava_expira_enquanto_espera_o_lock_na_entrada(meta, cru, pegar, operacional):
    """Renovou, mas outro escritor segurou o lock além do prazo: a posse expirou na entrada."""
    trava = pronta(meta, pegar, config=RAPIDA)
    bloqueador = sqlite3.connect(meta.banco_meta, autocommit=True, timeout=5, check_same_thread=False)
    original = trava._renovar

    def renovar_e_bloquear():
        original()
        if threading.current_thread() is threading.main_thread():
            bloqueador.execute("BEGIN IMMEDIATE")
            threading.Timer(RAPIDA.prazo_s + 0.3, lambda: bloqueador.execute("ROLLBACK")).start()

    trava._renovar = renovar_e_bloquear
    promotor, chamadas_medir = PromotorSimulado(operacional), []
    try:
        with pytest.raises(TravaPerdida, match="expirou"):
            promover(trava, operacional, promotor, medir=lambda: chamadas_medir.append(1))
    finally:
        time.sleep(0.1)
        bloqueador.close()

    assert promotor.chamadas == [] and chamadas_medir == []
    assert operacional.read_bytes() == ORIGINAL
    assert (linha(cru, trava.referencia)["estado"], linha(cru, trava.referencia)["etapa"]) == ("processando",
                                                                                               "promocao")


def test_dono_antigo_nao_promove_depois_de_substituido(meta, cru, pegar, operacional):
    antigo = pronta(meta, pegar)
    abandonar_por_sql(antigo, cru)
    restaurador_b = RestauradorSimulado(operacional)
    novo = pegar("retencao", None, instancia=INST_B, restaurador=restaurador_b)
    recuperada, trava_b = linha(cru, antigo.referencia), linha_trava(cru)
    promotor, chamadas_medir = PromotorSimulado(operacional), []

    with pytest.raises(TravaPerdida):
        promover(antigo, operacional, promotor, medir=lambda: chamadas_medir.append(1))

    assert promotor.chamadas == [] and chamadas_medir == []
    assert recuperada["estado"] == "falhou" and recuperada["banco_restaurado"] == 1
    assert linha(cru, antigo.referencia) == recuperada and linha_trava(cru) == trava_b
    assert operacional.read_bytes() == ORIGINAL
    novo.liberar()


def test_trava_ja_liberada_nao_promove_de_novo(meta, cru, pegar, operacional):
    trava = pronta(meta, pegar)
    promover(trava, operacional)
    promotor = PromotorSimulado(operacional)
    with pytest.raises(TravaPerdida, match="liberada"):
        promover(trava, operacional, promotor)
    assert promotor.chamadas == []


@pytest.mark.parametrize("etapa", ["carga", "backup"])
def test_execucao_fora_de_promocao_e_recusada(meta, cru, pegar, operacional, etapa):
    trava = pronta(meta, pegar, etapa=etapa)
    promotor = PromotorSimulado(operacional)
    with pytest.raises(TransicaoInvalida, match=etapa):
        promover(trava, operacional, promotor)
    assert promotor.chamadas == [] and operacional.read_bytes() == ORIGINAL
    assert linha(cru, trava.referencia)["estado"] == "processando"
    trava.liberar()


# --- caminho C: stat --------------------------------------------------------------------------

def _mudar_tamanho(caminho):
    estado = os.stat(caminho)
    caminho.write_bytes(ORIGINAL + b"+externo")
    os.utime(caminho, ns=(estado.st_atime_ns, estado.st_mtime_ns))  # mesmo mtime, outro tamanho


def _mudar_mtime(caminho):
    estado = os.stat(caminho)
    os.utime(caminho, ns=(estado.st_atime_ns, estado.st_mtime_ns + 1_000_000_000))


def _remover(caminho):
    caminho.unlink()


@pytest.mark.parametrize("interferencia", [_mudar_tamanho, _mudar_mtime, _remover],
                         ids=["tamanho", "mtime", "arquivo_sumiu"])
def test_stat_divergente_impede_a_promocao(meta, cru, pegar, operacional, interferencia):
    trava = pronta(meta, pegar)
    referencia = medidor(operacional)()
    interferencia(operacional)
    depois_da_escrita_externa = operacional.read_bytes() if operacional.exists() else None
    promotor, restaurador = PromotorSimulado(operacional), RestauradorSimulado(operacional)

    resultado = promover(trava, operacional, promotor, restaurador, stat=referencia)

    assert (resultado.estado, resultado.motivo, resultado.banco_restaurado) == ("falhou", "escrita_externa", None)
    assert promotor.chamadas == [] and restaurador.chamadas == []
    assert (operacional.read_bytes() if operacional.exists() else None) == depois_da_escrita_externa
    gravada = linha(cru, trava.referencia)
    assert (gravada["estado"], gravada["etapa"], gravada["tipo_erro"]) == ("falhou", "promocao", "tecnico")
    assert gravada["banco_restaurado"] is None and "escrita externa" in gravada["mensagem_erro"]
    assert linha_trava(cru) is None and trava.liberada and not trava._thread.is_alive()
    if interferencia is _remover:
        assert isinstance(resultado.causa, FileNotFoundError)


def test_stat_medido_dentro_da_secao(meta, cru, pegar, operacional):
    """A medição acontece depois de conferir o token, com o lock de escrita do app_meta."""
    trava = pronta(meta, pegar)
    estado_na_medicao = []
    medir_real = medidor(operacional)

    def medir():
        estado_na_medicao.append(linha_trava(cru)["renovada_em"])
        return medir_real()

    antes = linha_trava(cru)["renovada_em"]
    time.sleep(0.01)
    promover(trava, operacional, medir=medir, stat=medir_real())
    assert estado_na_medicao[0] > antes, "a medição veio depois da renovação de entrada"


# --- caminho B: a promoção falhou --------------------------------------------------------------

@pytest.mark.parametrize("resposta", [False, None, "sim", RuntimeError("staging inválido")],
                         ids=["false", "none", "texto", "excecao"])
def test_falha_da_promocao_restaura_e_registra(meta, cru, pegar, operacional, resposta):
    trava = pronta(meta, pegar)
    promotor = PromotorSimulado(operacional, resposta=resposta)  # escreve antes de falhar (parcial)
    restaurador = RestauradorSimulado(operacional)

    resultado = promover(trava, operacional, promotor, restaurador)

    assert (resultado.estado, resultado.motivo, resultado.banco_restaurado) == ("falhou", "promocao_falhou", 1)
    assert restaurador.chamadas == ["verificar_backup", "restaurar"]
    assert operacional.read_bytes() == ORIGINAL
    gravada = linha(cru, trava.referencia)
    assert (gravada["estado"], gravada["etapa"], gravada["banco_restaurado"]) == ("falhou", "promocao", 1)
    assert gravada["finalizado_em"] is not None and linha_trava(cru) is None
    assert trava.liberada and not trava._thread.is_alive()
    if isinstance(resposta, BaseException):
        assert resultado.causa is resposta and "staging inválido" in gravada["mensagem_erro"]


@pytest.mark.parametrize("restaurador_args, chamadas", [
    ({"backup_ok": False}, ["verificar_backup"]),
    ({"backup_ok": OSError("backup ilegível")}, ["verificar_backup"]),
    ({"restaurou": False}, ["verificar_backup", "restaurar"]),
    ({"restaurou": OSError("disco cheio")}, ["verificar_backup", "restaurar"]),
], ids=["backup_reprovado", "backup_com_erro", "restauracao_nao_confirmada", "restauracao_com_erro"])
def test_falha_da_promocao_sem_restauracao_possivel(meta, cru, pegar, operacional, restaurador_args, chamadas):
    """R1 + G1: sem restauração, NADA é gravado; a posse é abandonada e a trava apagada, então
    a próxima recuperação já tenta restaurar, sem esperar o prazo da trava."""
    trava = pronta(meta, pegar)
    restaurador = RestauradorSimulado(operacional, **restaurador_args)

    with pytest.raises(RestauracaoFalhou) as info:
        promover(trava, operacional, PromotorSimulado(operacional, resposta=False), restaurador)

    assert info.value.execucao_id == trava.referencia and "intervenção manual" in info.value.motivo
    assert any("abandonada e a trava apagada" in nota for nota in info.value.__notes__)
    assert restaurador.chamadas == chamadas
    gravada = linha(cru, trava.referencia)
    assert (gravada["estado"], gravada["etapa"], gravada["banco_restaurado"]) == ("processando", "promocao", None)
    assert linha_trava(cru) is None
    assert trava.abandonada and not trava.liberada and not trava._thread.is_alive()
    assert operacional.read_bytes() == PROMOVIDO  # o promotor escreveu e ninguém restaurou ainda

    # sem retroagir o prazo: a próxima aquisição já recupera (a trava foi invalidada)
    bom = RestauradorSimulado(operacional)
    pegar("retencao", None, instancia=INST_B, restaurador=bom).liberar()
    assert bom.chamadas == ["verificar_backup", "restaurar"]
    assert operacional.read_bytes() == ORIGINAL
    recuperada = linha(cru, trava.referencia)
    assert (recuperada["estado"], recuperada["banco_restaurado"]) == ("falhou", 1)


def test_reinicio_imediato_depois_da_falha_tenta_restaurar_de_novo(meta, cru, pegar, operacional):
    """O cenário da revisão: a restauração falha na promoção e a recuperação isolada (a da
    subida) roda logo em seguida, dentro do prazo original da trava."""
    trava = pronta(meta, pegar)
    with pytest.raises(RestauracaoFalhou):
        promover(trava, operacional, PromotorSimulado(operacional, resposta=False),
                 RestauradorSimulado(operacional, restaurou=False))

    ainda_falhando = RestauradorSimulado(operacional, restaurou=False)
    with pytest.raises(RestauracaoFalhou):
        recuperar(meta, ainda_falhando)
    assert ainda_falhando.chamadas == ["verificar_backup", "restaurar"]  # tentou de novo
    assert linha(cru, trava.referencia)["estado"] == "processando"

    funciona = RestauradorSimulado(operacional)
    recuperadas = recuperar(meta, funciona)
    assert [(r.execucao_id, r.banco_restaurado) for r in recuperadas] == [(trava.referencia, 1)]
    assert operacional.read_bytes() == ORIGINAL


# --- caminho D: falhas no app_meta ANTES de tocar no operacional -------------------------------------

def test_falha_na_finalizacao_nao_toca_no_operacional(meta, cru, pegar, operacional):
    trava = pronta(meta, pegar, contagens=False)  # o CHECK de 'concluida' exige as contagens
    promotor = PromotorSimulado(operacional)

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        promover(trava, operacional, promotor)

    assert promotor.chamadas == []
    assert_intocado(cru, trava, operacional)
    falhar_execucao(trava, tipo_erro="tecnico", mensagem="contagens ausentes")  # caminho seguro continua
    assert linha(cru, trava.referencia)["estado"] == "falhou"


def test_falha_na_liberacao_nao_toca_no_operacional(meta, cru, pegar, operacional):
    """Trigger de teste (só neste banco do tmp_path) impede apagar a trava."""
    trava = pronta(meta, pegar)
    cru.execute("CREATE TRIGGER teste_bloquear_liberacao BEFORE DELETE ON trava "
                "BEGIN SELECT RAISE(ABORT, 'liberacao bloqueada no teste'); END")
    promotor = PromotorSimulado(operacional)

    with pytest.raises(sqlite3.IntegrityError, match="liberacao bloqueada"):
        promover(trava, operacional, promotor)

    assert promotor.chamadas == []
    assert_intocado(cru, trava, operacional)
    cru.execute("DROP TRIGGER teste_bloquear_liberacao")
    assert promover(trava, operacional).estado == "concluida"


def test_renovacao_volta_depois_de_falha_antes_da_promocao(meta, cru, pegar, operacional):
    trava = pronta(meta, pegar, contagens=False, config=RAPIDA)
    origem, original = [], trava._renovar

    def contar():
        origem.append(threading.current_thread() is trava._thread)
        return original()

    trava._renovar = contar
    with pytest.raises(sqlite3.IntegrityError):
        promover(trava, operacional)
    chamadas_antes = origem.count(True)
    time.sleep(3 * RAPIDA.renovacao_s)
    assert origem.count(True) > chamadas_antes, "a thread de renovação voltou a renovar"
    trava.verificar()
    trava.liberar()


# --- caminho E: falha DEPOIS de chamar o promotor --------------------------------------------------

def _commit_falha_ao_apagar_a_trava(cru):
    """Só neste banco de teste: o DELETE da trava grava uma linha com FK ADIADA inválida,
    então o COMMIT da seção falha depois que o promotor já rodou."""
    cru.execute("CREATE TABLE teste_fk (upload_id TEXT REFERENCES uploads(id) DEFERRABLE INITIALLY DEFERRED)")
    cru.execute("CREATE TRIGGER teste_commit_falha AFTER DELETE ON trava "
                "BEGIN INSERT INTO teste_fk VALUES ('nao-existe'); END")


def _desfazer_sabotagem(cru):
    cru.execute("DROP TRIGGER teste_commit_falha")
    cru.execute("DROP TABLE teste_fk")


@pytest.mark.parametrize("promocao_ok", [True, False], ids=["depois_de_promover", "depois_de_restaurar"])
def test_commit_falha_depois_do_promotor_abandona_e_a_recuperacao_restaura(meta, cru, pegar, operacional,
                                                                            promocao_ok):
    trava = pronta(meta, pegar)
    _commit_falha_ao_apagar_a_trava(cru)
    promotor = PromotorSimulado(operacional, resposta=promocao_ok)

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY") as info:
        promover(trava, operacional, promotor, RestauradorSimulado(operacional))

    # app_meta desfeito; posse abandonada sem escrever; exceção original com a nota
    assert any("abandonada" in nota for nota in info.value.__notes__)
    assert trava.abandonada and not trava.liberada and not trava._thread.is_alive()
    gravada = linha(cru, trava.referencia)
    assert (gravada["estado"], gravada["etapa"]) == ("processando", "promocao")
    assert linha_trava(cru)["token"] == trava.token
    assert len(promotor.chamadas) == 1

    # G1: a invalidação também falhou (a sabotagem pega todo DELETE da trava), sem esconder a
    # exceção original: a trava continua válida e protegida pelo prazo
    assert any("não pôde ser apagada" in nota for nota in info.value.__notes__)
    assert isinstance(trava.ultimo_erro_invalidacao, sqlite3.IntegrityError)
    assert linha_trava(cru)["expira_em"] > agora_utc()
    with pytest.raises(TravaOcupada):
        pegar("retencao", None, instancia=INST_B)
    with pytest.raises(PromocaoComTravaViva):
        recuperar(meta, RestauradorSimulado(operacional))

    # caminho seguro: a trava expira e a próxima aquisição restaura o operacional
    _desfazer_sabotagem(cru)
    cru.execute("UPDATE trava SET adquirida_em = ?, renovada_em = ?, expira_em = ?", PASSADO)
    restaurador = RestauradorSimulado(operacional)
    pegar("retencao", None, instancia=INST_B, restaurador=restaurador).liberar()

    assert restaurador.chamadas == ["verificar_backup", "restaurar"]
    assert operacional.read_bytes() == ORIGINAL
    recuperada = linha(cru, trava.referencia)
    assert (recuperada["estado"], recuperada["banco_restaurado"]) == ("falhou", 1)
    assert cru.execute("SELECT count(*) FROM execucoes WHERE estado = 'concluida'").fetchone()[0] == 0
    with pytest.raises(TravaPerdida):  # o dono que abandonou não volta a operar
        promover(trava, operacional)


def test_commit_falha_sem_promotor_nao_abandona(meta, cru, pegar, operacional):
    """Escrita externa + COMMIT falhando: o operacional não foi tocado, a posse continua."""
    trava = pronta(meta, pegar)
    referencia = medidor(operacional)()
    _mudar_mtime(operacional)
    _commit_falha_ao_apagar_a_trava(cru)
    promotor = PromotorSimulado(operacional)

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY") as info:
        promover(trava, operacional, promotor, stat=referencia)

    assert not getattr(info.value, "__notes__", None)
    assert promotor.chamadas == [] and not trava.abandonada and trava._thread.is_alive()
    assert linha(cru, trava.referencia)["estado"] == "processando"
    _desfazer_sabotagem(cru)
    trava.liberar()


def test_interrupcao_no_promotor_preserva_a_excecao_e_abandona(meta, cru, pegar, operacional):
    class Interrompido(BaseException):
        pass

    trava = pronta(meta, pegar)
    interrupcao = Interrompido("processo interrompido no meio da promoção")
    restaurador = RestauradorSimulado(operacional)

    with pytest.raises(Interrompido) as info:
        promover(trava, operacional, PromotorSimulado(operacional, resposta=interrupcao), restaurador)

    assert info.value is interrupcao
    assert restaurador.chamadas == [], "BaseException não é tratada como falha comum da promoção"
    assert trava.abandonada and not trava._thread.is_alive()
    assert linha(cru, trava.referencia)["estado"] == "processando"
    assert operacional.read_bytes() == PROMOVIDO  # alterado: fica para a recuperação


def test_falha_ao_registrar_a_falha_da_promocao_abandona(meta, cru, pegar, operacional):
    """Caminho B com erro no próprio registro: desfaz o app_meta e deixa para a recuperação."""
    trava = pronta(meta, pegar)
    erro = RuntimeError("falha ao gravar")

    class RestauradorQueQuebra(RestauradorSimulado):
        def restaurar(self, execucao):
            super().restaurar(execucao)
            raise KeyboardInterrupt  # BaseException: escapa do tratamento normal

    with pytest.raises(KeyboardInterrupt):
        promover(trava, operacional, PromotorSimulado(operacional, resposta=erro), RestauradorQueQuebra(operacional))

    assert trava.abandonada
    assert linha(cru, trava.referencia)["estado"] == "processando"
    assert linha_trava(cru) is None  # G1: a trava foi invalidada mesmo com o KeyboardInterrupt


# --- pausa cooperativa e concorrência --------------------------------------------------------------

def test_pausa_cooperativa_prolongada_durante_a_promocao(meta, cru, pegar, operacional):
    trava = pronta(meta, pegar, config=RAPIDA)
    origem, original = [], trava._renovar
    dentro = threading.Event()

    def contar():
        origem.append((threading.current_thread() is trava._thread, dentro.is_set()))
        return original()

    trava._renovar = contar
    entrou, retomar, resultado = threading.Event(), threading.Event(), []

    def pausar():
        dentro.set()
        entrou.set()
        retomar.wait(timeout=10)
        dentro.clear()

    promotor = PromotorSimulado(operacional, ao_promover=pausar)
    ta = threading.Thread(target=lambda: resultado.append(promover(trava, operacional, promotor)))
    ta.start()
    assert entrou.wait(timeout=5)

    tentativas = []
    fim = time.monotonic() + 3 * RAPIDA.prazo_s
    while time.monotonic() < fim:
        try:
            tentativas.append(pegar("retencao", None, instancia=INST_B, config=RAPIDA,
                                    restaurador=RestauradorSimulado(operacional)))
        except TravaOcupada as erro:
            tentativas.append(erro)
        time.sleep(0.05)
    retomar.set()
    ta.join(timeout=10)

    assert tentativas and all(isinstance(t, TravaOcupada) for t in tentativas)
    assert (True, True) not in origem, "a renovação tentou escrever durante a seção"
    assert resultado[0].estado == "concluida"
    assert linha(cru, trava.referencia)["estado"] == "concluida" and linha_trava(cru) is None


# --- validação de parâmetros e conexões ------------------------------------------------------------

@pytest.fixture
def conexoes(cru, monkeypatch):
    registradas = []
    original = conexao.sqlite3.connect

    def registrar(*args, **kwargs):
        conn = original(*args, **kwargs)
        registradas.append(conn)
        return conn

    monkeypatch.setattr(conexao.sqlite3, "connect", registrar)
    return registradas


@pytest.mark.parametrize("argumentos, erro", [
    ({"stat_referencia": [10, 20]}, ValueError),
    ({"stat_referencia": (10,)}, ValueError),
    ({"stat_referencia": (10, -1)}, ValueError),
    ({"stat_referencia": (True, 20)}, ValueError),
    ({"stat_referencia": (10.0, 20)}, ValueError),
    ({"promotor": None}, TypeError),
    ({"restaurador": None}, TypeError),
    ({"restaurador": object()}, TypeError),
    ({"medir_stat": None}, TypeError),
])
def test_parametros_invalidos_sao_recusados_antes_de_qualquer_io(meta, cru, pegar, operacional, conexoes,
                                                                argumentos, erro):
    trava = pronta(meta, pegar)
    abertas_antes = len(conexoes)
    base = {"stat_referencia": medidor(operacional)(), "medir_stat": medidor(operacional),
            "promotor": PromotorSimulado(operacional), "restaurador": RestauradorSimulado(operacional)}
    base.update(argumentos)

    with pytest.raises(erro):
        promover_execucao(trava, **base)

    assert len(conexoes) == abertas_antes
    assert base["promotor"] is None or getattr(base["promotor"], "chamadas", []) == []
    assert_intocado(cru, trava, operacional)
    trava.liberar()


def fechada(conn):
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def test_conexoes_e_transacoes_encerradas_em_todos_os_caminhos(meta, cru, pegar, operacional, conexoes):
    promover(pronta(meta, pegar), operacional)                                        # A
    promover(pronta(meta, pegar), operacional, PromotorSimulado(operacional, resposta=False))  # B
    trava = pronta(meta, pegar)
    referencia = medidor(operacional)()
    _mudar_mtime(operacional)
    promover(trava, operacional, stat=referencia)                                     # C
    trava = pronta(meta, pegar, contagens=False)
    with pytest.raises(sqlite3.IntegrityError):
        promover(trava, operacional)                                                  # D
    falhar_execucao(trava, tipo_erro="tecnico", mensagem="x")
    trava = pronta(meta, pegar)
    _commit_falha_ao_apagar_a_trava(cru)
    with pytest.raises(sqlite3.IntegrityError):
        promover(trava, operacional)                                                  # E
    _desfazer_sabotagem(cru)

    assert len(conexoes) > 20
    assert all(fechada(c) for c in conexoes)
    cru.execute("BEGIN IMMEDIATE")  # nenhuma transação pendurada
    cru.execute("ROLLBACK")
    assert linha_trava(cru)["token"] == trava.token  # a abandonada continua lá até expirar
    assert linha_trava(cru)["expira_em"] > agora_utc()
