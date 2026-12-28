"""Limpeza segura das áreas `.pre-*` abandonadas (P4.5.6).

Tudo em `tmp_path`: app_meta, `runs/` e uploads gravados pelo código real. As datas das
áreas são recuadas com `os.utime` (nunca há espera de 24 h). Cada teste compara o retrato
completo de `runs/` (pastas, tamanhos, datas e SHA-256) antes e depois: o que não devia
ser removido continua byte a byte igual.
"""
import _winapi
import logging
import multiprocessing
import os
import shutil
import sqlite3
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import auxiliares_limpeza as aux
from api import limpeza
from api.limpeza import IDADE_MINIMA_S, limpar_areas_abandonadas
from api.main import create_app
from api.meta.repositorio import buscar_upload
from api.meta.trava import ConfigTrava, adquirir
from api.pre_validacao_upload import pre_validar_upload
from auxiliares_limpeza import areas_pre, criar_area, envelhecer, retrato, sem_area
from auxiliares_upload import CODIGO_MORTE, ESPERA_MAXIMA
from test_uvicorn_meta import ambiente, data_real_intocado, servidores  # noqa: F401 (fixtures)

CONTEXTO = multiprocessing.get_context("spawn")


# --- infraestrutura -----------------------------------------------------------------------------

@pytest.fixture
def base(settings_tmp):
    """Dois uploads reais (arquivos + registro) e o caminho de `runs/`."""
    ids = aux.gravar_uploads(settings_tmp.data_dir, 2)
    runs = Path(settings_tmp.runs_dir)
    return settings_tmp, runs, [runs / i for i in ids]


@pytest.fixture
def trava_global(base):
    settings = base[0]
    travas = []

    def _adquirir(**extra):
        trava = adquirir(settings, "pre_validacao", str(uuid.uuid4()), instancia=str(uuid.uuid4()), **extra)
        travas.append(trava)
        return trava

    yield _adquirir
    for trava in travas:
        trava.abandonar()


def limpar(settings, trava):
    return limpeza.limpar_areas_abandonadas(settings, trava)


def junction(link, alvo):
    _winapi.CreateJunction(str(alvo), str(link))


@pytest.fixture
def fora(tmp_path):
    """Pasta FORA de runs/ com a forma de uma área (`raw/`), alvo dos links nos testes: só a
    recusa do link a protege (a forma e a idade, sozinhas, a deixariam ser removida)."""
    pasta = tmp_path / "fora"
    (pasta / "raw").mkdir(parents=True)
    (pasta / "raw" / "precioso.txt").write_bytes(b"nao pode sumir")
    envelhecer(pasta)
    return pasta


# --- o que é removido ---------------------------------------------------------------------------

@pytest.mark.parametrize("forma", ["vazia", "raw", "completa"])
def test_area_abandonada_ha_mais_de_24_h_e_removida(base, trava_global, forma):
    settings, runs, (pasta, outra) = base
    area = criar_area(pasta, forma)
    envelhecer(area)
    antes = retrato(runs)

    resultado = limpar(settings, trava_global())

    assert resultado.removidas == (area,) and resultado.falhas == ()
    assert not area.exists()
    assert retrato(runs) == sem_area(antes, area, runs)      # originais e o resto intactos


def test_varias_areas_de_varios_uploads(base, trava_global):
    settings, runs, pastas = base
    areas = [criar_area(p, f) for p in pastas for f in ("vazia", "completa")]
    for area in areas:
        envelhecer(area)
    antes = retrato(runs)
    resultado = limpar(settings, trava_global())
    assert sorted(resultado.removidas) == sorted(areas)
    esperado = antes
    for area in areas:
        esperado = sem_area(esperado, area, runs)
    assert retrato(runs) == esperado


