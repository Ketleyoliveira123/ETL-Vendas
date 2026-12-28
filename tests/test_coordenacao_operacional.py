"""Coordenação de leitura/escrita do operacional (P4.6.2): `api/coordenacao_operacional.py`.

Tudo em diretório temporário (`settings_tmp`). Processos reais (spawn) para provar o lock
entre processos e a liberação depois de morte abrupta.
"""
import contextlib
import hashlib
import multiprocessing
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

import auxiliares_coordenacao as aux
from api import coordenacao_operacional as coord
from api.coordenacao_operacional import (
    CoordenacaoIndisponivel,
    LockIndisponivel,
    caminho_coordenacao,
    escrita_exclusiva,
    leitura_compartilhada,
    preparar_coordenacao,
)

CONTEXTO = multiprocessing.get_context("spawn")
MARGEM_PRAZO_S = 0.25      # a recusa passa do prazo em dezenas de ms (P4.6.1); folga para máquina carregada
GERENTES = {"leitura": leitura_compartilhada, "escrita": escrita_exclusiva}


# --- infraestrutura -------------------------------------------------------------------------

@pytest.fixture
def preparado(settings_tmp):
    preparar_coordenacao(settings_tmp)
    return settings_tmp


@pytest.fixture
def processos():
    criados = []
    yield criados
    for processo in criados:
        if processo.is_alive():
            processo.kill()
            processo.join(aux.ESPERA_MAXIMA)


def iniciar_segurador(processos, settings, tipo, **extra):
    pronto, soltar, fila = CONTEXTO.Event(), CONTEXTO.Event(), CONTEXTO.Queue()
    processo = CONTEXTO.Process(target=aux.filho_segura,
                                args=(str(settings.data_dir), tipo, pronto, soltar, fila), kwargs=extra)
    processo.start()
    processos.append(processo)
    assert pronto.wait(aux.ESPERA_MAXIMA), "o filho não ficou pronto"
    evento = fila.get(timeout=aux.ESPERA_MAXIMA)
    assert evento[0] == "pegou", evento
    return processo, soltar, fila, evento[2]


def soltar_e_juntar(processo, soltar, fila, *_):
    soltar.set()
    evento = fila.get(timeout=aux.ESPERA_MAXIMA)
    assert evento[0] == "soltou", evento
    processo.join(aux.ESPERA_MAXIMA)
    assert processo.exitcode == 0
    return evento[2]


def tentar_em_processo(processos, settings, tipo, prazo_s):
    fila = CONTEXTO.Queue()
    processo = CONTEXTO.Process(target=aux.filho_tenta, args=(str(settings.data_dir), tipo, prazo_s, fila))
    processo.start()
    processos.append(processo)
    resultado = fila.get(timeout=prazo_s + aux.ESPERA_MAXIMA)
    processo.join(aux.ESPERA_MAXIMA)
    assert resultado[0] != "erro", resultado
    return resultado


def tentar(settings, tipo, prazo_s):
    inicio = time.monotonic()
    try:
        with GERENTES[tipo](settings, prazo_s=prazo_s):
            return "obteve", time.monotonic() - inicio
    except LockIndisponivel:
        return "indisponivel", time.monotonic() - inicio


def esperar_obter(settings, tipo, resultado):
    """Em thread: espera o lock (prazo longo) e anota o instante monotônico em que o obteve."""
    try:
        with GERENTES[tipo](settings, prazo_s=aux.ESPERA_MAXIMA):
            resultado["em"] = time.monotonic()
    except BaseException as erro:  # noqa: BLE001
        resultado["erro"] = repr(erro)


def retrato(caminho):
    info = os.stat(caminho)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, hashlib.sha256(Path(caminho).read_bytes()).hexdigest()


def irmaos(settings):
    """Tudo no data/ que começa com o nome do arquivo de coordenação, menos ele mesmo."""
    caminho = caminho_coordenacao(settings)
    return sorted(p.name for p in Path(settings.data_dir).iterdir()
                  if p.name.startswith(caminho.name) and p.name != caminho.name)


