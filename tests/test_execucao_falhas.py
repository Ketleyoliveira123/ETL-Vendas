"""Testes das falhas da execução (P5.3): uma falha em cada etapa, D4, D5, `dados` × `tecnico`,
disco e os desfechos da promoção ainda não cobertos na P5.2.

Mesma infraestrutura de `test_execucao_servico.py` (tudo em `tmp_path`, ETL real sobre CSVs
sintéticos, pré-validação real). "Reproduzido pelo SQLite" = o erro veio do próprio motor
(`max_page_count`); "simulado" = o erro foi injetado. Nenhum volume é enchido de verdade.
"""
import errno
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import auxiliares_operacional as aux
import pandas as pd
import pytest

from api import banco_operacional
from api import execucao as modulo
from api.banco_operacional import RestauradorOperacional, SecaoDePromocao, caminho_backup, caminho_reserva, sha256_arquivo
from api.coordenacao_operacional import caminho_coordenacao, preparar_coordenacao
from api.meta import execucoes as meta_execucoes
from api.meta.execucoes import buscar_execucao, consultar_execucao
from api.pre_validacao import EspacoInsuficiente
from api.routers.execucoes import FALHA_TECNICA, FALHA_TECNICA_RESTAURADO, erro_seguro
from src import clean_data, load_data, merge_data
from test_execucao_servico import (  # noqa: F401 — fixtures reaproveitadas
    assinatura,
    cru,
    diretorio_upload,
    executar,
    falhar_em,
    iniciar,
    linha_execucao,
    meta,
    pre_validado,
    recuperar_por_aquisicao,
    remocao_rapida,
    travas,
    travas_no_banco,
    vendas_grandes,
    area_de,
)
from api.execucao import executar_execucao


def arquivos_do_operacional(meta):
    return sorted(p.name for p in Path(meta.banco_operacional).parent.iterdir() if p.name.startswith("salesflow.db"))


def retrato_operacional(meta):
    operacional = Path(meta.banco_operacional)
    return sha256_arquivo(operacional) if operacional.exists() else None


def preparar_operacional(meta, presente):
    if presente:
        aux.gravar_operacional(meta.banco_operacional, "A")


def assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, antes, etapa, categoria, presente):
    """Critério 3 do plano geral."""
    assert (desfecho.estado, desfecho.etapa, desfecho.motivo, desfecho.pendente, desfecho.categoria) == (
        "falhou", etapa, "falha_tecnica", False, categoria)
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["etapa"], linha["tipo_erro"], linha["banco_restaurado"]) == (
        "falhou", etapa, "tecnico", None)
    assert linha["mensagem_erro"].startswith(f"[{categoria}] ")
    assert linha["backup_sha256"] is None and linha["ausencia_reserva"] is None or etapa == "promocao"
    assert retrato_operacional(meta) == antes
    assert arquivos_do_operacional(meta) == (["salesflow.db"] if presente else [])
    assert travas_no_banco(cru) == 0
    assert not area_de(meta, iniciada.upload_id, iniciada.execucao_id).exists()


# --- matriz: uma falha em cada etapa antes da promoção (critério 3) ---------------------------

