"""Testes do orquestrador da execução (P5.2): `api/execucao.py`.

Tudo em `tmp_path`: app_meta, coordenação, `runs/`, `backups/` e operacional. Os uploads
passam pelo caminho real (`gravar_upload`) e pela pré-validação REAL, então as contagens
`pre_*` são as verdadeiras. O ETL roda de verdade sobre CSVs sintéticos pequenos; falhas são
simuladas com monkeypatch (src/ não muda).

T15/T17 reproduzem o SQLITE_FULL do PRÓPRIO SQLite (`PRAGMA max_page_count` no destino da
cópia); T15b/T16 INJETAM o erro "database or disk is full" (simulação). Nenhum teste enche
um volume de verdade.
"""
import hashlib
import io
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import auxiliares_operacional as aux
import pytest

from api import banco_operacional
from api import execucao as modulo
from api.banco_operacional import (
    RestauradorOperacional,
    SecaoDePromocao,
    assinatura_logica,
    caminho_backup,
    caminho_reserva,
    sha256_arquivo,
)
from api.coordenacao_operacional import escrita_exclusiva, preparar_coordenacao
from api.execucao import (
    ExecucaoExistente,
    executar_execucao,
    iniciar_execucao,
)
from api.meta.conexao import agora_utc, ler_data
from api.meta.esquema import inicializar_banco_meta
from api.meta.execucoes import (
    RecuperacaoPendente,
    adquirir_com_recuperacao,
    consultar_execucao,
)
from api.meta.repositorio import TIPOS_ARQUIVO, NaoEncontrado, TransicaoInvalida, descartar_upload
from api.meta.trava import ConfigTrava, TravaOcupada, adquirir
from api.pre_validacao import ArquivosAlterados, EspacoInsuficiente
from api.pre_validacao_upload import pre_validar_upload
from api.upload import ArquivoRecebido, gravar_upload
from src import clean_data, load_data, merge_data

HV = "id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda\n"
VENDAS = (HV + "1,10,100,2,5.50,2024-01-01\n2,11,101,três,3.00,2024-01-02\n"
          "3,10,101,0,3.00,2024-01-03\n4,11,100,1,2.50,2024-01-04\n")
VENDAS_B = (HV + "1,10,100,3,5.50,2024-02-01\n2,11,101,1,3.00,2024-02-02\n"
            "3,10,101,4,3.00,2024-02-03\n")
CLIENTES = "id_cliente,nome,cidade,estado\n10,ana silva,recife,pe\n11,bruno,natal,rn\n"
PRODUTOS = "id_produto,nome_produto,categoria,preco_referencia\n100,Caneta,Papelaria,2.0\n101,Caderno,Papelaria,15.0\n"
PADRAO = {"vendas": VENDAS, "clientes": CLIENTES, "produtos": PRODUTOS}


def vendas_grandes(n=3000):
    """Vendas válidas em quantidade: o staging fica com dezenas de páginas."""
    # o preço único por linha evita "venda duplicada" (mesmo conteúdo fora o id_venda)
    return HV + "".join(f"{i},{10 + i % 2},{100 + i % 2},{1 + i % 4},{i / 100:.2f},2024-03-{1 + i % 28:02d}\n"
                        for i in range(1, n + 1))


INSTANCIA = str(uuid.uuid4())
CONFIG = ConfigTrava(prazo_s=30, renovacao_s=10, timeout_aquisicao_s=0.3)
CURTA = ConfigTrava(prazo_s=2, renovacao_s=0.5, timeout_aquisicao_s=0.3)
ESPERA_MAXIMA = 20.0


# --- infraestrutura ------------------------------------------------------------------------------

@pytest.fixture
def meta(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    preparar_coordenacao(settings_tmp)   # como a subida (lifespan)
    return settings_tmp


@pytest.fixture
def cru(meta):
    conn = sqlite3.connect(meta.banco_meta, autocommit=True, timeout=5)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


@pytest.fixture
def travas():
    """Toda trava criada pelo teste tem a renovação encerrada no fim (sem tocar no banco)."""
    criadas = []
    yield criadas
    for trava in criadas:
        trava._encerrar_renovacao()


@pytest.fixture(autouse=True)
def remocao_rapida(monkeypatch):
    monkeypatch.setattr(modulo, "ESPERA_REMOCAO", 0.01)


def enviar(meta, **conteudos):
    arquivos = [ArquivoRecebido(t, f"{t}.csv", io.BytesIO(conteudos.get(t, PADRAO[t]).encode("utf-8")))
                for t in TIPOS_ARQUIVO]
    return gravar_upload(meta, arquivos).upload.id


def pre_validado(meta, **conteudos):
    upload_id = enviar(meta, **conteudos)
    concluida = pre_validar_upload(meta, upload_id, instancia=INSTANCIA, config_trava=CONFIG)
    assert concluida.upload.estado == "pre_validada", concluida.resultado
    return upload_id


def iniciar(meta, travas, upload_id, **extra):
    extra.setdefault("config_trava", CONFIG)
    extra.setdefault("restaurador", RestauradorOperacional(meta))
    iniciada = iniciar_execucao(meta, upload_id, instancia=INSTANCIA, **extra)
    travas.append(iniciada.trava)
    return iniciada


def executar(meta, travas, upload_id, **extra):
    iniciada = iniciar(meta, travas, upload_id)
    return iniciada, executar_execucao(iniciada, meta, **extra)


def linha_execucao(cru, execucao_id):
    linha = cru.execute("SELECT * FROM execucoes WHERE id = ?", (execucao_id,)).fetchone()
    return None if linha is None else dict(linha)


def travas_no_banco(cru):
    return cru.execute("SELECT count(*) FROM trava").fetchone()[0]


def execucoes_no_banco(cru):
    return cru.execute("SELECT count(*) FROM execucoes").fetchone()[0]


def diretorio_upload(meta, upload_id):
    return Path(meta.runs_dir) / upload_id


def area_de(meta, upload_id, execucao_id):
    return diretorio_upload(meta, upload_id) / f".exec-{execucao_id}"


def marcador_de(meta, upload_id, execucao_id):
    return diretorio_upload(meta, upload_id) / f".exec-{execucao_id}.limpeza.json"


def retrato_raw(meta, upload_id):
    raw = diretorio_upload(meta, upload_id) / "raw"
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(raw.iterdir())}