def criar_wal(caminho):
    with contextlib.closing(sqlite3.connect(caminho, autocommit=True)) as conn:
        assert conn.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
        conn.execute(coord._DDL)
        conn.execute("INSERT INTO coordenacao VALUES (1)")


def criar_sem_tabela(caminho):
    with contextlib.closing(sqlite3.connect(caminho, autocommit=True)) as conn:
        conn.execute("CREATE TABLE outra (x INTEGER)")


def criar_com_conteudo_errado(caminho):
    with contextlib.closing(sqlite3.connect(caminho, autocommit=True)) as conn:
        conn.execute(coord._DDL)


def criar_com_tabela_a_mais(caminho):
    with contextlib.closing(sqlite3.connect(caminho, autocommit=True)) as conn:
        conn.execute(coord._DDL)
        conn.execute("INSERT INTO coordenacao VALUES (1)")
        conn.execute("CREATE TABLE intrusa (x INTEGER)")


def criar_corrompido(caminho):
    """Cabeçalho válido (journal de rollback) e o resto da página 1 destruído."""
    with contextlib.closing(sqlite3.connect(caminho, autocommit=True)) as conn:
        conn.execute(coord._DDL)
        conn.execute("INSERT INTO coordenacao VALUES (1)")
    conteudo = Path(caminho).read_bytes()
    Path(caminho).write_bytes(conteudo[:100] + b"\xff" * (len(conteudo) - 100))


INVALIDOS = {
    "wal": criar_wal,
    "corrompido": criar_corrompido,
    "sem_tabela": criar_sem_tabela,
    "sem_a_linha": criar_com_conteudo_errado,
    "tabela_a_mais": criar_com_tabela_a_mais,
    "nao_sqlite": lambda caminho: Path(caminho).write_bytes(b"isto nao e um banco" * 20),
    "vazio": lambda caminho: Path(caminho).write_bytes(b""),
}


# --- preparo ----------------------------------------------------------------------------------

def test_preparar_cria_o_arquivo_em_journal_de_rollback_com_uma_linha(settings_tmp):
    caminho = caminho_coordenacao(settings_tmp)
    assert caminho == Path(settings_tmp.data_dir) / "coordenacao_operacional.db"
    assert not caminho.exists()

    preparar_coordenacao(settings_tmp)

    cabecalho = caminho.read_bytes()[:100]
    assert cabecalho.startswith(b"SQLite format 3\x00") and (cabecalho[18], cabecalho[19]) == (1, 1)
    with contextlib.closing(sqlite3.connect(caminho.as_uri() + "?mode=ro", uri=True)) as conn:
        assert conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema").fetchall() == coord._ESQUEMA
        assert conn.execute("SELECT id FROM coordenacao").fetchall() == [(1,)]
    assert irmaos(settings_tmp) == []           # nem temporário nem -journal


def test_preparar_e_idempotente_e_nunca_reescreve(preparado):
    antes = retrato(caminho_coordenacao(preparado))
    for _ in range(3):
        preparar_coordenacao(preparado)
    with leitura_compartilhada(preparado, prazo_s=1):
        pass
    with escrita_exclusiva(preparado, prazo_s=1):
        pass
    assert retrato(caminho_coordenacao(preparado)) == antes
    assert irmaos(preparado) == []


def test_preparar_em_varios_processos_ao_mesmo_tempo_publica_um_unico_arquivo(settings_tmp, processos):
    largada, fila = CONTEXTO.Event(), CONTEXTO.Queue()
    for _ in range(6):
        processo = CONTEXTO.Process(target=aux.filho_prepara, args=(str(settings_tmp.data_dir), largada, fila))
        processo.start()
        processos.append(processo)
    time.sleep(1.0)                              # todos importados e parados na largada
    largada.set()
    resultados = [fila.get(timeout=aux.ESPERA_MAXIMA) for _ in range(6)]
    for processo in processos:
        processo.join(aux.ESPERA_MAXIMA)
    assert [r[0] for r in resultados] == ["ok"] * 6, resultados
    assert irmaos(settings_tmp) == []
    preparar_coordenacao(settings_tmp)           # o que ficou é válido
    with escrita_exclusiva(settings_tmp, prazo_s=1):
        pass


