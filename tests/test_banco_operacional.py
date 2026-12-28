"""Backup, verificação e restauração reais do banco operacional (P4.5.3).

Bancos SQLite REAIS, sempre dentro de `tmp_path` (`settings_tmp`): nunca o data/ real.
A idempotência não é aceita só pelo `integrity_check`: o conteúdo restaurado é comparado
linha a linha com o do backup (e com a assinatura lógica). Interrupção = processo
`spawn` morto (TerminateProcess) no meio da cópia.
"""
import hashlib
import multiprocessing
import os
import sqlite3
import time
import uuid
from collections import namedtuple
from contextlib import closing
from pathlib import Path

import pytest

import auxiliares_operacional as aux
from auxiliares_operacional import conteudo, gravar_operacional, integro
from api import banco_operacional as modulo
from api.banco_operacional import (
    PRAZO_PADRAO_S,
    BackupReprovado,
    PrazoEsgotado,
    RestauracaoNaoConfirmada,
    RestauradorOperacional,
    assinatura_logica,
    caminho_backup,
    criar_backup,
    sha256_arquivo,
)

Execucao = namedtuple("Execucao", "id backup_sha256 ausencia_reserva", defaults=(None,))  # v3: P4.5.7
LINHAS = aux.LINHAS
FOLGA_S = 1.5   # tolerância de tempo acima do prazo (escalonador, sleep de 50 ms)


# --- dados ------------------------------------------------------------------------------------

def assinatura(caminho):
    with closing(sqlite3.connect(caminho)) as conn:
        return assinatura_logica(conn)


def estado_arquivo(caminho):
    info = os.stat(caminho)
    return (sha256_arquivo(caminho), info.st_size, info.st_mtime_ns)


def auxiliares(caminho):
    return sorted(p.name for p in Path(caminho).parent.iterdir()
                  if p.name.startswith(Path(caminho).name) and p.name != Path(caminho).name)


class Cenario:
    """Operacional com 'A' → backup da execução → operacional alterado para 'B'.

    Simula uma promoção que alterou o operacional: restaurar deve voltar a 'A'.
    """

    def __init__(self, settings):
        self.settings = settings
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.operacional = Path(settings.banco_operacional)
        gravar_operacional(self.operacional, "A")
        self.conteudo_a = conteudo(self.operacional)
        self.execucao_id = str(uuid.uuid4())
        self.sha = criar_backup(settings, self.execucao_id)
        self.backup = caminho_backup(settings, self.execucao_id)
        gravar_operacional(self.operacional, "B", n=LINHAS + 37)
        self.conteudo_b = conteudo(self.operacional)
        self.execucao = Execucao(self.execucao_id, self.sha)
        self.restaurador = RestauradorOperacional(settings)


@pytest.fixture(autouse=True)
def coordenacao_preparada(settings_tmp):
    """P4.6.4: promoção e restauração exigem o arquivo de coordenação, que em produção a
    subida cria (`preparar_coordenacao` no lifespan). Aqui ele é criado como na subida."""
    from api.coordenacao_operacional import preparar_coordenacao

    preparar_coordenacao(settings_tmp)


@pytest.fixture
def cenario(settings_tmp):
    return Cenario(settings_tmp)


@pytest.fixture
def leitor():
    """Abre uma transação de leitura no arquivo indicado (lock SHARED) e a fecha no fim."""
    abertas = []

    def _abrir(caminho):
        conn = sqlite3.connect(caminho)
        conn.execute("BEGIN")
        conn.execute("SELECT count(*) FROM t").fetchone()
        abertas.append(conn)
        return conn

    yield _abrir
    for conn in abertas:
        conn.close()


# --- assinatura lógica ------------------------------------------------------------------------

def test_assinatura_logica_ignora_os_bytes_do_arquivo(tmp_path):
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    gravar_operacional(a, "X")
    gravar_operacional(b, "X")
    with closing(sqlite3.connect(b)) as conn:
        conn.execute("VACUUM")
    assert assinatura(a) == assinatura(b)