# --- idade ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("idade, removida", [(IDADE_MINIMA_S - 60, False), (IDADE_MINIMA_S + 60, True)])
def test_idade_minima_de_24_h(base, trava_global, idade, removida):
    settings, runs, (pasta, _) = base
    area = criar_area(pasta)
    envelhecer(area, idade)
    assert IDADE_MINIMA_S == 24 * 3600
    resultado = limpar(settings, trava_global())
    assert area.exists() is not removida
    assert (resultado.removidas == (area,)) is removida


def test_arquivo_recente_no_fundo_da_arvore_mantem_a_area(base, trava_global):
    """A idade é a da modificação mais recente em TODA a árvore, não a do diretório."""
    settings, runs, (pasta, _) = base
    area = criar_area(pasta)
    envelhecer(area)
    profundo = area / "trabalho" / "processed" / "vendas_limpas.csv"
    os.utime(profundo, None)                           # só este arquivo é recente
    os.utime(profundo.parent, (time.time() - aux.VELHA_S,) * 2)
    os.utime(area / "trabalho", (time.time() - aux.VELHA_S,) * 2)
    assert area.stat().st_mtime < time.time() - IDADE_MINIMA_S
    antes = retrato(runs)
    assert limpar(settings, trava_global()).removidas == ()
    assert retrato(runs) == antes


def test_data_no_futuro_nao_conta_como_antiga(base, trava_global):
    settings, runs, (pasta, _) = base
    area = criar_area(pasta)
    envelhecer(area)
    futuro = time.time() + 10 * aux.HORA
    os.utime(area / "raw" / "vendas.csv", (futuro, futuro))
    os.utime(area / "raw", (time.time() - aux.VELHA_S,) * 2)
    os.utime(area, (time.time() - aux.VELHA_S,) * 2)
    assert limpar(settings, trava_global()).removidas == ()
    assert area.exists()


# --- o que NUNCA é tocado ----------------------------------------------------------------------------

def _caso(nome, runs, pasta):
    """Cria, já envelhecido, um caminho que a limpeza NÃO pode remover."""
    u = str(uuid.uuid4())
    if nome == "nome_fora_do_padrao":
        return criar_area(pasta, nome=".pre-xyz")
    if nome == "uuid_maiusculo":
        return criar_area(pasta, nome=f".pre-{u.upper()}")
    if nome == "uuid_v1":
        return criar_area(pasta, nome=f".pre-{uuid.uuid1()}")
    if nome == "arquivo_com_nome_de_area":
        caminho = pasta / f".pre-{u}"
        caminho.write_bytes(b"x")
        return caminho
    if nome == "conteudo_inesperado_arquivo":
        area = criar_area(pasta)
        (area / "anotacoes.txt").write_bytes(b"de outra coisa")
        return area
    if nome == "conteudo_inesperado_pasta":
        area = criar_area(pasta, "raw")
        (area / "backup").mkdir()
        return area
    if nome == "upload_nao_registrado":
        return criar_area(runs / str(uuid.uuid4()))
    if nome == "pai_que_nao_e_upload":
        return criar_area(runs / "outra_operacao")
    if nome == "direto_em_runs":
        return criar_area(runs)
    if nome == "aninhada_no_raw_original":
        return criar_area(pasta / "raw")
    if nome == "dentro_de_parcial_de_upload":
        return criar_area(runs / f".parcial-{u}")
    if nome == "parcial_de_upload":
        parcial = runs / f".parcial-{u}" / "raw"
        parcial.mkdir(parents=True)
        (parcial / "vendas.csv").write_bytes(b"em gravacao")
        return parcial.parent
    raise AssertionError(nome)


CASOS = ["nome_fora_do_padrao", "uuid_maiusculo", "uuid_v1", "arquivo_com_nome_de_area",
         "conteudo_inesperado_arquivo", "conteudo_inesperado_pasta", "upload_nao_registrado",
         "pai_que_nao_e_upload", "direto_em_runs", "aninhada_no_raw_original",
         "dentro_de_parcial_de_upload", "parcial_de_upload"]


