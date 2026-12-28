"""Escritores do operacional com o lock exclusivo de coordenação (P4.6.4).

Promoção (`promover_staging`) e restauração (`RestauradorOperacional.restaurar`) só escrevem
segurando `escrita_exclusiva`. Decisões da P4.6: a espera pelo lock tem orçamento próprio
(12 s) ANTES do prazo da operação (decisão 2); lock não obtido na promoção → `falhou`,
motivo `operacional_em_uso`, `banco_restaurado` NULL, nada tocado (decisão 3).

Bancos SQLite REAIS em `tmp_path` (`settings_tmp`); nunca o data/ real. Para saber se o
lock está seguro, o teste tenta o lock compartilhado por outra conexão com prazo curto.
"""
import hashlib
import inspect
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

import auxiliares_operacional as aux
from api import banco_operacional as modulo
from api import disponibilidade
from api.banco_operacional import (
    PRAZO_LOCK_ESCRITA_S,
    PRAZO_PADRAO_S,
    RestauradorOperacional,
    preparar_backup,
    promover_staging,
    sha256_arquivo,
)
from api.coordenacao_operacional import (
    CoordenacaoIndisponivel,
    LockIndisponivel,
    caminho_coordenacao,
    escrita_exclusiva,
    leitura_compartilhada,
    preparar_coordenacao,
)
from api.meta import promocao
from api.meta.execucoes import RestauracaoFalhou, TransicaoInvalida, buscar_execucao, recuperar
from auxiliares_operacional import conteudo, gravar_operacional
from test_ausencia_operacional import Cenario as CenarioAusencia
from test_ausencia_operacional import sobras
from test_coordenacao_operacional import iniciar_segurador, processos, soltar_e_juntar  # noqa: F401
from test_leitura_coordenada import requisicao
from test_promocao_operacional import Cenario, auxiliares, trava_registrada

FOLGA_S = 1.5


# --- infraestrutura ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def coordenacao_preparada(settings_tmp):
    """Como a subida faz (`preparar_coordenacao` no lifespan)."""
    preparar_coordenacao(settings_tmp)


@pytest.fixture
def cenario(settings_tmp, tmp_path):
    criado = Cenario(settings_tmp, tmp_path)
    yield criado
    criado.trava.abandonar()


@pytest.fixture
def cenario_ausencia(settings_tmp, tmp_path):
    criado = CenarioAusencia(settings_tmp, tmp_path)
    yield criado
    if criado.trava is not None:
        criado.trava.abandonar()


def lock_ocupado(settings):
    """True se alguém segura o exclusivo (o compartilhado não vem em 50 ms)."""
    try:
        with leitura_compartilhada(settings, prazo_s=0.05):
            return False
    except LockIndisponivel:
        return True


def impressao(caminho):
    """Bytes do arquivo + auxiliares: qualquer escrita muda a impressão."""
    caminho = Path(caminho)
    digest = hashlib.sha256(caminho.read_bytes())
    return digest.hexdigest(), auxiliares(caminho)


class Leitora(threading.Thread):
    """Segura o lock COMPARTILHADO (como uma leitura da API) até `soltar` ou `segurar_s`."""

    def __init__(self, settings, *, segurar_s=30.0):
        super().__init__(daemon=True)
        self.settings, self.segurar_s = settings, segurar_s
        self.pegou, self.soltar = threading.Event(), threading.Event()
        self.solta_em = self.erro = None

    def run(self):
        try:
            with leitura_compartilhada(self.settings, prazo_s=5.0):
                self.pegou.set()
                self.soltar.wait(self.segurar_s)
                self.solta_em = time.monotonic()
        except BaseException as erro:   # noqa: BLE001 (o teste confere)
            self.erro = erro
            self.pegou.set()

    def __enter__(self):
        self.start()
        assert self.pegou.wait(5.0) and self.erro is None, self.erro
        return self

    def __exit__(self, *_):
        self.soltar.set()
        self.join(5.0)
        assert not self.is_alive()


def registrar_lock(monkeypatch):
    """Anota pedido/obtenção/soltura do exclusivo pedido por `api.banco_operacional`."""
    eventos = []
    original = modulo.escrita_exclusiva

    @contextmanager
    def registrado(settings, *, prazo_s):
        eventos.append(("pedido", time.monotonic(), prazo_s))
        with original(settings, prazo_s=prazo_s):
            eventos.append(("obtido", time.monotonic(), prazo_s))
            try:
                yield
            finally:
                eventos.append(("solto", time.monotonic(), prazo_s))

    monkeypatch.setattr(modulo, "escrita_exclusiva", registrado)
    return eventos