def assinatura(caminho):
    with closing(sqlite3.connect(caminho)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        return assinatura_logica(conn)


def assinatura_independente(tmp_path, **conteudos):
    """O ETL rodado à parte, sobre os mesmos CSVs: a referência do conteúdo esperado."""
    base = tmp_path / f"referencia-{uuid.uuid4()}"
    raw = base / "raw"
    raw.mkdir(parents=True)
    for tipo in TIPOS_ARQUIVO:
        (raw / f"{tipo}.csv").write_text(conteudos.get(tipo, PADRAO[tipo]), encoding="utf-8")
    clean_data.limpar_dados(raw, base / "processed")
    merge_data.integrar_dados(base / "processed")
    load_data.carregar_dados(base / "processed", base / "ref.db")
    return assinatura(base / "ref.db")


def recuperar_por_aquisicao(meta):
    """Próxima aquisição (D8): recupera as órfãs com o restaurador real e solta a trava."""
    trava = adquirir_com_recuperacao(meta, "pre_validacao", str(uuid.uuid4()), instancia=INSTANCIA,
                                     config=CONFIG, restaurador=RestauradorOperacional(meta))
    trava.liberar()


def esperar_ate(condicao, limite=ESPERA_MAXIMA):
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(0.05)
    return condicao()   # consulta final (Modern Standby: o relógio pode saltar)


def sem_execucao_e_sem_trava(cru):
    assert execucoes_no_banco(cru) == 0
    assert travas_no_banco(cru) == 0


def falhar_em(monkeypatch, alvo, nome, erro):
    def falhar(*_, **__):
        raise erro
    monkeypatch.setattr(alvo, nome, falhar)


# --- caminho feliz ------------------------------------------------------------------------------

def test_primeira_execucao_sem_operacional_conclui(meta, cru, travas, tmp_path):
    upload_id = pre_validado(meta)
    upload = dict(cru.execute("SELECT * FROM uploads WHERE id = ?", (upload_id,)).fetchone())
    assert not Path(meta.banco_operacional).exists()

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.estado, desfecho.etapa, desfecho.motivo, desfecho.pendente) == (
        "concluida", "promocao", "promovida", False)
    assert (desfecho.situacao_posse, desfecho.area_pendente, desfecho.registro_pendencia) == (
        "liberada", False, None)
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["etapa"], linha["upload_id"]) == ("concluida", "promocao", upload_id)
    assert (linha["lidas"], linha["aprovadas"], linha["rejeitadas"]) == (
        upload["pre_lidas"], upload["pre_aprovadas"], upload["pre_rejeitadas"]) == (4, 3, 1)
    assert linha["integradas"] == linha["carregadas"] == linha["aprovadas"]
    assert linha["ausencia_reserva"] is not None and linha["backup_sha256"] is None
    assert not caminho_reserva(meta, iniciada.execucao_id).exists()
    assert assinatura(meta.banco_operacional) == assinatura_independente(tmp_path)
    assert travas_no_banco(cru) == 0
    assert cru.execute("SELECT estado FROM uploads WHERE id = ?", (upload_id,)).fetchone()[0] == "pre_validada"
    consulta = consultar_execucao(meta, iniciada.execucao_id)
    assert (consulta.execucao.estado, consulta.interrompida) == ("concluida", False)
    assert not area_de(meta, upload_id, iniciada.execucao_id).exists()
    assert not marcador_de(meta, upload_id, iniciada.execucao_id).exists()


def test_segunda_execucao_faz_backup_e_troca_o_operacional(meta, cru, travas, tmp_path):
    _, primeira = executar(meta, travas, pre_validado(meta))
    assert primeira.estado == "concluida"
    conteudo_a = assinatura(meta.banco_operacional)

    iniciada, desfecho = executar(meta, travas, pre_validado(meta, vendas=VENDAS_B))

    assert (desfecho.estado, desfecho.motivo) == ("concluida", "promovida")
    linha = linha_execucao(cru, iniciada.execucao_id)
    backup = caminho_backup(meta, iniciada.execucao_id)
    assert linha["backup_sha256"] == sha256_arquivo(backup) and linha["ausencia_reserva"] is None
    assert assinatura(backup) == conteudo_a
    assert assinatura(meta.banco_operacional) == assinatura_independente(tmp_path, vendas=VENDAS_B)
    assert (linha["lidas"], linha["aprovadas"], linha["rejeitadas"]) == (3, 3, 0)
    assert travas_no_banco(cru) == 0