@pytest.mark.parametrize("nome", CASOS)
def test_caminho_que_nao_e_area_da_pre_validacao_nao_e_tocado(base, trava_global, nome):
    settings, runs, (pasta, _) = base
    alvo = _caso(nome, runs, pasta)
    envelhecer(runs)                                    # TUDO velho: só a idade não basta
    valida = criar_area(pasta)                          # controle: esta é removida
    envelhecer(valida)
    antes = retrato(runs)

    resultado = limpar(settings, trava_global())

    assert resultado.removidas == (valida,) and resultado.falhas == ()
    assert alvo.exists()
    assert retrato(runs) == sem_area(antes, valida, runs)


@pytest.mark.parametrize("onde", ["a_propria_area", "dentro_da_area", "pasta_do_upload"])
def test_junction_nunca_e_seguida_nem_removida(base, trava_global, fora, onde):
    settings, runs, (pasta, _) = base
    if onde == "a_propria_area":
        link = pasta / f".pre-{uuid.uuid4()}"
        junction(link, fora)
    elif onde == "dentro_da_area":
        area = criar_area(pasta, "vazia")
        link = area / "raw"
        junction(link, fora / "raw")
    else:
        u = str(uuid.uuid4())
        alvo_upload = fora / u
        criar_area(alvo_upload, "raw")
        envelhecer(fora)
        link = runs / buscar_upload(settings, pasta.name).id   # nome de upload registrado...
        shutil.rmtree(pasta)                                    # ...trocado por uma junction
        junction(link, alvo_upload)
    envelhecer(runs)
    antes_fora, antes = retrato(fora), retrato(runs)

    resultado = limpar(settings, trava_global())

    assert resultado.removidas == () and resultado.falhas == ()
    assert os.path.lexists(link)
    assert retrato(fora) == antes_fora and retrato(runs) == antes
    assert (fora / "raw" / "precioso.txt").read_bytes() == b"nao pode sumir"
    for caminho in (link, *link.parent.iterdir()):
        assert os.lstat(caminho).st_mtime < time.time() - IDADE_MINIMA_S, caminho   # protegida só pelo link


def test_link_simbolico_nunca_e_seguido(base, trava_global, fora):
    settings, runs, (pasta, _) = base
    area = criar_area(pasta, "vazia")
    try:
        os.symlink(fora, area / "raw", target_is_directory=True)
    except OSError as erro:
        pytest.skip(f"links simbólicos exigem privilégio nesta máquina: {erro}")
    envelhecer(runs)
    antes_fora = retrato(fora)
    assert limpar(settings, trava_global()).removidas == ()
    assert area.exists() and retrato(fora) == antes_fora


def test_sem_runs_nao_cria_nada(settings_tmp):
    from api.meta.esquema import inicializar_banco_meta

    inicializar_banco_meta(settings_tmp)
    trava = adquirir(settings_tmp, "pre_validacao", str(uuid.uuid4()), instancia=str(uuid.uuid4()))
    try:
        assert limpar_areas_abandonadas(settings_tmp, trava).removidas == ()
        assert not Path(settings_tmp.runs_dir).exists()
    finally:
        trava.abandonar()


# --- trava e falhas ---------------------------------------------------------------------------------

def test_sem_a_posse_da_trava_nada_e_removido(base, trava_global, caplog):
    settings, runs, (pasta, outra) = base
    for area in (criar_area(pasta), criar_area(outra)):
        envelhecer(area)
    trava = trava_global()
    trava.abandonar(invalidar=True)                    # posse perdida antes da limpeza
    antes = retrato(runs)
    with caplog.at_level(logging.WARNING, logger="api.limpeza"):
        resultado = limpar(settings, trava)
    assert resultado.removidas == () and retrato(runs) == antes
    assert caplog.text.count("trava foi perdida") == 1      # para na primeira: não segue tentando