@pytest.mark.parametrize("comando", [
    "UPDATE t SET livre = '7' WHERE id = 8",                # 7 → '7' (coluna sem afinidade de tipo)
    "UPDATE t SET livre = 7.0 WHERE id = 8",                # 7 → 7.0
    "UPDATE t SET dado = CAST(dado AS TEXT) WHERE id = 9",  # BLOB → TEXT com os mesmos bytes
    "UPDATE sem_rowid SET v = v + 1 WHERE k = 'X3'",        # só a tabela sem rowid muda
    "DELETE FROM sem_rowid WHERE k = 'X49'",
    "CREATE INDEX ix_extra ON t (n)",                       # só o esquema muda
], ids=["int_vs_texto", "real_vs_int", "blob_vs_texto", "sem_rowid_valor", "sem_rowid_linha", "indice"])
def test_assinatura_logica_distingue_cada_diferenca(tmp_path, comando):
    """Uma cópia nova por caso: a única diferença entre os bancos é o comando."""
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    gravar_operacional(a, "X")
    gravar_operacional(b, "X")
    assert assinatura(a) == assinatura(b)
    with closing(sqlite3.connect(b)) as conn, conn:
        conn.execute(comando)
    assert assinatura(a) != assinatura(b)


# --- criar_backup -----------------------------------------------------------------------------

def test_backup_copia_o_operacional_sem_alterar_e_registra_o_hash(settings_tmp):
    settings_tmp.data_dir.mkdir(parents=True, exist_ok=True)
    gravar_operacional(settings_tmp.banco_operacional, "A")
    antes = estado_arquivo(settings_tmp.banco_operacional)
    execucao_id = str(uuid.uuid4())

    sha = criar_backup(settings_tmp, execucao_id)

    backup = caminho_backup(settings_tmp, execucao_id)
    assert backup == settings_tmp.backups_dir / f"{execucao_id}.db"
    assert sha == hashlib.sha256(backup.read_bytes()).hexdigest()
    assert integro(backup)
    assert conteudo(backup) == conteudo(settings_tmp.banco_operacional)
    assert estado_arquivo(settings_tmp.banco_operacional) == antes
    assert sorted(p.name for p in settings_tmp.backups_dir.iterdir()) == [backup.name]


def test_backup_nunca_sobrescreve_o_de_uma_execucao(cenario):
    antes = estado_arquivo(cenario.backup)
    with pytest.raises(FileExistsError):
        criar_backup(cenario.settings, cenario.execucao_id)
    assert estado_arquivo(cenario.backup) == antes


def test_backup_sem_operacional_falha_sem_criar_nada(settings_tmp):
    with pytest.raises(FileNotFoundError):
        criar_backup(settings_tmp, str(uuid.uuid4()))
    assert not settings_tmp.backups_dir.exists()


@pytest.mark.parametrize("execucao_id", ["../fora", "", str(uuid.uuid4()).upper(), str(uuid.uuid1()), None])
def test_id_invalido_e_recusado_antes_de_qualquer_io(settings_tmp, execucao_id):
    antes = sorted(settings_tmp.data_dir.iterdir())   # só o arquivo de coordenação (fixture autouse)
    with pytest.raises(ValueError):
        criar_backup(settings_tmp, execucao_id)
    assert sorted(settings_tmp.data_dir.iterdir()) == antes


def test_sobra_de_backup_interrompido_e_descartada(settings_tmp):
    settings_tmp.data_dir.mkdir(parents=True, exist_ok=True)
    gravar_operacional(settings_tmp.banco_operacional, "A")
    execucao_id = str(uuid.uuid4())
    settings_tmp.backups_dir.mkdir()
    parcial = settings_tmp.backups_dir / f"{execucao_id}.db.parcial"
    gravar_operacional(parcial, "LIXO", n=10)
    Path(f"{parcial}-journal").write_bytes(b"journal antigo de outra copia" * 100)

    sha = criar_backup(settings_tmp, execucao_id)

    backup = caminho_backup(settings_tmp, execucao_id)
    assert conteudo(backup) == conteudo(settings_tmp.banco_operacional)
    assert sha == sha256_arquivo(backup)
    assert sorted(p.name for p in settings_tmp.backups_dir.iterdir()) == [backup.name]