def test_etapas_avancam_em_ordem_com_a_contagem_gravada_antes(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    original = modulo.avancar_etapa
    vistos = []

    def espiao(trava, etapa):
        linha = linha_execucao(cru, trava.referencia)
        vistos.append((etapa, linha["etapa"], {c: linha[c] for c in
                                               ("lidas", "aprovadas", "rejeitadas", "integradas", "carregadas")}))
        return original(trava, etapa)

    monkeypatch.setattr(modulo, "avancar_etapa", espiao)
    _, desfecho = executar(meta, travas, upload_id)

    assert desfecho.estado == "concluida"
    assert [(nova, anterior) for nova, anterior, _ in vistos] == [
        ("integracao", "limpeza"), ("carga", "integracao"), ("validacao_staging", "carga"),
        ("backup", "validacao_staging")]
    contagens = [c for _, _, c in vistos]
    assert contagens[0] == {"lidas": 4, "aprovadas": 3, "rejeitadas": 1, "integradas": None, "carregadas": None}
    assert contagens[1]["integradas"] == 3 and contagens[1]["carregadas"] is None
    assert contagens[2]["carregadas"] == 3
    assert contagens[3] == {"lidas": 4, "aprovadas": 3, "rejeitadas": 1, "integradas": 3, "carregadas": 3}


def test_etl_so_usa_a_area_e_a_trava_esta_viva_em_cada_etapa(meta, cru, travas, monkeypatch):
    """Isolamento + Q2 (T5): o ETL só recebe caminhos da área, e a trava continua minha e
    viva durante cada chamada (nada é solto antes de o ETL retornar)."""
    upload_id = pre_validado(meta)
    antes = retrato_raw(meta, upload_id)
    chamadas = []
    estado = {}

    def espionar(alvo, nome):
        original = getattr(alvo, nome)

        def espiao(*args):
            trava = estado["trava"]
            linha = cru.execute("SELECT token, expira_em FROM trava WHERE id = 1").fetchone()
            viva = (linha is not None and linha["token"] == trava.token
                    and ler_data(linha["expira_em"]) > datetime.now(timezone.utc)
                    and not trava._liberada and not trava._abandonada)
            chamadas.append((nome, [Path(a) for a in args], viva))
            return original(*args)
        monkeypatch.setattr(alvo, nome, espiao)

    espionar(clean_data, "limpar_dados")
    espionar(merge_data, "integrar_dados")
    espionar(load_data, "carregar_dados")

    iniciada = iniciar(meta, travas, upload_id)
    estado["trava"] = iniciada.trava
    desfecho = executar_execucao(iniciada, meta)

    assert desfecho.estado == "concluida"
    area = area_de(meta, upload_id, iniciada.execucao_id)
    assert [nome for nome, _, _ in chamadas] == ["limpar_dados", "integrar_dados", "carregar_dados"]
    for _, caminhos, viva in chamadas:
        assert viva
        assert all(c.is_relative_to(area) for c in caminhos), caminhos
    assert retrato_raw(meta, upload_id) == antes
    assert not area.exists()
    assert sorted(p.name for p in diretorio_upload(meta, upload_id).iterdir()) == ["raw"]
    permitidos = {"app_meta.db", "app_meta.db-wal", "app_meta.db-shm", "coordenacao_operacional.db",
                  "salesflow.db", "runs", "backups"}
    assert {p.name for p in Path(meta.data_dir).iterdir()} <= permitidos


def test_importar_o_orquestrador_nao_importa_o_etl():
    codigo = ("import sys; import api.execucao; "
              "print(any(m == 'src' or m.startswith('src.') for m in sys.modules))")
    ambiente = {k: v for k, v in os.environ.items() if k != "SALESFLOW_DATA_DIR"}
    saida = subprocess.run([sys.executable, "-X", "utf8", "-c", codigo], capture_output=True, text=True,
                           cwd=Path(__file__).resolve().parent.parent, env=ambiente, timeout=60)
    assert saida.returncode == 0, saida.stderr
    assert saida.stdout.strip() == "False"


# --- iniciar: nenhuma falha consome o upload nem deixa trava --------------------------------------

def test_upload_inexistente(meta, cru, travas):
    with pytest.raises(NaoEncontrado):
        iniciar(meta, travas, str(uuid.uuid4()))
    sem_execucao_e_sem_trava(cru)


def test_upload_recebida_ou_descartada_e_recusado(meta, cru, travas):
    recebida = enviar(meta)
    descartada = enviar(meta)
    descartar_upload(meta, descartada, "usuario")
    for upload_id in (recebida, descartada):
        with pytest.raises(TransicaoInvalida, match="pre_validada"):
            iniciar(meta, travas, upload_id)
    sem_execucao_e_sem_trava(cru)


def test_upload_ja_executado_gera_execucao_existente(meta, cru, travas):
    upload_id = pre_validado(meta)
    iniciada, _ = executar(meta, travas, upload_id)

    with pytest.raises(ExecucaoExistente) as erro:
        iniciar(meta, travas, upload_id)
    assert erro.value.execucao_id == iniciada.execucao_id and isinstance(erro.value, TransicaoInvalida)
    assert execucoes_no_banco(cru) == 1 and travas_no_banco(cru) == 0


def test_execucao_existente_e_conferida_antes_de_pedir_a_trava(meta, cru, travas):
    upload_id = pre_validado(meta)
    iniciada, _ = executar(meta, travas, upload_id)
    outra = adquirir(meta, "pre_validacao", str(uuid.uuid4()), instancia=INSTANCIA, config=CONFIG)
    travas.append(outra)
    with pytest.raises(ExecucaoExistente):          # e não TravaOcupada
        iniciar(meta, travas, upload_id)
    outra.liberar()


@pytest.mark.parametrize("interrupcao", [KeyboardInterrupt, SystemExit])
def test_interrupcao_no_iniciar_abandona_a_posse_e_relanca(meta, cru, travas, monkeypatch, interrupcao):
    upload_id = pre_validado(meta)
    capturadas = []
    original = modulo.adquirir_com_recuperacao

    def adquirir_e_guardar(*args, **kwargs):
        trava = original(*args, **kwargs)
        capturadas.append(trava)
        travas.append(trava)
        return trava

    monkeypatch.setattr(modulo, "adquirir_com_recuperacao", adquirir_e_guardar)
    falhar_em(monkeypatch, modulo, "criar_execucao", interrupcao())
    with pytest.raises(interrupcao):
        iniciar(meta, travas, upload_id)
    [trava] = capturadas
    assert trava._abandonada and not trava._thread.is_alive()
    sem_execucao_e_sem_trava(cru)


def test_trava_ocupada_propaga_sem_criar(meta, cru, travas):
    upload_id = pre_validado(meta)
    outra = adquirir(meta, "pre_validacao", str(uuid.uuid4()), instancia=INSTANCIA, config=CONFIG)
    travas.append(outra)
    with pytest.raises(TravaOcupada):
        iniciar(meta, travas, upload_id)
    assert execucoes_no_banco(cru) == 0
    outra.liberar()


def test_recuperacao_pendente_propaga_sem_criar(meta, cru, travas):
    upload_id = pre_validado(meta)
    aux.gravar_operacional(meta.banco_operacional, "A")
    orfa, _ = aux.execucao_em_promocao(meta, aux.upload_pre_validado(meta), config=CONFIG)
    travas.append(orfa)
    orfa.abandonar(invalidar=True)

    with pytest.raises(RecuperacaoPendente):
        iniciar(meta, travas, upload_id, restaurador=None)
    assert cru.execute("SELECT count(*) FROM execucoes WHERE upload_id = ?", (upload_id,)).fetchone()[0] == 0
    assert travas_no_banco(cru) == 0


@pytest.mark.parametrize("alterar", ["faltando", "tamanho"])
def test_arquivo_faltando_ou_com_outro_tamanho_nao_consome_o_upload(meta, cru, travas, alterar):
    upload_id = pre_validado(meta)
    vendas = diretorio_upload(meta, upload_id) / "raw" / "vendas.csv"
    original = vendas.read_bytes()
    if alterar == "faltando":
        vendas.unlink()
    else:
        vendas.write_bytes(original + b"5,10,100,1,1.00,2024-01-05\n")

    with pytest.raises(ArquivosAlterados) as erro:
        iniciar(meta, travas, upload_id)
    assert erro.value.tipo == "vendas"
    sem_execucao_e_sem_trava(cru)

    vendas.write_bytes(original)   # o upload não foi consumido: dá para executar depois
    _, desfecho = executar(meta, travas, upload_id)
    assert desfecho.estado == "concluida"


def test_disco_insuficiente_na_conferencia_1_nao_consome_o_upload(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    monkeypatch.setattr(modulo.shutil, "disk_usage", lambda caminho: type("U", (), {"free": 1024})())
    with pytest.raises(EspacoInsuficiente):
        iniciar(meta, travas, upload_id)
    sem_execucao_e_sem_trava(cru)


# --- volumes (Q4) ---------------------------------------------------------------------------------

def _volumes(monkeypatch, mapa, livre):
    """`mapa`: nome do destino → volume simulado; `livre`: volume → bytes livres."""
    def volume_de(caminho):
        return mapa[Path(caminho).name], Path(caminho)

    monkeypatch.setattr(modulo, "_volume_de", volume_de)
    monkeypatch.setattr(modulo.shutil, "disk_usage",
                        lambda caminho: type("U", (), {"free": livre[mapa[Path(caminho).name]]})())


def test_volumes_diferentes_sao_conferidos_cada_um_com_a_sua_exigencia(monkeypatch, tmp_path):
    exigencias = [(tmp_path / "runs", 1000), (tmp_path / "backups", 300), (tmp_path / "dados", 500)]
    _volumes(monkeypatch, {"runs": 1, "backups": 2, "dados": 2}, {1: 1000 + 10, 2: 800 + 10})
    modulo._conferir_disco(exigencias, 10)            # cada volume tem exatamente o que precisa

    _volumes(monkeypatch, {"runs": 1, "backups": 2, "dados": 2}, {1: 1000 + 10, 2: 800 + 9})
    with pytest.raises(EspacoInsuficiente):
        modulo._conferir_disco(exigencias, 10)        # backups + dados somados no volume 2


def test_mesmo_volume_soma_as_exigencias_com_uma_margem(monkeypatch, tmp_path):
    exigencias = [(tmp_path / "runs", 1000), (tmp_path / "backups", 300), (tmp_path / "dados", 500)]
    _volumes(monkeypatch, {"runs": 1, "backups": 1, "dados": 1}, {1: 1800 + 10})
    modulo._conferir_disco(exigencias, 10)
    _volumes(monkeypatch, {"runs": 1, "backups": 1, "dados": 1}, {1: 1800 + 9})
    with pytest.raises(EspacoInsuficiente):
        modulo._conferir_disco(exigencias, 10)


def test_volume_real_e_lido_do_ancestral_existente(tmp_path):
    volume, existente = modulo._volume_de(tmp_path / "nao" / "existe")
    assert existente == tmp_path and volume == os.stat(tmp_path).st_dev and volume != 0


def test_conferencia_1_exige_staging_estimado_e_backup(meta, travas, monkeypatch):
    upload_id = pre_validado(meta)
    aux.gravar_operacional(meta.banco_operacional, "A")
    pedidos = []
    original = modulo._conferir_disco
    monkeypatch.setattr(modulo, "_conferir_disco", lambda exig, margem: pedidos.append((exig, margem)) or
                        original(exig, margem))
    iniciada = iniciar(meta, travas, upload_id)
    iniciada.trava.liberar()   # só a conferência interessa aqui

    total = sum(a.tamanho_bytes for a in iniciada.esperados.values())
    operacional = os.stat(meta.banco_operacional).st_size
    [(exigencias, margem)] = pedidos
    assert exigencias == [(diretorio_upload(meta, upload_id), 10 * total), (meta.backups_dir, operacional),
                          (Path(meta.banco_operacional).parent, operacional + modulo.FATOR_STAGING * total)]
    assert margem == modulo.MARGEM_DISCO


def test_conferencia_2_reprovada_falha_sem_backup_e_sem_tocar_no_operacional(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    aux.gravar_operacional(meta.banco_operacional, "A")
    antes = sha256_arquivo(meta.banco_operacional)
    pedidos = []
    original = modulo._conferir_disco

    def conferir(exigencias, margem):
        pedidos.append(exigencias)
        if len(pedidos) == 2:
            [staging] = diretorio_upload(meta, upload_id).glob(".exec-*/staging.db")
            pedidos.append(staging.stat().st_size)
            raise EspacoInsuficiente("simulado na conferência 2")
        return original(exigencias, margem)

    monkeypatch.setattr(modulo, "_conferir_disco", conferir)
    iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.estado, desfecho.etapa, desfecho.motivo) == ("falhou", "validacao_staging", "falha_tecnica")
    operacional = os.stat(meta.banco_operacional).st_size
    assert pedidos[1] == [(meta.backups_dir, operacional),
                          (Path(meta.banco_operacional).parent, operacional + pedidos[2])]
    assert not caminho_backup(meta, iniciada.execucao_id).exists()
    assert sha256_arquivo(meta.banco_operacional) == antes
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["tipo_erro"], linha["banco_restaurado"]) == ("falhou", "tecnico", None)
    assert travas_no_banco(cru) == 0


def test_falha_no_backup_vira_falhou_tecnico_sem_tocar_no_operacional(meta, cru, travas, monkeypatch):
    """O backup só LÊ o operacional: uma falha nele ainda é anterior à promoção."""
    upload_id = pre_validado(meta)
    aux.gravar_operacional(meta.banco_operacional, "A")
    antes = sha256_arquivo(meta.banco_operacional)
    falhar_em(monkeypatch, banco_operacional, "criar_backup", OSError("falha simulada no backup"))

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.estado, desfecho.etapa, desfecho.motivo, desfecho.pendente) == (
        "falhou", "backup", "falha_tecnica", False)
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["etapa"], linha["banco_restaurado"]) == ("falhou", "backup", None)
    assert sha256_arquivo(meta.banco_operacional) == antes and travas_no_banco(cru) == 0