def test_trava_expirada_e_tomada_por_outro_impede_a_remocao(base, trava_global):
    settings, runs, (pasta, _) = base
    area = criar_area(pasta)
    envelhecer(area)
    velha = trava_global(config=ConfigTrava(prazo_s=0.3, renovacao_s=0.1, timeout_aquisicao_s=1.0))
    velha._encerrar_renovacao()
    time.sleep(0.5)
    trava_global()                                     # outra instância tomou a trava
    assert limpar(settings, velha).removidas == ()
    assert area.exists()


def test_falha_de_remocao_e_registrada_e_ignorada(base, trava_global, caplog):
    """No Windows, arquivo aberto não pode ser apagado: a área falha, a outra é removida."""
    settings, runs, (pasta, outra) = base
    presa, livre = criar_area(pasta), criar_area(outra)
    for area in (presa, livre):
        envelhecer(area)
    trava = trava_global()
    aberto = open(presa / "raw" / "vendas.csv", "rb")
    try:
        with caplog.at_level(logging.WARNING, logger="api.limpeza"):
            resultado = limpar(settings, trava)
        assert resultado.removidas == (livre,) and resultado.falhas == (presa,)
        assert "falha ao tratar" in caplog.text and presa.name in caplog.text
        assert (presa / "raw" / "vendas.csv").exists()
    finally:
        aberto.close()

    # a remoção parcial mudou a data: só volta a ser candidata 24 h depois
    assert limpar(settings, trava).removidas == ()
    envelhecer(presa)
    assert limpar(settings, trava).removidas == (presa,)


def test_erro_inesperado_nunca_propaga(base, trava_global, monkeypatch, caplog):
    settings, runs, (pasta, _) = base
    envelhecer(criar_area(pasta))

    def quebrado(*_):
        raise PermissionError("acesso negado")

    monkeypatch.setattr(limpeza, "_candidatas", quebrado)
    with caplog.at_level(logging.WARNING, logger="api.limpeza"):
        resultado = limpar(settings, trava_global())
    assert resultado.removidas == () and "falhou" in caplog.text


def test_app_meta_indisponivel_durante_a_conferencia_vira_falha_registrada(base, trava_global, monkeypatch):
    settings, runs, (pasta, outra) = base
    a, b = criar_area(pasta), criar_area(outra)
    for area in (a, b):
        envelhecer(area)
    original = limpeza.buscar_upload

    def instavel(settings, upload_id):
        if upload_id == pasta.name:
            raise sqlite3.OperationalError("database is locked")
        return original(settings, upload_id)

    monkeypatch.setattr(limpeza, "buscar_upload", instavel)
    resultado = limpar(settings, trava_global())
    assert resultado.falhas == (a,) and resultado.removidas == (b,)
    assert a.exists()


def test_limite_de_remocoes_por_chamada(base, trava_global, monkeypatch):
    settings, runs, (pasta, _) = base
    areas = [criar_area(pasta, "vazia") for _ in range(3)]
    for area in areas:
        envelhecer(area)
    monkeypatch.setattr(limpeza, "MAXIMO_POR_CHAMADA", 2)
    trava = trava_global()
    assert len(limpar(settings, trava).removidas) == 2
    assert len(limpar(settings, trava).removidas) == 1
    assert areas_pre(runs) == []


# --- integração com a pré-validação --------------------------------------------------------------------

def test_pre_validacao_remove_as_abandonadas_antes_do_ensaio(base):
    settings, runs, (pasta, outra) = base
    abandonadas = [criar_area(pasta), criar_area(outra, "raw")]
    for area in abandonadas:
        envelhecer(area)
    recente = criar_area(outra)                        # < 24 h: fica
    originais = {p.name: retrato(p / "raw") for p in (pasta, outra)}

    concluida = pre_validar_upload(settings, pasta.name, instancia=str(uuid.uuid4()))

    assert concluida.upload.estado in ("pre_validada", "descartada")
    assert areas_pre(runs) == [recente]                # a própria área também foi removida
    assert {p.name: retrato(p / "raw") for p in (pasta, outra)} == originais