@pytest.mark.parametrize("tipo", INVALIDOS)
def test_preparar_recusa_um_arquivo_existente_invalido_sem_alterar_nada(settings_tmp, tipo):
    caminho = caminho_coordenacao(settings_tmp)
    INVALIDOS[tipo](caminho)
    antes = retrato(caminho)
    nomes = sorted(os.listdir(settings_tmp.data_dir))

    with pytest.raises(CoordenacaoIndisponivel):
        preparar_coordenacao(settings_tmp)

    assert retrato(caminho) == antes
    assert sorted(os.listdir(settings_tmp.data_dir)) == nomes   # nem -wal/-shm, nem temporário


def test_preparar_que_falha_ao_publicar_remove_so_o_proprio_temporario(settings_tmp, monkeypatch):
    def link_falha(origem, destino):
        raise OSError("sem suporte a link físico")
    monkeypatch.setattr(coord.os, "link", link_falha)

    with pytest.raises(CoordenacaoIndisponivel, match="não foi possível criar"):
        preparar_coordenacao(settings_tmp)

    assert not caminho_coordenacao(settings_tmp).exists()
    assert irmaos(settings_tmp) == []


def test_preparar_perde_a_corrida_de_publicacao_sem_erro(settings_tmp, monkeypatch):
    """Outro processo publicou entre a checagem e o link: o link falha com FileExistsError,
    o arquivo do outro é mantido e conferido."""
    original = coord.os.link

    def outro_publica_antes(origem, destino):
        original(origem, str(destino) + ".outro")
        os.replace(str(destino) + ".outro", destino)   # "o outro" publicou o mesmo conteúdo
        return original(origem, destino)                # → FileExistsError
    monkeypatch.setattr(coord.os, "link", outro_publica_antes)

    preparar_coordenacao(settings_tmp)

    assert irmaos(settings_tmp) == []
    with escrita_exclusiva(settings_tmp, prazo_s=1):
        pass


def test_preparar_sem_o_diretorio_de_dados_falha_fechado(settings_tmp, tmp_path):
    from api.config import Settings

    inexistente = Settings.para_diretorio(tmp_path / "nao_existe")
    with pytest.raises(CoordenacaoIndisponivel):
        preparar_coordenacao(inexistente)
    assert not (tmp_path / "nao_existe").exists()


# --- falha fechada ao adquirir ----------------------------------------------------------------

@pytest.mark.parametrize("tipo", GERENTES)
def test_adquirir_sem_o_arquivo_falha_fechado_e_nao_cria_nada(settings_tmp, tipo):
    with pytest.raises(CoordenacaoIndisponivel):
        with GERENTES[tipo](settings_tmp, prazo_s=0.5):
            pytest.fail("não podia entrar")
    assert os.listdir(settings_tmp.data_dir) == []


@pytest.mark.parametrize("invalido", INVALIDOS)
@pytest.mark.parametrize("tipo", GERENTES)
def test_adquirir_recusa_arquivo_invalido_sem_alterar_nada(settings_tmp, tipo, invalido):
    caminho = caminho_coordenacao(settings_tmp)
    INVALIDOS[invalido](caminho)
    antes, nomes = retrato(caminho), sorted(os.listdir(settings_tmp.data_dir))

    with pytest.raises(CoordenacaoIndisponivel):
        with GERENTES[tipo](settings_tmp, prazo_s=0.5):
            pytest.fail("não podia entrar")

    assert retrato(caminho) == antes
    assert sorted(os.listdir(settings_tmp.data_dir)) == nomes


@pytest.mark.parametrize("tipo", GERENTES)
def test_wal_e_recusado_pelo_cabecalho_sem_nem_conectar(settings_tmp, tipo, monkeypatch):
    criar_wal(caminho_coordenacao(settings_tmp))
    conexoes = []
    original = coord.sqlite3.connect
    monkeypatch.setattr(coord.sqlite3, "connect", lambda *a, **k: conexoes.append(a) or original(*a, **k))

    with pytest.raises(CoordenacaoIndisponivel, match="WAL não é aceito"):
        with GERENTES[tipo](settings_tmp, prazo_s=0.5):
            pytest.fail("não podia entrar")
    assert conexoes == []


