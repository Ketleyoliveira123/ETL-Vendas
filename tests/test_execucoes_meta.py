"""Testes de execuções e recuperação (api/meta/execucoes.py) — P4.2, Etapa 6.

Bancos só em `tmp_path`. As conferências leem o SQLite por uma conexão independente.
O restaurador é SIMULADO: registra chamadas e devolve o que o teste mandar. Nenhuma
restauração real do banco operacional é feita nem validada aqui (isso é da P4.5).
"""
import sqlite3
import threading
import uuid

import pytest

from api.meta import conexao
from api.meta.esquema import ETAPAS, inicializar_banco_meta
from api.meta.execucoes import (
    Execucao,
    NaoEncontrado,
    PromocaoComTravaViva,
    RecuperacaoPendente,
    RestauracaoFalhou,
    TransicaoInvalida,
    adquirir_com_recuperacao,
    avancar_etapa,
    buscar_execucao,
    concluir_execucao,
    concluir_na_transacao,
    criar_execucao,
    declarar_restauracao_manual,
    falhar_execucao,
    recuperar,
    recuperar_abandonadas,
    registrar_backup_verificado,
    registrar_contagens,
)
from api.meta.repositorio import ArquivoUpload, TIPOS_ARQUIVO, descartar_upload, marcar_pre_validada, registrar_upload
from api.meta.trava import ConfigTrava, TravaOcupada, TravaPerdida, adquirir

INST_A = str(uuid.uuid4())
INST_B = str(uuid.uuid4())
CONFIG = ConfigTrava(prazo_s=30, renovacao_s=10, timeout_aquisicao_s=0.3)
PASSADO = ("2020-01-01T00:00:00.000Z", "2020-01-01T00:00:00.000Z", "2020-01-01T00:01:00.000Z")
CONTAGENS_OK = {"lidas": 10, "aprovadas": 8, "rejeitadas": 2, "integradas": 8, "carregadas": 8}


# --- infraestrutura ------------------------------------------------------------------