def test_copia_reprovada_no_integrity_check_nao_vira_backup(settings_tmp, monkeypatch):
    settings_tmp.data_dir.mkdir(parents=True, exist_ok=True)
    gravar_operacional(settings_tmp.banco_operacional, "A")
    monkeypatch.setattr(modulo, "_integro", lambda conn: False)

    with pytest.raises(BackupReprovado, match="integrity_check"):
        criar_backup(settings_tmp, str(uuid.uuid4()))

    assert list(settings_tmp.backups_dir.iterdir()) == []


def test_backup_com_operacional_bloqueado_respeita_o_prazo(settings_tmp):
    settings_tmp.data_dir.mkdir(parents=True, exist_ok=True)
    gravar_operacional(settings_tmp.banco_operacional, "A")
    escritor = sqlite3.connect(settings_tmp.banco_operacional)
    escritor.execute("BEGIN EXCLUSIVE")
    try:
        inicio = time.monotonic()
        with pytest.raises(PrazoEsgotado):
            criar_backup(settings_tmp, str(uuid.uuid4()), prazo_s=1.0)
        decorrido = time.monotonic() - inicio
    finally:
        escritor.close()
    assert 1.0 <= decorrido < 1.0 + FOLGA_S
    assert list(settings_tmp.backups_dir.iterdir()) == []


# --- verificar_backup -------------------------------------------------------------------------

def test_verificacao_aprova_e_nunca_altera_o_backup(cenario):
    antes = estado_arquivo(cenario.backup)
    for _ in range(5):
        assert cenario.restaurador.verificar_backup(cenario.execucao) is True
    assert estado_arquivo(cenario.backup) == antes
    assert auxiliares(cenario.backup) == []


def test_verificacao_sem_hash_registrado_reprova(cenario):
    with pytest.raises(BackupReprovado, match="não tem o hash"):
        cenario.restaurador.verificar_backup(Execucao(cenario.execucao_id, None))


def test_verificacao_sem_arquivo_reprova(cenario):
    cenario.backup.unlink()
    with pytest.raises(BackupReprovado, match="não existe"):
        cenario.restaurador.verificar_backup(cenario.execucao)


def test_verificacao_com_backup_alterado_reprova(cenario):
    with open(cenario.backup, "ab") as arquivo:
        arquivo.write(b"\0")
    with pytest.raises(BackupReprovado, match="SHA-256"):
        cenario.restaurador.verificar_backup(cenario.execucao)


def test_verificacao_com_backup_corrompido_reprova_mesmo_com_hash_coerente(cenario):
    """Hash conferindo não basta: o integrity_check também é exigido."""
    dados = bytearray(cenario.backup.read_bytes())
    tamanho_pagina = int.from_bytes(dados[16:18], "big")
    for posicao in range(5 * tamanho_pagina + 8, 5 * tamanho_pagina + 200):
        dados[posicao] = 0xA5
    cenario.backup.write_bytes(bytes(dados))
    corrompido = Execucao(cenario.execucao_id, sha256_arquivo(cenario.backup))

    with pytest.raises((BackupReprovado, sqlite3.DatabaseError)):
        cenario.restaurador.verificar_backup(corrompido)


# --- restaurar --------------------------------------------------------------------------------

def test_restauracao_devolve_o_conteudo_do_backup(cenario):
    assert conteudo(cenario.operacional) == cenario.conteudo_b

    assert cenario.restaurador.restaurar(cenario.execucao) is True

    assert conteudo(cenario.operacional) == cenario.conteudo_a
    assert integro(cenario.operacional)
    assert assinatura(cenario.operacional) == assinatura(cenario.backup)
    assert sha256_arquivo(cenario.backup) == cenario.sha


def test_restauracao_repetida_e_idempotente(cenario):
    """Três vezes seguidas: sempre o conteúdo do backup (os bytes do arquivo podem variar)."""
    for _ in range(3):
        assert cenario.restaurador.verificar_backup(cenario.execucao) is True
        assert cenario.restaurador.restaurar(cenario.execucao) is True
        assert conteudo(cenario.operacional) == cenario.conteudo_a
        assert integro(cenario.operacional)
    assert sha256_arquivo(cenario.backup) == cenario.sha
    assert auxiliares(cenario.backup) == []
    assert auxiliares(cenario.operacional) == []


