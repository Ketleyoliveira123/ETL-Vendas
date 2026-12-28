"""Primeira execução sem banco operacional: backup de ausência (P4.5.7).

Bancos reais em `tmp_path`: app_meta (esquema v3), staging SQLite e o caminho do
operacional, que NÃO existe no início. Interrupções reais com processos `spawn` mortos em
cada ponto crítico da promoção e da restauração. Depois de toda recuperação, os metadados
são conferidos (integrity_check, foreign_key_check, trava, estado da execução).
"""
import multiprocessing
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

import auxiliares_operacional as aux
from api import banco_operacional as modulo
from api.banco_operacional import (
    BackupReprovado,
    OperacionalInconsistente,
    RestauradorOperacional,
    caminho_backup,
    caminho_descarte,
    caminho_reserva,
    medir_stat,
    preparar_backup,
    promover_staging,
)
from api.meta.conexao import conectar, transacao
from api.meta.esquema import DDL_V1, MIGRACAO_V2, inicializar_banco_meta
from api.meta.execucoes import (
    PromocaoComTravaViva,
    RestauracaoFalhou,
    buscar_execucao,
    declarar_restauracao_manual,
    recuperar,
    registrar_ausencia_verificada,
    registrar_backup_verificado,
)
from auxiliares_operacional import conteudo, gravar_operacional, integro
from test_uvicorn_meta import ambiente, data_real_intocado, servidores  # noqa: F401 (fixtures)

CONTEXTO = multiprocessing.get_context("spawn")
JOURNAL_QUENTE = bytes.fromhex("d9d505f920a163d7")
HASH = "c" * 64


# --- infraestrutura ---------------------------------------------------------------------------

class Cenario:
    """app_meta inicializado, operacional AUSENTE, staging 'S' e um upload pré-validado."""

    def __init__(self, settings, tmp_path):
        self.settings = settings
        inicializar_banco_meta(settings)
        self.operacional = Path(settings.banco_operacional)
        assert not self.operacional.exists()
        self.staging = tmp_path / "staging" / "staging.db"
        self.staging.parent.mkdir()
        gravar_operacional(self.staging, "S", n=aux.LINHAS + 91)
        self.conteudo_s = conteudo(self.staging)
        self.upload_id = aux.upload_pre_validado(settings)
        self.trava = None

    def em_backup(self, **extra):
        self.trava = aux.execucao_em_backup(self.settings, self.upload_id, **extra)
        return self.trava

    def preparado(self):
        """Execução até a promoção, com a ausência registrada; devolve o stat (None)."""
        self.em_backup()
        return preparar_backup(self.trava, self.settings)

    def promover(self, **extra):
        return promover_staging(self.trava, self.settings, self.staging, stat_referencia=None, **extra)

    @property
    def reserva(self):
        return caminho_reserva(self.settings, self.trava.referencia)

    def execucao(self, execucao_id=None):
        return buscar_execucao(self.settings, execucao_id or self.trava.referencia)


@pytest.fixture(autouse=True)
def coordenacao_preparada(settings_tmp):
    """P4.6.4: promoção e restauração exigem o arquivo de coordenação, que em produção a
    subida cria (`preparar_coordenacao` no lifespan). Aqui ele é criado como na subida."""
    from api.coordenacao_operacional import preparar_coordenacao

    preparar_coordenacao(settings_tmp)


@pytest.fixture
def cenario(settings_tmp, tmp_path):
    criado = Cenario(settings_tmp, tmp_path)
    yield criado
    if criado.trava is not None:
        criado.trava.abandonar()


@pytest.fixture
def leitor():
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


def identidade(caminho):
    info = os.lstat(caminho)
    return f"{info.st_dev}:{info.st_ino}"


def sobras(settings):
    """Tudo que o operacional, a reserva ou o descarte deixaram no data/ (fora o app_meta)."""
    nome = Path(settings.banco_operacional).name
    return sorted(p.name for p in Path(settings.data_dir).iterdir() if p.name.startswith(nome))


def ausente(settings):
    return sobras(settings) == []