@pytest.fixture
def meta(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    return settings_tmp


@pytest.fixture
def cru(meta):
    conn = sqlite3.connect(meta.banco_meta, autocommit=True, timeout=5)
    conn.row_factory = sqlite3.Row
    yield conn
    if conn.in_transaction:
        conn.execute("ROLLBACK")
    conn.close()


@pytest.fixture
def travas():
    criadas = []
    yield criadas
    for trava in criadas:
        trava._encerrar_renovacao()


@pytest.fixture(autouse=True)
def sem_threads_de_renovacao_sobrando():
    yield
    vivas = [t.name for t in threading.enumerate() if t.name.startswith("renovacao-trava") and t.is_alive()]
    assert vivas == []


@pytest.fixture
def pegar(meta, travas):
    """Aquisição COM recuperação (a forma usada pela aplicação)."""
    def _pegar(operacao="execucao", referencia=None, *, instancia=INST_A, restaurador=None, **extra):
        if referencia is None and operacao != "retencao":
            referencia = str(uuid.uuid4())
        trava = adquirir_com_recuperacao(meta, operacao, referencia, instancia=instancia, config=CONFIG,
                                         restaurador=restaurador, **extra)
        travas.append(trava)
        return trava
    return _pegar


@pytest.fixture
def pegar_sem_recuperacao(meta, travas):
    def _pegar(operacao="execucao", referencia=None, *, instancia=INST_A):
        trava = adquirir(meta, operacao, referencia or str(uuid.uuid4()), instancia=instancia, config=CONFIG)
        travas.append(trava)
        return trava
    return _pegar


def arquivos():
    return [ArquivoUpload(t, f"{t}.csv", 10, f"{i:064x}") for i, t in enumerate(TIPOS_ARQUIVO, start=1)]


def upload_pre_validado(meta):
    upload = registrar_upload(meta, arquivos())
    return marcar_pre_validada(meta, upload.id, lidas=10, aprovadas=8, rejeitadas=2).id


def linha(cru, execucao_id):
    resultado = cru.execute("SELECT * FROM execucoes WHERE id = ?", (execucao_id,)).fetchone()
    return None if resultado is None else dict(resultado)


def linha_trava(cru):
    resultado = cru.execute("SELECT * FROM trava WHERE id = 1").fetchone()
    return None if resultado is None else dict(resultado)


def contagem(cru, tabela):
    return cru.execute(f"SELECT count(*) FROM {tabela}").fetchone()[0]


def levar_ate(trava, etapa):
    for proxima in ETAPAS[1:ETAPAS.index(etapa) + 1]:
        if proxima == "promocao":
            registrar_backup_verificado(trava, backup_sha256="b" * 64)
        else:
            avancar_etapa(trava, proxima)


def iniciar(meta, pegar, etapa="limpeza", **extra):
    trava = pegar(**extra)
    criar_execucao(trava, upload_pre_validado(meta))
    levar_ate(trava, etapa)
    return trava


def abandonar(trava, cru):
    """A instância morreu: a renovação para e o prazo vence (horários no passado)."""
    trava._encerrar_renovacao()
    cru.execute("UPDATE trava SET adquirida_em = ?, renovada_em = ?, expira_em = ? WHERE token = ?",
                (*PASSADO, trava.token))


class RestauradorSimulado:
    def __init__(self, backup_ok=True, restaurou=True):
        self.backup_ok = backup_ok
        self.restaurou = restaurou
        self.chamadas = []

    def _responder(self, resposta):
        if isinstance(resposta, BaseException):
            raise resposta
        return resposta

    def verificar_backup(self, execucao):
        self.chamadas.append(("verificar_backup", execucao.id))
        return self._responder(self.backup_ok)

    def restaurar(self, execucao):
        self.chamadas.append(("restaurar", execucao.id))
        return self._responder(self.restaurou)


# --- criação -------------------------------------------------------------------------

def test_criar_execucao_valida(meta, cru, pegar):
    trava = pegar()
    upload_id = upload_pre_validado(meta)

    execucao = criar_execucao(trava, upload_id)

    gravada = linha(cru, trava.referencia)
    assert (gravada["upload_id"], gravada["estado"], gravada["etapa"]) == (upload_id, "processando", "limpeza")
    assert gravada["iniciado_em"] == gravada["atualizado_em"]
    for coluna in ("finalizado_em", "tipo_erro", "mensagem_erro", "backup_verificado_em", "banco_restaurado",
                   *CONTAGENS_OK):
        assert gravada[coluna] is None
    assert isinstance(execucao, Execucao) and execucao == buscar_execucao(meta, trava.referencia)
    trava.liberar()


@pytest.mark.parametrize("upload_id", [str(uuid.uuid4()), "nao-e-uuid", ""])
def test_criar_para_upload_inexistente(meta, cru, pegar, upload_id):
    trava = pegar()
    with pytest.raises(NaoEncontrado):
        criar_execucao(trava, upload_id)
    assert contagem(cru, "execucoes") == 0
    trava.liberar()


@pytest.mark.parametrize("situacao", ["recebida", "descartada"])
def test_criar_para_upload_nao_pre_validado(meta, cru, pegar, situacao):
    upload = registrar_upload(meta, arquivos())
    if situacao == "descartada":
        descartar_upload(meta, upload.id, "usuario")
    trava = pegar()
    with pytest.raises(TransicaoInvalida, match=situacao):
        criar_execucao(trava, upload.id)
    assert contagem(cru, "execucoes") == 0
    trava.liberar()


def test_criar_para_upload_ja_executado(meta, cru, pegar):
    primeira = pegar()
    upload_id = upload_pre_validado(meta)
    criar_execucao(primeira, upload_id)
    falhar_execucao(primeira, tipo_erro="dados", mensagem="arquivo vazio")

    segunda = pegar()
    with pytest.raises(TransicaoInvalida, match="já tem execução"):
        criar_execucao(segunda, upload_id)
    assert contagem(cru, "execucoes") == 1
    segunda.liberar()


@pytest.mark.parametrize("operacao", ["pre_validacao", "retencao"])
def test_criar_com_trava_de_outra_operacao_e_barrado_pelo_t8(meta, cru, pegar, operacao):
    trava = pegar(operacao, None if operacao == "retencao" else str(uuid.uuid4()))
    with pytest.raises(sqlite3.IntegrityError):
        criar_execucao(trava, upload_pre_validado(meta))
    assert contagem(cru, "execucoes") == 0
    trava.liberar()


def test_criar_sem_posse_da_trava(meta, cru, pegar):
    trava = pegar()
    cru.execute("DELETE FROM trava")
    with pytest.raises(TravaPerdida):
        criar_execucao(trava, upload_pre_validado(meta))
    assert contagem(cru, "execucoes") == 0


def test_duas_execucoes_ativas_sao_impossiveis(meta, cru, pegar, pegar_sem_recuperacao):
    orfa = iniciar(meta, pegar, "carga")
    abandonar(orfa, cru)

    # sem recuperação (uso indevido de trava.adquirir), o índice único ainda barra a segunda
    intrusa = pegar_sem_recuperacao(instancia=INST_B)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        criar_execucao(intrusa, upload_pre_validado(meta))
    assert contagem(cru, "execucoes") == 1
    intrusa.liberar()

    # com recuperação, a órfã é encerrada antes e a nova execução pode começar
    correta = pegar(instancia=INST_B)
    criar_execucao(correta, upload_pre_validado(meta))
    assert linha(cru, orfa.referencia)["estado"] == "falhou"
    assert cru.execute("SELECT count(*) FROM execucoes WHERE estado = 'processando'").fetchone()[0] == 1
    correta.liberar()


def test_referencia_de_execucao_existente_e_recusada_na_aquisicao(meta, cru, pegar):
    orfa = iniciar(meta, pegar, "integracao")
    abandonar(orfa, cru)
    antes = (linha(cru, orfa.referencia), linha_trava(cru))

    with pytest.raises(TransicaoInvalida, match="já é uma execução"):
        pegar(referencia=orfa.referencia, instancia=INST_B)

    assert (linha(cru, orfa.referencia), linha_trava(cru)) == antes


# --- etapas e contagens -----------------------------------------------------------------------

def test_avanco_sequencial_por_todas_as_etapas(meta, cru, pegar):
    trava = iniciar(meta, pegar)
    vistas = [linha(cru, trava.referencia)["etapa"]]
    for proxima in ETAPAS[1:-1]:
        anterior = linha(cru, trava.referencia)
        avancar_etapa(trava, proxima)
        atual = linha(cru, trava.referencia)
        vistas.append(atual["etapa"])
        assert atual["atualizado_em"] >= anterior["atualizado_em"]
        assert atual["backup_verificado_em"] is None
    registrar_backup_verificado(trava, backup_sha256="b" * 64)
    final = linha(cru, trava.referencia)
    vistas.append(final["etapa"])

    assert vistas == list(ETAPAS)
    assert final["backup_verificado_em"] is not None and final["estado"] == "processando"
    trava.liberar()


def test_atualizacao_na_mesma_etapa(meta, cru, pegar):
    trava = iniciar(meta, pegar)
    registrar_contagens(trava, lidas=10, aprovadas=8, rejeitadas=2)
    avancar_etapa(trava, "integracao")
    resultado = registrar_contagens(trava, integradas=8)

    gravada = linha(cru, trava.referencia)
    assert gravada["etapa"] == "integracao"
    assert (gravada["lidas"], gravada["aprovadas"], gravada["rejeitadas"], gravada["integradas"]) == (10, 8, 2, 8)
    assert resultado.integradas == 8
    trava.liberar()


@pytest.mark.parametrize("contagens", [
    {"lidas": 10, "aprovadas": 7, "rejeitadas": 2},
    {"lidas": 10},
    {"carregadas": -1},
    {"integradas": "muitas"},
])
def test_contagens_incoerentes_sao_barradas_e_nada_muda(meta, cru, pegar, contagens):
    trava = iniciar(meta, pegar)
    antes = linha(cru, trava.referencia)
    with pytest.raises(sqlite3.IntegrityError):
        registrar_contagens(trava, **contagens)
    assert linha(cru, trava.referencia) == antes
    trava.liberar()


@pytest.mark.parametrize("contagens", [{}, {"linhas": 1}, {"lidas": 1, "etapa": "carga"}])
def test_contagens_desconhecidas_sao_recusadas(meta, cru, pegar, contagens):
    trava = iniciar(meta, pegar)
    with pytest.raises(ValueError):
        registrar_contagens(trava, **contagens)
    trava.liberar()


@pytest.mark.parametrize("atual, pedida", [
    ("limpeza", "carga"),               # salto
    ("limpeza", "backup"),              # salto grande
    ("carga", "integracao"),            # retrocesso
    ("backup", "carga"),                # retrocesso
    ("carga", "carga"),                 # repetição
    ("promocao", "backup"),             # retrocesso a partir da promoção
])
def test_saltos_retrocessos_e_repeticoes_sao_recusados(meta, cru, pegar, atual, pedida):
    trava = iniciar(meta, pegar, atual)
    antes = linha(cru, trava.referencia)
    with pytest.raises(TransicaoInvalida, match=atual):
        avancar_etapa(trava, pedida)
    assert linha(cru, trava.referencia) == antes
    trava.liberar()


@pytest.mark.parametrize("pedida", ["limpeza", "promocao", "deploy", None])
def test_etapas_que_nao_se_avancam_por_avancar_etapa(meta, pegar, pedida):
    trava = iniciar(meta, pegar)
    with pytest.raises(ValueError):
        avancar_etapa(trava, pedida)
    trava.liberar()


@pytest.mark.parametrize("atual", ["limpeza", "validacao_staging", "promocao"])
def test_backup_verificado_so_a_partir_da_etapa_backup(meta, cru, pegar, atual):
    trava = iniciar(meta, pegar, atual)
    antes = linha(cru, trava.referencia)
    with pytest.raises(TransicaoInvalida):
        registrar_backup_verificado(trava, backup_sha256="b" * 64)
    assert linha(cru, trava.referencia) == antes
    trava.liberar()


def test_backup_verificado_grava_o_hash_do_backup(meta, cru, pegar):
    trava = iniciar(meta, pegar, "backup")
    hash_backup = "0123456789abcdef" * 4

    execucao = registrar_backup_verificado(trava, backup_sha256=hash_backup)

    assert execucao.backup_sha256 == hash_backup
    assert linha(cru, trava.referencia)["backup_sha256"] == hash_backup
    assert buscar_execucao(meta, trava.referencia).backup_sha256 == hash_backup
    trava.liberar()


@pytest.mark.parametrize("valor", [None, "", "B" * 64, "b" * 63, 123])
def test_backup_verificado_sem_hash_valido_nao_muda_nada(meta, cru, pegar, valor):
    trava = iniciar(meta, pegar, "backup")
    antes, trava_antes = linha(cru, trava.referencia), linha_trava(cru)

    with pytest.raises(sqlite3.IntegrityError):
        registrar_backup_verificado(trava, backup_sha256=valor)

    assert linha(cru, trava.referencia) == antes
    assert linha_trava(cru)["token"] == trava_antes["token"]
    trava.liberar()


def test_backup_verificado_exige_o_hash_como_argumento(meta, pegar):
    trava = iniciar(meta, pegar, "backup")
    with pytest.raises(TypeError):
        registrar_backup_verificado(trava)  # noqa: o hash é obrigatório e nomeado
    trava.liberar()


# --- finalização ------------------------------------------------------------------------------

def concluivel(meta, pegar):
    trava = iniciar(meta, pegar)
    registrar_contagens(trava, **CONTAGENS_OK)
    levar_ate(trava, "promocao")
    return trava


def test_conclusao_valida_libera_a_trava_no_mesmo_commit(meta, cru, pegar):
    trava = concluivel(meta, pegar)
    concluir_execucao(trava)

    gravada = linha(cru, trava.referencia)
    assert gravada["estado"] == "concluida" and gravada["etapa"] == "promocao"
    assert gravada["finalizado_em"] == gravada["atualizado_em"]
    assert gravada["banco_restaurado"] is None
    assert linha_trava(cru) is None and trava.liberada


@pytest.mark.parametrize("finalizar", ["concluir", "falhar"])
def test_finalizacao_e_liberacao_sao_atomicas(meta, cru, pegar, finalizar):
    """I11: se apagar a trava falhar, a finalização também é desfeita (mesma transação).

    O trigger que impede o DELETE existe só neste banco de teste (tmp_path).
    """
    trava = concluivel(meta, pegar)
    antes = (linha(cru, trava.referencia), linha_trava(cru))
    cru.execute("CREATE TRIGGER teste_bloquear_liberacao BEFORE DELETE ON trava "
                "BEGIN SELECT RAISE(ABORT, 'liberacao bloqueada no teste'); END")

    with pytest.raises(sqlite3.IntegrityError, match="liberacao bloqueada"):
        if finalizar == "concluir":
            concluir_execucao(trava)
        else:
            falhar_execucao(trava, tipo_erro="tecnico", mensagem="x")

    assert (linha(cru, trava.referencia), linha_trava(cru)) == antes
    cru.execute("DROP TRIGGER teste_bloquear_liberacao")
    concluir_execucao(trava)
    assert linha(cru, trava.referencia)["estado"] == "concluida"


@pytest.mark.parametrize("cenario", ["antes_da_promocao", "sem_contagens"])
def test_conclusao_invalida_nao_muda_nada_e_mantem_a_trava(meta, cru, pegar, cenario):
    trava = iniciar(meta, pegar, "carga" if cenario == "antes_da_promocao" else "promocao")
    antes = (linha(cru, trava.referencia), linha_trava(cru))

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        concluir_execucao(trava)

    assert (linha(cru, trava.referencia), linha_trava(cru)) == antes
    assert not trava.liberada
    trava.liberar()


@pytest.mark.parametrize("etapa", ETAPAS)
def test_falha_preserva_a_etapa(meta, cru, pegar, etapa):
    trava = iniciar(meta, pegar, etapa)
    falhar_execucao(trava, tipo_erro="dados", mensagem="coluna ausente")

    gravada = linha(cru, trava.referencia)
    assert (gravada["estado"], gravada["etapa"]) == ("falhou", etapa)
    assert (gravada["tipo_erro"], gravada["mensagem_erro"]) == ("dados", "coluna ausente")
    assert gravada["banco_restaurado"] is None and gravada["finalizado_em"] is not None
    assert linha_trava(cru) is None


@pytest.mark.parametrize("campos", [{"tipo_erro": "outro", "mensagem": "x"}, {"tipo_erro": "dados", "mensagem": None}])
def test_falha_invalida_nao_muda_nada(meta, cru, pegar, campos):
    trava = iniciar(meta, pegar, "carga")
    antes = (linha(cru, trava.referencia), linha_trava(cru))
    with pytest.raises(sqlite3.IntegrityError):
        falhar_execucao(trava, **campos)
    assert (linha(cru, trava.referencia), linha_trava(cru)) == antes
    trava.liberar()


@pytest.mark.parametrize("terminal", ["concluida", "falhou"])
def test_execucao_terminal_e_imutavel_mesmo_com_trava_que_a_referencia(meta, cru, pegar, pegar_sem_recuperacao,
                                                                        terminal):
    """Mesmo com uma trava (obtida sem recuperação) apontando para ela, nada muda."""
    trava = concluivel(meta, pegar)
    if terminal == "concluida":
        concluir_execucao(trava)
    else:
        falhar_execucao(trava, tipo_erro="tecnico", mensagem="erro")
    antes = linha(cru, trava.referencia)

    outra = pegar_sem_recuperacao(referencia=trava.referencia, instancia=INST_B)
    tentativas = [
        lambda: registrar_contagens(outra, carregadas=0),
        lambda: registrar_backup_verificado(outra, backup_sha256="b" * 64),
        lambda: falhar_execucao(outra, tipo_erro="dados", mensagem="reescrever"),
        lambda: concluir_execucao(outra),
    ]
    for tentativa in tentativas:
        with pytest.raises(TransicaoInvalida, match=terminal):
            tentativa()

    assert linha(cru, trava.referencia) == antes
    outra.liberar()


def test_buscar_execucao_inexistente(meta):
    with pytest.raises(NaoEncontrado):
        buscar_execucao(meta, str(uuid.uuid4()))


# --- recuperação ------------------------------------------------------------------------------

@pytest.mark.parametrize("etapa", ETAPAS[:-1])
def test_recuperacao_antes_da_promocao_dispensa_restaurador(meta, cru, pegar, etapa):
    orfa = iniciar(meta, pegar, etapa)
    abandonar(orfa, cru)
    restaurador = RestauradorSimulado()

    nova = pegar("retencao", None, instancia=INST_B, restaurador=restaurador)

    gravada = linha(cru, orfa.referencia)
    assert (gravada["estado"], gravada["etapa"], gravada["tipo_erro"]) == ("falhou", etapa, "tecnico")
    assert "interrompida" in gravada["mensagem_erro"] and gravada["banco_restaurado"] is None
    assert restaurador.chamadas == []
    assert linha_trava(cru)["token"] == nova.token
    nova.liberar()


def test_recuperacao_antes_da_promocao_tambem_sem_restaurador(meta, cru, pegar):
    orfa = iniciar(meta, pegar, "backup")
    abandonar(orfa, cru)
    nova = pegar(instancia=INST_B)
    assert linha(cru, orfa.referencia)["estado"] == "falhou"
    nova.liberar()


def test_recuperacao_e_idempotente(meta, cru, pegar):
    orfa = iniciar(meta, pegar, "promocao")
    abandonar(orfa, cru)
    restaurador = RestauradorSimulado()

    pegar("retencao", None, instancia=INST_B, restaurador=restaurador).liberar()
    depois_da_primeira = linha(cru, orfa.referencia)

    assert recuperar(meta, restaurador) == []
    pegar("retencao", None, restaurador=restaurador).liberar()
    pegar("retencao", None, restaurador=restaurador).liberar()

    assert linha(cru, orfa.referencia) == depois_da_primeira
    assert restaurador.chamadas == [("verificar_backup", orfa.referencia), ("restaurar", orfa.referencia)]


def test_recuperacao_interrompida_e_desfeita_e_refeita_depois(meta, cru, pegar):
    """Queda no meio (depois de marcar, antes do commit): a próxima aquisição refaz tudo."""
    orfa = iniciar(meta, pegar, "promocao")
    abandonar(orfa, cru)
    antes = (linha(cru, orfa.referencia), linha_trava(cru))
    restaurador = RestauradorSimulado()

    class Queda(BaseException):
        pass

    def cair(conn):
        raise Queda()

    with pytest.raises(Queda):
        pegar("retencao", None, instancia=INST_B, restaurador=restaurador, ao_adquirir=cair)
    assert (linha(cru, orfa.referencia), linha_trava(cru)) == antes

    pegar("retencao", None, instancia=INST_B, restaurador=restaurador).liberar()
    gravada = linha(cru, orfa.referencia)
    assert (gravada["estado"], gravada["banco_restaurado"]) == ("falhou", 1)
    # a restauração foi refeita a partir do backup verificado de novo (I6)
    assert [c[0] for c in restaurador.chamadas] == ["verificar_backup", "restaurar"] * 2


def test_promocao_com_restaurador_verifica_o_backup_antes_de_restaurar(meta, cru, pegar):
    orfa = iniciar(meta, pegar, "promocao")
    abandonar(orfa, cru)
    restaurador = RestauradorSimulado()

    pegar("retencao", None, instancia=INST_B, restaurador=restaurador).liberar()

    assert restaurador.chamadas == [("verificar_backup", orfa.referencia), ("restaurar", orfa.referencia)]
    gravada = linha(cru, orfa.referencia)
    assert (gravada["estado"], gravada["etapa"], gravada["tipo_erro"]) == ("falhou", "promocao", "tecnico")
    assert gravada["banco_restaurado"] == 1
    assert "restaurado a partir do backup verificado" in gravada["mensagem_erro"]


def test_promocao_sem_restaurador_gera_recuperacao_pendente_e_nao_marca_nada(meta, cru, pegar):
    orfa = iniciar(meta, pegar, "promocao")
    abandonar(orfa, cru)
    antes = (linha(cru, orfa.referencia), linha_trava(cru))

    with pytest.raises(RecuperacaoPendente) as info:
        pegar("retencao", None, instancia=INST_B)
    assert info.value.execucao_id == orfa.referencia
    with pytest.raises(RecuperacaoPendente):
        recuperar(meta)

    assert (linha(cru, orfa.referencia), linha_trava(cru)) == antes
    # com o restaurador, a recuperação acontece normalmente
    pegar("retencao", None, instancia=INST_B, restaurador=RestauradorSimulado()).liberar()
    assert linha(cru, orfa.referencia)["banco_restaurado"] == 1


@pytest.mark.parametrize("resposta", [False, None, "ok", 1, RuntimeError("arquivo truncado")],
                         ids=["false", "none", "texto", "um", "excecao"])
def test_backup_reprovado_nunca_e_usado(meta, cru, pegar, resposta):
    """Só `True` aprova o backup. Reprovado: não restaura e NADA é gravado (R1): a execução
    continua pendente em processando/promocao e a aquisição é negada."""
    orfa = iniciar(meta, pegar, "promocao")
    abandonar(orfa, cru)
    antes = (linha(cru, orfa.referencia), linha_trava(cru))
    restaurador = RestauradorSimulado(backup_ok=resposta)

    with pytest.raises(RestauracaoFalhou) as info:
        pegar("retencao", None, instancia=INST_B, restaurador=restaurador)

    assert restaurador.chamadas == [("verificar_backup", orfa.referencia)]
    assert isinstance(info.value, RecuperacaoPendente) and info.value.execucao_id == orfa.referencia
    assert "NÃO restaurado" in info.value.motivo and "intervenção manual" in info.value.motivo
    assert (linha(cru, orfa.referencia), linha_trava(cru)) == antes  # nada gravado, trava não concedida


@pytest.mark.parametrize("resposta", [False, None, OSError("disco cheio")], ids=["false", "none", "excecao"])
def test_falha_do_restaurador(meta, cru, pegar, resposta):
    """Restauração não confirmada: `RestauracaoFalhou`, nada gravado, execução pendente (R1)."""
    orfa = iniciar(meta, pegar, "promocao")
    abandonar(orfa, cru)
    antes = (linha(cru, orfa.referencia), linha_trava(cru))
    restaurador = RestauradorSimulado(restaurou=resposta)

    with pytest.raises(RestauracaoFalhou) as info:
        pegar("retencao", None, instancia=INST_B, restaurador=restaurador)

    assert restaurador.chamadas == [("verificar_backup", orfa.referencia), ("restaurar", orfa.referencia)]
    assert "intervenção manual" in info.value.motivo
    if isinstance(resposta, Exception):
        assert "disco cheio" in info.value.motivo
    assert (linha(cru, orfa.referencia), linha_trava(cru)) == antes
    gravada = linha(cru, orfa.referencia)
    assert (gravada["estado"], gravada["etapa"], gravada["banco_restaurado"]) == ("processando", "promocao", None)


@pytest.mark.parametrize("restaurador", [None, RestauradorSimulado(), RestauradorSimulado(backup_ok=False),
                                         RestauradorSimulado(restaurou=False)],
                         ids=["sem", "ok", "backup_ruim", "restauracao_falha"])
def test_orfa_nunca_e_promovida(meta, cru, pegar, restaurador):
    orfa = iniciar(meta, pegar, "promocao")
    registrar_contagens(orfa, **CONTAGENS_OK)  # tudo pronto para concluir...
    abandonar(orfa, cru)

    try:
        pegar("retencao", None, instancia=INST_B, restaurador=restaurador).liberar()
    except RecuperacaoPendente:
        pass
    # ...e o dono antigo tenta concluir depois de perder a posse
    with pytest.raises(TravaPerdida):
        concluir_execucao(orfa)

    assert linha(cru, orfa.referencia)["estado"] != "concluida"
    assert cru.execute("SELECT count(*) FROM execucoes WHERE estado = 'concluida'").fetchone()[0] == 0


def test_execucao_de_instancia_viva_nunca_e_recuperada(meta, cru, pegar):
    viva = iniciar(meta, pegar, "carga")
    antes = linha(cru, viva.referencia)

    assert recuperar(meta, RestauradorSimulado()) == []
    with pytest.raises(TravaOcupada):
        pegar("retencao", None, instancia=INST_B)
    with viva.transacao_do_dono() as conn:  # nem chamada dentro da própria transação do dono
        assert recuperar_abandonadas(conn) == []

    assert linha(cru, viva.referencia) == antes
    assert linha_trava(cru)["token"] == viva.token
    viva.liberar()


def test_recuperacao_isolada_apaga_so_trava_expirada(meta, cru, pegar):
    orfa = iniciar(meta, pegar, "limpeza")
    abandonar(orfa, cru)

    recuperadas = recuperar(meta)

    assert [r.execucao_id for r in recuperadas] == [orfa.referencia]
    assert recuperadas[0].etapa == "limpeza" and recuperadas[0].banco_restaurado is None
    assert linha_trava(cru) is None
    assert linha(cru, orfa.referencia)["estado"] == "falhou"


def test_trava_expirada_sem_execucao_e_so_apagada(meta, cru, pegar):
    """Queda durante a revalidação dos hashes: a trava referencia execução que não existe."""
    antiga = pegar()
    abandonar(antiga, cru)
    nova = pegar(instancia=INST_B)
    assert linha_trava(cru)["token"] == nova.token
    assert contagem(cru, "execucoes") == 0
    nova.liberar()


# --- perda da trava e dono antigo ---------------------------------------------------------------

def test_perda_da_trava_durante_a_operacao(meta, cru, pegar):
    trava = iniciar(meta, pegar, "integracao")
    cru.execute("UPDATE trava SET token = ? WHERE id = 1", (str(uuid.uuid4()),))
    antes = linha(cru, trava.referencia)

    with pytest.raises(TravaPerdida):
        avancar_etapa(trava, "carga")
    with pytest.raises(TravaPerdida):
        registrar_contagens(trava, integradas=1)

    assert linha(cru, trava.referencia) == antes
    assert trava.perdida.is_set()


def test_dono_antigo_nao_finaliza_depois_de_substituido(meta, cru, pegar):
    antigo = iniciar(meta, pegar, "promocao")
    registrar_contagens(antigo, **CONTAGENS_OK)
    abandonar(antigo, cru)
    novo = pegar("retencao", None, instancia=INST_B, restaurador=RestauradorSimulado())
    recuperada = linha(cru, antigo.referencia)

    for tentativa in (lambda: concluir_execucao(antigo),
                      lambda: falhar_execucao(antigo, tipo_erro="tecnico", mensagem="sobrescrever"),
                      lambda: avancar_etapa(antigo, "backup"),
                      lambda: registrar_contagens(antigo, carregadas=0)):
        with pytest.raises(TravaPerdida):
            tentativa()

    assert linha(cru, antigo.referencia) == recuperada
    assert linha_trava(cru)["token"] == novo.token
    novo.liberar()


def test_dono_antigo_nao_finaliza_depois_de_expirar_mesmo_sem_substituto(meta, cru, pegar):
    antigo = iniciar(meta, pegar, "promocao")
    registrar_contagens(antigo, **CONTAGENS_OK)
    abandonar(antigo, cru)
    antes = linha(cru, antigo.referencia)

    with pytest.raises(TravaPerdida, match="expirou"):
        concluir_execucao(antigo)
    assert linha(cru, antigo.referencia) == antes  # continua processando, à espera da recuperação


def test_conclusao_na_secao_critica(meta, cru, pegar):
    """Uso previsto para a P4.5: finalização + liberação dentro da seção crítica."""
    trava = concluivel(meta, pegar)
    trava.secao_critica(lambda conn: concluir_na_transacao(conn, trava.referencia), liberar_ao_final=True)
    assert linha(cru, trava.referencia)["estado"] == "concluida"
    assert linha_trava(cru) is None


# --- conexões e transações ------------------------------------------------------------------------

@pytest.fixture
def conexoes(cru, monkeypatch):
    registradas = []
    original = conexao.sqlite3.connect

    def registrar(*args, **kwargs):
        conn = original(*args, **kwargs)
        registradas.append(conn)
        return conn

    monkeypatch.setattr(conexao.sqlite3, "connect", registrar)
    return registradas


def fechada(conn):
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def test_conexoes_e_transacoes_encerradas_em_sucesso_e_falha(meta, cru, pegar, conexoes):
    trava = concluivel(meta, pegar)
    with pytest.raises(TransicaoInvalida):
        avancar_etapa(trava, "carga")
    with pytest.raises(sqlite3.IntegrityError):
        registrar_contagens(trava, lidas=1)
    concluir_execucao(trava)

    orfa = iniciar(meta, pegar, "promocao")
    abandonar(orfa, cru)
    with pytest.raises(RecuperacaoPendente):
        pegar("retencao", None, instancia=INST_B)
    with pytest.raises(RecuperacaoPendente):
        recuperar(meta)
    with pytest.raises(RestauracaoFalhou):
        pegar("retencao", None, instancia=INST_B, restaurador=RestauradorSimulado(restaurou=OSError()))
    pegar("retencao", None, instancia=INST_B, restaurador=RestauradorSimulado()).liberar()
    with pytest.raises(TravaPerdida):
        concluir_execucao(orfa)
    buscar_execucao(meta, orfa.referencia)

    assert len(conexoes) > 15
    assert all(fechada(c) for c in conexoes)
    cru.execute("BEGIN IMMEDIATE")  # nenhuma transação pendurada segurando o lock
    cru.execute("ROLLBACK")


# --- R1: restauração que falha deixa a execução pendente; nova tentativa ------------------------

def test_nova_tentativa_depois_de_restauracao_falha_restaura(meta, cru, pegar):
    orfa = iniciar(meta, pegar, "promocao")
    abandonar(orfa, cru)
    for _ in range(2):  # falhas repetidas, por aquisição e pela recuperação isolada: nada é gravado
        with pytest.raises(RestauracaoFalhou):
            pegar("retencao", None, instancia=INST_B, restaurador=RestauradorSimulado(restaurou=False))
        with pytest.raises(RestauracaoFalhou):
            recuperar(meta, RestauradorSimulado(backup_ok=False))
    pendente = linha(cru, orfa.referencia)
    assert (pendente["estado"], pendente["etapa"], pendente["banco_restaurado"]) == ("processando", "promocao", None)

    restaurador = RestauradorSimulado()
    recuperadas = recuperar(meta, restaurador)

    assert [(r.execucao_id, r.banco_restaurado) for r in recuperadas] == [(orfa.referencia, 1)]
    assert restaurador.chamadas == [("verificar_backup", orfa.referencia), ("restaurar", orfa.referencia)]
    gravada = linha(cru, orfa.referencia)
    assert (gravada["estado"], gravada["banco_restaurado"]) == ("falhou", 1)
    assert linha_trava(cru) is None


def test_nenhum_caminho_grava_banco_restaurado_zero(meta, cru, pegar):
    for restaurador in (None, RestauradorSimulado(backup_ok=False), RestauradorSimulado(restaurou=False),
                        RestauradorSimulado(restaurou=OSError("x"))):
        orfa = iniciar(meta, pegar, "promocao")
        abandonar(orfa, cru)
        with pytest.raises(RecuperacaoPendente):
            recuperar(meta, restaurador)
        recuperar(meta, RestauradorSimulado())  # resolve antes da próxima rodada
    assert cru.execute("SELECT count(*) FROM execucoes WHERE banco_restaurado = 0").fetchone()[0] == 0


# --- G2/G3: recuperação isolada x promoção com trava válida ---------------------------------------

def test_recuperacao_isolada_recusa_promocao_com_trava_viva(meta, cru, pegar):
    viva = iniciar(meta, pegar, "promocao")
    antes = (linha(cru, viva.referencia), linha_trava(cru))
    restaurador = RestauradorSimulado()

    with pytest.raises(PromocaoComTravaViva) as info:
        recuperar(meta, restaurador)

    assert isinstance(info.value, RecuperacaoPendente)
    assert info.value.execucao_id == viva.referencia
    assert info.value.expira_em == antes[1]["expira_em"]
    assert restaurador.chamadas == []
    assert (linha(cru, viva.referencia), linha_trava(cru)) == antes  # nada tocado
    viva.renovar_agora()  # o dono continua operando normalmente

    # depois que a trava deixa de valer (aqui: liberada sem finalizar), a recuperação prossegue
    viva.liberar()
    recuperadas = recuperar(meta, restaurador)
    assert [(r.execucao_id, r.banco_restaurado) for r in recuperadas] == [(viva.referencia, 1)]


def test_recuperacao_isolada_prossegue_depois_que_a_trava_expira(meta, cru, pegar):
    morta = iniciar(meta, pegar, "promocao")
    morta._encerrar_renovacao()  # o dono morreu, mas a trava ainda está no prazo
    with pytest.raises(PromocaoComTravaViva):
        recuperar(meta, RestauradorSimulado())

    abandonar(morta, cru)  # o prazo vence
    recuperadas = recuperar(meta, RestauradorSimulado())

    assert [(r.execucao_id, r.banco_restaurado) for r in recuperadas] == [(morta.referencia, 1)]
    assert linha_trava(cru) is None


@pytest.mark.parametrize("etapa", [e for e in ETAPAS if e != "promocao"])
def test_trava_viva_fora_da_promocao_nao_bloqueia_a_recuperacao_isolada(meta, cru, pegar, etapa):
    viva = iniciar(meta, pegar, etapa)
    antes = (linha(cru, viva.referencia), linha_trava(cru))

    assert recuperar(meta, RestauradorSimulado()) == []

    assert (linha(cru, viva.referencia), linha_trava(cru)) == antes


# --- R2: declaração manual --------------------------------------------------------------------

def pendente_em_promocao(meta, cru, pegar):
    orfa = iniciar(meta, pegar, "promocao")
    abandonar(orfa, cru)
    with pytest.raises(RestauracaoFalhou):
        recuperar(meta, RestauradorSimulado(backup_ok=False))
    return orfa


def test_declaracao_manual_resolve_e_registra_a_intervencao_humana(meta, cru, pegar):
    orfa = pendente_em_promocao(meta, cru, pegar)

    resolvida = declarar_restauracao_manual(meta, orfa.referencia, responsavel="  equipe de suporte  ",
                                            descricao=" operacional recuperado da cópia de ontem ")

    gravada = linha(cru, orfa.referencia)
    assert (gravada["estado"], gravada["etapa"], gravada["tipo_erro"], gravada["banco_restaurado"]) == \
        ("falhou", "promocao", "tecnico", 1)
    mensagem = gravada["mensagem_erro"]
    assert mensagem.startswith("RESOLUÇÃO MANUAL declarada por equipe de suporte em ")
    assert "operacional recuperado da cópia de ontem" in mensagem
    assert "NÃO restaurou nem verificou o banco operacional" in mensagem
    assert gravada["finalizado_em"] is not None
    assert linha_trava(cru) is None  # a trava expirada que sobrou foi apagada
    assert (resolvida.estado, resolvida.banco_restaurado, resolvida.mensagem_erro) == ("falhou", 1, mensagem)
    assert recuperar(meta) == []  # sem restaurador: nada mais pendente


@pytest.mark.parametrize("campo, valor", [("responsavel", ""), ("responsavel", "   "), ("responsavel", None),
                                          ("descricao", ""), ("descricao", "\n\t"), ("descricao", 123)])
def test_declaracao_manual_exige_responsavel_e_descricao(meta, cru, pegar, campo, valor):
    orfa = pendente_em_promocao(meta, cru, pegar)
    antes = (linha(cru, orfa.referencia), linha_trava(cru))
    argumentos = {"responsavel": "suporte", "descricao": "recuperado por fora", campo: valor}

    with pytest.raises(ValueError, match=campo):
        declarar_restauracao_manual(meta, orfa.referencia, **argumentos)

    assert (linha(cru, orfa.referencia), linha_trava(cru)) == antes


def test_declaracao_manual_recusa_execucao_inexistente(meta):
    with pytest.raises(NaoEncontrado):
        declarar_restauracao_manual(meta, str(uuid.uuid4()), responsavel="suporte", descricao="x")


@pytest.mark.parametrize("situacao", ["orfa_em_carga", "concluida", "falhou"])
def test_declaracao_manual_recusa_execucao_fora_de_processando_promocao(meta, cru, pegar, situacao):
    if situacao == "orfa_em_carga":
        trava = iniciar(meta, pegar, "carga")
        abandonar(trava, cru)
    elif situacao == "concluida":
        trava = concluivel(meta, pegar)
        concluir_execucao(trava)
    else:
        trava = iniciar(meta, pegar, "limpeza")
        falhar_execucao(trava, tipo_erro="dados", mensagem="dados ruins")
    antes = (linha(cru, trava.referencia), linha_trava(cru))

    with pytest.raises(TransicaoInvalida, match="processando/promocao"):
        declarar_restauracao_manual(meta, trava.referencia, responsavel="suporte", descricao="x")

    assert (linha(cru, trava.referencia), linha_trava(cru)) == antes


def test_declaracao_manual_recusa_trava_valida(meta, cru, pegar):
    viva = iniciar(meta, pegar, "promocao")  # o dono está vivo: não há o que declarar
    antes = (linha(cru, viva.referencia), linha_trava(cru))

    with pytest.raises(TravaOcupada) as info:
        declarar_restauracao_manual(meta, viva.referencia, responsavel="suporte", descricao="x")

    assert info.value.ocupante["referencia"] == viva.referencia
    assert (linha(cru, viva.referencia), linha_trava(cru)) == antes


def test_declaracao_manual_repetida_nao_altera_nada(meta, cru, pegar):
    orfa = pendente_em_promocao(meta, cru, pegar)
    declarar_restauracao_manual(meta, orfa.referencia, responsavel="suporte", descricao="primeira")
    depois = linha(cru, orfa.referencia)

    with pytest.raises(TransicaoInvalida):
        declarar_restauracao_manual(meta, orfa.referencia, responsavel="outra pessoa", descricao="segunda")

    assert linha(cru, orfa.referencia) == depois