@pytest.mark.parametrize("tipo", GERENTES)
def test_arquivo_que_some_depois_do_cabecalho_nao_e_recriado(settings_tmp, tipo, monkeypatch):
    """A corrida entre conferir o cabeçalho e conectar: `mode=rw` nunca cria o arquivo."""
    monkeypatch.setattr(coord, "_conferir_cabecalho", lambda caminho: None)
    with pytest.raises(CoordenacaoIndisponivel):
        with GERENTES[tipo](settings_tmp, prazo_s=0.5):
            pytest.fail("não podia entrar")
    assert os.listdir(settings_tmp.data_dir) == []


@pytest.mark.parametrize("tipo", GERENTES)
def test_wal_que_escapa_do_cabecalho_e_recusado_sob_o_lock(settings_tmp, tipo, monkeypatch):
    """Segunda linha de defesa: o journal efetivo é conferido com o lock em mãos."""
    criar_wal(caminho_coordenacao(settings_tmp))
    monkeypatch.setattr(coord, "_conferir_cabecalho", lambda caminho: None)
    with pytest.raises(CoordenacaoIndisponivel, match="journal 'wal'"):
        with GERENTES[tipo](settings_tmp, prazo_s=0.5):
            pytest.fail("não podia entrar")


@pytest.mark.skipif(sys.platform != "win32", reason="no Windows, arquivo aberto pelo SQLite não pode ser renomeado")
@pytest.mark.parametrize("com_erro", [False, True], ids=["normal", "com_erro"])
@pytest.mark.parametrize("tipo", GERENTES)
def test_a_conexao_e_fechada_ao_sair_do_bloco(preparado, tipo, com_erro):
    caminho = caminho_coordenacao(preparado)
    with contextlib.suppress(ZeroDivisionError):
        with GERENTES[tipo](preparado, prazo_s=1):
            if com_erro:
                1 / 0
    movido = caminho.with_name(caminho.name + ".movido")
    os.rename(caminho, movido)                   # falharia (WinError 32) com um handle aberto
    os.rename(movido, caminho)


@pytest.mark.parametrize("prazo", [0, -1, float("nan"), float("inf"), True, "1", None])
@pytest.mark.parametrize("tipo", GERENTES)
def test_prazo_invalido_e_recusado_antes_de_abrir(preparado, tipo, prazo):
    with pytest.raises((TypeError, ValueError)):
        with GERENTES[tipo](preparado, prazo_s=prazo):
            pytest.fail("não podia entrar")


# --- semântica do lock --------------------------------------------------------------------------

def test_leituras_convivem_entre_processos_e_excluem_a_escrita(preparado, processos):
    seguradores = [iniciar_segurador(processos, preparado, "leitura") for _ in range(4)]

    quinta = tentar_em_processo(processos, preparado, "leitura", 0.5)
    escrita = tentar_em_processo(processos, preparado, "escrita", 0.5)
    pegaram = [s[3] for s in seguradores]
    soltaram = [soltar_e_juntar(*s) for s in seguradores]

    assert max(pegaram) < min(soltaram)          # as quatro estiveram com o lock ao mesmo tempo
    assert quinta[0] == "obteve"
    assert escrita[0] == "indisponivel"


def test_leituras_convivem_entre_threads_e_excluem_a_escrita(preparado, processos):
    n = 8
    barreira, liberar, erros = threading.Barrier(n + 1, timeout=aux.ESPERA_MAXIMA), threading.Event(), []

    def leitora():
        try:
            with leitura_compartilhada(preparado, prazo_s=2):
                barreira.wait()
                liberar.wait(aux.ESPERA_MAXIMA)
        except BaseException as erro:  # noqa: BLE001
            erros.append(repr(erro))

    threads = [threading.Thread(target=leitora) for _ in range(n)]
    for t in threads:
        t.start()
    try:
        barreira.wait()                          # as n threads estão dentro do lock juntas
        escrita_aqui = tentar(preparado, "escrita", 0.5)
        escrita_fora = tentar_em_processo(processos, preparado, "escrita", 0.5)
    finally:
        liberar.set()
        for t in threads:
            t.join(aux.ESPERA_MAXIMA)
    assert erros == []
    assert escrita_aqui[0] == escrita_fora[0] == "indisponivel"


