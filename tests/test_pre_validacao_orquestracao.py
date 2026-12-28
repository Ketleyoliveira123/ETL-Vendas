"""Testes da orquestração da pré-validação (P4.4.3): `api/pre_validacao_upload.py`.

Tudo em `tmp_path`: banco de metadados, `runs/` e uploads criados pelo caminho real da
P4.3 (`gravar_upload`). O ETL roda de verdade no ensaio; falhas de infraestrutura são
simuladas com monkeypatch nos módulos (src/ não muda). Sem HTTP.
"""
import hashlib
import io
import logging
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import pytest

from api import pre_validacao as servico
from api import pre_validacao_upload as orquestrador
from api.meta.esquema import ETAPAS, inicializar_banco_meta
from api.meta.execucoes import RecuperacaoPendente, avancar_etapa, criar_execucao, registrar_backup_verificado
from api.meta.repositorio import (
    TIPOS_ARQUIVO,
    NaoEncontrado,
    TransicaoInvalida,
    buscar_upload,
    descartar_upload,
)
from api.meta.trava import ConfigTrava, Trava, TravaOcupada, TravaPerdida, adquirir
from api.pre_validacao import (
    PREFIXO_AREA,
    ArquivosAlterados,
    EspacoInsuficiente,
    FalhaInterna,
)
from api.pre_validacao_upload import PreValidacaoConcluida, pre_validar_upload
from api.upload import ArquivoRecebido, gravar_upload
from src import clean_data, load_data, merge_data

HV = "id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda\n"
VENDAS = (HV + "1,10,100,2,5.50,2024-01-01\n2,11,101,três,3.00,2024-01-02\n"
          "3,10,101,0,3.00,2024-01-03\n4,11,100,1,2.50,2024-01-04\n")
CLIENTES = "id_cliente,nome,cidade,estado\n10,ana silva,recife,pe\n11,bruno,natal,rn\n"
PRODUTOS = "id_produto,nome_produto,categoria,preco_referencia\n100,Caneta,Papelaria,2.0\n101,Caderno,Papelaria,15.0\n"
PADRAO = {"vendas": VENDAS, "clientes": CLIENTES, "produtos": PRODUTOS}

INSTANCIA = str(uuid.uuid4())
CONFIG = ConfigTrava(prazo_s=30, renovacao_s=10, timeout_aquisicao_s=0.3)
RAPIDA = ConfigTrava(prazo_s=0.6, renovacao_s=0.15, timeout_aquisicao_s=0.3)
PASSADO = ("2000-01-01T00:00:00.000Z", "2000-01-01T00:00:01.000Z", "2000-01-01T00:01:00.000Z")


# --- infraestrutura ------------------------------------------------------------------------

@pytest.fixture
def meta(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    return settings_tmp


@pytest.fixture
def cru(meta):
    conn = sqlite3.connect(meta.banco_meta, autocommit=True, timeout=5)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


@pytest.fixture
def travas_externas(meta):
    """Travas criadas pelo teste (outras operações); a renovação é encerrada no fim."""
    criadas = []

    def _adquirir(operacao, referencia, config=CONFIG):
        trava = adquirir(meta, operacao, referencia, instancia=str(uuid.uuid4()), config=config)
        criadas.append(trava)
        return trava

    yield _adquirir
    for trava in criadas:
        trava._encerrar_renovacao()


def enviar(meta, **conteudos):
    """Upload pelo caminho real da P4.3; devolve o id."""
    arquivos = [ArquivoRecebido(t, f"{t}.csv", io.BytesIO(_bytes(conteudos.get(t, PADRAO[t]))))
                for t in TIPOS_ARQUIVO]
    return gravar_upload(meta, arquivos).upload.id


def _bytes(conteudo):
    return conteudo.encode("utf-8") if isinstance(conteudo, str) else conteudo


def validar(meta, upload_id, **extra):
    extra.setdefault("config_trava", CONFIG)
    return pre_validar_upload(meta, upload_id, instancia=INSTANCIA, **extra)


def linha(cru, upload_id):
    return dict(cru.execute("SELECT * FROM uploads WHERE id = ?", (upload_id,)).fetchone())


def travas_no_banco(cru):
    return cru.execute("SELECT count(*) FROM trava").fetchone()[0]


def raw(meta, upload_id):
    return Path(meta.runs_dir) / upload_id / "raw"


def retrato_raw(meta, upload_id):
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(raw(meta, upload_id).iterdir())}


