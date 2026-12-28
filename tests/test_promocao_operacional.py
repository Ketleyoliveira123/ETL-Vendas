"""Promoção real do staging para o operacional, na seção crítica (P4.5.4).

Bancos SQLite REAIS em `tmp_path` (`settings_tmp`), execução real no app_meta com backup
real (`criar_backup`) e a seção crítica de `promover_execucao`. O conteúdo é sempre
comparado linha a linha. Um único prazo vale para a seção inteira (decisão da P4.5).
"""
import multiprocessing
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

import auxiliares_operacional as aux
from api import banco_operacional as modulo
from api.banco_operacional import (
    PRAZO_PADRAO_S,
    PrazoEsgotado,
    RestauradorOperacional,
    SecaoDePromocao,
    caminho_backup,
    medir_stat,
    promover_staging,
    sha256_arquivo,
)
from api.meta.esquema import inicializar_banco_meta
from api.meta.execucoes import (
    PromocaoComTravaViva,
    RestauracaoFalhou,
    buscar_execucao,
    recuperar,
)
from auxiliares_operacional import conteudo, gravar_operacional, integro

FOLGA_S = 1.5


def execucao(settings, trava):
    return buscar_execucao(settings, trava.referencia)


def trava_registrada(settings):
    with closing(sqlite3.connect(settings.banco_meta)) as conn:
        return conn.execute("SELECT token FROM trava WHERE id = 1").fetchone()


def auxiliares(caminho):
    return sorted(p.name for p in Path(caminho).parent.iterdir()
                  if p.name.startswith(Path(caminho).name) and p.name != Path(caminho).name)


class Cenario:
    """Operacional 'A', staging 'S' e uma execução real em promoção (backup de 'A')."""

    def __init__(self, settings, tmp_path, *, config=None, preparar_execucao=True):
        self.settings = settings
        inicializar_banco_meta(settings)
        self.operacional = Path(settings.banco_operacional)
        gravar_operacional(self.operacional, "A")
        self.conteudo_a = conteudo(self.operacional)
        self.staging = tmp_path / "staging" / "staging.db"
        self.staging.parent.mkdir()
        gravar_operacional(self.staging, "S", n=aux.LINHAS + 91)
        self.conteudo_s = conteudo(self.staging)
        self.hash_staging = sha256_arquivo(self.staging)
        self.upload_id = aux.upload_pre_validado(settings)
        if preparar_execucao:
            self.trava, self.stat = aux.execucao_em_promocao(settings, self.upload_id, config=config)
            self.backup = caminho_backup(settings, self.trava.referencia)
            self.hash_backup = sha256_arquivo(self.backup)

    def promover(self, **extra):
        return promover_staging(self.trava, self.settings, self.staging, stat_referencia=self.stat, **extra)


@pytest.fixture(autouse=True)
def coordenacao_preparada(settings_tmp):
    """P4.6.4: promoção e restauração exigem o arquivo de coordenação, que em produção a
    subida cria (`preparar_coordenacao` no lifespan). Aqui ele é criado como na subida."""
    from api.coordenacao_operacional import preparar_coordenacao

    preparar_coordenacao(settings_tmp)


@pytest.fixture
def cenario(settings_tmp, tmp_path):
    cenario = Cenario(settings_tmp, tmp_path)
    yield cenario
    cenario.trava.abandonar()   # garante que nenhuma thread de renovação sobra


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


# --- caminho feliz --------------------------------------------------------------------------

def test_promocao_bem_sucedida(cenario):
    resultado = cenario.promover()

    assert (resultado.estado, resultado.motivo, resultado.banco_restaurado) == ("concluida", "promovida", None)
    assert conteudo(cenario.operacional) == cenario.conteudo_s
    assert integro(cenario.operacional)
    final = execucao(cenario.settings, cenario.trava)
    assert (final.estado, final.etapa, final.banco_restaurado) == ("concluida", "promocao", None)
    assert trava_registrada(cenario.settings) is None and cenario.trava.liberada
    assert sha256_arquivo(cenario.staging) == cenario.hash_staging          # staging só lido
    assert sha256_arquivo(cenario.backup) == cenario.hash_backup            # backup intocado
    assert auxiliares(cenario.operacional) == []


# --- falhas antes e durante a cópia ----------------------------------------------------------

