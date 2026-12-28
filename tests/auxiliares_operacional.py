"""Alvos dos processos-filho dos testes do banco operacional (P4.5.3).

Mesmas regras de `auxiliares_concorrencia.py`: filhos criados com `spawn`, recebem só
valores primitivos e objetos de sincronização, removem `SALESFLOW_DATA_DIR` antes de
importar a API, montam o próprio `Settings` e toda espera tem timeout.
"""
import os
import sqlite3
import time
import traceback
from contextlib import closing
from pathlib import Path

ESPERA_MAXIMA = 20.0
LINHAS = 2000   # ~ dezenas de páginas: a cópia leva vários passos


# --- dados -----------------------------------------------------------------------------------

def gravar_operacional(caminho, marca, n=LINHAS):
    """(Re)escreve o conteúdo: tipos variados, índice e uma tabela sem rowid."""
    with closing(sqlite3.connect(caminho)) as conn, conn:
        conn.executescript("""
            DROP TABLE IF EXISTS t; DROP TABLE IF EXISTS sem_rowid;
            CREATE TABLE t (id INTEGER PRIMARY KEY, texto TEXT, valor REAL, dado BLOB, n INTEGER, livre);
            CREATE INDEX ix_t_texto ON t (texto);
            CREATE TABLE sem_rowid (k TEXT PRIMARY KEY, v INTEGER) WITHOUT ROWID;
        """)
        conn.executemany("INSERT INTO t (texto, valor, dado, n, livre) VALUES (?, ?, ?, ?, ?)",
                         ((f"{marca}-{i}" * 5, i / 7, bytes([i % 256]) * 8, i, i) for i in range(n)))
        conn.executemany("INSERT INTO sem_rowid VALUES (?, ?)", ((f"{marca}{i}", i) for i in range(50)))


def conteudo(caminho):
    """Conteúdo lógico explícito (independe de `assinatura_logica`): esquema + linhas.

    Abre para escrita de propósito: é assim que o SQLite desfaz um journal pendente.
    """
    with closing(sqlite3.connect(caminho)) as conn:
        esquema = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()
        return (esquema,
                conn.execute("SELECT * FROM t ORDER BY id").fetchall(),
                conn.execute("SELECT * FROM sem_rowid ORDER BY k").fetchall())


def integro(caminho):
    with closing(sqlite3.connect(caminho)) as conn:
        return conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def _preparar(data_dir):
    os.environ.pop("SALESFLOW_DATA_DIR", None)
    from api.config import Settings

    return Settings.para_diretorio(Path(data_dir))


class _ExecucaoMinima:
    def __init__(self, execucao_id, backup_sha256):
        self.id = execucao_id
        self.backup_sha256 = backup_sha256
        self.ausencia_reserva = None   # v3 (P4.5.7): só a execução sem operacional tem