def instante(eventos, nome):
    [momento] = [t for evento, t, _ in eventos if evento == nome]
    return momento


def copias(monkeypatch, settings, verificar=True):
    """Anota cada `copiar_banco` (origem, lock seguro naquele momento?)."""
    feitas = []
    original = modulo.copiar_banco

    def copiar(origem, destino, *, prazo):
        feitas.append((Path(origem), lock_ocupado(settings) if verificar else None))
        original(origem, destino, prazo=prazo)

    monkeypatch.setattr(modulo, "copiar_banco", copiar)
    return feitas


def em_thread(funcao):
    resultado = {}

    def alvo():
        try:
            resultado["valor"] = funcao()
        except BaseException as erro:   # noqa: BLE001
            resultado["erro"] = erro

    thread = threading.Thread(target=alvo, daemon=True)
    thread.start()
    return thread, resultado


# --- decisão 2: orçamento próprio ------------------------------------------------------------

def test_orcamento_do_lock_e_12_s_e_cobre_uma_leitura_inteira(settings_tmp):
    assert PRAZO_LOCK_ESCRITA_S == 12.0
    assert PRAZO_PADRAO_S == 30.0                                   # o prazo da seção continua o mesmo
    # uma leitora segura o compartilhado no máximo pela revalidação + o prazo de leitura
    assert PRAZO_LOCK_ESCRITA_S > disponibilidade.TIMEOUT_CONSULTA_S + disponibilidade.PRAZO_LEITURA_S
    assert RestauradorOperacional(settings_tmp).prazo_lock_s == PRAZO_LOCK_ESCRITA_S
    assert inspect.signature(promover_staging).parameters["prazo_lock_s"].default == PRAZO_LOCK_ESCRITA_S


@pytest.mark.parametrize("prazo", [0, -1, True, "1", None, float("nan")])
def test_prazo_do_lock_invalido_e_recusado_sem_tocar_em_nada(cenario, prazo):
    with pytest.raises(ValueError):
        RestauradorOperacional(cenario.settings, prazo_lock_s=prazo)
    antes = impressao(cenario.operacional)
    with pytest.raises(ValueError):
        cenario.promover(prazo_lock_s=prazo)
    assert impressao(cenario.operacional) == antes
    assert buscar_execucao(cenario.settings, cenario.trava.referencia).estado == "processando"
    assert trava_registrada(cenario.settings) is not None and not cenario.trava.liberada
    assert not lock_ocupado(cenario.settings)


def test_orcamento_do_lock_e_separado_do_prazo_da_secao(cenario, monkeypatch):
    """A leitora segura 1,5 s; a seção tem só 1 s. Se a espera comesse o prazo, falharia."""
    eventos = registrar_lock(monkeypatch)
    with Leitora(cenario.settings, segurar_s=1.5):
        resultado = cenario.promover(prazo_s=1.0, prazo_lock_s=5.0)

    assert (resultado.estado, resultado.motivo) == ("concluida", "promovida")
    assert instante(eventos, "obtido") - instante(eventos, "pedido") >= 1.3
    assert conteudo(cenario.operacional) == cenario.conteudo_s


# --- promoção com o lock ---------------------------------------------------------------------

def test_promocao_segura_o_lock_do_inicio_ao_commit(cenario, monkeypatch):
    feitas = copias(monkeypatch, cenario.settings)
    vistos = {}
    original = promocao.promover_execucao

    def observado(trava, **argumentos):
        vistos["na_entrada"] = lock_ocupado(cenario.settings)        # antes do BEGIN IMMEDIATE
        resultado = original(trava, **argumentos)
        # COMMIT feito (o desfecho já está gravado) e o lock continua seguro
        vistos["estado_gravado"] = buscar_execucao(cenario.settings, trava.referencia).estado
        vistos["depois_do_commit"] = lock_ocupado(cenario.settings)
        return resultado

    monkeypatch.setattr(promocao, "promover_execucao", observado)
    resultado = cenario.promover()

    assert resultado.motivo == "promovida"
    assert vistos == {"na_entrada": True, "estado_gravado": "concluida", "depois_do_commit": True}
    assert feitas == [(cenario.staging, True)]
    assert not lock_ocupado(cenario.settings)                        # solto ao sair