# --- arquivos: pré-checagem × SHA-256 (ponto 3) ------------------------------------------------------

def test_alteracao_com_mesmo_tamanho_entre_iniciar_e_executar_e_pega_pelo_sha(meta, cru, travas):
    upload_id = pre_validado(meta)
    iniciada = iniciar(meta, travas, upload_id)      # o stat passou
    vendas = diretorio_upload(meta, upload_id) / "raw" / "vendas.csv"
    adulterado = vendas.read_bytes().replace(b"5.50", b"9.50")
    assert len(adulterado) == vendas.stat().st_size
    vendas.write_bytes(adulterado)

    desfecho = executar_execucao(iniciada, meta)

    assert (desfecho.estado, desfecho.etapa, desfecho.motivo) == ("falhou", "limpeza", "falha_tecnica")
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert "ArquivosAlterados" in linha["mensagem_erro"] and linha["lidas"] is None
    assert not Path(meta.banco_operacional).exists()
    assert travas_no_banco(cru) == 0 and not area_de(meta, upload_id, iniciada.execucao_id).exists()


def test_alteracao_durante_a_copia_e_pega_pelo_sha(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    original = modulo.copiar_verificando
    produtos = diretorio_upload(meta, upload_id) / "raw" / "produtos.csv"

    def copiar(origem, destino, esperados):
        produtos.write_bytes(produtos.read_bytes().replace(b"Caneta", b"Lapis!"))   # mesmo tamanho
        return original(origem, destino, esperados)

    monkeypatch.setattr(modulo, "copiar_verificando", copiar)
    iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.estado, desfecho.motivo) == ("falhou", "falha_tecnica")
    assert "produtos.csv" in linha_execucao(cru, iniciada.execucao_id)["mensagem_erro"]


def test_alteracao_do_raw_depois_da_copia_nao_afeta_a_execucao(meta, cru, travas, monkeypatch, tmp_path):
    upload_id = pre_validado(meta)
    original = clean_data.limpar_dados
    vendas = diretorio_upload(meta, upload_id) / "raw" / "vendas.csv"

    def limpar(raw, processed):
        vendas.write_text(VENDAS_B, encoding="utf-8")   # o original muda; a cópia, não
        return original(raw, processed)

    monkeypatch.setattr(clean_data, "limpar_dados", limpar)
    iniciada, desfecho = executar(meta, travas, upload_id)

    assert desfecho.estado == "concluida"
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["lidas"], linha["aprovadas"], linha["rejeitadas"]) == (4, 3, 1)
    assert assinatura(meta.banco_operacional) == assinatura_independente(tmp_path)


# --- validação do staging (D5) ------------------------------------------------------------------------