def areas(meta, upload_id):
    return [p for p in (Path(meta.runs_dir) / upload_id).iterdir() if p.name.startswith(PREFIXO_AREA)]


def assert_intacto(meta, cru, upload_id, antes):
    """O upload continua `recebida`, sem contagens nem descarte, sem trava e sem sobras."""
    atual = linha(cru, upload_id)
    assert atual["estado"] == "recebida"
    assert atual["pre_validado_em"] is None and atual["pre_lidas"] is None
    assert atual["motivo_descarte"] is None and atual["mensagem"] is None
    assert travas_no_banco(cru) == 0
    assert retrato_raw(meta, upload_id) == antes
    assert areas(meta, upload_id) == []


def substituir(monkeypatch, modulo, nome, erro):
    def falhar(*_, **__):
        raise erro
    monkeypatch.setattr(modulo, nome, falhar)


# --- 1. desfechos confirmados --------------------------------------------------------------

def test_conjunto_valido_vira_pre_validada_e_libera_a_trava(meta, cru):
    upload_id = enviar(meta)
    antes = retrato_raw(meta, upload_id)

    concluida = validar(meta, upload_id)

    assert isinstance(concluida, PreValidacaoConcluida)
    assert concluida.resultado.aprovado
    atual = linha(cru, upload_id)
    assert atual["estado"] == "pre_validada"
    assert (atual["pre_lidas"], atual["pre_aprovadas"], atual["pre_rejeitadas"]) == (4, 3, 1)
    assert concluida.upload == buscar_upload(meta, upload_id)
    assert travas_no_banco(cru) == 0
    assert retrato_raw(meta, upload_id) == antes and areas(meta, upload_id) == []


@pytest.mark.parametrize("conteudos, codigo", [
    # 0 byte já é recusado pelo upload (P4.3); só linhas em branco chegam até aqui
    ({"vendas": b"\n  \n"}, "arquivo_vazio"),
    ({"clientes": CLIENTES.replace(",", ";")}, "separador_invalido"),
    ({"vendas": VENDAS + "5,99,100,1,1.0,2024-01-05\n"}, "cliente_inexistente"),
    ({"produtos": PRODUTOS.replace("Caneta,Papelaria", "Caneta,")}, "campo_obrigatorio_vazio"),
    ({"vendas": HV}, "sem_vendas_aprovadas"),
])
def test_erro_de_conteudo_comprovado_descarta_com_a_mensagem(meta, cru, conteudos, codigo):
    upload_id = enviar(meta, **conteudos)
    antes = retrato_raw(meta, upload_id)

    concluida = validar(meta, upload_id)

    assert not concluida.resultado.aprovado
    assert codigo in [e.codigo for e in concluida.resultado.erros]
    atual = linha(cru, upload_id)
    assert (atual["estado"], atual["motivo_descarte"]) == ("descartada", "pre_validacao_falhou")
    assert atual["mensagem"] == concluida.resultado.mensagem and 0 < len(atual["mensagem"]) <= 500
    assert atual["pre_validado_em"] is None
    assert concluida.upload.estado == "descartada"
    assert travas_no_banco(cru) == 0
    # os originais continuam no disco: remoção é da retenção, não da pré-validação
    assert retrato_raw(meta, upload_id) == antes and areas(meta, upload_id) == []


def test_etl_roda_somente_na_area_temporaria_do_upload(meta, monkeypatch):
    upload_id = enviar(meta)
    caminhos = []
    for modulo, nome in ((clean_data, "limpar_dados"), (merge_data, "integrar_dados"),
                         (load_data, "carregar_dados")):
        original = getattr(modulo, nome)

        def espiado(*args, _original=original, **kwargs):
            caminhos.extend(Path(a) for a in args)
            return _original(*args, **kwargs)

        monkeypatch.setattr(modulo, nome, espiado)

    validar(meta, upload_id)

    pasta = Path(meta.runs_dir) / upload_id
    assert len(caminhos) == 5
    for caminho in caminhos:
        area = next(p for p in caminho.parents if p.name.startswith(PREFIXO_AREA))
        assert area.parent == pasta