def test_escrita_exclui_leituras_e_outra_escrita_em_processo_e_thread(preparado, processos):
    segurador = iniciar_segurador(processos, preparado, "escrita")

    assert tentar_em_processo(processos, preparado, "leitura", 0.5)[0] == "indisponivel"
    assert tentar(preparado, "leitura", 0.5)[0] == "indisponivel"
    assert tentar_em_processo(processos, preparado, "escrita", 0.5)[0] == "indisponivel"

    espera = {}
    thread = threading.Thread(target=esperar_obter, args=(preparado, "leitura", espera))
    thread.start()
    time.sleep(0.3)
    soltou = soltar_e_juntar(*segurador)
    thread.join(aux.ESPERA_MAXIMA)
    assert "em" in espera, espera
    assert espera["em"] - soltou < 0.5           # obtido logo depois da soltura


def test_a_escrita_nao_e_reentrante_no_mesmo_processo(preparado):
    """Documenta o limite: quem segura a escrita e pede outra espera por si mesmo."""
    with escrita_exclusiva(preparado, prazo_s=1):
        assert tentar(preparado, "escrita", 0.3)[0] == "indisponivel"
        assert tentar(preparado, "leitura", 0.3)[0] == "indisponivel"


def test_a_escrita_espera_ate_a_ultima_leitura_soltar(preparado, processos):
    seguradores = [iniciar_segurador(processos, preparado, "leitura") for _ in range(3)]
    assert tentar(preparado, "escrita", 0.5)[0] == "indisponivel"
    soltar_e_juntar(*seguradores[0])
    soltar_e_juntar(*seguradores[1])
    assert tentar_em_processo(processos, preparado, "escrita", 0.5)[0] == "indisponivel"   # ainda resta uma

    espera = {}
    thread = threading.Thread(target=esperar_obter, args=(preparado, "escrita", espera))
    thread.start()
    time.sleep(0.3)
    ultima = soltar_e_juntar(*seguradores[2])
    thread.join(aux.ESPERA_MAXIMA)
    assert "em" in espera, espera
    assert espera["em"] - ultima < 0.5


@pytest.mark.parametrize("tipo", GERENTES)
def test_erro_dentro_do_bloco_solta_o_lock_e_propaga(preparado, tipo):
    with pytest.raises(ZeroDivisionError):
        with GERENTES[tipo](preparado, prazo_s=1):
            1 / 0
    assert tentar(preparado, "escrita", 0.5)[0] == "obteve"


@pytest.mark.parametrize("tipo", GERENTES)
def test_morte_abrupta_solta_o_lock(preparado, processos, tipo):
    contrario = "leitura" if tipo == "escrita" else "escrita"
    for _ in range(5):
        processo, *_ = iniciar_segurador(processos, preparado, tipo)
        assert tentar(preparado, contrario, 0.2)[0] == "indisponivel"
        processo.kill()
        processo.join(aux.ESPERA_MAXIMA)
        assert processo.exitcode not in (0, None)
        desfecho, gasto = tentar(preparado, contrario, 5)
        assert desfecho == "obteve" and gasto < 1.0, (desfecho, gasto)
    assert irmaos(preparado) == []               # nenhum -journal deixado pelos mortos


# --- prazo -----------------------------------------------------------------------------------

@pytest.mark.parametrize("prazo", [0.2, 0.5, 1.0])
def test_a_recusa_respeita_o_prazo(preparado, processos, prazo):
    segurador = iniciar_segurador(processos, preparado, "escrita")
    desfecho, gasto = tentar(preparado, "leitura", prazo)
    soltar_e_juntar(*segurador)
    assert desfecho == "indisponivel"
    assert prazo <= gasto < prazo + MARGEM_PRAZO_S