def _injetar(monkeypatch, meta, ponto):
    if ponto == "copia_oserror":
        falhar_em(monkeypatch, modulo, "copiar_verificando", OSError("falha simulada na cópia"))
    elif ponto == "copia_enospc":
        falhar_em(monkeypatch, modulo, "copiar_verificando", OSError(errno.ENOSPC, "No space left on device"))
    elif ponto == "limpar":
        falhar_em(monkeypatch, clean_data, "limpar_dados", RuntimeError("falha simulada"))
    elif ponto == "registrar":
        falhar_em(monkeypatch, modulo, "registrar_contagens", sqlite3.OperationalError("disk I/O error (simulado)"))
    elif ponto == "avancar":
        falhar_em(monkeypatch, modulo, "avancar_etapa", sqlite3.OperationalError("disk I/O error (simulado)"))
    elif ponto == "integrar":
        falhar_em(monkeypatch, merge_data, "integrar_dados", RuntimeError("falha simulada"))
    elif ponto == "carregar":
        falhar_em(monkeypatch, load_data, "carregar_dados", RuntimeError("falha simulada"))
    elif ponto == "d5":
        original = clean_data.limpar_dados
        monkeypatch.setattr(clean_data, "limpar_dados", lambda raw, processed: {
            **(r := original(raw, processed)), "lidas": r["lidas"] + 1, "rejeitadas": r["rejeitadas"] + 1})
    elif ponto == "conferencia_2":
        original, chamadas = modulo._conferir_disco, []

        def conferir(exigencias, margem):
            chamadas.append(1)
            if len(chamadas) == 2:
                raise EspacoInsuficiente("simulado")
            return original(exigencias, margem)
        monkeypatch.setattr(modulo, "_conferir_disco", conferir)
    elif ponto == "criar_backup":
        falhar_em(monkeypatch, banco_operacional, "criar_backup", OSError("falha simulada no backup"))
    elif ponto == "registrar_backup":
        falhar_em(monkeypatch, meta_execucoes, "registrar_backup_verificado",
                  sqlite3.OperationalError("disk I/O error (simulado)"))
    elif ponto == "reserva":
        real = banco_operacional.os.open

        def abrir(caminho, *args, **kwargs):
            if Path(caminho).name.startswith("salesflow.db.promocao-"):
                raise PermissionError("reserva simulada recusada")
            return real(caminho, *args, **kwargs)
        monkeypatch.setattr(banco_operacional.os, "open", abrir)
    elif ponto == "registrar_ausencia":
        falhar_em(monkeypatch, meta_execucoes, "registrar_ausencia_verificada",
                  sqlite3.OperationalError("disk I/O error (simulado)"))
    else:
        raise AssertionError(ponto)


MATRIZ = [
    # (ponto, etapa gravada, categoria, operacionais em que se aplica)
    ("copia_oserror", "limpeza", "interno", (False, True)),
    ("copia_enospc", "limpeza", "espaco_insuficiente", (False, True)),
    ("limpar", "limpeza", "etl", (False, True)),
    ("registrar", "limpeza", "interno", (False, True)),
    ("avancar", "limpeza", "interno", (False, True)),
    ("integrar", "integracao", "etl", (False, True)),
    ("carregar", "carga", "etl", (False, True)),
    ("d5", "validacao_staging", "validacao_staging", (False, True)),
    ("conferencia_2", "validacao_staging", "espaco_insuficiente", (False, True)),
    ("criar_backup", "backup", "backup", (True,)),
    ("registrar_backup", "backup", "backup", (True,)),
    ("reserva", "backup", "backup", (False,)),
    ("registrar_ausencia", "backup", "backup", (False,)),
]
CASOS = [pytest.param(ponto, etapa, categoria, presente,
                      id=f"{ponto}-{'com' if presente else 'sem'}_operacional")
         for ponto, etapa, categoria, operacionais in MATRIZ for presente in operacionais]


@pytest.mark.parametrize("ponto, etapa, categoria, presente", CASOS)
def test_falha_em_cada_etapa_antes_da_promocao(meta, cru, travas, monkeypatch, ponto, etapa, categoria, presente):
    upload_id = pre_validado(meta)
    preparar_operacional(meta, presente)
    antes = retrato_operacional(meta)
    _injetar(monkeypatch, meta, ponto)

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, antes, etapa, categoria, presente)
    if ponto == "registrar_backup":   # o arquivo de backup ficou, sem registro (retenção: fase própria)
        assert caminho_backup(meta, iniciada.execucao_id).exists()
    elif presente:
        assert not caminho_backup(meta, iniciada.execucao_id).exists()


# --- disco cheio durante o ETL -----------------------------------------------------------------

class _Sqlite3DaCarga:
    """Fachada do `sqlite3` de `src.load_data` (só no teste): o staging não passa de
    `paginas` páginas, então crescer gera o SQLITE_FULL do PRÓPRIO SQLite."""

    def __init__(self, real, paginas):
        self._real, self._paginas = real, paginas

    def __getattr__(self, nome):
        return getattr(self._real, nome)

    def connect(self, *args, **kwargs):
        conn = self._real.connect(*args, **kwargs)
        conn.execute(f"PRAGMA max_page_count = {self._paginas}")
        return conn


def test_sqlite_full_real_na_carga(meta, cru, travas, monkeypatch):
    """REPRODUZIDO pelo SQLite: a carga recebe SQLITE_FULL do motor."""
    upload_id = pre_validado(meta, vendas=vendas_grandes())
    monkeypatch.setattr(load_data, "sqlite3", _Sqlite3DaCarga(sqlite3, 4))
    original, erros = load_data.carregar_dados, []

    def carregar(processed, banco):
        try:
            return original(processed, banco)
        except sqlite3.Error as erro:
            erros.append(erro)
            raise
    monkeypatch.setattr(load_data, "carregar_dados", carregar)

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert erros and erros[0].sqlite_errorcode & 0xFF == sqlite3.SQLITE_FULL
    assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, None, "carga", "espaco_insuficiente", False)