# --- 2. pedidos recusados antes da trava ---------------------------------------------------

@pytest.mark.parametrize("upload_id", [str(uuid.uuid4()), "../../fora", "NAO-E-UUID"])
def test_upload_inexistente_ou_id_invalido_nao_toma_a_trava(meta, cru, monkeypatch, upload_id):
    substituir(monkeypatch, orquestrador, "adquirir_com_recuperacao", AssertionError("tomou a trava"))

    with pytest.raises(NaoEncontrado):
        validar(meta, upload_id)
    assert travas_no_banco(cru) == 0


@pytest.mark.parametrize("estado", ["pre_validada", "descartada"])
def test_upload_fora_de_recebida_nao_toma_a_trava(meta, cru, monkeypatch, estado):
    upload_id = enviar(meta)
    if estado == "pre_validada":
        validar(meta, upload_id)
    else:
        descartar_upload(meta, upload_id, "usuario")
    antes = linha(cru, upload_id)
    substituir(monkeypatch, orquestrador, "adquirir_com_recuperacao", AssertionError("tomou a trava"))

    with pytest.raises(TransicaoInvalida):
        validar(meta, upload_id)
    assert linha(cru, upload_id) == antes


@pytest.mark.parametrize("operacao", ["execucao", "pre_validacao", "retencao"])
def test_trava_ocupada_por_outra_operacao_gera_trava_ocupada(meta, cru, travas_externas, operacao):
    upload_id = enviar(meta)
    antes = retrato_raw(meta, upload_id)
    referencia = None if operacao == "retencao" else str(uuid.uuid4())
    outra = travas_externas(operacao, referencia)

    inicio = time.monotonic()
    with pytest.raises(TravaOcupada):
        validar(meta, upload_id)
    assert time.monotonic() - inicio < 3

    assert cru.execute("SELECT token FROM trava").fetchone()["token"] == outra.token
    outra.liberar()
    assert_intacto(meta, cru, upload_id, antes)


# --- 3. recuperação na aquisição ---------------------------------------------------------

def test_trava_orfa_de_pre_validacao_e_substituida(meta, cru):
    # plano P4.2, linha 325: queda durante a pré-validação deixa a trava sem dono vivo
    upload_id = enviar(meta)
    cru.execute("INSERT INTO trava VALUES (1, ?, 'pre_validacao', ?, ?, 1, ?, ?, ?)",
                (str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4()), *PASSADO))

    assert validar(meta, upload_id).resultado.aprovado
    assert travas_no_banco(cru) == 0


def test_recuperacao_pendente_propaga_sem_mudar_nada(meta, cru, travas_externas):
    # execução órfã parada na promoção e sem restaurador: a aquisição inteira é desfeita
    alvo = enviar(meta)
    antes = retrato_raw(meta, alvo)
    executado = enviar(meta)
    validar(meta, executado)
    execucao_id = str(uuid.uuid4())
    trava_execucao = travas_externas("execucao", execucao_id)
    criar_execucao(trava_execucao, executado)
    for etapa in ETAPAS[1:-1]:
        avancar_etapa(trava_execucao, etapa)
    registrar_backup_verificado(trava_execucao, backup_sha256="b" * 64)
    trava_execucao._encerrar_renovacao()
    cru.execute("UPDATE trava SET adquirida_em = ?, renovada_em = ?, expira_em = ?", PASSADO)

    with pytest.raises(RecuperacaoPendente):
        validar(meta, alvo)

    atual = linha(cru, alvo)
    assert atual["estado"] == "recebida" and atual["pre_lidas"] is None
    assert cru.execute("SELECT operacao, referencia FROM trava").fetchone()[:] == ("execucao", execucao_id)
    assert cru.execute("SELECT estado FROM execucoes").fetchone()[0] == "processando"
    assert retrato_raw(meta, alvo) == antes


# --- 4. falhas de infraestrutura: nunca descartam -----------------------------------------

def _alterar_arquivo(meta, upload_id, monkeypatch):
    caminho = raw(meta, upload_id) / "clientes.csv"
    original, info = caminho.read_bytes(), caminho.stat()
    caminho.write_bytes(original.replace(b"ana", b"ANA"))

    def restaurar():  # devolve bytes E datas, para a comparação do retrato valer
        caminho.write_bytes(original)
        os.utime(caminho, ns=(info.st_atime_ns, info.st_mtime_ns))
    return restaurar


