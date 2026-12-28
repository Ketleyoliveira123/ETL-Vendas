"""Consulta de execuções no app_meta, com `interrompida` (P5.1).

Tudo em `tmp_path` (`settings_tmp`): execuções reais criadas com a trava real; nada do
banco operacional é necessário (o backup verificado é registrado com um hash sintético,
que o banco só confere no formato).
"""
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import timedelta

import pytest

import auxiliares_operacional as aux
from api.meta import execucoes as modulo
from api.meta.conexao import ler_data
from api.meta.esquema import inicializar_banco_meta
from api.meta.execucoes import (
    ConsultaExecucao,
    NaoEncontrado,
    adquirir_com_recuperacao,
    buscar_execucao,
    concluir_execucao,
    consultar_execucao,
    consultar_execucao_do_upload,
    criar_execucao,
    falhar_execucao,
    registrar_backup_verificado,
    situacao_do_operacional,
)
from api.meta.trava import ConfigTrava, adquirir

ESPERA_MAXIMA_S = 10.0
HASH_SINTETICO = "ab" * 32
IDS_INVALIDOS = ["nao-e-uuid", "", "' OR 1=1 --", "A" * 500]


@pytest.fixture
def settings(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    return settings_tmp


@pytest.fixture
def travas():
    """Toda trava criada no teste para de renovar no fim (sem threads sobrando)."""
    lista = []
    yield lista
    for trava in lista:
        trava.abandonar()


def nova_execucao(settings, travas, upload_id=None, *, config=None):
    upload_id = upload_id or aux.upload_pre_validado(settings)
    trava = adquirir_com_recuperacao(settings, "execucao", str(uuid.uuid4()), instancia=str(uuid.uuid4()),
                                     config=config)
    travas.append(trava)
    criar_execucao(trava, upload_id)
    return trava


def em_promocao(settings, travas):
    trava = aux.execucao_em_backup(settings, aux.upload_pre_validado(settings))
    travas.append(trava)
    registrar_backup_verificado(trava, backup_sha256=HASH_SINTETICO)
    return trava


def expira_em(settings):
    with closing(sqlite3.connect(settings.banco_meta)) as conn:
        return conn.execute("SELECT expira_em FROM trava WHERE id = 1").fetchone()[0]


def formatar(momento):
    return momento.strftime("%Y-%m-%dT%H:%M:%S") + f".{momento.microsecond // 1000:03d}Z"


def despejo(settings):
    with closing(sqlite3.connect(settings.banco_meta)) as conn:
        return list(conn.iterdump())


# --- por id ----------------------------------------------------------------------------------

@pytest.mark.parametrize("execucao_id", [str(uuid.uuid4())] + IDS_INVALIDOS)
def test_id_inexistente_ou_fora_do_formato_gera_nao_encontrado(settings, execucao_id):
    with pytest.raises(NaoEncontrado):
        consultar_execucao(settings, execucao_id)


def test_processando_com_trava_viva_nao_esta_interrompida(settings, travas):
    trava = nova_execucao(settings, travas)
    consulta = consultar_execucao(settings, trava.referencia)
    assert isinstance(consulta, ConsultaExecucao)
    assert consulta.execucao == buscar_execucao(settings, trava.referencia)
    assert consulta.execucao.estado == "processando"
    assert consulta.interrompida is False


def test_processando_sem_trava_esta_interrompida(settings, travas):
    trava = nova_execucao(settings, travas)
    assert trava.abandonar(invalidar=True) is True   # o dono "morreu" e a trava sumiu
    consulta = consultar_execucao(settings, trava.referencia)
    assert consulta.execucao.estado == "processando"
    assert consulta.interrompida is True


def test_trava_expirada_torna_a_execucao_interrompida(settings, travas):
    trava = nova_execucao(settings, travas, config=ConfigTrava(prazo_s=1, renovacao_s=0.5))
    trava.abandonar()   # para de renovar sem apagar: a linha fica até expirar
    assert consultar_execucao(settings, trava.referencia).interrompida is False

    limite = time.monotonic() + ESPERA_MAXIMA_S
    while time.monotonic() < limite and not consultar_execucao(settings, trava.referencia).interrompida:
        time.sleep(0.1)
    # consulta final depois do prazo: congelamentos do processo não viram falso negativo
    assert consultar_execucao(settings, trava.referencia).interrompida is True


def test_fronteira_do_prazo_trava_que_expira_agora_ja_nao_vale(settings, travas, monkeypatch):
    """Mesmo critério da recuperação: válida só com `expira_em > agora` (estrito)."""
    trava = nova_execucao(settings, travas)
    trava.abandonar()   # congela expira_em
    prazo = expira_em(settings)
    um_ms_antes = formatar(ler_data(prazo) - timedelta(milliseconds=1))

    monkeypatch.setattr(modulo, "agora_utc", lambda: um_ms_antes)
    assert consultar_execucao(settings, trava.referencia).interrompida is False
    assert consultar_execucao_do_upload(settings, buscar_execucao(settings, trava.referencia).upload_id
                                        ).interrompida is False
    monkeypatch.setattr(modulo, "agora_utc", lambda: prazo)
    assert consultar_execucao(settings, trava.referencia).interrompida is True
    assert consultar_execucao_do_upload(settings, buscar_execucao(settings, trava.referencia).upload_id
                                        ).interrompida is True


@pytest.mark.parametrize("ocupante", ["outra_operacao", "outra_operacao_mesma_referencia", "outra_execucao"])
def test_trava_viva_que_nao_referencia_a_execucao_nao_a_protege(settings, travas, ocupante):
    """Só protege uma trava de EXECUÇÃO com referência = id da execução (critério da
    recuperação). `outra_operacao_mesma_referencia` é artificial de propósito: mesma
    referência, operação diferente, e a recuperação também a trataria como órfã."""
    trava = nova_execucao(settings, travas)
    upload_id = buscar_execucao(settings, trava.referencia).upload_id
    trava.abandonar(invalidar=True)
    # `adquirir` puro (sem recuperação): a órfã continua `processando`
    operacao, referencia = {
        "outra_operacao": ("pre_validacao", upload_id),
        "outra_operacao_mesma_referencia": ("pre_validacao", trava.referencia),
        "outra_execucao": ("execucao", str(uuid.uuid4())),
    }[ocupante]
    travas.append(adquirir(settings, operacao, referencia, instancia=str(uuid.uuid4())))

    assert consultar_execucao(settings, trava.referencia).interrompida is True
    assert consultar_execucao_do_upload(settings, upload_id).interrompida is True


def test_falhou_nunca_esta_interrompida(settings, travas):
    trava = nova_execucao(settings, travas)
    falhar_execucao(trava, tipo_erro="tecnico", mensagem="falha de teste")
    consulta = consultar_execucao(settings, trava.referencia)
    assert consulta.execucao.estado == "falhou"
    assert consulta.interrompida is False


def test_concluida_nunca_esta_interrompida(settings, travas):
    trava = em_promocao(settings, travas)
    concluir_execucao(trava)
    consulta = consultar_execucao(settings, trava.referencia)
    assert consulta.execucao.estado == "concluida"
    assert consulta.interrompida is False


# --- por upload ------------------------------------------------------------------------------

@pytest.mark.parametrize("upload_id", [str(uuid.uuid4())] + IDS_INVALIDOS)
def test_upload_inexistente_ou_fora_do_formato_gera_nao_encontrado(settings, upload_id):
    with pytest.raises(NaoEncontrado):
        consultar_execucao_do_upload(settings, upload_id)


def test_upload_sem_execucao_devolve_none(settings):
    assert consultar_execucao_do_upload(settings, aux.upload_pre_validado(settings)) is None


def test_upload_sem_execucao_ao_lado_de_outro_com_execucao(settings, travas):
    trava = nova_execucao(settings, travas)
    outro = aux.upload_pre_validado(settings)
    assert consultar_execucao_do_upload(settings, outro) is None
    com_execucao = buscar_execucao(settings, trava.referencia).upload_id
    assert consultar_execucao_do_upload(settings, com_execucao).execucao.id == trava.referencia


@pytest.mark.parametrize("abandonar", [False, True])
def test_por_upload_igual_a_consulta_por_id(settings, travas, abandonar):
    trava = nova_execucao(settings, travas)
    if abandonar:
        trava.abandonar(invalidar=True)
    upload_id = buscar_execucao(settings, trava.referencia).upload_id
    assert consultar_execucao_do_upload(settings, upload_id) == consultar_execucao(settings, trava.referencia)
    assert consultar_execucao_do_upload(settings, upload_id).interrompida is abandonar


def test_por_upload_de_execucao_finalizada(settings, travas):
    trava = nova_execucao(settings, travas)
    falhar_execucao(trava, tipo_erro="dados", mensagem="falha de teste")
    upload_id = buscar_execucao(settings, trava.referencia).upload_id
    consulta = consultar_execucao_do_upload(settings, upload_id)
    assert consulta == consultar_execucao(settings, trava.referencia)
    assert (consulta.execucao.estado, consulta.interrompida) == ("falhou", False)


# --- coerência e ausência de escrita ----------------------------------------------------------

@pytest.mark.parametrize("abandonar, situacao", [(False, "promocao_em_andamento"),
                                                 (True, "recuperacao_pendente")])
def test_coerente_com_situacao_do_operacional_na_promocao(settings, travas, abandonar, situacao):
    trava = em_promocao(settings, travas)
    if abandonar:
        trava.abandonar(invalidar=True)
    assert situacao_do_operacional(settings).situacao == situacao
    consulta = consultar_execucao(settings, trava.referencia)
    assert (consulta.execucao.etapa, consulta.interrompida) == ("promocao", abandonar)


def test_consulta_nao_espera_o_lock_de_escrita(settings, travas):
    trava = nova_execucao(settings, travas)
    upload_id = buscar_execucao(settings, trava.referencia).upload_id
    with closing(sqlite3.connect(settings.banco_meta, isolation_level=None)) as escritor:
        escritor.execute("BEGIN IMMEDIATE")
        try:
            inicio = time.monotonic()
            assert consultar_execucao(settings, trava.referencia, timeout=0.2).interrompida is False
            assert consultar_execucao_do_upload(settings, upload_id, timeout=0.2) is not None
            assert time.monotonic() - inicio < ESPERA_MAXIMA_S
        finally:
            escritor.execute("ROLLBACK")


def test_consultas_nao_alteram_o_app_meta(settings, travas):
    trava = nova_execucao(settings, travas)
    trava.abandonar(invalidar=True)
    upload_id = buscar_execucao(settings, trava.referencia).upload_id
    sem_execucao = aux.upload_pre_validado(settings)
    antes = despejo(settings)
    consultar_execucao(settings, trava.referencia)
    consultar_execucao_do_upload(settings, upload_id)
    consultar_execucao_do_upload(settings, sem_execucao)
    with pytest.raises(NaoEncontrado):
        consultar_execucao(settings, str(uuid.uuid4()))
    assert despejo(settings) == antes