def test_escrita_externa_depois_do_backup_impede_a_promocao(cenario):
    gravar_operacional(cenario.operacional, "EXTERNO", n=10)
    externo = conteudo(cenario.operacional)

    resultado = cenario.promover()

    assert (resultado.estado, resultado.motivo, resultado.banco_restaurado) == ("falhou", "escrita_externa", None)
    assert conteudo(cenario.operacional) == externo                          # nem promove nem restaura
    assert execucao(cenario.settings, cenario.trava).estado == "falhou"
    assert trava_registrada(cenario.settings) is None


@pytest.mark.parametrize("defeito", ["ausente", "corrompido", "indice_inconsistente"])
def test_staging_invalido_falha_e_restaura_dentro_da_secao(cenario, defeito, monkeypatch):
    if defeito == "ausente":
        cenario.staging.unlink()
    elif defeito == "indice_inconsistente":
        # só o integrity_check percebe: as linhas continuam legíveis (assinatura funciona)
        with closing(sqlite3.connect(cenario.staging)) as conn:
            conn.execute("PRAGMA writable_schema = ON")
            conn.execute("UPDATE sqlite_master SET sql = 'CREATE INDEX ix_t_texto ON t (n)' "
                         "WHERE name = 'ix_t_texto'")
            conn.commit()
    else:
        dados = bytearray(cenario.staging.read_bytes())
        pagina = int.from_bytes(dados[16:18], "big")
        dados[5 * pagina + 8:5 * pagina + 200] = b"\xa5" * 192
        cenario.staging.write_bytes(bytes(dados))

    origens = []
    original = modulo.copiar_banco

    def copiar_e_anotar(origem, destino, *, prazo):
        origens.append(Path(origem))
        original(origem, destino, prazo=prazo)

    monkeypatch.setattr(modulo, "copiar_banco", copiar_e_anotar)
    resultado = cenario.promover()

    assert (resultado.estado, resultado.motivo, resultado.banco_restaurado) == ("falhou", "promocao_falhou", 1)
    assert cenario.staging not in origens                     # o staging defeituoso nunca é copiado
    assert origens == [cenario.backup]                        # só a restauração escreveu no operacional
    if defeito == "ausente":
        assert "o staging não existe" in resultado.mensagem
    elif defeito == "indice_inconsistente":
        assert "o staging falhou no integrity_check" in resultado.mensagem
    else:
        assert "integrity_check" in resultado.mensagem or "malformed" in resultado.mensagem
    assert conteudo(cenario.operacional) == cenario.conteudo_a
    final = execucao(cenario.settings, cenario.trava)
    assert (final.estado, final.banco_restaurado) == ("falhou", 1)
    assert trava_registrada(cenario.settings) is None


def test_conteudo_divergente_depois_da_copia_restaura(cenario, monkeypatch):
    original = modulo.assinatura_logica
    chamadas = {"n": 0}

    def divergente(conn):
        chamadas["n"] += 1
        return "0" * 64 if chamadas["n"] == 2 else original(conn)   # 2ª = operacional após a promoção

    monkeypatch.setattr(modulo, "assinatura_logica", divergente)
    resultado = cenario.promover()

    assert (resultado.motivo, resultado.banco_restaurado) == ("promocao_falhou", 1)
    assert "PromocaoNaoConfirmada" in resultado.mensagem
    assert conteudo(cenario.operacional) == cenario.conteudo_a


def test_staging_alterado_durante_a_copia_restaura(cenario, monkeypatch):
    original = modulo.copiar_banco

    def copiar_e_adulterar(origem, destino, *, prazo):
        original(origem, destino, prazo=prazo)
        if Path(origem) == cenario.staging:
            with open(origem, "ab") as arquivo:
                arquivo.write(b"\0")

    monkeypatch.setattr(modulo, "copiar_banco", copiar_e_adulterar)
    resultado = cenario.promover()

    assert (resultado.motivo, resultado.banco_restaurado) == ("promocao_falhou", 1)
    assert "mudou durante a promoção" in resultado.mensagem
    assert conteudo(cenario.operacional) == cenario.conteudo_a


# --- prazo único da seção --------------------------------------------------------------------