def _sem_disco(meta, upload_id, monkeypatch):
    uso = servico.shutil.disk_usage(meta.runs_dir)
    monkeypatch.setattr(servico.shutil, "disk_usage", lambda _: uso._replace(free=0))
    return monkeypatch.undo


def _falha_no_etl(erro, modulo, nome):
    def preparar(meta, upload_id, monkeypatch):
        substituir(monkeypatch, modulo, nome, erro)
        return monkeypatch.undo
    return preparar


def _falha_no_servico(erro):
    def preparar(meta, upload_id, monkeypatch):
        substituir(monkeypatch, orquestrador, "pre_validar_arquivos", erro)
        return monkeypatch.undo
    return preparar


FALHAS_DE_INFRAESTRUTURA = {
    "arquivo_alterado": (_alterar_arquivo, ArquivosAlterados),
    "disco_insuficiente": (_sem_disco, EspacoInsuficiente),
    "key_error_na_limpeza": (_falha_no_etl(KeyError("quantidade"), clean_data, "limpar_dados"), FalhaInterna),
    "value_error_desconhecido": (_falha_no_etl(ValueError("inesperado"), merge_data, "integrar_dados"), FalhaInterna),
    "memoria_na_carga": (_falha_no_etl(MemoryError(), load_data, "carregar_dados"), FalhaInterna),
    "banco_temporario_travado": (_falha_no_etl(sqlite3.OperationalError("database is locked"),
                                               load_data, "carregar_dados"), FalhaInterna),
    "integrity_error_desconhecido": (_falha_no_etl(sqlite3.IntegrityError("UNIQUE constraint failed: vendas.id_venda"),
                                                   load_data, "carregar_dados"), FalhaInterna),
    "memoria_fora_do_servico": (_falha_no_servico(MemoryError()), MemoryError),
    "erro_inesperado_fora_do_servico": (_falha_no_servico(RuntimeError("bug")), RuntimeError),
    "interrupcao": (_falha_no_etl(KeyboardInterrupt(), merge_data, "integrar_dados"), KeyboardInterrupt),
}


@pytest.mark.parametrize("caso", sorted(FALHAS_DE_INFRAESTRUTURA))
def test_falha_de_infraestrutura_preserva_recebida_e_permite_nova_tentativa(meta, cru, monkeypatch, caso):
    preparar, excecao = FALHAS_DE_INFRAESTRUTURA[caso]
    upload_id = enviar(meta)
    antes = retrato_raw(meta, upload_id)
    desfazer = preparar(meta, upload_id, monkeypatch)

    with pytest.raises(excecao):
        validar(meta, upload_id)

    desfazer()
    assert_intacto(meta, cru, upload_id, antes)
    # a causa sumiu: a próxima tentativa conclui normalmente
    assert validar(meta, upload_id).resultado.aprovado
    assert linha(cru, upload_id)["estado"] == "pre_validada"


def test_falha_interna_e_registrada_com_o_detalhe(meta, monkeypatch, caplog):
    upload_id = enviar(meta)
    substituir(monkeypatch, clean_data, "limpar_dados", KeyError("coluna_x"))

    with caplog.at_level(logging.ERROR, logger="api.pre_validacao_upload"):
        with pytest.raises(FalhaInterna):
            validar(meta, upload_id)

    assert upload_id in caplog.text and "KeyError" in caplog.text and "coluna_x" in caplog.text


def test_liberacao_que_falha_abandona_a_posse_e_propaga_a_excecao_original(meta, cru, monkeypatch, caplog):
    upload_id = enviar(meta)
    substituir(monkeypatch, clean_data, "limpar_dados", KeyError("original"))
    substituir(monkeypatch, Trava, "liberar", sqlite3.OperationalError("database is locked"))

    with caplog.at_level(logging.WARNING, logger="api.pre_validacao_upload"):
        with pytest.raises(FalhaInterna, match="original"):
            validar(meta, upload_id)

    assert "abandonando a posse" in caplog.text
    assert travas_no_banco(cru) == 0  # abandonar(invalidar=True) apagou a própria trava
    assert linha(cru, upload_id)["estado"] == "recebida"