class _Sqlite3CacheMinimo:
    """Fachada do módulo sqlite3 cujas conexões têm cache de 2 páginas: força o SQLite a
    gravar no arquivo de destino (depois de sincronizar o journal) durante a cópia."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, nome):
        return getattr(self._real, nome)

    def connect(self, *args, **kwargs):
        conn = self._real.connect(*args, **kwargs)
        conn.execute("PRAGMA cache_size = 2")
        return conn


def filho_restaura_e_para_no_meio(data_dir, execucao_id, backup_sha256, fila, gravar_no_arquivo, passos):
    """Restaura copiando 1 página por passo e PARA no meio da cópia, esperando ser morto.

    - `gravar_no_arquivo=False`: as páginas copiadas ainda estão só no cache quando para;
    - `gravar_no_arquivo=True`: cache mínimo, então o operacional já está parcialmente
      sobrescrito (com o journal quente) quando para.
    Avisa o pai ("copiando") depois de `passos` páginas.
    """
    settings = _preparar(data_dir)
    from api import banco_operacional as modulo

    modulo.PAGINAS_POR_PASSO = 1
    if gravar_no_arquivo:
        modulo.sqlite3 = _Sqlite3CacheMinimo(modulo.sqlite3)
    original = modulo._verificar_prazo
    chamadas = {"n": 0}

    def verificar_e_parar(prazo, situacao):
        original(prazo, situacao)
        chamadas["n"] += 1
        if chamadas["n"] == passos:
            fila.put(("copiando", os.getpid()))
            time.sleep(ESPERA_MAXIMA * 3)   # o pai mata o processo aqui

    modulo._verificar_prazo = verificar_e_parar
    try:
        modulo.RestauradorOperacional(settings, prazo_s=ESPERA_MAXIMA * 6).restaurar(
            _ExecucaoMinima(execucao_id, backup_sha256))
        fila.put(("terminou_sem_ser_morto", None))
    except BaseException as erro:  # noqa: BLE001
        fila.put(("erro", f"{type(erro).__name__}: {erro}\n{traceback.format_exc()}"))


def filho_recupera(data_dir, nome, largada, fila):
    """Recuperação isolada com o restaurador real; informa quantas vezes ele restaurou."""
    try:
        settings = _preparar(data_dir)
        from api.banco_operacional import RestauradorOperacional
        from api.meta.execucoes import recuperar

        class RestauradorContado(RestauradorOperacional):
            restauracoes = 0

            def restaurar(self, execucao):
                RestauradorContado.restauracoes += 1
                return super().restaurar(execucao)

        if not largada.wait(timeout=ESPERA_MAXIMA):
            raise TimeoutError("a largada não chegou")
        recuperadas = recuperar(settings, RestauradorContado(settings), timeout=ESPERA_MAXIMA)
        fila.put((nome, "ok", [r.execucao_id for r in recuperadas], RestauradorContado.restauracoes))
    except BaseException as erro:  # noqa: BLE001
        fila.put((nome, "erro", f"{type(erro).__name__}: {erro}", traceback.format_exc()))


# --- app_meta: execução real até a promoção ----------------------------------------------------

def upload_pre_validado(settings):
    from api.meta.repositorio import TIPOS_ARQUIVO, ArquivoUpload, marcar_pre_validada, registrar_upload

    arquivos = [ArquivoUpload(t, f"{t}.csv", 10, f"{i:064x}") for i, t in enumerate(TIPOS_ARQUIVO, 1)]
    upload = registrar_upload(settings, arquivos)
    marcar_pre_validada(settings, upload.id, lidas=10, aprovadas=8, rejeitadas=2)
    return upload.id


def execucao_em_promocao(settings, upload_id, *, config=None):
    """Adquire a trava, leva uma execução nova até a promoção com backup REAL do operacional
    e devolve `(trava, stat_referencia)`, medido depois do backup (como no fluxo real)."""
    import uuid

    from api.banco_operacional import criar_backup, medir_stat
    from api.meta.execucoes import (adquirir_com_recuperacao, avancar_etapa, criar_execucao,
                                    registrar_backup_verificado, registrar_contagens)

    execucao_id = str(uuid.uuid4())
    trava = adquirir_com_recuperacao(settings, "execucao", execucao_id, instancia=str(uuid.uuid4()),
                                     config=config)
    criar_execucao(trava, upload_id)
    registrar_contagens(trava, lidas=10, aprovadas=8, rejeitadas=2, integradas=8, carregadas=8)
    for etapa in ("integracao", "carga", "validacao_staging", "backup"):
        avancar_etapa(trava, etapa)
    registrar_backup_verificado(trava, backup_sha256=criar_backup(settings, execucao_id))
    return trava, medir_stat(settings.banco_operacional)


def filho_promove_e_e_morto(data_dir, staging, upload_id, fila, momento):
    """Promove de verdade e PARA esperando ser morto:

    - momento "no_meio_da_copia": operacional já parcialmente sobrescrito (cache mínimo,
      journal quente) quando para;
    - momento "depois_da_copia": cópia concluída e conferida, antes do COMMIT do app_meta (L3).
    A trava tem prazo curto (2 s) para a recuperação poder agir logo depois da morte.
    """
    try:
        settings = _preparar(data_dir)
        from api import banco_operacional as modulo
        from api.meta.trava import ConfigTrava

        trava, stat = execucao_em_promocao(
            settings, upload_id, config=ConfigTrava(prazo_s=2, renovacao_s=0.5, timeout_aquisicao_s=1.0))

        def parar():
            fila.put(("parado", trava.referencia))
            time.sleep(ESPERA_MAXIMA * 3)   # o pai mata o processo aqui

        if momento == "no_meio_da_copia":
            modulo.PAGINAS_POR_PASSO = 1
            modulo.sqlite3 = _Sqlite3CacheMinimo(modulo.sqlite3)
            original = modulo._verificar_prazo
            paginas = {"n": 0}

            def verificar_e_parar(prazo, situacao):
                original(prazo, situacao)
                if situacao.startswith("cópia para salesflow.db"):
                    paginas["n"] += 1
                    if paginas["n"] == 40:
                        parar()

            modulo._verificar_prazo = verificar_e_parar
        else:
            original = modulo._conferir_destino

            def conferir_e_parar(destino, esperada, prazo, erro):
                original(destino, esperada, prazo, erro)
                parar()

            modulo._conferir_destino = conferir_e_parar

        modulo.promover_staging(trava, settings, staging, stat_referencia=stat, prazo_s=ESPERA_MAXIMA * 6)
        fila.put(("terminou_sem_ser_morto", None))
    except BaseException as erro:  # noqa: BLE001
        fila.put(("erro", f"{type(erro).__name__}: {erro}\n{traceback.format_exc()}"))


# --- primeira execução, sem operacional (P4.5.7) ------------------------------------------------

def execucao_em_backup(settings, upload_id, *, config=None):
    """Adquire a trava e leva uma execução nova até a etapa `backup` (antes de preparar_backup)."""
    import uuid

    from api.meta.execucoes import adquirir_com_recuperacao, avancar_etapa, criar_execucao, registrar_contagens

    trava = adquirir_com_recuperacao(settings, "execucao", str(uuid.uuid4()), instancia=str(uuid.uuid4()),
                                     config=config)
    criar_execucao(trava, upload_id)
    registrar_contagens(trava, lidas=10, aprovadas=8, rejeitadas=2, integradas=8, carregadas=8)
    for etapa in ("integracao", "carga", "validacao_staging", "backup"):
        avancar_etapa(trava, etapa)
    return trava


PONTOS_PROMOCAO_AUSENCIA = ("antes_da_promocao", "no_meio_da_copia", "ausencia_reserva_conferida",
                            "ausencia_renomeado")
PONTOS_RESTAURACAO_AUSENCIA = ("ausencia_sem_leitores", "ausencia_descarte_renomeado",
                               "ausencia_descarte_removido")


def _parar(fila, *dados):
    fila.put(("parado", *dados))
    time.sleep(ESPERA_MAXIMA * 3)   # o pai mata o processo aqui


def filho_primeira_execucao_e_morto(data_dir, staging, upload_id, fila, momento):
    """Primeira execução REAL (operacional ausente) que PARA em `momento` esperando ser morta.

    Trava com prazo curto (2 s), para a recuperação poder agir logo depois da morte.
    """
    try:
        settings = _preparar(data_dir)
        from api import banco_operacional as modulo
        from api.meta.trava import ConfigTrava

        trava = execucao_em_backup(settings, upload_id,
                                   config=ConfigTrava(prazo_s=2, renovacao_s=0.5, timeout_aquisicao_s=1.0))
        stat = modulo.preparar_backup(trava, settings)
        if stat is not None:
            raise AssertionError(f"o operacional deveria estar ausente: {stat}")
        if momento == "antes_da_promocao":
            _parar(fila, trava.referencia)
        elif momento == "no_meio_da_copia":
            modulo.PAGINAS_POR_PASSO = 1
            modulo.sqlite3 = _Sqlite3CacheMinimo(modulo.sqlite3)
            reserva = modulo.caminho_reserva(settings, trava.referencia).name
            original = modulo._verificar_prazo
            paginas = {"n": 0}

            def verificar_e_parar(prazo, situacao):
                original(prazo, situacao)
                if situacao.startswith(f"cópia para {reserva}"):
                    paginas["n"] += 1
                    if paginas["n"] == 40:
                        _parar(fila, trava.referencia)

            modulo._verificar_prazo = verificar_e_parar
        else:
            modulo._marco = lambda nome: _parar(fila, trava.referencia) if nome == momento else None
        modulo.promover_staging(trava, settings, staging, stat_referencia=None, prazo_s=ESPERA_MAXIMA * 6)
        fila.put(("terminou_sem_ser_morto", None))
    except BaseException as erro:  # noqa: BLE001
        fila.put(("erro", f"{type(erro).__name__}: {erro}\n{traceback.format_exc()}"))


def filho_recupera_ausencia_e_morto(data_dir, fila, momento):
    """Recuperação REAL (`recuperar` com o restaurador real) que PARA em `momento` da
    restauração da ausência, esperando ser morta."""
    try:
        settings = _preparar(data_dir)
        from api import banco_operacional as modulo
        from api.meta.execucoes import recuperar

        modulo._marco = lambda nome: _parar(fila) if nome == momento else None
        recuperar(settings, modulo.RestauradorOperacional(settings))
        fila.put(("terminou_sem_ser_morto", None))
    except BaseException as erro:  # noqa: BLE001
        fila.put(("erro", f"{type(erro).__name__}: {erro}\n{traceback.format_exc()}"))