def test_restauracao_recria_o_operacional_ausente(cenario):
    cenario.operacional.unlink()
    assert cenario.restaurador.restaurar(cenario.execucao) is True
    assert conteudo(cenario.operacional) == cenario.conteudo_a


def test_restauracao_com_backup_trocado_depois_da_verificacao_nao_copia(cenario):
    assert cenario.restaurador.verificar_backup(cenario.execucao) is True
    gravar_operacional(cenario.backup, "TROCADO", n=5)

    with pytest.raises(BackupReprovado, match="SHA-256"):
        cenario.restaurador.restaurar(cenario.execucao)

    assert conteudo(cenario.operacional) == cenario.conteudo_b


def test_backup_alterado_durante_a_copia_nao_e_confirmado(cenario, monkeypatch):
    original = modulo.copiar_banco

    def copiar_e_adulterar(origem, destino, *, prazo):
        original(origem, destino, prazo=prazo)
        with open(origem, "ab") as arquivo:
            arquivo.write(b"\0")

    monkeypatch.setattr(modulo, "copiar_banco", copiar_e_adulterar)
    with pytest.raises(BackupReprovado, match="SHA-256"):
        cenario.restaurador.restaurar(cenario.execucao)


def test_restauracao_nao_confirmada_quando_o_operacional_falha_no_integrity_check(cenario, monkeypatch):
    monkeypatch.setattr(modulo, "_integro", lambda conn: False)   # só a conferência pós-cópia o usa
    with pytest.raises(RestauracaoNaoConfirmada, match="integrity_check"):
        cenario.restaurador.restaurar(cenario.execucao)


def test_restauracao_nao_confirmada_quando_o_conteudo_diverge(cenario, monkeypatch):
    chamadas = {"n": 0}
    original = modulo.assinatura_logica

    def assinatura_divergente(conn):
        chamadas["n"] += 1
        return original(conn) if chamadas["n"] == 1 else "0" * 64

    monkeypatch.setattr(modulo, "assinatura_logica", assinatura_divergente)
    with pytest.raises(RestauracaoNaoConfirmada):
        cenario.restaurador.restaurar(cenario.execucao)


@pytest.mark.parametrize("bloqueio", ["leitor", "escritor"])
def test_operacional_bloqueado_nao_prende_a_restauracao(cenario, bloqueio):
    """Com o destino ocupado, o backup() do CPython esperaria para sempre: o prazo vale."""
    conn = sqlite3.connect(cenario.operacional)
    conn.execute("BEGIN" if bloqueio == "leitor" else "BEGIN EXCLUSIVE")
    conn.execute("SELECT count(*) FROM t").fetchone()
    restaurador = RestauradorOperacional(cenario.settings, prazo_s=1.0)
    try:
        inicio = time.monotonic()
        with pytest.raises(PrazoEsgotado):
            restaurador.restaurar(cenario.execucao)
        decorrido = time.monotonic() - inicio
    finally:
        conn.close()

    assert 1.0 <= decorrido < 1.0 + FOLGA_S
    assert conteudo(cenario.operacional) == cenario.conteudo_b      # nada foi alterado
    assert integro(cenario.operacional)
    assert restaurador.restaurar(cenario.execucao) is True           # liberado, restaura
    assert conteudo(cenario.operacional) == cenario.conteudo_a


def test_prazo_padrao_de_30_s_e_efetivo(cenario, leitor):
    """O prazo aprovado, sem redução: um leitor preso não segura a restauração além dele."""
    assert PRAZO_PADRAO_S == 30.0
    assert cenario.restaurador.prazo_s == 30.0
    leitor(cenario.operacional)

    inicio = time.monotonic()
    with pytest.raises(PrazoEsgotado):
        cenario.restaurador.restaurar(cenario.execucao)
    decorrido = time.monotonic() - inicio

    assert 30.0 <= decorrido < 30.0 + FOLGA_S
    assert conteudo(cenario.operacional) == cenario.conteudo_b


@pytest.mark.parametrize("prazo", [0, -1, True, "30", None])
def test_prazo_invalido_e_recusado(settings_tmp, prazo):
    with pytest.raises(ValueError):
        RestauradorOperacional(settings_tmp, prazo_s=prazo)


# --- interrupção real -------------------------------------------------------------------------