# --- 5. mudanças durante a pré-validação ---------------------------------------------------

def test_estado_que_muda_antes_da_trava_e_detectado_sob_a_trava(meta, cru, monkeypatch):
    upload_id = enviar(meta)
    adquirir_original = orquestrador.adquirir_com_recuperacao

    def descartar_e_adquirir(*args, **kwargs):
        descartar_upload(meta, upload_id, "usuario")
        return adquirir_original(*args, **kwargs)

    monkeypatch.setattr(orquestrador, "adquirir_com_recuperacao", descartar_e_adquirir)
    substituir(monkeypatch, orquestrador, "pre_validar_arquivos", AssertionError("ensaiou"))

    with pytest.raises(TransicaoInvalida):
        validar(meta, upload_id)

    assert linha(cru, upload_id)["motivo_descarte"] == "usuario"
    assert travas_no_banco(cru) == 0


@pytest.mark.parametrize("conteudos", [{}, {"vendas": HV}])
def test_descarte_pelo_usuario_durante_o_ensaio_nao_e_sobrescrito(meta, cru, monkeypatch, conteudos):
    upload_id = enviar(meta, **conteudos)
    original = orquestrador.pre_validar_arquivos

    def ensaiar_e_descartar(*args, **kwargs):
        resultado = original(*args, **kwargs)
        descartar_upload(meta, upload_id, "usuario", "desisti")
        return resultado

    monkeypatch.setattr(orquestrador, "pre_validar_arquivos", ensaiar_e_descartar)

    with pytest.raises(TransicaoInvalida):
        validar(meta, upload_id)

    atual = linha(cru, upload_id)
    assert (atual["estado"], atual["motivo_descarte"], atual["mensagem"]) == ("descartada", "usuario", "desisti")
    assert atual["pre_lidas"] is None and travas_no_banco(cru) == 0


def test_trava_perdida_durante_o_ensaio_impede_a_transicao(meta, cru, monkeypatch):
    upload_id = enviar(meta)
    antes = retrato_raw(meta, upload_id)
    original = orquestrador.pre_validar_arquivos
    token_alheio = str(uuid.uuid4())

    def ensaiar_e_perder(*args, **kwargs):
        resultado = original(*args, **kwargs)
        cru.execute("UPDATE trava SET token = ? WHERE id = 1", (token_alheio,))
        return resultado

    monkeypatch.setattr(orquestrador, "pre_validar_arquivos", ensaiar_e_perder)

    with pytest.raises(TravaPerdida):
        validar(meta, upload_id)

    atual = linha(cru, upload_id)
    assert atual["estado"] == "recebida" and atual["pre_lidas"] is None
    # a trava de outro dono não é apagada por quem a perdeu
    assert cru.execute("SELECT token FROM trava").fetchone()[0] == token_alheio
    cru.execute("DELETE FROM trava")
    assert_intacto(meta, cru, upload_id, antes)


def test_ensaio_mais_longo_que_o_prazo_mantem_a_trava_pela_renovacao(meta, cru, monkeypatch):
    upload_id = enviar(meta)
    original = orquestrador.pre_validar_arquivos

    def ensaio_lento(*args, **kwargs):
        time.sleep(4 * RAPIDA.prazo_s)
        return original(*args, **kwargs)

    monkeypatch.setattr(orquestrador, "pre_validar_arquivos", ensaio_lento)

    assert validar(meta, upload_id, config_trava=RAPIDA).resultado.aprovado
    assert linha(cru, upload_id)["estado"] == "pre_validada" and travas_no_banco(cru) == 0


# --- 6. concorrência -----------------------------------------------------------------------