def test_enospc_simulado_na_limpeza(meta, cru, travas, monkeypatch):
    """SIMULADO: OSError ENOSPC injetado na limpeza."""
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, clean_data, "limpar_dados", OSError(errno.ENOSPC, "No space left on device"))
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, None, "limpeza", "espaco_insuficiente", False)


# --- dados × tecnico (Q1: sempre tecnico) -------------------------------------------------------

def _codigo_seguro(meta, execucao_id):
    return erro_seguro(buscar_execucao(meta, execucao_id))


@pytest.mark.parametrize("alvo, nome, erro, etapa, codigo", [
    (merge_data, "integrar_dados", ValueError("Existem IDs de clientes duplicados."), "integracao",
     "id_cliente_duplicado"),
    (load_data, "carregar_dados", sqlite3.IntegrityError("datatype mismatch"), "carga", "id_venda_invalido"),
], ids=["integracao", "carga"])
def test_erro_de_conteudo_comprovado_e_tecnico_com_categoria_conteudo(meta, cru, travas, monkeypatch,
                                                                      alvo, nome, erro, etapa, codigo):
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, alvo, nome, erro)
    iniciada, desfecho = executar(meta, travas, upload_id)

    assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, None, etapa, "conteudo", False)
    mensagem = linha_execucao(cru, iniciada.execucao_id)["mensagem_erro"]
    assert f"({codigo})" in mensagem and "a regra mudou, não os dados" in mensagem
    assert _codigo_seguro(meta, iniciada.execucao_id) == FALHA_TECNICA


def test_erro_nao_comprovado_e_etl(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, merge_data, "integrar_dados", ValueError("algo que nenhuma causa conhecida explica"))
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, None, "integracao", "etl", False)
    assert _codigo_seguro(meta, iniciada.execucao_id) == FALHA_TECNICA


def test_csv_malformado_e_reproduzido_na_copia_da_area(meta, cru, travas, monkeypatch):
    """A classificação relê a CÓPIA (área), não o original: só nela o arquivo foi estragado."""
    upload_id = pre_validado(meta)
    original = clean_data.limpar_dados

    def limpar(raw, processed):
        (Path(raw) / "vendas.csv").write_text('id_venda,id_cliente\n1,"aberto\n', encoding="utf-8")
        return original(raw, processed)

    monkeypatch.setattr(clean_data, "limpar_dados", limpar)
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, None, "limpeza", "conteudo", False)
    assert "(csv_malformado)" in linha_execucao(cru, iniciada.execucao_id)["mensagem_erro"]


def test_mensagem_de_conteudo_fora_do_etl_nao_e_classificada(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, modulo, "registrar_contagens", ValueError("Existem IDs de clientes duplicados."))
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, None, "limpeza", "interno", False)


def test_falha_na_classificacao_nao_muda_o_desfecho(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, merge_data, "integrar_dados", ValueError("Existem IDs de clientes duplicados."))
    falhar_em(monkeypatch, modulo, "classificar_falha", RuntimeError("classificador quebrado"))
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, None, "integracao", "etl", False)


# --- desfechos da promoção ainda não cobertos ---------------------------------------------------

def _depois_do_backup(monkeypatch, acao):
    original = modulo.preparar_backup

    def preparar(trava, settings, **kwargs):
        resultado = original(trava, settings, **kwargs)
        acao(settings)
        return resultado

    monkeypatch.setattr(modulo, "preparar_backup", preparar)


def test_escrita_externa_com_operacional(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    aux.gravar_operacional(meta.banco_operacional, "A")
    _depois_do_backup(monkeypatch, lambda s: aux.gravar_operacional(s.banco_operacional, "EXTERNO", n=30))

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.estado, desfecho.motivo, desfecho.banco_restaurado, desfecho.categoria) == (
        "falhou", "escrita_externa", None, None)
    assert aux.conteudo(meta.banco_operacional)[1][0][1].startswith("EXTERNO")   # a escrita externa fica
    assert travas_no_banco(cru) == 0
    assert _codigo_seguro(meta, iniciada.execucao_id) == FALHA_TECNICA