def test_contagens_diferentes_da_pre_validacao_falham(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    original = clean_data.limpar_dados

    def limpar(raw, processed):
        resumo = original(raw, processed)
        return {**resumo, "lidas": resumo["lidas"] + 1, "rejeitadas": resumo["rejeitadas"] + 1}

    monkeypatch.setattr(clean_data, "limpar_dados", limpar)
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert (desfecho.estado, desfecho.etapa) == ("falhou", "validacao_staging")
    assert "D5" in linha_execucao(cru, iniciada.execucao_id)["mensagem_erro"]
    assert not Path(meta.banco_operacional).exists()


def test_integracao_com_contagem_diferente_das_aprovadas_falha(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    original = merge_data.integrar_dados
    monkeypatch.setattr(merge_data, "integrar_dados", lambda processed: original(processed) + 1)
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert (desfecho.estado, desfecho.etapa) == ("falhou", "validacao_staging")
    assert "integradas=4" in linha_execucao(cru, iniciada.execucao_id)["mensagem_erro"]


def test_limpeza_com_contagens_incoerentes_falha_sem_gravar(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    original = clean_data.limpar_dados
    monkeypatch.setattr(clean_data, "limpar_dados",
                        lambda raw, processed: {**original(raw, processed), "lidas": 99})
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert (desfecho.estado, desfecho.etapa) == ("falhou", "limpeza")
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert "contagens incoerentes" in linha["mensagem_erro"] and linha["lidas"] is None


def test_count_do_staging_diferente_da_carga_falha(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    original = load_data.carregar_dados

    def carregar(processed, banco):
        total = original(processed, banco)
        with closing(sqlite3.connect(banco)) as conn, conn:
            conn.execute("DELETE FROM vendas WHERE rowid = (SELECT max(rowid) FROM vendas)")
        return total

    monkeypatch.setattr(load_data, "carregar_dados", carregar)
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert (desfecho.estado, desfecho.etapa) == ("falhou", "validacao_staging")
    assert "a carga informou" in linha_execucao(cru, iniciada.execucao_id)["mensagem_erro"]


def test_staging_corrompido_falha_no_integrity_check(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    real = modulo.sqlite3

    class Falsa:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, *args):
            if sql.startswith("PRAGMA integrity_check"):
                return type("C", (), {"fetchall": lambda self: [("*** página corrompida",)]})()
            return self._conn.execute(sql, *args)

        def close(self):
            self._conn.close()

    class Fachada:
        """Só o `sqlite3` do orquestrador (a validação do staging) vê o integrity_check falso."""

        def __getattr__(self, nome):
            return getattr(real, nome)

        def connect(self, *args, **kwargs):
            return Falsa(real.connect(*args, **kwargs))

    monkeypatch.setattr(modulo, "sqlite3", Fachada())
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert (desfecho.estado, desfecho.etapa) == ("falhou", "validacao_staging")
    assert "integrity_check" in linha_execucao(cru, iniciada.execucao_id)["mensagem_erro"]


# --- rede de segurança --------------------------------------------------------------------------------

def test_falha_antes_da_promocao_vira_falhou_tecnico(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    aux.gravar_operacional(meta.banco_operacional, "A")
    antes = sha256_arquivo(meta.banco_operacional)
    falhar_em(monkeypatch, merge_data, "integrar_dados", RuntimeError("falha simulada"))

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.estado, desfecho.etapa, desfecho.motivo, desfecho.pendente) == (
        "falhou", "integracao", "falha_tecnica", False)
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["etapa"], linha["tipo_erro"], linha["banco_restaurado"]) == (
        "falhou", "integracao", "tecnico", None)
    assert "RuntimeError: falha simulada" in linha["mensagem_erro"]
    assert travas_no_banco(cru) == 0
    assert not area_de(meta, upload_id, iniciada.execucao_id).exists()
    assert sha256_arquivo(meta.banco_operacional) == antes


def test_excecao_dentro_da_promocao_fica_pendente_e_a_recuperacao_restaura(meta, cru, travas, monkeypatch):
    aux.gravar_operacional(meta.banco_operacional, "A")
    antes = assinatura(meta.banco_operacional)
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, modulo, "promover_staging", RuntimeError("falha simulada na promoção"))

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.motivo, desfecho.pendente, desfecho.situacao_posse, desfecho.orfa_a_partir_de) == (
        "pendente_restauracao", True, "orfa_comprovada", None)
    assert (desfecho.estado, desfecho.etapa) == ("processando", "promocao")
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["etapa"], linha["tipo_erro"]) == ("processando", "promocao", None)
    assert travas_no_banco(cru) == 0
    assert consultar_execucao(meta, iniciada.execucao_id).interrompida is True

    recuperar_por_aquisicao(meta)
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["tipo_erro"], linha["banco_restaurado"]) == ("falhou", "tecnico", 1)
    assert assinatura(meta.banco_operacional) == antes


# --- ponto 1: abandono comprovado ---------------------------------------------------------------------

def _falhar_e_segurar_o_app_meta(monkeypatch, meta, cru):
    """`falhar_execucao` falha E deixa o lock de escrita do app_meta ocupado: o DELETE do
    `abandonar` expira (a leitura de conferência continua possível, WAL)."""
    def falhar(trava, **_):
        cru.execute("BEGIN IMMEDIATE")
        raise sqlite3.OperationalError("database is locked (simulado)")
    monkeypatch.setattr(modulo, "falhar_execucao", falhar)


def test_registro_da_falha_e_delete_falham_orfa_comprovada_no_prazo_do_banco(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, merge_data, "integrar_dados", RuntimeError("falha simulada"))
    _falhar_e_segurar_o_app_meta(monkeypatch, meta, cru)
    iniciada = iniciar(meta, travas, upload_id, config_trava=CURTA)

    desfecho = executar_execucao(iniciada, meta)
    cru.execute("ROLLBACK")

    assert (desfecho.motivo, desfecho.situacao_posse, desfecho.pendente) == (
        "falha_nao_registrada", "orfa_comprovada", True)
    assert not iniciada.trava._thread.is_alive()
    [linha] = cru.execute("SELECT token, expira_em FROM trava").fetchall()
    assert linha["token"] == iniciada.trava.token
    assert desfecho.orfa_a_partir_de == ler_data(linha["expira_em"])
    assert (desfecho.estado, desfecho.etapa) == ("processando", "integracao")

    assert esperar_ate(lambda: datetime.now(timezone.utc) > desfecho.orfa_a_partir_de)
    assert consultar_execucao(meta, iniciada.execucao_id).interrompida is True
    # nenhuma renovação estendeu o prazo depois do abandono
    assert ler_data(cru.execute("SELECT expira_em FROM trava").fetchone()[0]) == desfecho.orfa_a_partir_de
    recuperar_por_aquisicao(meta)
    final = linha_execucao(cru, iniciada.execucao_id)
    assert (final["estado"], final["etapa"], final["tipo_erro"], final["banco_restaurado"]) == (
        "falhou", "integracao", "tecnico", None)


def test_registro_da_falha_falha_e_o_abandono_apaga_orfa_ja(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, merge_data, "integrar_dados", RuntimeError("falha simulada"))
    falhar_em(monkeypatch, modulo, "falhar_execucao", sqlite3.OperationalError("disk I/O error (simulado)"))

    iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.motivo, desfecho.situacao_posse, desfecho.orfa_a_partir_de) == (
        "falha_nao_registrada", "orfa_comprovada", None)
    assert travas_no_banco(cru) == 0
    assert consultar_execucao(meta, iniciada.execucao_id).interrompida is True
    recuperar_por_aquisicao(meta)
    assert linha_execucao(cru, iniciada.execucao_id)["estado"] == "falhou"


def test_abandono_que_apaga_e_leitura_que_falha_continua_comprovada(meta, cru, travas, monkeypatch):
    """O DELETE desta posse foi confirmado pelo próprio `abandonar`: órfã já, mesmo sem leitura."""
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, merge_data, "integrar_dados", RuntimeError("falha simulada"))
    falhar_em(monkeypatch, modulo, "falhar_execucao", sqlite3.OperationalError("disk I/O error (simulado)"))
    falhar_em(monkeypatch, modulo, "conectar", sqlite3.OperationalError("leitura simulada falhou"))
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert (desfecho.situacao_posse, desfecho.orfa_a_partir_de) == ("orfa_comprovada", None)
    assert travas_no_banco(cru) == 0


def test_linha_de_outro_dono_nao_da_prazo_a_esta_execucao(meta, cru, travas, monkeypatch):
    """Se a linha da trava já é de outra posse (outro token e referência), esta execução
    está órfã agora: o prazo da linha alheia não vale para ela."""
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, merge_data, "integrar_dados", RuntimeError("falha simulada"))

    def falhar(trava, **_):
        cru.execute("UPDATE trava SET token = ?, referencia = ?, operacao = 'pre_validacao'",
                    (str(uuid.uuid4()), str(uuid.uuid4())))
        raise sqlite3.OperationalError("disk I/O error (simulado)")

    monkeypatch.setattr(modulo, "falhar_execucao", falhar)
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert (desfecho.situacao_posse, desfecho.orfa_a_partir_de) == ("orfa_comprovada", None)
    assert consultar_execucao(meta, iniciada.execucao_id).interrompida is True
    cru.execute("DELETE FROM trava")


class _ThreadQueNaoPara:
    """Substitui a thread de renovação: o `join` do `abandonar` volta e ela continua "viva"."""

    def is_alive(self):
        return True

    def join(self, timeout=None):
        return None