def test_espera_pelo_lock_nao_segura_o_app_meta(cenario, monkeypatch):
    """Ordem coordenação → app_meta: esperando o lock, o app_meta continua livre para escrita."""
    eventos = registrar_lock(monkeypatch)
    with Leitora(cenario.settings) as leitora:
        thread, saida = em_thread(lambda: cenario.promover(prazo_lock_s=10.0))
        limite = time.monotonic() + 5
        while not eventos and time.monotonic() < limite:
            time.sleep(0.01)
        assert eventos and eventos[0][0] == "pedido"
        time.sleep(0.2)
        with closing(sqlite3.connect(cenario.settings.banco_meta, timeout=0, autocommit=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")                          # ninguém segura o lock de escrita
            conn.execute("ROLLBACK")
        assert thread.is_alive()                                     # a promoção continua esperando
    thread.join(10)

    assert saida["valor"].motivo == "promovida", saida
    assert instante(eventos, "obtido") >= leitora.solta_em


def test_restauracao_dentro_da_promocao_usa_o_lock_ja_seguro(cenario, monkeypatch):
    """O lock não é reentrante: se a restauração o pedisse de novo, esperaria por si mesma
    e a promoção viraria R1. Ela restaura com o lock da promoção, sem novo pedido."""
    eventos = registrar_lock(monkeypatch)
    feitas = copias(monkeypatch, cenario.settings)
    cenario.staging.write_bytes(b"isto nao e um banco sqlite" * 100)

    inicio = time.monotonic()
    resultado = cenario.promover(prazo_lock_s=5.0)

    assert (resultado.motivo, resultado.banco_restaurado) == ("promocao_falhou", 1)
    assert time.monotonic() - inicio < 5.0
    assert [e for e, _, _ in eventos] == ["pedido", "obtido", "solto"]
    assert feitas == [(cenario.backup, True)]                        # restaurou segurando o lock
    assert conteudo(cenario.operacional) == cenario.conteudo_a


def test_lock_e_solto_quando_a_promocao_termina_em_excecao(cenario):
    """Leitor SEM coordenação (ex.: run_queries) prende o operacional: R1, e o lock é solto."""
    with closing(sqlite3.connect(cenario.operacional)) as externo:
        externo.execute("BEGIN")
        externo.execute("SELECT count(*) FROM t").fetchone()
        with pytest.raises(RestauracaoFalhou):
            cenario.promover(prazo_s=0.5)
        assert not lock_ocupado(cenario.settings)
    assert conteudo(cenario.operacional) == cenario.conteudo_a


# --- decisão 3: lock não obtido --------------------------------------------------------------

def _conferir_operacional_em_uso(cenario, resultado, antes, decorrido, prazo_lock_s):
    assert (resultado.estado, resultado.motivo, resultado.banco_restaurado) == ("falhou", "operacional_em_uso", None)
    assert isinstance(resultado.causa, LockIndisponivel)
    assert prazo_lock_s <= decorrido < prazo_lock_s + FOLGA_S
    final = buscar_execucao(cenario.settings, cenario.trava.referencia)
    assert (final.estado, final.etapa, final.tipo_erro, final.banco_restaurado) == (
        "falhou", "promocao", "tecnico", None)
    assert "em uso" in final.mensagem_erro and "nada foi restaurado" in final.mensagem_erro
    assert final.mensagem_erro == resultado.mensagem
    assert trava_registrada(cenario.settings) is None and cenario.trava.liberada
    assert impressao(cenario.operacional) == antes                   # operacional intocado
    assert conteudo(cenario.operacional) == cenario.conteudo_a
    assert sha256_arquivo(cenario.staging) == cenario.hash_staging
    assert sha256_arquivo(cenario.backup) == cenario.hash_backup


def test_lock_nao_obtido_falha_com_operacional_em_uso_sem_tocar_em_nada(cenario, monkeypatch):
    feitas = copias(monkeypatch, cenario.settings, verificar=False)
    antes = impressao(cenario.operacional)
    with Leitora(cenario.settings):
        inicio = time.monotonic()
        resultado = cenario.promover(prazo_lock_s=0.5)
        decorrido = time.monotonic() - inicio

    _conferir_operacional_em_uso(cenario, resultado, antes, decorrido, 0.5)
    assert feitas == []


def test_lock_nao_obtido_com_a_leitora_em_outro_processo(cenario, processos):  # noqa: F811
    antes = impressao(cenario.operacional)
    segurador = iniciar_segurador(processos, cenario.settings, "leitura")   # lock COMPARTILHADO
    inicio = time.monotonic()
    resultado = cenario.promover(prazo_lock_s=0.5)
    decorrido = time.monotonic() - inicio
    soltar_e_juntar(*segurador)

    _conferir_operacional_em_uso(cenario, resultado, antes, decorrido, 0.5)


def test_lock_nao_obtido_na_ausencia_remove_so_a_reserva(cenario_ausencia):
    assert cenario_ausencia.preparado() is None
    assert sobras(cenario_ausencia.settings) == [cenario_ausencia.reserva.name]
    with Leitora(cenario_ausencia.settings):
        resultado = cenario_ausencia.promover(prazo_lock_s=0.3)

    assert (resultado.estado, resultado.motivo, resultado.banco_restaurado) == ("falhou", "operacional_em_uso", None)
    assert sobras(cenario_ausencia.settings) == []                   # nem reserva nem operacional
    final = cenario_ausencia.execucao()
    assert (final.estado, final.banco_restaurado) == ("falhou", None)
    assert cenario_ausencia.trava.liberada


def test_lock_nao_obtido_fora_da_promocao_nao_marca_nada(cenario_ausencia):
    trava = cenario_ausencia.em_backup()                             # etapa 'backup', não 'promocao'
    with Leitora(cenario_ausencia.settings), pytest.raises(TransicaoInvalida):
        promover_staging(trava, cenario_ausencia.settings, cenario_ausencia.staging,
                         stat_referencia=None, prazo_lock_s=0.2)
    final = cenario_ausencia.execucao()
    assert (final.estado, final.etapa) == ("processando", "backup")
    assert trava_registrada(cenario_ausencia.settings) is not None and not trava.liberada


@pytest.mark.parametrize("defeito", ["ausente", "corrompido"])
def test_coordenacao_indisponivel_na_promocao_nao_toca_em_nada(cenario, monkeypatch, defeito):
    feitas = copias(monkeypatch, cenario.settings, verificar=False)
    arquivo = caminho_coordenacao(cenario.settings)
    if defeito == "ausente":
        arquivo.unlink()
    else:
        arquivo.write_bytes(b"lixo" * 100)
    antes = impressao(cenario.operacional)

    with pytest.raises(CoordenacaoIndisponivel):
        cenario.promover()

    assert feitas == [] and impressao(cenario.operacional) == antes
    pendente = buscar_execucao(cenario.settings, cenario.trava.referencia)
    assert (pendente.estado, pendente.etapa) == ("processando", "promocao")
    assert trava_registrada(cenario.settings) is not None and not cenario.trava.liberada
    assert defeito != "ausente" or not arquivo.exists()              # a promoção nunca cria o arquivo

    arquivo.unlink(missing_ok=True)                                  # corrigido o arquivo, dá para promover
    preparar_coordenacao(cenario.settings)
    assert cenario.promover().motivo == "promovida"


# --- leitura coordenada × promoção -----------------------------------------------------------

def test_leitura_em_andamento_termina_antes_da_promocao_escrever(settings_tmp, tmp_path, monkeypatch):
    """A leitura começa com a execução ainda em 'backup' (porta aberta). A execução entra em
    'promocao' e pede o lock; a leitura vê o conteúdo antigo do começo ao fim e a promoção
    só escreve depois que ela solta o lock."""
    cenario = Cenario(settings_tmp, tmp_path, preparar_execucao=False)
    eventos = registrar_lock(monkeypatch)
    trava = aux.execucao_em_backup(settings_tmp, cenario.upload_id)
    try:
        with disponibilidade.leitura_coordenada(requisicao(settings_tmp)) as conn:
            inicio_leitura = time.monotonic()
            primeira = conn.execute("SELECT count(*), group_concat(texto) FROM t").fetchone()
            stat = preparar_backup(trava, settings_tmp)              # porta fecha: etapa 'promocao'
            thread, saida = em_thread(lambda: promover_staging(trava, settings_tmp, cenario.staging,
                                                               stat_referencia=stat, prazo_lock_s=10.0))
            time.sleep(0.5)
            segunda = conn.execute("SELECT count(*), group_concat(texto) FROM t").fetchone()
            assert thread.is_alive() and [e for e, _, _ in eventos] == ["pedido"]
            fim_leitura = time.monotonic()
        thread.join(10)
    finally:
        trava.abandonar()

    assert primeira == segunda                                       # nada mudou durante a leitura
    assert inicio_leitura < fim_leitura <= instante(eventos, "obtido")
    assert saida["valor"].motivo == "promovida", saida
    assert conteudo(cenario.operacional) == cenario.conteudo_s
    with disponibilidade.leitura_coordenada(requisicao(settings_tmp)) as conn:
        assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == aux.LINHAS + 91


# --- restauração na recuperação --------------------------------------------------------------

def test_restauracao_segura_o_lock_durante_a_copia(cenario, monkeypatch):
    feitas = copias(monkeypatch, cenario.settings)
    gravar_operacional(cenario.operacional, "B", n=5)
    execucao = buscar_execucao(cenario.settings, cenario.trava.referencia)

    assert RestauradorOperacional(cenario.settings).restaurar(execucao) is True

    assert feitas == [(cenario.backup, True)]
    assert conteudo(cenario.operacional) == cenario.conteudo_a
    assert not lock_ocupado(cenario.settings)


def test_restauracao_sem_o_lock_nao_toca_no_operacional(cenario, monkeypatch):
    feitas = copias(monkeypatch, cenario.settings, verificar=False)
    gravar_operacional(cenario.operacional, "B", n=5)
    antes = impressao(cenario.operacional)
    execucao = buscar_execucao(cenario.settings, cenario.trava.referencia)

    with Leitora(cenario.settings):
        inicio = time.monotonic()
        with pytest.raises(LockIndisponivel):
            RestauradorOperacional(cenario.settings, prazo_lock_s=0.3).restaurar(execucao)
        decorrido = time.monotonic() - inicio

    assert 0.3 <= decorrido < 0.3 + FOLGA_S
    assert feitas == [] and impressao(cenario.operacional) == antes


def test_prazo_da_restauracao_comeca_com_o_lock(cenario):
    gravar_operacional(cenario.operacional, "B", n=5)
    execucao = buscar_execucao(cenario.settings, cenario.trava.referencia)
    with Leitora(cenario.settings, segurar_s=1.2):
        assert RestauradorOperacional(cenario.settings, prazo_s=1.0, prazo_lock_s=5.0).restaurar(execucao) is True
    assert conteudo(cenario.operacional) == cenario.conteudo_a


def test_verificacao_do_backup_nao_pede_o_lock(cenario):
    execucao = buscar_execucao(cenario.settings, cenario.trava.referencia)
    with escrita_exclusiva(cenario.settings, prazo_s=1.0):
        assert RestauradorOperacional(cenario.settings, prazo_lock_s=0.1).verificar_backup(execucao) is True


def test_recuperacao_com_operacional_em_uso_fica_pendente_e_restaura_depois(cenario):
    """Órfã em promoção (posse abandonada, operacional alterado). Com uma leitora segurando o
    compartilhado, a restauração não obtém o lock: R1, nada gravado. Solta a leitora, restaura."""
    assert cenario.trava.abandonar(invalidar=True)
    gravar_operacional(cenario.operacional, "B", n=5)
    alterado = conteudo(cenario.operacional)

    with Leitora(cenario.settings), pytest.raises(RestauracaoFalhou) as falha:
        recuperar(cenario.settings, RestauradorOperacional(cenario.settings, prazo_lock_s=0.3))
    assert "LockIndisponivel" in str(falha.value)
    pendente = buscar_execucao(cenario.settings, cenario.trava.referencia)
    assert (pendente.estado, pendente.etapa, pendente.banco_restaurado) == ("processando", "promocao", None)
    assert conteudo(cenario.operacional) == alterado

    [recuperada] = recuperar(cenario.settings, RestauradorOperacional(cenario.settings, prazo_lock_s=0.3))
    assert recuperada.banco_restaurado == 1
    assert conteudo(cenario.operacional) == cenario.conteudo_a
    final = buscar_execucao(cenario.settings, cenario.trava.referencia)
    assert (final.estado, final.banco_restaurado) == ("falhou", 1)