def test_escrita_externa_sem_operacional(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    _depois_do_backup(monkeypatch, lambda s: aux.gravar_operacional(s.banco_operacional, "EXTERNO", n=30))

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.estado, desfecho.motivo, desfecho.banco_restaurado) == ("falhou", "escrita_externa", None)
    assert arquivos_do_operacional(meta) == ["salesflow.db"]          # só o externo; a reserva saiu
    assert aux.conteudo(meta.banco_operacional)[1][0][1].startswith("EXTERNO")


def _estragar_coordenacao(modo):
    def acao(settings):
        caminho = caminho_coordenacao(settings)
        if modo == "apagada":
            caminho.unlink()
        else:
            caminho.write_bytes(b"isto nao e um banco sqlite" * 10)
    return acao


@pytest.mark.parametrize("presente", [True, False], ids=["com_operacional", "sem_operacional"])
@pytest.mark.parametrize("modo", ["apagada", "corrompida"])
def test_d4_coordenacao_indisponivel_falha_sem_tocar_nem_restaurar(meta, cru, travas, monkeypatch, presente, modo):
    upload_id = pre_validado(meta)
    preparar_operacional(meta, presente)
    antes = retrato_operacional(meta)
    _depois_do_backup(monkeypatch, _estragar_coordenacao(modo))
    chamadas = []
    for classe in (SecaoDePromocao, RestauradorOperacional):
        for metodo in ("promover", "restaurar", "verificar_backup"):
            if hasattr(classe, metodo):
                original = getattr(classe, metodo)
                monkeypatch.setattr(classe, metodo, lambda self, *a, _n=f"{classe.__name__}.{metodo}", _o=original:
                                    chamadas.append(_n) or _o(self, *a))

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert chamadas == []
    assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, antes, "promocao", "coordenacao_indisponivel", presente)
    assert not caminho_reserva(meta, iniciada.execucao_id).exists()
    assert _codigo_seguro(meta, iniciada.execucao_id) == FALHA_TECNICA


@pytest.mark.parametrize("presente", [True, False], ids=["com_operacional", "sem_operacional"])
def test_d4_com_registro_da_falha_falhando_fica_para_a_recuperacao(meta, cru, travas, monkeypatch, presente):
    upload_id = pre_validado(meta)
    preparar_operacional(meta, presente)
    antes = assinatura(meta.banco_operacional) if presente else None
    _depois_do_backup(monkeypatch, _estragar_coordenacao("apagada"))
    falhar_em(monkeypatch, modulo, "falhar_execucao", sqlite3.OperationalError("disk I/O error (simulado)"))

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.motivo, desfecho.situacao_posse, desfecho.pendente, desfecho.categoria) == (
        "falha_nao_registrada", "orfa_comprovada", True, "coordenacao_indisponivel")
    assert (desfecho.estado, desfecho.etapa) == ("processando", "promocao")
    # Q2: a reserva só sai depois do `falhou` gravado; aqui ele não foi gravado
    assert caminho_reserva(meta, iniciada.execucao_id).exists() is (not presente)

    monkeypatch.undo()
    preparar_coordenacao(meta)                # a coordenação volta (como na próxima subida)
    recuperar_por_aquisicao(meta)
    final = linha_execucao(cru, iniciada.execucao_id)
    assert (final["estado"], final["tipo_erro"], final["banco_restaurado"]) == ("falhou", "tecnico", 1)
    # restaurar copia o backup: o conteúdo lógico volta a ser o de antes (os bytes podem mudar)
    assert (assinatura(meta.banco_operacional) if presente else None) == antes
    assert arquivos_do_operacional(meta) == (["salesflow.db"] if presente else [])
    assert _codigo_seguro(meta, iniciada.execucao_id) == FALHA_TECNICA_RESTAURADO