def test_falha_na_limpeza_nao_muda_o_desfecho(base):
    settings, runs, (pasta, outra) = base
    presa = criar_area(outra)
    envelhecer(presa)
    with open(presa / "raw" / "vendas.csv", "rb"):
        concluida = pre_validar_upload(settings, pasta.name, instancia=str(uuid.uuid4()))
    assert concluida.upload.estado in ("pre_validada", "descartada")
    assert presa.exists()


def test_trava_ocupada_nao_limpa(base, trava_global):
    settings, runs, (pasta, _) = base
    area = criar_area(pasta)
    envelhecer(area)
    trava_global()                                      # outra operação ativa
    from api.meta.trava import TravaOcupada

    with pytest.raises(TravaOcupada):
        pre_validar_upload(settings, pasta.name, instancia=str(uuid.uuid4()))
    assert area.exists()


def test_subida_da_aplicacao_nao_limpa(base):
    settings, runs, (pasta, _) = base
    area = criar_area(pasta)
    envelhecer(area)
    antes = retrato(runs)
    with TestClient(create_app(settings)) as cliente:
        assert cliente.get("/api/ping").status_code == 200
        assert retrato(runs) == antes
    assert retrato(runs) == antes


# --- concorrência entre processos --------------------------------------------------------------------

def _processo(alvo, *args):
    processo = CONTEXTO.Process(target=alvo, args=args)
    processo.start()
    return processo


def _receber(fila):
    return fila.get(timeout=ESPERA_MAXIMA * 2)


def _encerrar(*processos):
    for processo in processos:
        processo.join(timeout=ESPERA_MAXIMA)
        if processo.is_alive():
            processo.kill()
            processo.join(timeout=10)
            pytest.fail(f"processo {processo.pid} não terminou")


def test_processo_morto_no_ensaio_deixa_area_que_outro_processo_limpa(base):
    settings, runs, (pasta, outra) = base
    originais = retrato(pasta / "raw")
    fila, continuar = CONTEXTO.Queue(), CONTEXTO.Event()

    morto = _processo(aux.filho_pre_valida, str(settings.data_dir), pasta.name, fila, "morre", continuar)
    evento, area = _receber(fila)
    morto.join(timeout=ESPERA_MAXIMA)
    assert (evento, morto.exitcode) == ("ensaio", CODIGO_MORTE)
    area = Path(area)
    assert area.parent == pasta and (area / "raw").is_dir()      # o lixo real do processo morto
    assert buscar_upload(settings, pasta.name).estado == "recebida"

    time.sleep(2.2)                                    # a trava do morto (2 s) expira
    fila2 = CONTEXTO.Queue()
    jovem = _processo(aux.filho_pre_valida, str(settings.data_dir), outra.name, fila2, "normal", continuar)
    fim, desfecho, removidas = _receber(fila2)
    _encerrar(jovem)
    assert fim == "fim" and desfecho in ("pre_validada", "descartada") and removidas == []
    assert area.exists()                               # < 24 h: continua

    envelhecer(area)
    fila3 = CONTEXTO.Queue()
    limpador = _processo(aux.filho_pre_valida, str(settings.data_dir), pasta.name, fila3, "normal", continuar)
    fim, desfecho, removidas = _receber(fila3)
    _encerrar(limpador)
    assert fim == "fim" and desfecho in ("pre_validada", "descartada"), desfecho
    assert removidas == [str(area)] and not area.exists()
    assert retrato(pasta / "raw") == originais         # originais do upload do morto intactos
    assert areas_pre(runs) == []