MAGICO_JOURNAL = bytes.fromhex("d9d505f920a163d7")   # cabeçalho de um journal sincronizado


def _journal(operacional):
    caminho = Path(f"{operacional}-journal")
    return caminho.read_bytes() if caminho.exists() else None


@pytest.mark.parametrize("gravar_no_arquivo", [False, True], ids=["so_no_cache", "operacional_parcialmente_gravado"])
def test_restauracao_interrompida_no_meio_nao_corrompe_e_e_refeita(cenario, gravar_no_arquivo):
    """Processo morto no meio da cópia; dois momentos:

    - so_no_cache: as páginas copiadas ainda não chegaram ao arquivo (journal frio, ignorado);
    - operacional_parcialmente_gravado: o arquivo JÁ foi parcialmente sobrescrito e o
      journal está quente: o SQLite precisa desfazer a cópia ao reabrir.
    """
    antes = sha256_arquivo(cenario.operacional)
    contexto = multiprocessing.get_context("spawn")
    fila = contexto.Queue()
    filho = contexto.Process(target=aux.filho_restaura_e_para_no_meio,
                             args=(str(cenario.settings.data_dir), cenario.execucao_id, cenario.sha, fila,
                                   gravar_no_arquivo, 40 if gravar_no_arquivo else 5))
    filho.start()
    try:
        evento, dados = fila.get(timeout=aux.ESPERA_MAXIMA)
        assert evento == "copiando", dados
        journal = _journal(cenario.operacional)
        assert journal is not None                                      # a cópia estava em curso
        if gravar_no_arquivo:
            assert journal[:8] == MAGICO_JOURNAL                        # journal quente
            assert sha256_arquivo(cenario.operacional) != antes         # arquivo já alterado
        else:
            assert journal[:8] == bytes(8)                              # journal frio
            assert sha256_arquivo(cenario.operacional) == antes         # arquivo intocado
        filho.kill()
        filho.join(aux.ESPERA_MAXIMA)
    finally:
        if filho.is_alive():
            filho.kill()
            filho.join(aux.ESPERA_MAXIMA)
    assert filho.exitcode not in (0, None)

    # ao reabrir, o operacional está com o conteúdo ANTERIOR, inteiro e íntegro
    assert conteudo(cenario.operacional) == cenario.conteudo_b
    assert integro(cenario.operacional)
    if gravar_no_arquivo:
        assert _journal(cenario.operacional) is None                    # journal quente aplicado e apagado

    # a próxima recuperação verifica e restaura normalmente, e pode repetir
    for _ in range(2):
        assert cenario.restaurador.verificar_backup(cenario.execucao) is True
        assert cenario.restaurador.restaurar(cenario.execucao) is True
        assert conteudo(cenario.operacional) == cenario.conteudo_a
        assert integro(cenario.operacional)
    assert auxiliares(cenario.operacional) == []                        # sem journal esquecido
    assert sha256_arquivo(cenario.backup) == cenario.sha


# --- integração com a recuperação do app_meta -------------------------------------------------

def _execucao_abandonada_na_promocao(settings):
    """Execução real levada até a promoção com backup real; o operacional é alterado
    (promoção parcial) e a instância morre (posse abandonada). Devolve o conteúdo do backup."""
    from api.meta.esquema import inicializar_banco_meta
    from api.meta.execucoes import (adquirir_com_recuperacao, avancar_etapa, criar_execucao,
                                    registrar_backup_verificado)
    from api.meta.repositorio import TIPOS_ARQUIVO, ArquivoUpload, marcar_pre_validada, registrar_upload

    inicializar_banco_meta(settings)
    gravar_operacional(settings.banco_operacional, "A")
    esperado = conteudo(settings.banco_operacional)
    arquivos = [ArquivoUpload(t, f"{t}.csv", 10, f"{i:064x}") for i, t in enumerate(TIPOS_ARQUIVO, 1)]
    upload = registrar_upload(settings, arquivos)
    marcar_pre_validada(settings, upload.id, lidas=10, aprovadas=8, rejeitadas=2)
    execucao_id = str(uuid.uuid4())
    trava = adquirir_com_recuperacao(settings, "execucao", execucao_id, instancia=str(uuid.uuid4()))
    criar_execucao(trava, upload.id)
    for etapa in ("integracao", "carga", "validacao_staging", "backup"):
        avancar_etapa(trava, etapa)
    registrar_backup_verificado(trava, backup_sha256=criar_backup(settings, execucao_id))
    gravar_operacional(settings.banco_operacional, "B")
    assert trava.abandonar(invalidar=True)
    return execucao_id, esperado