def metadados_integros(settings, *, trava_livre=True):
    with closing(sqlite3.connect(settings.banco_meta)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        if trava_livre:
            assert conn.execute("SELECT count(*) FROM trava WHERE expira_em > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
                                ).fetchone()[0] == 0


def recuperar_quando_puder(settings):
    """A trava do filho morto expira em ~2 s; até lá a recuperação isolada recusa (G2)."""
    limite = time.monotonic() + aux.ESPERA_MAXIMA
    while True:
        try:
            return recuperar(settings, RestauradorOperacional(settings))
        except PromocaoComTravaViva:
            if time.monotonic() > limite:
                raise
            time.sleep(0.2)


def _morrer_na_promocao(cenario, momento):
    fila = CONTEXTO.Queue()
    filho = CONTEXTO.Process(target=aux.filho_primeira_execucao_e_morto,
                             args=(str(cenario.settings.data_dir), str(cenario.staging), cenario.upload_id,
                                   fila, momento))
    filho.start()
    try:
        evento, *dados = fila.get(timeout=aux.ESPERA_MAXIMA * 2)
        assert evento == "parado", dados
        filho.kill()
        filho.join(aux.ESPERA_MAXIMA)
    finally:
        if filho.is_alive():
            filho.kill()
            filho.join(aux.ESPERA_MAXIMA)
    assert filho.exitcode not in (0, None)
    return dados


def morrer_na_restauracao(settings, momento):
    fila = CONTEXTO.Queue()
    filho = CONTEXTO.Process(target=aux.filho_recupera_ausencia_e_morto,
                             args=(str(settings.data_dir), fila, momento))
    filho.start()
    try:
        evento, *dados = fila.get(timeout=aux.ESPERA_MAXIMA * 2)
        assert evento == "parado", dados
        filho.kill()
        filho.join(aux.ESPERA_MAXIMA)
    finally:
        if filho.is_alive():
            filho.kill()
            filho.join(aux.ESPERA_MAXIMA)
    assert filho.exitcode not in (0, None)


def _trava_viva(settings):
    with closing(sqlite3.connect(settings.banco_meta)) as conn:
        return conn.execute("SELECT count(*) FROM trava WHERE expira_em > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
                            ).fetchone()[0] > 0


def esperar_trava_expirar(settings):
    """Espera a trava do filho morto vencer. A decisão é sempre de uma consulta: passado o
    prazo, uma consulta FINAL decide. Sem ela, um processo congelado (ex.: Modern Standby
    do Windows, que congela o pytest enquanto o relógio monotônico anda) sairia do laço
    acusando uma trava que já venceu (diagnóstico da P4.5.7)."""
    limite = time.monotonic() + aux.ESPERA_MAXIMA
    while time.monotonic() < limite:
        if not _trava_viva(settings):
            return
        time.sleep(0.2)
    if not _trava_viva(settings):          # consulta final, depois do prazo
        return
    with closing(sqlite3.connect(settings.banco_meta)) as conn:
        linha = conn.execute("SELECT operacao, pid, renovada_em, expira_em, strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
                             "FROM trava").fetchall()
    raise AssertionError(f"a trava do filho morto não expirou: {linha}")


# --- esquema v3 --------------------------------------------------------------------------------

def _banco_v2(settings):
    """app_meta na v2, só com SQL (como a P4.5.3 o deixaria), com a execução legada da v1
    parada em promoção sem hash: a migração v3 precisa preservá-la."""
    from test_esquema_meta import _banco_v1

    legado = _banco_v1(settings)
    with conectar(settings.banco_meta) as conn:
        with transacao(conn):
            for comando in MIGRACAO_V2:
                conn.execute(comando)
            conn.execute("PRAGMA user_version = 2")
    return legado


def _esquema(caminho):
    with closing(sqlite3.connect(caminho)) as conn:
        return sorted(conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master").fetchall(),
                      key=lambda linha: (linha[0], linha[1]))


def test_v3_migra_banco_v2_preservando_dados(settings_tmp, tmp_path):
    from api.config import Settings

    legado = _banco_v2(settings_tmp)
    assert inicializar_banco_meta(settings_tmp) == 3
    execucao = buscar_execucao(settings_tmp, legado)
    assert (execucao.etapa, execucao.backup_sha256, execucao.ausencia_reserva) == ("promocao", None, None)
    novo = Settings.para_diretorio(tmp_path / "novo")
    inicializar_banco_meta(novo)
    assert _esquema(settings_tmp.banco_meta) == _esquema(novo.banco_meta)   # migrado = novo
    metadados_integros(settings_tmp, trava_livre=False)


def test_v3_migracao_e_atomica(settings_tmp):
    """Conflito no meio da v3: nada dela fica (versão 2, T11 da v2 intacto)."""
    _banco_v2(settings_tmp)
    with conectar(settings_tmp.banco_meta) as conn:
        conn.execute("ALTER TABLE execucoes ADD COLUMN ausencia_reserva TEXT")     # a v3 vai colidir
    antes = _esquema(settings_tmp.banco_meta)

    with pytest.raises(sqlite3.OperationalError, match="duplicate column"):
        inicializar_banco_meta(settings_tmp)

    assert _esquema(settings_tmp.banco_meta) == antes
    with conectar(settings_tmp.banco_meta) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        [sql] = conn.execute("SELECT sql FROM sqlite_master WHERE name = 't11_execucao_hash_do_backup'").fetchone()
        assert "ausencia" not in sql


@pytest.fixture
def em_backup(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    trava = aux.execucao_em_backup(settings_tmp, aux.upload_pre_validado(settings_tmp))
    yield trava
    trava.abandonar()


def _linha(settings, execucao_id):
    with closing(sqlite3.connect(settings.banco_meta)) as conn:
        return conn.execute("SELECT etapa, backup_verificado_em, backup_sha256, ausencia_reserva FROM execucoes "
                            "WHERE id = ?", (execucao_id,)).fetchone()


def test_ausencia_registrada(settings_tmp, em_backup):
    execucao = registrar_ausencia_verificada(em_backup, ausencia_reserva="123:456")
    assert (execucao.etapa, execucao.backup_sha256, execucao.ausencia_reserva) == ("promocao", None, "123:456")
    assert execucao.backup_verificado_em is not None


@pytest.mark.parametrize("valor", [None, "", "abc", "1:2:3", ":1", "1:", "12", "1:x", "1 :2", "-1:2",
                                   "1" * 50 + ":" + "2" * 50, 7])
def test_ausencia_fora_do_formato_nao_muda_nada(settings_tmp, em_backup, valor):
    antes = _linha(settings_tmp, em_backup.referencia)
    with pytest.raises(sqlite3.IntegrityError):
        registrar_ausencia_verificada(em_backup, ausencia_reserva=valor)
    assert _linha(settings_tmp, em_backup.referencia) == antes


def test_hash_e_ausencia_juntos_sao_recusados(settings_tmp, em_backup):
    with conectar(settings_tmp.banco_meta) as conn, pytest.raises(sqlite3.IntegrityError):
        with transacao(conn):
            conn.execute("UPDATE execucoes SET etapa = 'promocao', backup_verificado_em = atualizado_em, "
                         "backup_sha256 = ?, ausencia_reserva = '1:2' WHERE id = ?", (HASH, em_backup.referencia))


def test_promocao_sem_hash_nem_ausencia_e_recusada_pelo_t11(settings_tmp, em_backup):
    """Banco ausente ≠ backup ausente: sem nenhum dos dois registros, não há promoção."""
    with conectar(settings_tmp.banco_meta) as conn, pytest.raises(sqlite3.IntegrityError, match="T11"):
        with transacao(conn):
            conn.execute("UPDATE execucoes SET etapa = 'promocao', backup_verificado_em = atualizado_em "
                         "WHERE id = ?", (em_backup.referencia,))


@pytest.mark.parametrize("coluna, valor", [("ausencia_reserva", "9:9"), ("ausencia_reserva", None),
                                           ("backup_sha256", HASH)])
def test_ausencia_registrada_e_imutavel(settings_tmp, em_backup, coluna, valor):
    registrar_ausencia_verificada(em_backup, ausencia_reserva="123:456")
    with conectar(settings_tmp.banco_meta) as conn, pytest.raises(sqlite3.IntegrityError):
        with transacao(conn):
            conn.execute(f"UPDATE execucoes SET {coluna} = ? WHERE id = ?", (valor, em_backup.referencia))
    assert _linha(settings_tmp, em_backup.referencia)[3] == "123:456"


def test_ausencia_sem_backup_verificado_e_recusada(settings_tmp, em_backup):
    with conectar(settings_tmp.banco_meta) as conn, pytest.raises(sqlite3.IntegrityError):
        with transacao(conn):
            conn.execute("UPDATE execucoes SET ausencia_reserva = '1:2' WHERE id = ?", (em_backup.referencia,))


# --- preparação do backup ------------------------------------------------------------------------

def test_operacional_ausente_registra_a_ausencia_e_reserva_o_arquivo(cenario):
    assert cenario.preparado() is None
    execucao = cenario.execucao()
    assert (execucao.etapa, execucao.backup_sha256) == ("promocao", None)
    assert execucao.ausencia_reserva == identidade(cenario.reserva)
    assert cenario.reserva.stat().st_size == 0
    assert not cenario.operacional.exists()
    assert not Path(cenario.settings.backups_dir).exists()        # nenhum arquivo de backup


def test_operacional_presente_continua_com_backup_e_hash(cenario):
    gravar_operacional(cenario.operacional, "A")
    stat = cenario.preparado()
    execucao = cenario.execucao()
    assert stat == medir_stat(cenario.operacional)
    assert execucao.ausencia_reserva is None and execucao.backup_sha256 is not None
    assert caminho_backup(cenario.settings, execucao.id).is_file()
    assert not cenario.reserva.exists()


@pytest.mark.parametrize("sufixo", ["-journal", "-wal", "-shm"])
def test_auxiliar_sem_operacional_e_ambiguo_e_nada_muda(cenario, sufixo):
    Path(f"{cenario.operacional}{sufixo}").write_bytes(b"x" * 512)
    cenario.em_backup()
    with pytest.raises(OperacionalInconsistente):
        preparar_backup(cenario.trava, cenario.settings)
    assert cenario.execucao().etapa == "backup"
    assert sobras(cenario.settings) == [f"{cenario.operacional.name}{sufixo}"]


def test_falha_ao_registrar_remove_a_reserva(cenario, monkeypatch):
    import api.meta.execucoes as execucoes

    def falha(trava, *, ausencia_reserva):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(execucoes, "registrar_ausencia_verificada", falha)
    cenario.em_backup()
    with pytest.raises(sqlite3.OperationalError):
        preparar_backup(cenario.trava, cenario.settings)
    assert ausente(cenario.settings) and cenario.execucao().etapa == "backup"


# --- promoção na ausência --------------------------------------------------------------------------

def test_primeira_execucao_promove_o_staging(cenario):
    reservado = (cenario.preparado(), cenario.execucao().ausencia_reserva)[1]
    resultado = cenario.promover()

    assert (resultado.estado, resultado.motivo, resultado.banco_restaurado) == ("concluida", "promovida", None)
    assert conteudo(cenario.operacional) == cenario.conteudo_s and integro(cenario.operacional)
    assert identidade(cenario.operacional) == reservado          # o arquivo publicado é a reserva
    assert sobras(cenario.settings) == [cenario.operacional.name]
    assert cenario.execucao().estado == "concluida"
    metadados_integros(cenario.settings)


@pytest.mark.parametrize("defeito", ["ausente", "corrompido"])
def test_promocao_que_falha_restaura_a_ausencia(cenario, defeito):
    cenario.preparado()
    if defeito == "ausente":
        cenario.staging.unlink()
    else:
        dados = bytearray(cenario.staging.read_bytes())
        dados[4096 + 8:4096 + 400] = b"\xa5" * 392
        cenario.staging.write_bytes(bytes(dados))

    resultado = cenario.promover()

    assert (resultado.estado, resultado.motivo, resultado.banco_restaurado) == ("falhou", "promocao_falhou", 1)
    assert "ausente" in resultado.mensagem or "restaurado" in resultado.mensagem
    assert ausente(cenario.settings)
    final = cenario.execucao()
    assert (final.estado, final.banco_restaurado) == ("falhou", 1)
    metadados_integros(cenario.settings)


def test_falha_depois_de_publicar_restaura_a_ausencia(cenario, monkeypatch):
    """O rename já aconteceu (o operacional existe e é da tentativa) e algo falha: a
    restauração da ausência remove exatamente esse arquivo."""
    cenario.preparado()
    original = modulo._marco

    def falhar(nome):
        original(nome)
        if nome == "ausencia_renomeado":
            raise OSError("falha simulada depois do rename")

    monkeypatch.setattr(modulo, "_marco", falhar)
    resultado = cenario.promover()
    assert (resultado.motivo, resultado.banco_restaurado) == ("promocao_falhou", 1)
    assert ausente(cenario.settings)


def test_operacional_que_aparece_antes_da_secao_e_escrita_externa(cenario):
    cenario.preparado()
    gravar_operacional(cenario.operacional, "EXTERNO", n=10)
    externo = conteudo(cenario.operacional)

    resultado = cenario.promover()

    assert (resultado.motivo, resultado.banco_restaurado) == ("escrita_externa", None)
    assert conteudo(cenario.operacional) == externo                  # nunca tocado
    assert sobras(cenario.settings) == [cenario.operacional.name]    # a reserva saiu


def test_operacional_que_aparece_durante_a_promocao_nunca_e_sobrescrito_nem_removido(cenario, monkeypatch):
    """Alguém cria o operacional entre a cópia e o rename: o rename não sobrescreve, a
    restauração percebe que o arquivo não é da tentativa e NÃO o remove (R4, manual)."""
    cenario.preparado()
    original = modulo._marco

    def aparecer(nome):
        original(nome)
        if nome == "ausencia_reserva_conferida":
            gravar_operacional(cenario.operacional, "EXTERNO", n=10)

    monkeypatch.setattr(modulo, "_marco", aparecer)
    with pytest.raises(RestauracaoFalhou) as falha:
        cenario.promover()
    assert "não foi criado por esta tentativa" in str(falha.value)
    assert integro(cenario.operacional)
    assert gravar_marca(cenario.operacional) == "EXTERNO"
    pendente = cenario.execucao()
    assert (pendente.estado, pendente.etapa, pendente.banco_restaurado) == ("processando", "promocao", None)

    # a saída é a declaração humana; depois dela, nada pendente
    declarar_restauracao_manual(cenario.settings, pendente.id, responsavel="dba",
                                descricao="operacional externo conferido e mantido")
    assert gravar_marca(cenario.operacional) == "EXTERNO"


def gravar_marca(caminho):
    with closing(sqlite3.connect(caminho)) as conn:
        return conn.execute("SELECT texto FROM t ORDER BY id LIMIT 1").fetchone()[0].split("-")[0]


def test_reserva_trocada_impede_a_promocao(cenario, monkeypatch):
    cenario.preparado()
    cenario.reserva.unlink()
    cenario.reserva.write_bytes(b"")                     # mesmo nome, outro arquivo
    destinos = []
    original = modulo.copiar_banco

    def copiar_e_anotar(origem, destino, *, prazo):
        destinos.append(Path(destino))
        original(origem, destino, prazo=prazo)

    monkeypatch.setattr(modulo, "copiar_banco", copiar_e_anotar)
    resultado = cenario.promover()
    assert (resultado.motivo, resultado.banco_restaurado) == ("promocao_falhou", 1)
    assert "não existe ou não é a registrada" in resultado.mensagem
    assert destinos == []                                # o staging nunca foi copiado
    assert ausente(cenario.settings)


def test_journal_que_aparece_durante_a_promocao_impede_publicar(cenario, monkeypatch):
    """Um `-journal` órfão do operacional seria aplicado pelo SQLite ao arquivo publicado:
    a promoção não publica, e a restauração recusa o estado ambíguo (nada é removido)."""
    cenario.preparado()
    journal = Path(f"{cenario.operacional}-journal")
    original = modulo._marco

    def aparecer(nome):
        original(nome)
        if nome == "ausencia_reserva_conferida":
            journal.write_bytes(b"\0" * 512)

    monkeypatch.setattr(modulo, "_marco", aparecer)
    with pytest.raises(RestauracaoFalhou) as falha:
        cenario.promover()
    assert "o operacional apareceu durante a promoção" in str(falha.value)
    assert "ambíguo" in str(falha.value)
    assert not cenario.operacional.exists() and journal.exists()


def test_arquivo_trocado_logo_depois_de_publicar_nao_e_aceito_nem_removido(cenario, monkeypatch):
    cenario.preparado()
    original = modulo._marco

    def trocar(nome):
        original(nome)
        if nome == "ausencia_renomeado":
            cenario.operacional.unlink()
            gravar_operacional(cenario.operacional, "INTRUSO", n=10)

    monkeypatch.setattr(modulo, "_marco", trocar)
    with pytest.raises(RestauracaoFalhou) as falha:
        cenario.promover()
    assert "o operacional publicado não é a reserva conferida" in str(falha.value)
    assert gravar_marca(cenario.operacional) == "INTRUSO"   # não é da tentativa: fica


def test_prazo_unico_vale_para_a_promocao_na_ausencia(cenario, monkeypatch):
    cenario.preparado()
    original = modulo.copiar_banco

    def lenta(origem, destino, *, prazo):
        time.sleep(1.2)
        original(origem, destino, prazo=prazo)

    monkeypatch.setattr(modulo, "copiar_banco", lenta)
    inicio = time.monotonic()
    with pytest.raises(RestauracaoFalhou) as falha:     # o prazo único acabou: sem tempo de restaurar (R1)
        cenario.promover(prazo_s=1.0)
    assert time.monotonic() - inicio < 1.0 + 2.5
    assert "PrazoEsgotado" in str(falha.value)
    assert not cenario.operacional.exists()              # nada publicado
    assert cenario.execucao().estado == "processando"
    monkeypatch.setattr(modulo, "copiar_banco", original)
    [recuperada] = recuperar(cenario.settings, RestauradorOperacional(cenario.settings))
    assert recuperada.banco_restaurado == 1 and ausente(cenario.settings)


# --- restauração da ausência: segurança ----------------------------------------------------------

def pendente_com_operacional_da_tentativa(cenario):
    """Estado L3 real: processo morto depois do rename, antes do COMMIT do app_meta."""
    [execucao_id] = _morrer_na_promocao(cenario, "ausencia_renomeado")
    assert sobras(cenario.settings) == [cenario.operacional.name]
    assert conteudo(cenario.operacional) == cenario.conteudo_s
    esperar_trava_expirar(cenario.settings)
    return execucao_id


def test_leitor_no_operacional_impede_a_remocao_ate_ser_fechado(cenario, leitor):
    execucao_id = pendente_com_operacional_da_tentativa(cenario)
    conn = leitor(cenario.operacional)
    restaurador = RestauradorOperacional(cenario.settings, prazo_s=1.0)
    inicio = time.monotonic()
    with pytest.raises(RestauracaoFalhou) as falha:
        recuperar(cenario.settings, restaurador)
    assert time.monotonic() - inicio < 1.0 + 2.5
    assert "leitores" in str(falha.value)
    assert conteudo(cenario.operacional) == cenario.conteudo_s       # intacto
    assert cenario.execucao(execucao_id).estado == "processando"

    conn.close()
    [recuperada] = recuperar(cenario.settings, restaurador)
    assert recuperada.banco_restaurado == 1 and ausente(cenario.settings)
    metadados_integros(cenario.settings)


def test_handle_aberto_fora_do_sqlite_impede_a_remocao(cenario):
    """Windows: um handle comum (sem compartilhar exclusão) faz o rename falhar."""
    execucao_id = pendente_com_operacional_da_tentativa(cenario)
    with open(cenario.operacional, "rb"):
        with pytest.raises(RestauracaoFalhou):
            recuperar(cenario.settings, RestauradorOperacional(cenario.settings, prazo_s=1.0))
        assert conteudo(cenario.operacional) == cenario.conteudo_s
    [recuperada] = recuperar(cenario.settings, RestauradorOperacional(cenario.settings))
    assert recuperada.execucao_id == execucao_id and ausente(cenario.settings)


def test_operacional_recriado_por_outro_nao_e_removido(cenario):
    execucao_id = pendente_com_operacional_da_tentativa(cenario)
    cenario.operacional.unlink()
    gravar_operacional(cenario.operacional, "OUTRO", n=10)          # mesmo caminho, outro arquivo
    with pytest.raises(RestauracaoFalhou) as falha:
        recuperar(cenario.settings, RestauradorOperacional(cenario.settings))
    assert "não foi criado por esta tentativa" in str(falha.value)
    assert gravar_marca(cenario.operacional) == "OUTRO"
    assert cenario.execucao(execucao_id).estado == "processando"


def test_operacional_da_tentativa_usado_depois_nao_e_removido(cenario):
    pendente_com_operacional_da_tentativa(cenario)
    Path(f"{cenario.operacional}-journal").write_bytes(b"\0" * 512)   # alguém escreveu nele
    with pytest.raises(RestauracaoFalhou) as falha:
        recuperar(cenario.settings, RestauradorOperacional(cenario.settings))
    assert "auxiliares" in str(falha.value)
    assert conteudo_bruto_existe(cenario.operacional)


def conteudo_bruto_existe(caminho):
    return Path(caminho).is_file() and Path(caminho).stat().st_size > 0


def test_auxiliar_orfao_na_ausencia_e_ambiguo(cenario):
    cenario.preparado()
    cenario.trava.abandonar(invalidar=True)
    Path(f"{cenario.operacional}-journal").write_bytes(b"\0" * 512)
    with pytest.raises(RestauracaoFalhou) as falha:
        recuperar(cenario.settings, RestauradorOperacional(cenario.settings))
    assert "ambíguo" in str(falha.value)
    assert Path(f"{cenario.operacional}-journal").exists() and cenario.reserva.exists()


def test_descarte_alheio_nao_e_removido(cenario):
    execucao_id = pendente_com_operacional_da_tentativa(cenario)
    descarte = caminho_descarte(cenario.settings, execucao_id)
    descarte.write_bytes(b"de outra pessoa")
    with pytest.raises(RestauracaoFalhou) as falha:
        recuperar(cenario.settings, RestauradorOperacional(cenario.settings))
    assert "não é o arquivo desta tentativa" in str(falha.value)
    assert descarte.read_bytes() == b"de outra pessoa"
    assert conteudo(cenario.operacional) == cenario.conteudo_s


def test_sobra_inesperada_impede_confirmar_a_ausencia(cenario):
    execucao_id = pendente_com_operacional_da_tentativa(cenario)
    sobra = Path(f"{caminho_descarte(cenario.settings, execucao_id)}-journal")
    sobra.write_bytes(b"\0" * 512)
    with pytest.raises(RestauracaoFalhou) as falha:
        recuperar(cenario.settings, RestauradorOperacional(cenario.settings))
    assert "não pôde ser confirmada" in str(falha.value)
    assert sobra.exists() and cenario.execucao(execucao_id).estado == "processando"


def test_registro_com_hash_e_ausencia_e_reprovado(cenario):
    """O banco já impede a combinação; o restaurador também recusa (defesa em profundidade)."""
    from collections import namedtuple

    Execucao = namedtuple("Execucao", "id backup_sha256 ausencia_reserva")
    with pytest.raises(BackupReprovado, match="hash E ausência"):
        RestauradorOperacional(cenario.settings).verificar_backup(Execucao(
            "8a1e3c52-0b7d-4f6e-9a3b-2c4d5e6f7a8b", HASH, "1:2"))


def test_restauracao_da_ausencia_e_idempotente(cenario):
    execucao_id = pendente_com_operacional_da_tentativa(cenario)
    execucao = cenario.execucao(execucao_id)
    restaurador = RestauradorOperacional(cenario.settings)
    for _ in range(3):
        assert restaurador.verificar_backup(execucao) is True
        assert restaurador.restaurar(execucao) is True
        assert ausente(cenario.settings)


def test_banco_ausente_nao_se_confunde_com_backup_ausente(cenario):
    """Execução com HASH cujo arquivo de backup sumiu: reprovado, mesmo com o operacional
    ausente. Nada é criado no caminho do operacional."""
    gravar_operacional(cenario.operacional, "A")
    cenario.preparado()
    execucao = cenario.execucao()
    caminho_backup(cenario.settings, execucao.id).unlink()
    cenario.operacional.unlink()
    restaurador = RestauradorOperacional(cenario.settings)
    with pytest.raises(BackupReprovado, match="não existe"):
        restaurador.verificar_backup(execucao)
    with pytest.raises(BackupReprovado):
        restaurador.restaurar(execucao)
    assert ausente(cenario.settings)


def test_verificacao_da_ausencia_nao_procura_arquivo_de_backup(cenario):
    cenario.preparado()
    execucao = cenario.execucao()
    assert RestauradorOperacional(cenario.settings).verificar_backup(execucao) is True
    assert not Path(cenario.settings.backups_dir).exists()


# --- interrupções reais e recuperação -------------------------------------------------------------

@pytest.mark.parametrize("momento", aux.PONTOS_PROMOCAO_AUSENCIA)
def test_processo_morto_na_promocao_e_recuperado(cenario, momento):
    [execucao_id] = _morrer_na_promocao(cenario, momento)

    pendente = cenario.execucao(execucao_id)
    assert (pendente.estado, pendente.etapa, pendente.banco_restaurado) == ("processando", "promocao", None)
    restos = sobras(cenario.settings)
    reserva = caminho_reserva(cenario.settings, execucao_id).name
    if momento == "ausencia_renomeado":
        assert restos == [cenario.operacional.name]                  # publicado, sem COMMIT (L3)
    else:
        assert cenario.operacional.name not in restos and reserva in restos   # nunca meio publicado
    if momento == "no_meio_da_copia":
        assert Path(caminho_reserva(cenario.settings, execucao_id).with_name(reserva + "-journal")
                    ).read_bytes()[:8] == JOURNAL_QUENTE

    [recuperada] = recuperar_quando_puder(cenario.settings)

    assert (recuperada.execucao_id, recuperada.banco_restaurado) == (execucao_id, 1)
    assert ausente(cenario.settings)
    final = cenario.execucao(execucao_id)
    assert (final.estado, final.etapa, final.banco_restaurado) == ("falhou", "promocao", 1)
    metadados_integros(cenario.settings)
    assert recuperar(cenario.settings, RestauradorOperacional(cenario.settings)) == []   # nada mais a fazer


@pytest.mark.parametrize("momento", aux.PONTOS_RESTAURACAO_AUSENCIA)
def test_processo_morto_na_restauracao_e_retomado(cenario, momento):
    execucao_id = pendente_com_operacional_da_tentativa(cenario)
    morrer_na_restauracao(cenario.settings, momento)

    assert cenario.execucao(execucao_id).estado == "processando"     # o app_meta não confirmou
    descarte = caminho_descarte(cenario.settings, execucao_id).name
    restos = sobras(cenario.settings)
    esperado = {"ausencia_sem_leitores": [cenario.operacional.name],
                "ausencia_descarte_renomeado": [descarte],
                "ausencia_descarte_removido": []}[momento]
    assert restos == esperado

    [recuperada] = recuperar(cenario.settings, RestauradorOperacional(cenario.settings))
    assert (recuperada.execucao_id, recuperada.banco_restaurado) == (execucao_id, 1)
    assert ausente(cenario.settings)
    metadados_integros(cenario.settings)


def test_depois_de_recuperar_a_primeira_execucao_pode_ser_repetida(cenario):
    execucao_id = pendente_com_operacional_da_tentativa(cenario)
    recuperar(cenario.settings, RestauradorOperacional(cenario.settings))
    assert cenario.execucao(execucao_id).estado == "falhou"

    cenario.upload_id = aux.upload_pre_validado(cenario.settings)
    assert cenario.preparado() is None                               # de novo: ausência
    assert cenario.promover().motivo == "promovida"
    assert conteudo(cenario.operacional) == cenario.conteudo_s
    metadados_integros(cenario.settings)


# --- reinício com Uvicorn real ---------------------------------------------------------------------

def test_reinicio_real_restaura_a_ausencia_na_subida(ambiente, servidores, tmp_path, leitor, data_real_intocado):
    """Pendência real (morto depois do rename). Com um leitor no operacional, a subida falha
    e nada é removido; fechado o leitor, o `api.main:app` de PRODUÇÃO restaura a ausência."""
    from test_uvicorn_disponibilidade import lancar, subir_real
    from test_uvicorn_meta import esperar_fim
    from test_uvicorn_upload import encerrar_limpo

    from api.coordenacao_operacional import preparar_coordenacao

    cenario = Cenario(ambiente["settings"], tmp_path)          # inicializa o app_meta (cria dados/)
    preparar_coordenacao(ambiente["settings"])   # P4.6.4: como a subida, depois do app_meta
    execucao_id = pendente_com_operacional_da_tentativa(cenario)
    conn = leitor(cenario.operacional)

    presa = lancar(servidores, ambiente, "ausencia_presa")      # fábrica: restaurador real, prazo 1 s
    assert esperar_fim(presa) != 0
    assert "Application startup complete" not in presa.saida()
    assert conteudo(cenario.operacional) == cenario.conteudo_s
    assert cenario.execucao(execucao_id).estado == "processando"

    conn.close()
    servidor = subir_real(servidores, ambiente, "ausencia_padrao", app="padrao")
    assert ausente(cenario.settings)
    final = cenario.execucao(execucao_id)
    assert (final.estado, final.banco_restaurado) == ("falhou", 1)
    assert "recuperada na subida" in servidor.saida()
    encerrar_limpo(servidor)
    metadados_integros(cenario.settings)