def _vencer_a_trava(cru):
    """Leva a trava para o passado mantendo os CHECKs (adquirida ≤ renovada < expira)."""
    def antes(minutos):
        return (datetime.now(timezone.utc) - timedelta(minutes=minutos)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    alteradas = cru.execute("UPDATE trava SET adquirida_em = ?, renovada_em = ?, expira_em = ?",
                            (antes(10), antes(9), antes(5))).rowcount
    assert alteradas == 1


def test_trava_perdida_durante_as_etapas(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    aux.gravar_operacional(meta.banco_operacional, "A")
    antes = retrato_operacional(meta)
    original = merge_data.integrar_dados

    def integrar(processed):
        resultado = original(processed)
        _vencer_a_trava(cru)          # o processo "congelou" além do prazo
        return resultado

    monkeypatch.setattr(merge_data, "integrar_dados", integrar)
    original_registrar, erros = modulo.registrar_contagens, []

    def registrar(trava, **contagens):
        try:
            return original_registrar(trava, **contagens)
        except Exception as erro:
            erros.append(type(erro).__name__)
            raise

    monkeypatch.setattr(modulo, "registrar_contagens", registrar)
    iniciada, desfecho = executar(meta, travas, upload_id)

    assert erros == ["TravaPerdida"]
    assert (desfecho.motivo, desfecho.situacao_posse, desfecho.pendente) == (
        "falha_nao_registrada", "orfa_comprovada", True)
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["etapa"], linha["integradas"]) == ("processando", "integracao", None)
    assert consultar_execucao(meta, iniciada.execucao_id).interrompida is True
    recuperar_por_aquisicao(meta)
    final = linha_execucao(cru, iniciada.execucao_id)
    assert (final["estado"], final["tipo_erro"], final["banco_restaurado"]) == ("falhou", "tecnico", None)
    assert retrato_operacional(meta) == antes


def test_trava_perdida_na_promocao_fica_pendente_e_e_restaurada(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    aux.gravar_operacional(meta.banco_operacional, "A")
    antes = assinatura(meta.banco_operacional)
    original = modulo.promover_staging

    erros = []

    def promover(trava, settings, staging, **kwargs):
        _vencer_a_trava(cru)
        try:
            return original(trava, settings, staging, **kwargs)
        except Exception as erro:
            erros.append(type(erro).__name__)
            raise

    monkeypatch.setattr(modulo, "promover_staging", promover)
    iniciada, desfecho = executar(meta, travas, upload_id)

    assert erros == ["TravaPerdida"]

    assert (desfecho.motivo, desfecho.pendente, desfecho.situacao_posse) == (
        "pendente_restauracao", True, "orfa_comprovada")
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["etapa"], linha["tipo_erro"]) == ("processando", "promocao", None)
    recuperar_por_aquisicao(meta)
    assert linha_execucao(cru, iniciada.execucao_id)["banco_restaurado"] == 1
    assert assinatura(meta.banco_operacional) == antes


def test_operacional_inconsistente_falha_no_backup_sem_mexer_no_journal(meta, cru, travas):
    upload_id = pre_validado(meta)
    journal = Path(f"{meta.banco_operacional}-journal")
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_bytes(b"journal sem o arquivo principal")
    iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.estado, desfecho.etapa, desfecho.categoria) == ("falhou", "backup", "backup")
    assert "OperacionalInconsistente" in linha_execucao(cru, iniciada.execucao_id)["mensagem_erro"]
    assert journal.read_bytes() == b"journal sem o arquivo principal"
    assert arquivos_do_operacional(meta) == ["salesflow.db-journal"]
    assert travas_no_banco(cru) == 0


def test_backup_reprovado_falha_sem_registrar_backup(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    aux.gravar_operacional(meta.banco_operacional, "A")
    antes = retrato_operacional(meta)
    monkeypatch.setattr(banco_operacional, "_integro", lambda conn: False)

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, antes, "backup", "backup", True)
    assert "BackupReprovado" in linha_execucao(cru, iniciada.execucao_id)["mensagem_erro"]
    assert not caminho_backup(meta, iniciada.execucao_id).exists()
    assert not list(Path(meta.backups_dir).glob("*.parcial*"))


def test_desfechos_devolvidos_pela_promocao_nao_tem_categoria(meta, cru, travas):
    _, desfecho = executar(meta, travas, pre_validado(meta))
    assert (desfecho.motivo, desfecho.categoria) == ("promovida", None)


def test_categorias_publicadas():
    assert modulo.CATEGORIAS == ("arquivos_alterados", "espaco_insuficiente", "validacao_staging", "conteudo",
                                 "etl", "backup", "coordenacao_indisponivel", "interno")


def test_arquivo_alterado_depois_do_iniciar_tem_categoria_propria(meta, cru, travas):
    upload_id = pre_validado(meta)
    iniciada = iniciar(meta, travas, upload_id)
    vendas = diretorio_upload(meta, upload_id) / "raw" / "vendas.csv"
    vendas.write_bytes(vendas.read_bytes().replace(b"5.50", b"9.50"))   # mesmo tamanho
    desfecho = executar_execucao(iniciada, meta)
    assert_falhou_sem_tocar(meta, cru, iniciada, desfecho, None, "limpeza", "arquivos_alterados", False)