def test_area_de_pre_validacao_ativa_nunca_e_removida_por_outra_instancia(base):
    """Mesmo envelhecida à força, a área de um ensaio em andamento é protegida pela trava."""
    settings, runs, (pasta, outra) = base
    fila, continuar = CONTEXTO.Queue(), CONTEXTO.Event()
    ativo = _processo(aux.filho_pre_valida, str(settings.data_dir), pasta.name, fila, "pausa", continuar)
    try:
        evento, area = _receber(fila)                  # o ativo já passou pela própria limpeza
        area = Path(area)
        envelhecer(area)                               # parece abandonada, mas está em uso
        abandonada = criar_area(outra)                 # e uma abandonada de verdade
        envelhecer(abandonada)
        antes = retrato(runs)

        fila2 = CONTEXTO.Queue()
        outro = _processo(aux.filho_pre_valida, str(settings.data_dir), outra.name, fila2, "normal", continuar)
        fim, desfecho, removidas = _receber(fila2)
        _encerrar(outro)
        assert (fim, desfecho, removidas) == ("fim", "TravaOcupada", [])
        assert retrato(runs) == antes                  # nem a ativa nem a abandonada
    finally:
        continuar.set()
    fim, desfecho, _ = _receber(fila)
    _encerrar(ativo)
    assert fim == "fim" and desfecho in ("pre_validada", "descartada"), desfecho
    assert not area.exists()                           # removida pelo próprio dono

    fila3 = CONTEXTO.Queue()
    depois = _processo(aux.filho_pre_valida, str(settings.data_dir), outra.name, fila3, "normal", continuar)
    fim, desfecho, removidas = _receber(fila3)
    _encerrar(depois)
    assert removidas == [str(abandonada)] and areas_pre(runs) == []


def test_instancias_simultaneas_limpam_cada_area_uma_unica_vez(settings_tmp):
    ids = aux.gravar_uploads(settings_tmp.data_dir, 4)
    runs = Path(settings_tmp.runs_dir)
    abandonadas = [criar_area(runs / i) for i in ids[:2] for _ in range(2)]
    for area in abandonadas:
        envelhecer(area)
    largada, continuar = CONTEXTO.Barrier(2), CONTEXTO.Event()
    filas = [CONTEXTO.Queue() for _ in range(2)]
    processos = [_processo(aux.filho_pre_valida, str(settings_tmp.data_dir), ids[2 + i], filas[i], "normal",
                           continuar, largada) for i in range(2)]
    resultados = [_receber(f) for f in filas]
    _encerrar(*processos)

    assert all(r[0] == "fim" for r in resultados), resultados
    desfechos = sorted(r[1] for r in resultados)
    assert all(d in ("pre_validada", "descartada", "TravaOcupada") for d in desfechos), desfechos
    assert any(d != "TravaOcupada" for d in desfechos)
    removidas = [p for r in resultados for p in r[2]]
    assert sorted(removidas) == sorted(str(a) for a in abandonadas)    # cada uma uma única vez
    assert areas_pre(runs) == []


# --- Uvicorn real ---------------------------------------------------------------------------------------

def test_uvicorn_real_nao_limpa_na_subida_e_limpa_na_pre_validacao(ambiente, servidores, data_real_intocado):
    from test_uvicorn_upload import encerrar_limpo, requisitar, subir

    ids = aux.gravar_uploads(ambiente["dados"], 2)
    runs = Path(ambiente["settings"].runs_dir)
    area = criar_area(runs / ids[0])
    envelhecer(area)
    antes = retrato(runs)

    servidor = subir(servidores, ambiente, "limpeza")
    assert retrato(runs) == antes                      # a subida não limpa
    status, _, corpo = requisitar(servidor, "POST", f"/api/uploads/{ids[1]}/pre-validacao")
    assert status in (200, 422), corpo                # pré-validada ou descartada: ambas limpam antes
    assert not area.exists() and areas_pre(runs) == []
    assert retrato(runs) == sem_area(antes, area, runs)   # nada além da área mudou
    encerrar_limpo(servidor)
