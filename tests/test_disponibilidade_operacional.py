"""Bloqueio R4 em runtime (P4.5.5): situação do banco operacional e resposta 503.

`situacao_do_operacional` deriva a situação SÓ do app_meta (vale para várias instâncias e
se desfaz sozinha quando a recuperação conclui ou a resolução manual é declarada). A
dependência `exigir_operacional_disponivel` é a porta das rotas que leem o operacional:
ping, POST de upload e GET de metadados do upload continuam livres (decisão da P4.5).
Como nenhuma rota de produção lê o operacional ainda (P4.6), os testes montam uma rota de
teste protegida na aplicação REAL. Bancos reais em `tmp_path`; nada toca o data/ real.
"""
import hashlib
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

import auxiliares_operacional as aux
from api import disponibilidade
from api.banco_operacional import RestauradorOperacional
from api.main import create_app
from api.meta.esquema import inicializar_banco_meta
from api.meta.execucoes import (
    RestauracaoFalhou,
    SituacaoOperacional,
    buscar_execucao,
    declarar_restauracao_manual,
    recuperar,
    situacao_do_operacional,
)
from api.meta.trava import ConfigTrava, adquirir
from auxiliares_operacional import conteudo
from test_promocao_operacional import Cenario

ROTA = "/api/teste/operacional"
HV = "id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda\n"
CSV = {
    "vendas": (HV + "1,10,100,2,5.50,2024-01-01\n2,11,101,3,3.00,2024-01-02\n").encode(),
    "clientes": "id_cliente,nome,cidade,estado\n10,ana,recife,pe\n11,bruno,natal,rn\n".encode(),
    "produtos": b"id_produto,nome_produto,categoria,preco_referencia\n100,Caneta,Papelaria,2.0\n101,Caderno,Papelaria,15.0\n",
}


# --- infraestrutura ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def coordenacao_preparada(settings_tmp):
    """P4.6.4: promoção e restauração exigem o arquivo de coordenação, que em produção a
    subida cria (`preparar_coordenacao` no lifespan). Aqui ele é criado como na subida."""
    from api.coordenacao_operacional import preparar_coordenacao

    preparar_coordenacao(settings_tmp)


@pytest.fixture
def leitor():
    """Transação de leitura aberta no operacional: impede a cópia (promoção e restauração)."""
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


@pytest.fixture
def cenarios():
    criados = []
    yield criados
    for cenario in criados:
        if getattr(cenario, "trava", None) is not None:
            cenario.trava.abandonar()   # nenhuma thread de renovação sobra


def novo_cenario(cenarios, settings, tmp_path, **extra):
    cenario = Cenario(settings, tmp_path, **extra)
    cenarios.append(cenario)
    return cenario


def criar_pendencia(cenario, leitor):
    """R4 de verdade: a promoção falha e a restauração dentro da seção não conclui (o leitor
    segura o operacional). Devolve a conexão do leitor, ainda aberta."""
    conn = leitor(cenario.operacional)
    with pytest.raises(RestauracaoFalhou):
        cenario.promover(prazo_s=0.5)
    return conn


def montar(settings, *, prazo_s=1.0, inicializar_meta=True):
    """Aplicação real com o restaurador real e uma rota de teste protegida."""
    app = create_app(settings, inicializar_meta=inicializar_meta,
                     restaurador=RestauradorOperacional(settings, prazo_s=prazo_s))

    def ler_operacional():
        with closing(sqlite3.connect(Path(settings.banco_operacional).as_uri() + "?mode=ro", uri=True)) as conn:
            return {"linhas": conn.execute("SELECT count(*) FROM t").fetchone()[0]}

    app.add_api_route(ROTA, ler_operacional, methods=["GET"],
                      dependencies=[Depends(disponibilidade.exigir_operacional_disponivel)])
    return app


def enviar(cliente):
    arquivos = [(t, (f"{t}.csv", CSV[t], "text/csv")) for t in CSV]
    resposta = cliente.post("/api/uploads", files=arquivos)
    assert resposta.status_code == 201, resposta.text
    return resposta.json()["id"]