def test_leitor_bloqueando_esgota_o_prazo_e_a_recuperacao_restaura_depois(cenario, leitor):
    """Sem tempo para restaurar dentro da seção: R1. Nada gravado, posse abandonada,
    operacional intacto; liberado o leitor, a recuperação conclui."""
    conn = leitor(cenario.operacional)
    inicio = time.monotonic()
    with pytest.raises(RestauracaoFalhou) as falha:
        cenario.promover(prazo_s=1.0)
    decorrido = time.monotonic() - inicio

    assert decorrido < 1.0 + FOLGA_S
    assert "PrazoEsgotado" in str(falha.value)
    pendente = execucao(cenario.settings, cenario.trava)
    assert (pendente.estado, pendente.etapa, pendente.banco_restaurado) == ("processando", "promocao", None)
    assert trava_registrada(cenario.settings) is None and cenario.trava.abandonada
    conn.close()
    assert conteudo(cenario.operacional) == cenario.conteudo_a

    [recuperada] = recuperar(cenario.settings, RestauradorOperacional(cenario.settings))
    assert recuperada.banco_restaurado == 1
    assert conteudo(cenario.operacional) == cenario.conteudo_a


def test_prazo_de_30_s_vale_para_a_secao_inteira(cenario, leitor):
    """Promoção e restauração dividem os 30 s: a seção não chega a 60 s."""
    assert PRAZO_PADRAO_S == 30.0
    leitor(cenario.operacional)
    inicio = time.monotonic()
    with pytest.raises(RestauracaoFalhou):
        cenario.promover()
    decorrido = time.monotonic() - inicio

    assert 30.0 <= decorrido < 30.0 + FOLGA_S
    assert conteudo(cenario.operacional) == cenario.conteudo_a


def test_o_relogio_da_secao_comeca_na_medicao_do_stat(settings_tmp, tmp_path):
    cenario = Cenario(settings_tmp, tmp_path, preparar_execucao=False)
    secao = SecaoDePromocao(settings_tmp, cenario.staging, prazo_s=0.3)
    assert secao.prazo is None
    secao.medir_stat()
    prazo = secao.prazo
    time.sleep(0.4)

    with pytest.raises(PrazoEsgotado):
        secao.promover(aux._ExecucaoMinima("x", None))
    # a restauração dentro da seção usa o MESMO relógio: esgotado, ela não ganha outro prazo
    execucao_id = str(__import__("uuid").uuid4())
    settings_tmp.backups_dir.mkdir(parents=True, exist_ok=True)
    backup = caminho_backup(settings_tmp, execucao_id)
    gravar_operacional(backup, "B")
    registrada = aux._ExecucaoMinima(execucao_id, sha256_arquivo(backup))
    with pytest.raises(PrazoEsgotado):
        secao.verificar_backup(registrada)
    with pytest.raises(PrazoEsgotado):
        secao.restaurar(registrada)
    assert secao.prazo == prazo
    assert conteudo(cenario.operacional) == cenario.conteudo_a


def test_hash_de_arquivo_respeita_o_prazo(tmp_path):
    arquivo = tmp_path / "grande.bin"
    arquivo.write_bytes(b"x" * (3 << 20))
    with pytest.raises(PrazoEsgotado):
        sha256_arquivo(arquivo, time.monotonic() - 1)
    assert sha256_arquivo(arquivo) == sha256_arquivo(arquivo, time.monotonic() + 60)


def test_consulta_longa_e_interrompida_pelo_prazo(tmp_path):
    caminho = tmp_path / "grande.db"
    gravar_operacional(caminho, "G", n=20000)
    with closing(sqlite3.connect(caminho)) as conn:
        inicio = time.monotonic()
        with pytest.raises(PrazoEsgotado):
            with modulo._consultas_com_prazo(conn, time.monotonic() + 0.05, "teste"):
                conn.execute("SELECT count(*) FROM t a, t b").fetchone()
        assert time.monotonic() - inicio < 1.0
        assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == 20000   # conexão segue usável


@pytest.mark.parametrize("prazo", [0, -1, True, "30", None])
def test_prazo_invalido_da_secao_e_recusado(settings_tmp, tmp_path, prazo):
    with pytest.raises(ValueError):
        SecaoDePromocao(settings_tmp, tmp_path / "s.db", prazo_s=prazo)