def _congelar_a_primeira_espera(monkeypatch, segundos):
    chamadas = {"n": 0}

    def dormir(tempo):
        chamadas["n"] += 1
        time.sleep(segundos if chamadas["n"] == 1 else tempo)
    monkeypatch.setattr(coord, "_dormir", dormir)
    return chamadas


def test_congelamento_maior_que_o_prazo_com_o_lock_solto_obtem_pela_tentativa_final(preparado, processos,
                                                                                     monkeypatch):
    processo, soltar, fila, _ = iniciar_segurador(processos, preparado, "escrita")
    threading.Timer(0.3, soltar.set).start()     # o dono solta DURANTE o congelamento
    chamadas = _congelar_a_primeira_espera(monkeypatch, 1.5)

    desfecho, gasto = tentar(preparado, "leitura", 0.5)

    assert fila.get(timeout=aux.ESPERA_MAXIMA)[0] == "soltou"
    processo.join(aux.ESPERA_MAXIMA)
    assert desfecho == "obteve" and gasto >= 1.5
    assert chamadas["n"] == 1                    # uma espera, prazo vencido, e a tentativa final


def test_congelamento_com_o_lock_ainda_preso_continua_recusando(preparado, processos, monkeypatch):
    segurador = iniciar_segurador(processos, preparado, "escrita")
    _congelar_a_primeira_espera(monkeypatch, 1.0)
    desfecho, _ = tentar(preparado, "leitura", 0.3)
    soltar_e_juntar(*segurador)
    assert desfecho == "indisponivel"


# --- sem lease, sem relógio de parede, arquivo intocado -----------------------------------------

def test_o_lock_nao_expira_nem_usa_o_relogio_de_parede(preparado, processos):
    segurador = iniciar_segurador(processos, preparado, "escrita", proibir_relogio_de_parede=True)
    inicio = time.monotonic()
    recusas = []
    while time.monotonic() - inicio < 3.0:       # segura sem renovar nada
        recusas.append(tentar(preparado, "leitura", 0.05)[0])
        time.sleep(0.25)
    soltar_e_juntar(*segurador)

    assert recusas and set(recusas) == {"indisponivel"}
    assert tentar(preparado, "leitura", 1)[0] == "obteve"


def test_o_modulo_so_usa_o_relogio_monotonico_e_nao_conhece_os_bancos():
    fonte = Path(coord.__file__).read_text(encoding="utf-8")
    codigo = fonte.split('"""', 2)[2]            # sem o docstring do módulo
    for proibido in ("time.time(", "time_ns(", "datetime", "localtime", "gmtime",
                     "banco_operacional", "banco_meta", "api.meta", "salesflow.db", "app_meta"):
        assert proibido not in codigo, proibido


def test_o_arquivo_nunca_e_escrito_nem_removido(preparado, processos, monkeypatch):
    caminho = caminho_coordenacao(preparado)
    antes = retrato(caminho)
    removidos = []
    for nome in ("unlink", "remove"):
        original = getattr(os, nome)

        def espiao(alvo, *args, _original=original, **kwargs):
            removidos.append(os.path.abspath(alvo))
            return _original(alvo, *args, **kwargs)
        monkeypatch.setattr(os, nome, espiao)

    preparar_coordenacao(preparado)
    for tipo in ("leitura", "escrita"):
        with GERENTES[tipo](preparado, prazo_s=1):
            pass
    processo, *_ = iniciar_segurador(processos, preparado, "escrita")
    processo.kill()
    processo.join(aux.ESPERA_MAXIMA)
    with escrita_exclusiva(preparado, prazo_s=5):
        pass

    assert retrato(caminho) == antes
    assert os.path.abspath(caminho) not in removidos
    assert irmaos(preparado) == []


@pytest.mark.skipif(sys.platform != "win32", reason="garantia do Windows: arquivo aberto não pode ser removido")
@pytest.mark.parametrize("tipo", GERENTES)
def test_no_windows_o_arquivo_em_uso_nao_pode_ser_removido(preparado, tipo):
    caminho = caminho_coordenacao(preparado)
    with GERENTES[tipo](preparado, prazo_s=1):
        with pytest.raises(PermissionError) as erro:
            os.remove(caminho)
    assert erro.value.winerror == 32
    assert caminho.exists()
