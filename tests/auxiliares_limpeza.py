"""Auxiliares dos testes da limpeza das áreas `.pre-*` (P4.5.6).

Mesmas regras dos outros auxiliares de concorrência: filhos com `spawn`, só valores
primitivos e objetos de sincronização, `SALESFLOW_DATA_DIR` removida antes de importar a
API, toda espera com timeout. Nada aqui toca diretórios reais.
"""
import hashlib
import os
import sqlite3
import time
import traceback
import uuid
from contextlib import closing
from pathlib import Path

from auxiliares_upload import CODIGO_MORTE, ESPERA_MAXIMA, _preparar, recebidos

HORA = 3600
VELHA_S = 25 * HORA        # bem acima das 24 h exigidas


# --- disco ------------------------------------------------------------------------------------

def _envelhecer_link(caminho, momento):
    """Data do PRÓPRIO link/junction (o `os.utime` do Windows atravessaria até o alvo)."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.SetFileTime.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    FILE_WRITE_ATTRIBUTES, OPEN_EXISTING = 0x100, 3
    FLAGS = 0x02000000 | 0x00200000            # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
    alca = kernel.CreateFileW(str(caminho), FILE_WRITE_ATTRIBUTES, 7, None, OPEN_EXISTING, FLAGS, None)
    if alca in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        valor = ctypes.c_ulonglong(int(momento * 10_000_000) + 116444736000000000)
        if not kernel.SetFileTime(alca, None, ctypes.byref(valor), ctypes.byref(valor)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(alca)


def envelhecer(raiz, segundos=VELHA_S):
    """Recua a data de TUDO na árvore (filhos antes do pai), inclusive dos próprios links,
    sem atravessá-los."""
    momento = time.time() - segundos
    raiz = Path(raiz)
    for atual, pastas, arquivos in os.walk(raiz, topdown=False, followlinks=False):
        for nome in pastas + arquivos:
            caminho = Path(atual) / nome
            if caminho.is_symlink() or caminho.is_junction():
                _envelhecer_link(caminho, momento)
            else:
                os.utime(caminho, (momento, momento))
    if raiz.is_symlink() or raiz.is_junction():
        _envelhecer_link(raiz, momento)
    else:
        os.utime(raiz, (momento, momento))


def criar_area(pasta_upload, forma="completa", *, nome=None):
    """Área como a pré-validação deixaria: vazia, só a cópia (`raw`) ou com o ensaio."""
    area = Path(pasta_upload) / (nome or f".pre-{uuid.uuid4()}")
    area.mkdir(parents=True)
    if forma in ("raw", "completa"):
        (area / "raw").mkdir()
        for tipo in ("vendas", "clientes", "produtos"):
            (area / "raw" / f"{tipo}.csv").write_bytes(f"copia de {tipo}\n".encode())
    if forma == "completa":
        processed = area / "trabalho" / "processed"
        processed.mkdir(parents=True)
        (processed / "vendas_limpas.csv").write_bytes(b"a,b\n1,2\n")
        with closing(sqlite3.connect(area / "trabalho" / "ensaio.db")) as conn, conn:
            conn.execute("CREATE TABLE vendas (id INTEGER)")
            conn.execute("INSERT INTO vendas VALUES (1)")
    return area


def retrato(raiz):
    """Tudo sob `raiz`: pastas e arquivos com tamanho, mtime e SHA-256 (sem seguir links)."""
    raiz = Path(raiz)
    if not raiz.exists():
        return {}
    itens = {}
    for atual, pastas, arquivos in os.walk(raiz, followlinks=False):
        for nome in pastas:
            caminho = Path(atual) / nome
            itens[str(caminho.relative_to(raiz))] = ("link" if caminho.is_symlink() or caminho.is_junction()
                                                     else "pasta")
        for nome in arquivos:
            caminho = Path(atual) / nome
            info = caminho.stat()
            itens[str(caminho.relative_to(raiz))] = (info.st_size, info.st_mtime_ns,
                                                     hashlib.sha256(caminho.read_bytes()).hexdigest())
    return itens


def sem_area(itens, area, raiz):
    """O retrato sem a subárvore da área (o que deve sobrar depois de removê-la)."""
    prefixo = str(Path(area).relative_to(raiz))
    return {k: v for k, v in itens.items() if k != prefixo and not k.startswith(prefixo + os.sep)}


def areas_pre(runs):
    return sorted(p for p in Path(runs).glob("*/.pre-*"))


# --- processos-filho ----------------------------------------------------------------------------

def gravar_uploads(data_dir, quantidade):
    """Grava `quantidade` uploads reais (arquivos + registro) e devolve os ids."""
    settings = _preparar(data_dir)
    from api.meta.esquema import inicializar_banco_meta
    from api.upload import gravar_upload

    inicializar_banco_meta(settings)
    return [gravar_upload(settings, recebidos(f"limpeza-{i}-{uuid.uuid4()}")).upload.id for i in range(quantidade)]


def filho_pre_valida(data_dir, upload_id, fila, modo, continuar, largada=None):
    """Pré-valida `upload_id` de verdade (`pre_validar_upload`).

    - modo "normal": só pré-valida;
    - modo "pausa": no início do ensaio, envia ("ensaio", área) e espera `continuar`;
    - modo "morre": no início do ensaio, envia ("ensaio", área) e morre (`os._exit`), com
      trava de prazo curto (2 s) para a próxima aquisição poder substituí-la logo.
    Envia ("fim", desfecho ou nome da exceção, removidas pela limpeza) ao terminar.
    """
    try:
        settings = _preparar(data_dir)
        import api.limpeza as limpeza
        import api.pre_validacao as servico
        from api.meta.trava import ConfigTrava
        from api.pre_validacao_upload import pre_validar_upload

        original_ensaio = servico.ensaiar_etl
        original_limpeza = limpeza.limpar_areas_abandonadas
        removidas = []

        def limpar_e_anotar(settings, trava):
            resultado = original_limpeza(settings, trava)
            removidas.extend(str(p) for p in resultado.removidas)
            return resultado

        def ensaio(raw_dir, trabalho_dir):
            area = str(Path(raw_dir).parent)
            if modo in ("pausa", "morre"):
                fila.put(("ensaio", area))
            if modo == "morre":
                fila.close()
                fila.join_thread()
                os._exit(CODIGO_MORTE)
            if modo == "pausa" and not continuar.wait(ESPERA_MAXIMA):
                raise TimeoutError("o pai não liberou o ensaio")
            return original_ensaio(raw_dir, trabalho_dir)

        servico.ensaiar_etl = ensaio
        import api.pre_validacao_upload as orquestracao
        orquestracao.limpar_areas_abandonadas = limpar_e_anotar

        config = ConfigTrava(prazo_s=2, renovacao_s=0.5, timeout_aquisicao_s=1.0) if modo == "morre" else None
        if largada is not None:
            largada.wait(timeout=ESPERA_MAXIMA)
        try:
            concluida = pre_validar_upload(settings, upload_id, instancia=str(uuid.uuid4()), config_trava=config)
            desfecho = concluida.upload.estado
        except Exception as erro:  # noqa: BLE001
            desfecho = type(erro).__name__
        fila.put(("fim", desfecho, removidas))
    except BaseException as erro:  # noqa: BLE001
        fila.put(("erro", f"{type(erro).__name__}: {erro}\n{traceback.format_exc()}", []))