def test_renovacao_que_nao_para_e_critica_sem_prazo(meta, cru, travas, monkeypatch, caplog):
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, merge_data, "integrar_dados", RuntimeError("falha simulada"))
    falhar_em(monkeypatch, modulo, "falhar_execucao", sqlite3.OperationalError("disk I/O error (simulado)"))
    iniciada = iniciar(meta, travas, upload_id)
    real = iniciada.trava._thread
    iniciada.trava._thread = _ThreadQueNaoPara()   # a real para sozinha: o evento de parada é setado

    with caplog.at_level(logging.WARNING, logger="api.execucao"):
        desfecho = executar_execucao(iniciada, meta)
    real.join(5)

    assert (desfecho.situacao_posse, desfecho.orfa_a_partir_de, desfecho.estado, desfecho.etapa) == (
        "critica", None, None, None)
    assert desfecho.motivo == "falha_nao_registrada" and desfecho.pendente is True
    criticos = [r for r in caplog.records if r.levelno == logging.CRITICAL]
    assert criticos and iniciada.execucao_id in criticos[0].getMessage()
    depois = linha_execucao(cru, iniciada.execucao_id)   # nenhuma falha foi gravada
    assert (depois["estado"], depois["etapa"], depois["tipo_erro"], depois["finalizado_em"]) == (
        "processando", "integracao", None, None)


def test_thread_morta_e_leitura_que_falha_e_orfa_nao_confirmada(meta, cru, travas, monkeypatch):
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, merge_data, "integrar_dados", RuntimeError("falha simulada"))
    _falhar_e_segurar_o_app_meta(monkeypatch, meta, cru)
    falhar_em(monkeypatch, modulo, "conectar", sqlite3.OperationalError("leitura simulada falhou"))
    iniciada = iniciar(meta, travas, upload_id, config_trava=CURTA)

    desfecho = executar_execucao(iniciada, meta)
    cru.execute("ROLLBACK")

    assert desfecho.situacao_posse == "orfa_nao_confirmada"
    assert desfecho.orfa_a_partir_de == ler_data(iniciada.trava.expira_em)
    assert (desfecho.estado, desfecho.etapa, desfecho.pendente) == (None, None, True)


# --- Q7: interrupções ---------------------------------------------------------------------------------

@pytest.mark.parametrize("interrupcao", [KeyboardInterrupt, SystemExit])
def test_interrupcao_antes_da_promocao_abandona_e_relanca(meta, cru, travas, monkeypatch, interrupcao):
    upload_id = pre_validado(meta)
    falhar_em(monkeypatch, merge_data, "integrar_dados", interrupcao())
    chamadas = []
    monkeypatch.setattr(modulo, "falhar_execucao", lambda *a, **k: chamadas.append(a))
    iniciada = iniciar(meta, travas, upload_id)

    with pytest.raises(interrupcao):
        executar_execucao(iniciada, meta)

    assert chamadas == []
    assert iniciada.trava._abandonada and not iniciada.trava._thread.is_alive()
    assert travas_no_banco(cru) == 0
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["etapa"]) == ("processando", "integracao")
    assert area_de(meta, upload_id, iniciada.execucao_id).exists()           # sem limpeza (Q7)
    assert not marcador_de(meta, upload_id, iniciada.execucao_id).exists()   # nunca tentada
    recuperar_por_aquisicao(meta)
    final = linha_execucao(cru, iniciada.execucao_id)
    assert (final["estado"], final["tipo_erro"], final["banco_restaurado"]) == ("falhou", "tecnico", None)


def test_interrupcao_na_promocao_fica_pendente_e_e_restaurada(meta, cru, travas, monkeypatch):
    aux.gravar_operacional(meta.banco_operacional, "A")
    antes = assinatura(meta.banco_operacional)
    upload_id = pre_validado(meta)
    original = SecaoDePromocao.promover

    def promover_e_interromper(self, execucao):
        original(self, execucao)          # o operacional JÁ foi escrito
        raise KeyboardInterrupt

    monkeypatch.setattr(SecaoDePromocao, "promover", promover_e_interromper)
    iniciada = iniciar(meta, travas, upload_id)
    with pytest.raises(KeyboardInterrupt):
        executar_execucao(iniciada, meta)

    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["etapa"], linha["tipo_erro"]) == ("processando", "promocao", None)
    assert travas_no_banco(cru) == 0
    assert consultar_execucao(meta, iniciada.execucao_id).interrompida is True
    monkeypatch.undo()
    recuperar_por_aquisicao(meta)
    final = linha_execucao(cru, iniciada.execucao_id)
    assert (final["estado"], final["banco_restaurado"]) == ("falhou", 1)
    assert assinatura(meta.banco_operacional) == antes


# --- ponto 4: nada depois do retorno da promoção ----------------------------------------------------

def _sentinelas_depois_da_promocao(monkeypatch, cru, meta):
    """Envolve `promover_staging`: ao retornar, toda escrita/leitura do app_meta pelo
    orquestrador e todo método da trava passam a falhar o teste; guarda um retrato."""
    original = modulo.promover_staging
    retratos = {}

    def proibido(nome):
        def falhar(*_, **__):
            raise AssertionError(f"chamado depois da promoção: {nome}")
        return falhar

    def promover(trava, settings, staging, **kwargs):
        resultado = original(trava, settings, staging, **kwargs)
        retratos["resultado"] = resultado
        retratos["dump"] = list(cru.iterdump())
        retratos["versao"] = cru.execute("PRAGMA data_version").fetchone()[0]
        for nome in ("liberar", "abandonar", "transacao_do_dono", "secao_critica", "verificar",
                     "renovar_agora", "liberar_na_transacao"):
            monkeypatch.setattr(trava, nome, proibido(f"trava.{nome}"))
        for nome in ("falhar_execucao", "avancar_etapa", "registrar_contagens", "consultar_execucao_do_upload",
                     "conectar", "criar_execucao", "preparar_backup"):
            monkeypatch.setattr(modulo, nome, proibido(nome))
        return resultado

    monkeypatch.setattr(modulo, "promover_staging", promover)
    return retratos


@pytest.mark.parametrize("cenario", ["promovida", "promocao_falhou", "operacional_em_uso"])
def test_depois_do_retorno_da_promocao_nada_e_gravado_nem_liberado(meta, cru, travas, monkeypatch, cenario):
    aux.gravar_operacional(meta.banco_operacional, "A")
    upload_id = pre_validado(meta)
    extra = {}
    if cenario == "promocao_falhou":
        monkeypatch.setattr(SecaoDePromocao, "promover", lambda self, execucao: False)
    retratos = _sentinelas_depois_da_promocao(monkeypatch, cru, meta)
    iniciada = iniciar(meta, travas, upload_id)

    if cenario == "operacional_em_uso":
        with escrita_exclusiva(meta, prazo_s=5):
            desfecho = executar_execucao(iniciada, meta, prazo_lock_s=0.3)
    else:
        desfecho = executar_execucao(iniciada, meta, **extra)

    resultado = retratos["resultado"]
    assert resultado.motivo == cenario == desfecho.motivo
    assert (desfecho.estado, desfecho.banco_restaurado, desfecho.pendente) == (
        resultado.estado, resultado.banco_restaurado, False)
    assert list(cru.iterdump()) == retratos["dump"]
    assert cru.execute("PRAGMA data_version").fetchone()[0] == retratos["versao"]
    assert travas_no_banco(cru) == 0
    assert not area_de(meta, upload_id, iniciada.execucao_id).exists()