def _em_paralelo(funcoes):
    barreira = threading.Barrier(len(funcoes))
    saidas = [None] * len(funcoes)

    def rodar(i, funcao):
        barreira.wait()
        try:
            saidas[i] = funcao()
        except BaseException as erro:
            saidas[i] = erro

    threads = [threading.Thread(target=rodar, args=(i, f)) for i, f in enumerate(funcoes)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    return saidas


def test_pre_validacoes_simultaneas_do_mesmo_upload_tem_um_unico_desfecho(meta, cru):
    upload_id = enviar(meta)

    saidas = _em_paralelo([lambda: validar(meta, upload_id) for _ in range(4)])

    concluidas = [s for s in saidas if isinstance(s, PreValidacaoConcluida)]
    assert len(concluidas) == 1, saidas
    assert all(isinstance(s, (TravaOcupada, TransicaoInvalida)) for s in saidas if s not in concluidas)
    assert linha(cru, upload_id)["estado"] == "pre_validada" and travas_no_banco(cru) == 0


@pytest.fixture
def ensaio_retido(monkeypatch):
    """Segura o primeiro ensaio até `liberar.set()`; avisa em `dentro` quando entrou."""
    dentro, liberar = threading.Event(), threading.Event()
    original = orquestrador.pre_validar_arquivos

    def retido(*args, **kwargs):
        dentro.set()
        assert liberar.wait(timeout=30)
        return original(*args, **kwargs)

    monkeypatch.setattr(orquestrador, "pre_validar_arquivos", retido)
    return dentro, liberar


def test_outro_upload_recebe_trava_ocupada_enquanto_um_ensaio_roda(meta, cru, ensaio_retido):
    dentro, liberar = ensaio_retido
    primeiro, segundo = enviar(meta), enviar(meta)
    saida = {}
    thread = threading.Thread(target=lambda: saida.setdefault("r", validar(meta, primeiro)))
    thread.start()
    try:
        assert dentro.wait(timeout=10)
        inicio = time.monotonic()
        with pytest.raises(TravaOcupada):
            validar(meta, segundo)
        assert time.monotonic() - inicio < 3
        assert linha(cru, segundo)["estado"] == "recebida"
    finally:
        liberar.set()
        thread.join(timeout=60)

    assert saida["r"].resultado.aprovado
    assert validar(meta, segundo).resultado.aprovado  # depois, o segundo passa


def test_upload_novo_nao_e_bloqueado_por_um_ensaio_em_andamento(meta, cru, ensaio_retido):
    dentro, liberar = ensaio_retido
    primeiro = enviar(meta)
    thread = threading.Thread(target=lambda: validar(meta, primeiro))
    thread.start()
    try:
        assert dentro.wait(timeout=10)
        inicio = time.monotonic()
        novo = enviar(meta)  # o upload não usa a trava
        assert time.monotonic() - inicio < 3
        assert linha(cru, novo)["estado"] == "recebida"
    finally:
        liberar.set()
        thread.join(timeout=60)
    assert linha(cru, primeiro)["estado"] == "pre_validada"


# --- 7. releitura depois do commit (P4.4.4) ------------------------------------------------

@pytest.mark.parametrize("conteudos, estado_final", [({}, "pre_validada"), ({"vendas": HV}, "descartada")])
def test_falha_na_releitura_depois_do_commit_nao_desfaz_nem_reclassifica(meta, cru, monkeypatch,
                                                                          conteudos, estado_final):
    upload_id = enviar(meta, **conteudos)
    buscar = orquestrador.buscar_upload
    chamadas = []

    def buscar_falhando_na_terceira(*args, **kwargs):
        chamadas.append(1)
        if len(chamadas) == 3:  # 1ª prévia, 2ª sob a trava, 3ª depois do commit
            raise sqlite3.OperationalError("database is locked")
        return buscar(*args, **kwargs)

    monkeypatch.setattr(orquestrador, "buscar_upload", buscar_falhando_na_terceira)

    with pytest.raises(orquestrador.DesfechoConfirmadoSemLeitura) as erro:
        validar(meta, upload_id)

    assert erro.value.estado == estado_final and erro.value.upload_id == upload_id
    assert erro.value.resultado.aprovado == (estado_final == "pre_validada")
    assert isinstance(erro.value.__cause__, sqlite3.OperationalError)
    # o desfecho continua gravado: nada foi desfeito
    atual = linha(cru, upload_id)
    assert atual["estado"] == estado_final and travas_no_banco(cru) == 0
    if estado_final == "descartada":
        assert atual["motivo_descarte"] == "pre_validacao_falhou"


def test_desfecho_sem_leitura_nao_e_falha_de_pre_validacao():
    assert not issubclass(orquestrador.DesfechoConfirmadoSemLeitura, servico.FalhaNaPreValidacao)