# --- I5: o operacional só é aberto para escrita dentro da seção crítica ----------------------

@pytest.mark.parametrize("caminho", ["promovida", "restaurada"])
def test_operacional_so_e_aberto_para_escrita_na_secao_critica(settings_tmp, tmp_path, monkeypatch, caminho):
    aberturas = []
    real = sqlite3.connect
    cenario_ref = {}

    class Espiao:
        def __getattr__(self, nome):
            return getattr(sqlite3, nome)

        def connect(self, alvo, *args, **kwargs):
            texto = str(alvo)
            if "salesflow.db" in texto:
                somente_leitura = kwargs.get("uri") and "mode=ro" in texto
                trava = cenario_ref.get("trava")
                na_secao = trava is not None and trava._conn_secao is not None
                aberturas.append(("leitura" if somente_leitura else "escrita", na_secao))
            return real(alvo, *args, **kwargs)

    monkeypatch.setattr(modulo, "sqlite3", Espiao())
    cenario = Cenario(settings_tmp, tmp_path)            # inclui o backup (leitura do operacional)
    cenario_ref["trava"] = cenario.trava
    if caminho == "restaurada":
        cenario.staging.unlink()

    resultado = cenario.promover()

    assert resultado.motivo == ("promovida" if caminho == "promovida" else "promocao_falhou")
    escritas = [na_secao for modo, na_secao in aberturas if modo == "escrita"]
    assert escritas and all(escritas), aberturas
    assert ("leitura", False) in aberturas                   # o backup leu fora da seção


# --- interrupção real (processo morto) -------------------------------------------------------

def _esperar_recuperacao(settings):
    """A trava do filho morto expira em ~2 s; até lá a recuperação isolada recusa (G2)."""
    limite = time.monotonic() + aux.ESPERA_MAXIMA
    while True:
        try:
            return recuperar(settings, RestauradorOperacional(settings))
        except PromocaoComTravaViva:
            if time.monotonic() > limite:
                raise
            time.sleep(0.2)


@pytest.mark.parametrize("momento", ["no_meio_da_copia", "depois_da_copia"])
def test_processo_morto_durante_a_promocao_e_recuperado(settings_tmp, tmp_path, momento):
    """no_meio_da_copia: o journal desfaz a cópia parcial e a recuperação restaura.
    depois_da_copia (L3): a promoção chegou ao operacional mas o app_meta não confirmou;
    a recuperação conservadora DESFAZ a promoção (limitação L3 documentada)."""
    cenario = Cenario(settings_tmp, tmp_path, preparar_execucao=False)
    contexto = multiprocessing.get_context("spawn")
    fila = contexto.Queue()
    filho = contexto.Process(target=aux.filho_promove_e_e_morto,
                             args=(str(settings_tmp.data_dir), str(cenario.staging), cenario.upload_id, fila, momento))
    filho.start()
    try:
        evento, execucao_id = fila.get(timeout=aux.ESPERA_MAXIMA * 2)
        assert evento == "parado", execucao_id
        if momento == "no_meio_da_copia":
            assert Path(f"{cenario.operacional}-journal").read_bytes()[:8] == bytes.fromhex("d9d505f920a163d7")
        filho.kill()
        filho.join(aux.ESPERA_MAXIMA)
    finally:
        if filho.is_alive():
            filho.kill()
            filho.join(aux.ESPERA_MAXIMA)
    assert filho.exitcode not in (0, None)

    # o app_meta não confirmou nada da seção
    pendente = buscar_execucao(settings_tmp, execucao_id)
    assert (pendente.estado, pendente.etapa, pendente.banco_restaurado) == ("processando", "promocao", None)
    esperado_agora = cenario.conteudo_a if momento == "no_meio_da_copia" else cenario.conteudo_s
    assert conteudo(cenario.operacional) == esperado_agora       # nunca um conteúdo misturado
    assert integro(cenario.operacional)

    [recuperada] = _esperar_recuperacao(settings_tmp)

    assert (recuperada.execucao_id, recuperada.banco_restaurado) == (execucao_id, 1)
    assert conteudo(cenario.operacional) == cenario.conteudo_a
    assert buscar_execucao(settings_tmp, execucao_id).estado == "falhou"
    assert auxiliares(cenario.operacional) == []