# --- ponto 2: área pendente e marcador ---------------------------------------------------------------

def _rmtree_que_falha(monkeypatch, erro=PermissionError):
    def rmtree(caminho, onexc=None):
        onexc(os.unlink, str(Path(caminho) / "preso.db"), erro("[WinError 32] arquivo em uso: C:\\segredo"))
    monkeypatch.setattr(modulo.shutil, "rmtree", rmtree)


CAMPOS_MARCADOR = {"versao", "execucao_id", "upload_id", "tentativas", "primeira_tentativa_em",
                   "ultima_tentativa_em", "falhas", "ultimo_erro_tipo"}


def test_area_que_nao_sai_vira_pendencia_com_marcador(meta, cru, travas, monkeypatch, caplog):
    upload_id = pre_validado(meta)
    _rmtree_que_falha(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="api.execucao"):
        iniciada, desfecho = executar(meta, travas, upload_id)

    assert (desfecho.estado, desfecho.area_pendente, desfecho.registro_pendencia) == ("concluida", True, True)
    area = area_de(meta, upload_id, iniciada.execucao_id)
    assert area.is_dir()
    texto = marcador_de(meta, upload_id, iniciada.execucao_id).read_text(encoding="utf-8")
    dados = json.loads(texto)
    assert set(dados) == CAMPOS_MARCADOR
    assert (dados["versao"], dados["execucao_id"], dados["upload_id"], dados["tentativas"], dados["falhas"],
            dados["ultimo_erro_tipo"]) == (1, iniciada.execucao_id, upload_id, 1, 1, "PermissionError")
    assert dados["primeira_tentativa_em"] == dados["ultima_tentativa_em"]
    assert "segredo" not in texto and "\\" not in texto and str(meta.data_dir) not in texto
    assert not list(diretorio_upload(meta, upload_id).glob("*.tmp-*"))
    assert any(iniciada.execucao_id in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert linha_execucao(cru, iniciada.execucao_id)["estado"] == "concluida"


def test_segunda_falha_incrementa_e_sucesso_apaga_o_marcador(tmp_path, monkeypatch):
    upload_id, execucao_id = str(uuid.uuid4()), str(uuid.uuid4())
    area = tmp_path / upload_id / f".exec-{execucao_id}"
    (area / "processed").mkdir(parents=True)
    marcador = area.with_name(area.name + ".limpeza.json")
    real = modulo.shutil.rmtree

    _rmtree_que_falha(monkeypatch)
    assert modulo._limpar_area(area, execucao_id, upload_id) == (False, True)
    primeiro = json.loads(marcador.read_text(encoding="utf-8"))
    time.sleep(0.01)
    _rmtree_que_falha(monkeypatch, OSError)
    assert modulo._limpar_area(area, execucao_id, upload_id) == (False, True)
    segundo = json.loads(marcador.read_text(encoding="utf-8"))
    assert (segundo["tentativas"], segundo["falhas"], segundo["ultimo_erro_tipo"]) == (2, 2, "OSError")
    assert segundo["primeira_tentativa_em"] == primeiro["primeira_tentativa_em"]
    assert segundo["ultima_tentativa_em"] >= primeiro["ultima_tentativa_em"]

    monkeypatch.setattr(modulo.shutil, "rmtree", real)
    assert modulo._limpar_area(area, execucao_id, upload_id) == (True, None)
    assert not area.exists() and not marcador.exists()


def test_area_que_continua_existindo_sem_erro_nao_conta_como_removida(tmp_path, monkeypatch):
    upload_id, execucao_id = str(uuid.uuid4()), str(uuid.uuid4())
    area = tmp_path / upload_id / f".exec-{execucao_id}"
    area.mkdir(parents=True)
    monkeypatch.setattr(modulo.shutil, "rmtree", lambda caminho, onexc=None: None)   # "sucesso" falso
    assert modulo._limpar_area(area, execucao_id, upload_id) == (False, True)
    dados = json.loads(area.with_name(area.name + ".limpeza.json").read_text(encoding="utf-8"))
    assert dados["ultimo_erro_tipo"] == "AreaRemanescente"


def test_marcador_que_nao_pode_ser_gravado_e_registrado(meta, travas, monkeypatch, caplog):
    upload_id = pre_validado(meta)
    _rmtree_que_falha(monkeypatch)
    falhar_em(monkeypatch, modulo.os, "replace", OSError("replace simulado"))

    with caplog.at_level(logging.WARNING, logger="api.execucao"):
        iniciada, desfecho = executar(meta, travas, upload_id)
    monkeypatch.undo()

    assert (desfecho.estado, desfecho.area_pendente, desfecho.registro_pendencia) == ("concluida", True, False)
    assert not marcador_de(meta, upload_id, iniciada.execucao_id).exists()
    assert not list(diretorio_upload(meta, upload_id).glob("*.tmp-*"))
    assert any(r.levelno == logging.ERROR and iniciada.execucao_id in r.getMessage() for r in caplog.records)


@pytest.mark.skipif(sys.platform != "win32", reason="handle aberto impede remover só no Windows")
def test_handle_real_aberto_na_area_vira_pendencia(meta, travas, monkeypatch):
    upload_id = pre_validado(meta)
    original = modulo.promover_staging
    abertos = []

    def promover(trava, settings, staging, **kwargs):
        resultado = original(trava, settings, staging, **kwargs)
        abertos.append(open(Path(staging).parent / "preso.txt", "w"))   # handle de verdade
        return resultado

    monkeypatch.setattr(modulo, "promover_staging", promover)
    try:
        iniciada, desfecho = executar(meta, travas, upload_id)
    finally:
        for arquivo in abertos:
            arquivo.close()

    assert (desfecho.estado, desfecho.area_pendente, desfecho.registro_pendencia) == ("concluida", True, True)
    dados = json.loads(marcador_de(meta, upload_id, iniciada.execucao_id).read_text(encoding="utf-8"))
    assert dados["ultimo_erro_tipo"] == "PermissionError"
    assert (area_de(meta, upload_id, iniciada.execucao_id) / "preso.txt").exists()


# --- correção 3: disco cheio na promoção e na restauração --------------------------------------------

class _Sqlite3Limitado:
    """Fachada de `sqlite3` para `api.banco_operacional`: conexões com cache mínimo (as
    páginas chegam ao arquivo durante a cópia) e, para os destinos escolhidos, o
    `max_page_count` igual ao tamanho atual: crescer gera o SQLITE_FULL do PRÓPRIO SQLite."""

    def __init__(self, real, limitar):
        self._real = real
        self._limitar = limitar
        self.ativo = True

    def __getattr__(self, nome):
        return getattr(self._real, nome)

    def connect(self, *args, **kwargs):
        conn = self._real.connect(*args, **kwargs)
        conn.execute("PRAGMA cache_size = 2")
        if self.ativo and isinstance(args[0], (str, Path)) and self._limitar(Path(args[0]).name):
            paginas = conn.execute("PRAGMA page_count").fetchone()[0]
            conn.execute(f"PRAGMA max_page_count = {max(paginas, 1)}")
        return conn


def _registrar_copias(monkeypatch):
    original = banco_operacional.copiar_banco
    copias = []

    def copiar(origem, destino, *, prazo):
        try:
            original(origem, destino, prazo=prazo)
        except BaseException as erro:
            copias.append((Path(origem).name, Path(destino).name, type(erro).__name__,
                           getattr(erro, "sqlite_errorcode", None), str(erro)))
            raise
        copias.append((Path(origem).name, Path(destino).name, "ok", None, ""))

    monkeypatch.setattr(banco_operacional, "copiar_banco", copiar)
    return copias


def _segunda_execucao_maior(meta, travas):
    """Operacional pequeno (1ª execução) e um upload grande para a 2ª."""
    _, primeira = executar(meta, travas, pre_validado(meta))
    assert primeira.estado == "concluida"
    return assinatura(meta.banco_operacional), pre_validado(meta, vendas=vendas_grandes())


def test_t15_sqlite_full_real_na_promocao_restaura(meta, cru, travas, monkeypatch):
    """REPRODUZIDO pelo SQLite: `max_page_count` no operacional; a cópia do staging (maior)
    falha com SQLITE_FULL de verdade, com páginas já gravadas no arquivo."""
    antes, upload_id = _segunda_execucao_maior(meta, travas)
    monkeypatch.setattr(banco_operacional, "PAGINAS_POR_PASSO", 1)
    fachada = _Sqlite3Limitado(banco_operacional.sqlite3, lambda nome: nome == "salesflow.db")
    monkeypatch.setattr(banco_operacional, "sqlite3", fachada)
    copias = _registrar_copias(monkeypatch)

    iniciada, desfecho = executar(meta, travas, upload_id)

    [promocao] = [c for c in copias if c[0] == "staging.db"]
    assert promocao[1:3] == ("salesflow.db", "OperationalError")
    assert promocao[3] & 0xFF == sqlite3.SQLITE_FULL, promocao
    [restauracao] = [c for c in copias if c[0] == f"{iniciada.execucao_id}.db"]
    assert restauracao[1:3] == ("salesflow.db", "ok")
    assert (desfecho.estado, desfecho.motivo, desfecho.banco_restaurado, desfecho.pendente) == (
        "falhou", "promocao_falhou", 1, False)
    fachada.ativo = False
    assert assinatura(meta.banco_operacional) == antes
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["banco_restaurado"]) == ("falhou", 1)