def test_recuperacao_restaura_com_o_restaurador_real(settings_tmp):
    from api.meta.execucoes import buscar_execucao, recuperar

    execucao_id, esperado = _execucao_abandonada_na_promocao(settings_tmp)

    [recuperada] = recuperar(settings_tmp, RestauradorOperacional(settings_tmp))

    assert (recuperada.execucao_id, recuperada.banco_restaurado) == (execucao_id, 1)
    execucao = buscar_execucao(settings_tmp, execucao_id)
    assert (execucao.estado, execucao.banco_restaurado) == ("falhou", 1)
    assert conteudo(settings_tmp.banco_operacional) == esperado
    assert recuperar(settings_tmp, RestauradorOperacional(settings_tmp)) == []   # nada a refazer


def test_recuperacao_que_falha_nao_marca_nada_e_a_proxima_restaura(settings_tmp, leitor):
    from api.meta.execucoes import RestauracaoFalhou, buscar_execucao, recuperar

    execucao_id, esperado = _execucao_abandonada_na_promocao(settings_tmp)
    alterado = conteudo(settings_tmp.banco_operacional)
    conn = leitor(settings_tmp.banco_operacional)

    with pytest.raises(RestauracaoFalhou, match="PrazoEsgotado"):
        recuperar(settings_tmp, RestauradorOperacional(settings_tmp, prazo_s=0.5))

    execucao = buscar_execucao(settings_tmp, execucao_id)
    assert (execucao.estado, execucao.etapa, execucao.banco_restaurado) == ("processando", "promocao", None)
    assert conteudo(settings_tmp.banco_operacional) == alterado
    conn.close()

    [recuperada] = recuperar(settings_tmp, RestauradorOperacional(settings_tmp))
    assert recuperada.banco_restaurado == 1
    assert conteudo(settings_tmp.banco_operacional) == esperado


def test_backup_corrompido_leva_a_restauracao_falhou_sem_tocar_no_operacional(settings_tmp):
    from api.meta.execucoes import RestauracaoFalhou, buscar_execucao, recuperar

    execucao_id, _ = _execucao_abandonada_na_promocao(settings_tmp)
    alterado = conteudo(settings_tmp.banco_operacional)
    with open(caminho_backup(settings_tmp, execucao_id), "ab") as arquivo:
        arquivo.write(b"\0")

    with pytest.raises(RestauracaoFalhou, match="SHA-256"):
        recuperar(settings_tmp, RestauradorOperacional(settings_tmp))

    assert buscar_execucao(settings_tmp, execucao_id).estado == "processando"
    assert conteudo(settings_tmp.banco_operacional) == alterado


def test_duas_instancias_recuperando_juntas_restauram_uma_unica_vez(settings_tmp):
    execucao_id, esperado = _execucao_abandonada_na_promocao(settings_tmp)
    contexto = multiprocessing.get_context("spawn")
    fila, largada = contexto.Queue(), contexto.Event()
    filhos = [contexto.Process(target=aux.filho_recupera, args=(str(settings_tmp.data_dir), nome, largada, fila))
              for nome in ("A", "B")]
    for filho in filhos:
        filho.start()
    try:
        largada.set()
        respostas = [fila.get(timeout=aux.ESPERA_MAXIMA * 2) for _ in filhos]
        for filho in filhos:
            filho.join(aux.ESPERA_MAXIMA)
    finally:
        for filho in filhos:
            if filho.is_alive():
                filho.kill()
                filho.join(aux.ESPERA_MAXIMA)

    assert all(resposta[1] == "ok" for resposta in respostas), respostas
    assert sorted(len(resposta[2]) for resposta in respostas) == [0, 1]
    assert sum(resposta[3] for resposta in respostas) == 1
    assert [r[2] for r in respostas if r[2]] == [[execucao_id]]
    assert conteudo(settings_tmp.banco_operacional) == esperado