def codigo(resposta):
    return resposta.json()["detail"]["codigo"]


def impressao(caminho):
    """Bytes do app_meta e do WAL: provam que a consulta não escreve nada."""
    partes = []
    for sufixo in ("", "-wal"):
        arquivo = Path(str(caminho) + sufixo)
        partes.append(hashlib.sha256(arquivo.read_bytes()).hexdigest() if arquivo.exists() else None)
    return partes


# --- situacao_do_operacional --------------------------------------------------------------------

def test_sem_execucoes_o_operacional_esta_disponivel(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    assert situacao_do_operacional(settings_tmp) == SituacaoOperacional("disponivel", None, None)


def test_execucao_antes_da_promocao_nao_bloqueia(settings_tmp):
    """Antes da promoção o operacional não foi tocado: ETL em andamento não bloqueia leituras."""
    inicializar_banco_meta(settings_tmp)
    upload_id = aux.upload_pre_validado(settings_tmp)
    from api.meta.execucoes import (adquirir_com_recuperacao, avancar_etapa, criar_execucao,
                                    registrar_contagens)

    trava = adquirir_com_recuperacao(settings_tmp, "execucao", str(uuid.uuid4()), instancia=str(uuid.uuid4()))
    try:
        criar_execucao(trava, upload_id)
        assert situacao_do_operacional(settings_tmp).situacao == "disponivel"
        registrar_contagens(trava, lidas=10, aprovadas=8, rejeitadas=2, integradas=8, carregadas=8)
        for etapa in ("integracao", "carga", "validacao_staging", "backup"):
            avancar_etapa(trava, etapa)
            assert situacao_do_operacional(settings_tmp).situacao == "disponivel", etapa
        trava.abandonar(invalidar=True)   # órfã antes da promoção: também não toca o operacional
        assert situacao_do_operacional(settings_tmp).situacao == "disponivel"
    finally:
        trava.abandonar()


def test_promocao_com_trava_viva_esta_em_andamento(settings_tmp, tmp_path, cenarios):
    cenario = novo_cenario(cenarios, settings_tmp, tmp_path)
    situacao = situacao_do_operacional(settings_tmp)
    assert situacao.situacao == "promocao_em_andamento"
    assert situacao.execucao_id == cenario.trava.referencia
    assert situacao.expira_em is not None

    cenario.promover()
    assert situacao_do_operacional(settings_tmp).situacao == "disponivel"


def test_restauracao_falhou_em_runtime_deixa_recuperacao_pendente(settings_tmp, tmp_path, cenarios, leitor):
    cenario = novo_cenario(cenarios, settings_tmp, tmp_path)
    conn = criar_pendencia(cenario, leitor)
    situacao = situacao_do_operacional(settings_tmp)
    assert situacao == SituacaoOperacional("recuperacao_pendente", cenario.trava.referencia, None)

    conn.close()
    [recuperada] = recuperar(settings_tmp, RestauradorOperacional(settings_tmp))
    assert recuperada.banco_restaurado == 1
    assert situacao_do_operacional(settings_tmp).situacao == "disponivel"


def test_trava_que_nao_pode_ser_apagada_bloqueia_ate_expirar(settings_tmp, tmp_path, cenarios):
    """Dono morto/abandonado sem apagar a trava (L3): em andamento até expirar, depois pendente."""
    cenario = novo_cenario(cenarios, settings_tmp, tmp_path,
                           config=ConfigTrava(prazo_s=1.0, renovacao_s=0.5, timeout_aquisicao_s=1.0))
    cenario.trava.abandonar()                     # sem invalidar: a trava expira sozinha
    assert situacao_do_operacional(settings_tmp).situacao == "promocao_em_andamento"
    time.sleep(1.2)
    assert situacao_do_operacional(settings_tmp).situacao == "recuperacao_pendente"


def test_declaracao_manual_libera(settings_tmp, tmp_path, cenarios, leitor):
    cenario = novo_cenario(cenarios, settings_tmp, tmp_path)
    criar_pendencia(cenario, leitor)
    declarar_restauracao_manual(settings_tmp, cenario.trava.referencia, responsavel="dba",
                                descricao="operacional reposto a partir do backup externo")
    assert situacao_do_operacional(settings_tmp).situacao == "disponivel"


def test_consulta_so_le_e_nao_espera_o_lock_de_escrita(settings_tmp, tmp_path, cenarios, leitor):
    """Somente leitura (bytes do app_meta e do WAL iguais) e responde mesmo com o lock de
    escrita do app_meta tomado por outra conexão (como durante uma restauração)."""
    cenario = novo_cenario(cenarios, settings_tmp, tmp_path)
    criar_pendencia(cenario, leitor)
    antes = impressao(settings_tmp.banco_meta)
    with closing(sqlite3.connect(settings_tmp.banco_meta, autocommit=True)) as escritor:
        escritor.execute("BEGIN IMMEDIATE")
        inicio = time.monotonic()
        for _ in range(5):
            assert situacao_do_operacional(settings_tmp, timeout=0.1).situacao == "recuperacao_pendente"
        assert time.monotonic() - inicio < 1.0
        escritor.execute("ROLLBACK")
    assert impressao(settings_tmp.banco_meta) == antes


# --- dependência HTTP -----------------------------------------------------------------------------

def test_disponivel_responde_200(settings_tmp, tmp_path):
    aux.gravar_operacional(settings_tmp.banco_operacional, "A", n=7)
    with TestClient(montar(settings_tmp)) as cliente:
        resposta = cliente.get(ROTA)
    assert resposta.status_code == 200 and resposta.json() == {"linhas": 7}


def test_pendencia_em_runtime_responde_503_e_libera_apos_recuperar(settings_tmp, tmp_path, cenarios, leitor):
    """Ciclo completo sem reiniciar: R4 em runtime → 503 nas leituras e na operação; rotas livres
    seguem respondendo; liberado o bloqueio, a próxima aquisição restaura e tudo volta."""
    with TestClient(montar(settings_tmp)) as cliente:
        cenario = novo_cenario(cenarios, settings_tmp, tmp_path)
        upload_id = enviar(cliente)
        conn = criar_pendencia(cenario, leitor)

        resposta = cliente.get(ROTA)
        assert resposta.status_code == 503 and codigo(resposta) == "recuperacao_pendente"
        assert "retry-after" not in resposta.headers            # pode exigir intervenção
        assert str(settings_tmp.data_dir) not in resposta.text

        assert cliente.get("/api/ping").status_code == 200       # rotas livres (decisão 3)
        assert cliente.get(f"/api/uploads/{upload_id}").status_code == 200
        outro = enviar(cliente)

        resposta = cliente.post(f"/api/uploads/{upload_id}/pre-validacao")   # tenta recuperar e falha
        assert resposta.status_code == 503 and codigo(resposta) == "recuperacao_pendente"
        assert cliente.get(ROTA).status_code == 503

        conn.close()
        resposta = cliente.post(f"/api/uploads/{upload_id}/pre-validacao")   # recupera e segue
        assert resposta.status_code == 200, resposta.text
        assert cliente.get(ROTA).status_code == 200
        assert cliente.get(f"/api/uploads/{outro}").status_code == 200

    assert conteudo(cenario.operacional) == cenario.conteudo_a
    final = buscar_execucao(settings_tmp, cenario.trava.referencia)
    assert (final.estado, final.banco_restaurado) == ("falhou", 1)


def test_bloqueio_vale_durante_a_restauracao_de_outra_requisicao(settings_tmp, tmp_path, cenarios, leitor):
    """Enquanto a recuperação segura o lock de escrita do app_meta (restaurando), a leitura
    responde 503 rápido em vez de esperar ou ler o operacional pela metade."""
    with TestClient(montar(settings_tmp, prazo_s=3.0)) as cliente:
        cenario = novo_cenario(cenarios, settings_tmp, tmp_path)
        upload_id = enviar(cliente)
        criar_pendencia(cenario, leitor)            # o leitor continua: a restauração esgota 3 s

        saida = {}
        thread = threading.Thread(target=lambda: saida.setdefault(
            "r", cliente.post(f"/api/uploads/{upload_id}/pre-validacao")))
        thread.start()
        time.sleep(0.5)
        try:
            assert thread.is_alive()                # a restauração ainda está tentando
            inicio = time.monotonic()
            resposta = cliente.get(ROTA)
            assert time.monotonic() - inicio < 1.0
            assert resposta.status_code == 503 and codigo(resposta) == "recuperacao_pendente"
        finally:
            thread.join(timeout=aux.ESPERA_MAXIMA)
        assert saida["r"].status_code == 503 and codigo(saida["r"]) == "recuperacao_pendente"


def test_promocao_em_andamento_responde_503_com_retry_after(settings_tmp, tmp_path, cenarios):
    with TestClient(montar(settings_tmp)) as cliente:
        cenario = novo_cenario(cenarios, settings_tmp, tmp_path)
        resposta = cliente.get(ROTA)
        assert resposta.status_code == 503 and codigo(resposta) == "promocao_em_andamento"
        assert resposta.headers["retry-after"] == "5"
        cenario.promover()
        resposta = cliente.get(ROTA)
        assert resposta.status_code == 200 and resposta.json()["linhas"] == aux.LINHAS + 91


def test_sem_subida_responde_servico_indisponivel(settings_tmp):
    cliente = TestClient(montar(settings_tmp, inicializar_meta=False))   # sem lifespan: meta None
    resposta = cliente.get(ROTA)
    assert resposta.status_code == 503 and codigo(resposta) == "servico_indisponivel"
    assert resposta.headers["retry-after"] == "5"
    assert not Path(settings_tmp.banco_meta).exists()        # não abriu nem criou nada


def test_app_meta_ocupado_responde_banco_ocupado(settings_tmp, monkeypatch):
    erro = sqlite3.OperationalError("database is locked")
    erro.sqlite_errorcode = sqlite3.SQLITE_BUSY

    def ocupado(settings, **_):
        raise erro

    with TestClient(montar(settings_tmp)) as cliente:
        monkeypatch.setattr(disponibilidade, "situacao_do_operacional", ocupado)
        resposta = cliente.get(ROTA)
    assert resposta.status_code == 503 and codigo(resposta) == "banco_ocupado"
    assert resposta.headers["retry-after"] == "5"


@pytest.mark.parametrize("falha", [sqlite3.DatabaseError("file is not a database"),
                                   RuntimeError("C:/segredo/app_meta.db quebrou")])
def test_falha_inesperada_bloqueia_sem_vazar_detalhes(settings_tmp, monkeypatch, falha):
    """Sem saber a situação, a porta fica FECHADA (falha segura)."""
    def quebrada(settings, **_):
        raise falha

    with TestClient(montar(settings_tmp)) as cliente:
        monkeypatch.setattr(disponibilidade, "situacao_do_operacional", quebrada)
        resposta = cliente.get(ROTA)
    assert resposta.status_code == 503 and codigo(resposta) == "servico_indisponivel"
    for proibido in ("segredo", "database", "Traceback", str(settings_tmp.data_dir)):
        assert proibido not in resposta.text


def test_situacao_desconhecida_bloqueia(settings_tmp, monkeypatch):
    with TestClient(montar(settings_tmp)) as cliente:
        monkeypatch.setattr(disponibilidade, "situacao_do_operacional",
                            lambda settings, **_: SituacaoOperacional("outra_coisa", None, None))
        resposta = cliente.get(ROTA)
    assert resposta.status_code == 503 and codigo(resposta) == "servico_indisponivel"


# --- aplicação padrão (api.main:app) ---------------------------------------------------------------

def test_aplicacao_padrao_usa_o_restaurador_real():
    """O `api.main:app` (produção) recupera de verdade; `create_app` continua sem padrão."""
    import api.main as principal

    restaurador = principal.app.state.restaurador
    assert isinstance(restaurador, RestauradorOperacional)
    assert restaurador._settings is principal.app.state.settings
    assert restaurador.prazo_s == 30.0