def test_t15b_erro_de_disco_injetado_no_meio_da_copia_restaura(meta, cru, travas, monkeypatch):
    """SIMULADO: o erro "database or disk is full" é lançado no meio da cópia (journal
    quente, páginas já gravadas). Não é um disco cheio de verdade."""
    antes, upload_id = _segunda_execucao_maior(meta, travas)
    monkeypatch.setattr(banco_operacional, "PAGINAS_POR_PASSO", 1)
    monkeypatch.setattr(banco_operacional, "sqlite3",
                        _Sqlite3Limitado(banco_operacional.sqlite3, lambda nome: False))
    original = banco_operacional._verificar_prazo
    vistos = {"paginas": 0, "journal_quente": False, "injetado": False}
    operacional = Path(meta.banco_operacional)

    def verificar(prazo, situacao):
        original(prazo, situacao)
        if situacao.startswith("cópia para salesflow.db") and not vistos["injetado"]:
            vistos["paginas"] += 1
            if vistos["paginas"] == 20:
                journal = Path(f"{operacional}-journal")
                vistos["journal_quente"] = journal.exists() and journal.read_bytes()[:8] == bytes.fromhex(
                    "d9d505f920a163d7")
                vistos["injetado"] = True
                raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(banco_operacional, "_verificar_prazo", verificar)
    iniciada, desfecho = executar(meta, travas, upload_id)

    assert vistos["injetado"] and vistos["journal_quente"]
    assert (desfecho.estado, desfecho.motivo, desfecho.banco_restaurado) == ("falhou", "promocao_falhou", 1)
    monkeypatch.undo()
    assert assinatura(meta.banco_operacional) == antes


def test_t16_restauracao_tambem_falha_fica_pendente_e_e_restaurada_depois(meta, cru, travas, monkeypatch):
    """Promoção com SQLITE_FULL REAL; a restauração recebe o erro de disco INJETADO (o
    `max_page_count` não fica abaixo do tamanho atual, então não dá para reproduzir na cópia
    de mesmo tamanho). A execução fica pendente, nunca `falhou`."""
    antes, upload_id = _segunda_execucao_maior(meta, travas)
    monkeypatch.setattr(banco_operacional, "PAGINAS_POR_PASSO", 1)
    fachada = _Sqlite3Limitado(banco_operacional.sqlite3, lambda nome: nome == "salesflow.db")
    monkeypatch.setattr(banco_operacional, "sqlite3", fachada)
    copias = _registrar_copias(monkeypatch)
    original = banco_operacional._verificar_prazo

    def verificar(prazo, situacao):
        original(prazo, situacao)
        if situacao.startswith("cópia para salesflow.db") and any(c[0] == "staging.db" for c in copias):
            raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(banco_operacional, "_verificar_prazo", verificar)
    iniciada, desfecho = executar(meta, travas, upload_id)

    [promocao] = [c for c in copias if c[0] == "staging.db"]
    assert promocao[3] & 0xFF == sqlite3.SQLITE_FULL, promocao     # reproduzido pelo SQLite
    [restauracao] = [c for c in copias if c[0] == f"{iniciada.execucao_id}.db"]
    assert restauracao[2:] == ("OperationalError", None, "database or disk is full")   # injetado
    assert (desfecho.motivo, desfecho.pendente, desfecho.estado, desfecho.etapa) == (
        "pendente_restauracao", True, "processando", "promocao")
    linha = linha_execucao(cru, iniciada.execucao_id)
    assert (linha["estado"], linha["etapa"], linha["banco_restaurado"]) == ("processando", "promocao", None)
    assert consultar_execucao(meta, iniciada.execucao_id).interrompida is True

    monkeypatch.undo()                   # "o disco foi liberado"
    recuperar_por_aquisicao(meta)
    final = linha_execucao(cru, iniciada.execucao_id)
    assert (final["estado"], final["banco_restaurado"]) == ("falhou", 1)
    assert assinatura(meta.banco_operacional) == antes


def test_t17_sqlite_full_real_na_reserva_da_ausencia(meta, cru, travas, monkeypatch):
    """REPRODUZIDO pelo SQLite: a reserva (vazia) com `max_page_count` 1 não cresce; a
    restauração da ausência remove a reserva e o operacional continua ausente."""
    upload_id = pre_validado(meta, vendas=vendas_grandes())
    monkeypatch.setattr(banco_operacional, "PAGINAS_POR_PASSO", 1)
    monkeypatch.setattr(banco_operacional, "sqlite3", _Sqlite3Limitado(
        banco_operacional.sqlite3, lambda nome: nome.startswith("salesflow.db.promocao-")))
    copias = _registrar_copias(monkeypatch)

    iniciada, desfecho = executar(meta, travas, upload_id)

    [promocao] = [c for c in copias if c[0] == "staging.db"]
    assert promocao[1].startswith("salesflow.db.promocao-") and promocao[3] & 0xFF == sqlite3.SQLITE_FULL
    assert (desfecho.estado, desfecho.motivo, desfecho.banco_restaurado) == ("falhou", "promocao_falhou", 1)
    operacional = Path(meta.banco_operacional)
    assert not operacional.exists() and not caminho_reserva(meta, iniciada.execucao_id).exists()
    assert not [p for p in operacional.parent.iterdir() if p.name.startswith("salesflow.db")]
