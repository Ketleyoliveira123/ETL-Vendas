"""Testes do repositório de uploads (api/meta/repositorio.py) — P4.2, Etapa 4.

Tudo roda em bancos de `tmp_path`. As verificações leem o que ficou PERSISTIDO,
por uma conexão sqlite3 crua e independente, e não só o valor devolvido pela função.
"""
import hashlib
import sqlite3
import uuid
from datetime import datetime, timezone

import pytest

from api.meta import conexao
from api.meta.conexao import DadoCorrompido, agora_utc
from api.meta.esquema import inicializar_banco_meta
from api.meta.repositorio import (
    MOTIVOS_DESCARTE,
    TIPOS_ARQUIVO,
    ArquivoUpload,
    NaoEncontrado,
    TransicaoInvalida,
    Upload,
    buscar_upload,
    descartar_upload,
    listar_arquivos,
    marcar_pre_validada,
    registrar_upload,
)


# --- infraestrutura ------------------------------------------------------------------

@pytest.fixture
def meta(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    return settings_tmp


@pytest.fixture
def cru(meta):
    """Conexão independente para conferir o que está gravado no arquivo."""
    conn = sqlite3.connect(meta.banco_meta, autocommit=True)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


def sha(texto):
    return hashlib.sha256(texto.encode()).hexdigest()


def arquivos(**mudancas_por_tipo):
    lista = []
    for tipo in TIPOS_ARQUIVO:
        base = {"tipo": tipo, "nome_original": f"{tipo}.csv", "tamanho_bytes": 100, "sha256": sha(tipo)}
        base.update(mudancas_por_tipo.get(tipo, {}))
        lista.append(ArquivoUpload(**base))
    return lista


def linha_upload(cru, upload_id):
    return cru.execute("SELECT * FROM uploads WHERE id = ?", (upload_id,)).fetchone()


def contagem(cru, tabela):
    return cru.execute(f"SELECT count(*) FROM {tabela}").fetchone()[0]


def pre_validado(meta):
    upload = registrar_upload(meta, arquivos())
    return marcar_pre_validada(meta, upload.id, lidas=10, aprovadas=8, rejeitadas=2)


def com_execucao(meta, cru, upload_id):
    """Cria, por SQL direto, a trava e a execução que o T8 exige (execuções são da Etapa 6)."""
    eid, agora = str(uuid.uuid4()), agora_utc()
    cru.execute(
        "INSERT INTO trava VALUES (1, ?, 'execucao', ?, ?, 1, ?, ?, '2099-01-01T00:00:00.000Z')",
        (str(uuid.uuid4()), eid, str(uuid.uuid4()), agora, agora),
    )
    cru.execute(
        "INSERT INTO execucoes (id, upload_id, estado, etapa, iniciado_em, atualizado_em) "
        "VALUES (?, ?, 'processando', 'limpeza', ?, ?)",
        (eid, upload_id, agora, agora),
    )


UUID_AUSENTE = str(uuid.uuid4())
IDS_INVALIDOS = ["", "../etc/passwd", "nao-e-uuid", UUID_AUSENTE.upper(),
                 "6ba7b810-9dad-11d1-80b4-00c04fd430c8", None, 42]


# --- registrar_upload --------------------------------------------------------------------

def test_registrar_upload_persiste_upload_recebida(meta, cru):
    antes = datetime.now(timezone.utc)
    upload = registrar_upload(meta, arquivos())

    assert isinstance(upload, Upload)
    assert uuid.UUID(upload.id).version == 4 and str(uuid.UUID(upload.id)) == upload.id
    linha = linha_upload(cru, upload.id)
    assert linha["estado"] == "recebida"
    assert linha["criado_em"] == linha["atualizado_em"]
    assert len(linha["criado_em"]) == 24 and linha["criado_em"].endswith("Z")
    for coluna in ("pre_validado_em", "pre_lidas", "pre_aprovadas", "pre_rejeitadas", "descartado_em",
                   "motivo_descarte", "mensagem", "arquivos_removidos_em"):
        assert linha[coluna] is None
    assert upload.criado_em.tzinfo == timezone.utc
    assert abs((upload.criado_em - antes).total_seconds()) < 5


def test_registrar_upload_persiste_os_tres_arquivos(meta, cru):
    enviados = arquivos(vendas={"nome_original": "Vendas Março.csv", "tamanho_bytes": 12345})
    upload = registrar_upload(meta, enviados)

    gravados = cru.execute(
        "SELECT tipo, nome_original, tamanho_bytes, sha256 FROM arquivos_upload WHERE upload_id = ? ORDER BY tipo",
        (upload.id,),
    ).fetchall()
    assert [tuple(g) for g in gravados] == sorted(
        (a.tipo, a.nome_original, a.tamanho_bytes, a.sha256) for a in enviados
    )


def test_registrar_upload_aceita_os_arquivos_em_qualquer_ordem(meta, cru):
    upload = registrar_upload(meta, list(reversed(arquivos())))
    assert contagem(cru, "arquivos_upload") == 3
    assert linha_upload(cru, upload.id)["estado"] == "recebida"


def test_cada_registro_gera_um_upload_novo(meta, cru):
    ids = {registrar_upload(meta, arquivos()).id for _ in range(3)}
    assert len(ids) == 3
    assert contagem(cru, "uploads") == 3
    assert contagem(cru, "arquivos_upload") == 9


@pytest.mark.parametrize("lista", [
    pytest.param(arquivos()[:2], id="dois_arquivos"),
    pytest.param([], id="nenhum"),
    pytest.param(arquivos() + arquivos()[:1], id="quatro_arquivos"),
    pytest.param(arquivos()[:2] + arquivos()[:1], id="tipo_repetido"),
    pytest.param(arquivos()[:2] + [ArquivoUpload("pedidos", "p.csv", 1, sha("p"))], id="tipo_desconhecido"),
])
def test_conjunto_de_arquivos_errado_falha_antes_de_abrir_o_banco(meta, cru, monkeypatch, lista):
    """§9.3: 2 arquivos geram erro ANTES da transação — nem a conexão chega a ser aberta."""
    aberturas = []
    original = conexao.sqlite3.connect
    monkeypatch.setattr(conexao.sqlite3, "connect", lambda *a, **k: aberturas.append(a) or original(*a, **k))

    with pytest.raises(ValueError, match="exatamente um arquivo de cada tipo"):
        registrar_upload(meta, lista)

    assert aberturas == []
    assert contagem(cru, "uploads") == 0
    assert contagem(cru, "arquivos_upload") == 0


@pytest.mark.parametrize("tipo", TIPOS_ARQUIVO)
@pytest.mark.parametrize("hash_invalido", [
    pytest.param("A" * 64, id="maiusculo"),
    pytest.param("a" * 63, id="63_caracteres"),
    pytest.param("a" * 65, id="65_caracteres"),
    pytest.param("g" * 64, id="nao_hex"),
    pytest.param("", id="vazio"),
])
def test_hash_invalido_em_qualquer_arquivo_nao_grava_nada(meta, cru, tipo, hash_invalido):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        registrar_upload(meta, arquivos(**{tipo: {"sha256": hash_invalido}}))

    assert contagem(cru, "uploads") == 0
    assert contagem(cru, "arquivos_upload") == 0


@pytest.mark.parametrize("mudanca", [
    pytest.param({"tamanho_bytes": 0}, id="tamanho_zero"),
    pytest.param({"tamanho_bytes": -1}, id="tamanho_negativo"),
    pytest.param({"nome_original": ""}, id="nome_vazio"),
    pytest.param({"nome_original": "x" * 256}, id="nome_longo"),
    pytest.param({"tamanho_bytes": "cem"}, id="tamanho_texto_strict"),
])
def test_falha_no_terceiro_arquivo_desfaz_upload_e_anteriores(meta, cru, mudanca):
    """O upload e os dois primeiros arquivos já foram inseridos quando o terceiro falha."""
    with pytest.raises(sqlite3.Error):
        registrar_upload(meta, arquivos(produtos=mudanca))

    assert contagem(cru, "uploads") == 0
    assert contagem(cru, "arquivos_upload") == 0


def test_falha_de_um_registro_nao_afeta_registros_anteriores(meta, cru):
    bom = registrar_upload(meta, arquivos())
    with pytest.raises(sqlite3.IntegrityError):
        registrar_upload(meta, arquivos(clientes={"sha256": "x"}))

    assert [r["id"] for r in cru.execute("SELECT id FROM uploads")] == [bom.id]
    assert contagem(cru, "arquivos_upload") == 3


# --- registrar_upload com upload_id informado (P4.3.1) ---------------------------------------

def linhas_gravadas(cru):
    """Tudo o que está nas duas tabelas, para comparar antes e depois de uma falha."""
    return (
        [tuple(r) for r in cru.execute("SELECT * FROM uploads ORDER BY id")],
        [tuple(r) for r in cru.execute("SELECT * FROM arquivos_upload ORDER BY upload_id, tipo")],
    )


def test_upload_id_informado_vira_o_id_do_upload_e_dos_arquivos(meta, cru):
    escolhido = str(uuid.uuid4())
    upload = registrar_upload(meta, arquivos(), upload_id=escolhido)

    assert upload.id == escolhido
    assert upload.estado == "recebida"
    assert linha_upload(cru, escolhido)["estado"] == "recebida"
    donos = {r[0] for r in cru.execute("SELECT upload_id FROM arquivos_upload")}
    assert donos == {escolhido}
    assert contagem(cru, "arquivos_upload") == 3
    assert buscar_upload(meta, escolhido) == upload


def test_upload_id_none_explicito_gera_uuid_v4_como_antes(meta, cru):
    upload = registrar_upload(meta, arquivos(), upload_id=None)
    assert uuid.UUID(upload.id).version == 4 and str(uuid.UUID(upload.id)) == upload.id
    assert linha_upload(cru, upload.id)["estado"] == "recebida"


def test_upload_id_so_e_aceito_por_palavra_chave(meta, cru):
    with pytest.raises(TypeError):
        registrar_upload(meta, arquivos(), str(uuid.uuid4()))
    assert contagem(cru, "uploads") == 0


_UUID_BASE = str(uuid.uuid4())
IDS_RECUSADOS_PELO_CHECK = [
    pytest.param("", id="vazio"),
    pytest.param("../etc/passwd", id="caminho"),
    pytest.param("nao-e-uuid", id="texto"),
    pytest.param(_UUID_BASE.upper(), id="maiusculo"),
    pytest.param("6ba7b810-9dad-11d1-80b4-00c04fd430c8", id="uuid_v1"),
    pytest.param(_UUID_BASE.replace("-", ""), id="sem_hifens"),
    pytest.param(f" {_UUID_BASE}", id="espaco_inicial"),
    pytest.param(f"{_UUID_BASE}\n", id="quebra_final"),
    pytest.param(f"{{{_UUID_BASE}}}", id="com_chaves"),
    pytest.param(42, id="inteiro"),
]


@pytest.mark.parametrize("upload_id", IDS_RECUSADOS_PELO_CHECK)
def test_upload_id_fora_do_formato_e_recusado_pelo_banco_sem_gravar_nada(meta, cru, upload_id):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        registrar_upload(meta, arquivos(), upload_id=upload_id)

    assert contagem(cru, "uploads") == 0
    assert contagem(cru, "arquivos_upload") == 0


def test_upload_id_de_tipo_nao_suportado_pelo_sqlite_nao_grava_nada(meta, cru):
    """Um objeto uuid.UUID (e não str) nem chega a ser aceito pelo driver."""
    with pytest.raises(sqlite3.Error):
        registrar_upload(meta, arquivos(), upload_id=uuid.uuid4())

    assert contagem(cru, "uploads") == 0
    assert contagem(cru, "arquivos_upload") == 0


@pytest.mark.parametrize("origem", ["informado", "gerado"])
def test_upload_id_duplicado_e_recusado_e_o_original_fica_intacto(meta, cru, origem):
    if origem == "informado":
        original = registrar_upload(meta, arquivos(), upload_id=str(uuid.uuid4()))
    else:
        original = registrar_upload(meta, arquivos())
    antes = linhas_gravadas(cru)

    outros = arquivos(vendas={"nome_original": "outro.csv", "sha256": sha("outro")})
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        registrar_upload(meta, outros, upload_id=original.id)

    assert linhas_gravadas(cru) == antes
    assert listar_arquivos(meta, original.id) == tuple(sorted(arquivos(), key=lambda a: a.tipo))


def test_upload_id_duplicado_de_upload_ja_pre_validado_tambem_e_recusado(meta, cru):
    original = pre_validado(meta)
    antes = linhas_gravadas(cru)

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        registrar_upload(meta, arquivos(), upload_id=original.id)

    assert linhas_gravadas(cru) == antes
    assert buscar_upload(meta, original.id).estado == "pre_validada"


def test_conjunto_de_arquivos_errado_falha_antes_do_banco_mesmo_com_upload_id(meta, cru, monkeypatch):
    aberturas = []
    original = conexao.sqlite3.connect
    monkeypatch.setattr(conexao.sqlite3, "connect", lambda *a, **k: aberturas.append(a) or original(*a, **k))

    with pytest.raises(ValueError, match="exatamente um arquivo de cada tipo"):
        registrar_upload(meta, arquivos()[:2], upload_id=str(uuid.uuid4()))

    assert aberturas == []


def test_falha_num_arquivo_com_upload_id_desfaz_tudo_e_o_id_continua_livre(meta, cru):
    """O rollback libera o id: a mesma chamada, corrigida, consegue usá-lo em seguida."""
    escolhido = str(uuid.uuid4())
    with pytest.raises(sqlite3.IntegrityError):
        registrar_upload(meta, arquivos(produtos={"sha256": "x"}), upload_id=escolhido)

    assert contagem(cru, "uploads") == 0
    assert contagem(cru, "arquivos_upload") == 0

    assert registrar_upload(meta, arquivos(), upload_id=escolhido).id == escolhido
    assert contagem(cru, "arquivos_upload") == 3


def test_upload_id_informado_nao_e_lido_do_gerador_de_uuid(meta, monkeypatch):
    """Com id informado, uuid.uuid4 não é chamado; sem id, é chamado exatamente uma vez."""
    from api.meta import repositorio

    chamadas = []
    original = repositorio.uuid.uuid4
    monkeypatch.setattr(repositorio.uuid, "uuid4", lambda: chamadas.append(1) or original())

    registrar_upload(meta, arquivos(), upload_id=str(original()))
    assert chamadas == []
    registrar_upload(meta, arquivos())
    assert chamadas == [1]


# --- consultas -------------------------------------------------------------------------

def test_buscar_upload_devolve_o_que_esta_gravado(meta, cru):
    criado = registrar_upload(meta, arquivos())
    encontrado = buscar_upload(meta, criado.id)

    assert encontrado == criado
    linha = linha_upload(cru, criado.id)
    assert encontrado.criado_em == datetime.strptime(linha["criado_em"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(
        tzinfo=timezone.utc)


def test_listar_arquivos_devolve_os_tres_ordenados_por_tipo(meta):
    enviados = arquivos()
    upload = registrar_upload(meta, enviados)

    listados = listar_arquivos(meta, upload.id)

    assert listados == tuple(sorted(enviados, key=lambda a: a.tipo))


def test_listar_arquivos_nao_mistura_uploads(meta):
    a = registrar_upload(meta, arquivos(vendas={"sha256": sha("a")}))
    b = registrar_upload(meta, arquivos(vendas={"sha256": sha("b")}))

    assert {x.sha256 for x in listar_arquivos(meta, a.id)} == {sha("a"), sha("clientes"), sha("produtos")}
    assert {x.sha256 for x in listar_arquivos(meta, b.id)} == {sha("b"), sha("clientes"), sha("produtos")}


@pytest.mark.parametrize("upload_id", IDS_INVALIDOS, ids=repr)
def test_buscar_id_invalido_ou_inexistente_gera_nao_encontrado(meta, upload_id):
    registrar_upload(meta, arquivos())
    with pytest.raises(NaoEncontrado):
        buscar_upload(meta, upload_id)


@pytest.mark.parametrize("upload_id", IDS_INVALIDOS, ids=repr)
def test_listar_arquivos_de_id_invalido_ou_inexistente_gera_nao_encontrado(meta, upload_id):
    registrar_upload(meta, arquivos())
    with pytest.raises(NaoEncontrado):
        listar_arquivos(meta, upload_id)


def test_buscar_com_data_corrompida_gera_dado_corrompido(meta, cru):
    """Só contornando os CHECKs dá para gravar isso; a leitura continua sendo a barreira final."""
    upload = registrar_upload(meta, arquivos())
    cru.execute("PRAGMA ignore_check_constraints = ON")
    cru.execute("UPDATE uploads SET atualizado_em = '2026-02-30T10:00:00.000Z' WHERE id = ?", (upload.id,))

    with pytest.raises(DadoCorrompido):
        buscar_upload(meta, upload.id)


# --- marcar_pre_validada -------------------------------------------------------------------

def test_marcar_pre_validada_persiste_estado_e_contagens(meta, cru):
    upload = registrar_upload(meta, arquivos())
    resultado = marcar_pre_validada(meta, upload.id, lidas=10, aprovadas=7, rejeitadas=3)

    linha = linha_upload(cru, upload.id)
    assert linha["estado"] == "pre_validada"
    assert (linha["pre_lidas"], linha["pre_aprovadas"], linha["pre_rejeitadas"]) == (10, 7, 3)
    assert linha["pre_validado_em"] == linha["atualizado_em"]
    assert linha["atualizado_em"] >= linha["criado_em"]
    assert linha["criado_em"] == upload.criado_em.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    assert resultado == buscar_upload(meta, upload.id)


def test_pre_validada_com_zero_linhas_e_aceita(meta, cru):
    upload = registrar_upload(meta, arquivos())
    marcar_pre_validada(meta, upload.id, lidas=0, aprovadas=0, rejeitadas=0)
    assert linha_upload(cru, upload.id)["estado"] == "pre_validada"


@pytest.mark.parametrize("contagens", [
    pytest.param({"lidas": 10, "aprovadas": 7, "rejeitadas": 2}, id="soma_errada"),
    pytest.param({"lidas": -1, "aprovadas": -1, "rejeitadas": 0}, id="negativa"),
    pytest.param({"lidas": None, "aprovadas": 1, "rejeitadas": 0}, id="nula"),
])
def test_contagens_incoerentes_sao_rejeitadas_pelo_banco_e_nada_muda(meta, cru, contagens):
    upload = registrar_upload(meta, arquivos())
    antes = tuple(linha_upload(cru, upload.id))

    with pytest.raises(sqlite3.IntegrityError):
        marcar_pre_validada(meta, upload.id, **contagens)

    assert tuple(linha_upload(cru, upload.id)) == antes


def test_marcar_pre_validada_duas_vezes_gera_transicao_invalida(meta, cru):
    upload = pre_validado(meta)
    antes = tuple(linha_upload(cru, upload.id))

    with pytest.raises(TransicaoInvalida, match="pre_validada"):
        marcar_pre_validada(meta, upload.id, lidas=1, aprovadas=1, rejeitadas=0)

    assert tuple(linha_upload(cru, upload.id)) == antes


def test_marcar_pre_validada_de_descartada_gera_transicao_invalida(meta, cru):
    upload = registrar_upload(meta, arquivos())
    descartar_upload(meta, upload.id, "usuario")
    antes = tuple(linha_upload(cru, upload.id))

    with pytest.raises(TransicaoInvalida, match="descartada"):
        marcar_pre_validada(meta, upload.id, lidas=1, aprovadas=1, rejeitadas=0)

    assert tuple(linha_upload(cru, upload.id)) == antes


@pytest.mark.parametrize("upload_id", IDS_INVALIDOS, ids=repr)
def test_marcar_pre_validada_de_id_invalido_ou_inexistente(meta, cru, upload_id):
    registrar_upload(meta, arquivos())
    with pytest.raises(NaoEncontrado):
        marcar_pre_validada(meta, upload_id, lidas=1, aprovadas=1, rejeitadas=0)
    assert [r["estado"] for r in cru.execute("SELECT estado FROM uploads")] == ["recebida"]


def test_t3_continua_protegendo_upload_sem_os_tres_arquivos(meta, cru):
    """Upload criado por SQL direto sem arquivos: o repositório não contorna o T3."""
    uid, agora = str(uuid.uuid4()), agora_utc()
    cru.execute("INSERT INTO uploads (id, estado, criado_em, atualizado_em) VALUES (?, 'recebida', ?, ?)",
                (uid, agora, agora))

    with pytest.raises(sqlite3.IntegrityError, match="T3"):
        marcar_pre_validada(meta, uid, lidas=1, aprovadas=1, rejeitadas=0)

    assert linha_upload(cru, uid)["estado"] == "recebida"


# --- descartar_upload --------------------------------------------------------------------

@pytest.mark.parametrize("origem", ["recebida", "pre_validada"])
def test_descarte_pelo_usuario(meta, cru, origem):
    upload = registrar_upload(meta, arquivos()) if origem == "recebida" else pre_validado(meta)
    anterior = linha_upload(cru, upload.id)

    resultado = descartar_upload(meta, upload.id, "usuario")

    linha = linha_upload(cru, upload.id)
    assert linha["estado"] == "descartada"
    assert linha["motivo_descarte"] == "usuario"
    assert linha["descartado_em"] == linha["atualizado_em"]
    assert linha["mensagem"] is None
    # as contagens da pré-validação (se houver) ficam preservadas
    assert (linha["pre_lidas"], linha["pre_validado_em"]) == (anterior["pre_lidas"], anterior["pre_validado_em"])
    assert resultado == buscar_upload(meta, upload.id)


def test_descarte_pelo_usuario_guarda_mensagem_opcional(meta, cru):
    upload = registrar_upload(meta, arquivos())
    descartar_upload(meta, upload.id, "usuario", "enviei o arquivo errado")
    assert linha_upload(cru, upload.id)["mensagem"] == "enviei o arquivo errado"


def test_descarte_por_falha_na_pre_validacao(meta, cru):
    upload = registrar_upload(meta, arquivos())
    descartar_upload(meta, upload.id, "pre_validacao_falhou", "coluna 'valor' ausente em vendas.csv")

    linha = linha_upload(cru, upload.id)
    assert (linha["estado"], linha["motivo_descarte"]) == ("descartada", "pre_validacao_falhou")
    assert linha["mensagem"] == "coluna 'valor' ausente em vendas.csv"
    assert linha["pre_validado_em"] is None


def test_falha_na_pre_validacao_sem_mensagem_e_rejeitada_pelo_banco(meta, cru):
    upload = registrar_upload(meta, arquivos())
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        descartar_upload(meta, upload.id, "pre_validacao_falhou")
    assert linha_upload(cru, upload.id)["estado"] == "recebida"


def test_falha_na_pre_validacao_depois_de_pre_validada_e_transicao_invalida(meta, cru):
    upload = pre_validado(meta)
    with pytest.raises(TransicaoInvalida, match="pre_validada"):
        descartar_upload(meta, upload.id, "pre_validacao_falhou", "tarde demais")
    assert linha_upload(cru, upload.id)["estado"] == "pre_validada"


@pytest.mark.parametrize("motivo", MOTIVOS_DESCARTE)
def test_descartada_nao_pode_ser_descartada_de_novo(meta, cru, motivo):
    upload = registrar_upload(meta, arquivos())
    descartar_upload(meta, upload.id, "usuario", "primeiro")
    antes = tuple(linha_upload(cru, upload.id))

    with pytest.raises(TransicaoInvalida, match="descartada"):
        descartar_upload(meta, upload.id, motivo, "segundo")

    assert tuple(linha_upload(cru, upload.id)) == antes


@pytest.mark.parametrize("motivo", ["expirada", "qualquer", None])
def test_motivo_fora_desta_camada_e_recusado_sem_abrir_o_banco(meta, cru, monkeypatch, motivo):
    aberturas = []
    original = conexao.sqlite3.connect
    monkeypatch.setattr(conexao.sqlite3, "connect", lambda *a, **k: aberturas.append(a) or original(*a, **k))
    with pytest.raises(ValueError, match="motivo"):
        descartar_upload(meta, UUID_AUSENTE, motivo, "x")

    assert aberturas == []


def test_upload_com_execucao_nao_pode_ser_descartado(meta, cru):
    """T4 traduzido para exceção de domínio; nada muda."""
    upload = pre_validado(meta)
    com_execucao(meta, cru, upload.id)
    antes = tuple(linha_upload(cru, upload.id))

    with pytest.raises(TransicaoInvalida, match="execução") as info:
        descartar_upload(meta, upload.id, "usuario")

    assert isinstance(info.value.__cause__, sqlite3.IntegrityError)
    assert tuple(linha_upload(cru, upload.id)) == antes


@pytest.mark.parametrize("upload_id", IDS_INVALIDOS, ids=repr)
def test_descartar_id_invalido_ou_inexistente(meta, cru, upload_id):
    registrar_upload(meta, arquivos())
    with pytest.raises(NaoEncontrado):
        descartar_upload(meta, upload_id, "usuario")
    assert [r["estado"] for r in cru.execute("SELECT estado FROM uploads")] == ["recebida"]


# --- imutabilidade --------------------------------------------------------------------------

def test_arquivos_continuam_identicos_ao_longo_do_ciclo(meta, cru):
    upload = registrar_upload(meta, arquivos())
    inicial = listar_arquivos(meta, upload.id)

    marcar_pre_validada(meta, upload.id, lidas=3, aprovadas=3, rejeitadas=0)
    assert listar_arquivos(meta, upload.id) == inicial
    descartar_upload(meta, upload.id, "usuario")
    assert listar_arquivos(meta, upload.id) == inicial
    assert contagem(cru, "arquivos_upload") == 3


def test_upload_descartado_fica_registrado(meta, cru):
    """Descartar não apaga (T5): a linha continua e pode ser consultada."""
    upload = registrar_upload(meta, arquivos())
    descartar_upload(meta, upload.id, "usuario")

    assert buscar_upload(meta, upload.id).estado == "descartada"
    assert contagem(cru, "uploads") == 1


def test_id_e_criado_em_nunca_mudam(meta, cru):
    upload = registrar_upload(meta, arquivos())
    original = (linha_upload(cru, upload.id)["id"], linha_upload(cru, upload.id)["criado_em"])

    marcar_pre_validada(meta, upload.id, lidas=1, aprovadas=1, rejeitadas=0)
    descartar_upload(meta, upload.id, "usuario")

    final = linha_upload(cru, upload.id)
    assert (final["id"], final["criado_em"]) == original


def test_registro_nao_pode_ganhar_arquivos_depois_da_pre_validacao(meta, cru):
    """T6 continua valendo para arquivos inseridos por fora do repositório."""
    upload = pre_validado(meta)
    with pytest.raises(sqlite3.IntegrityError, match="T6"):
        cru.execute("INSERT INTO arquivos_upload VALUES (?, 'vendas', 'x.csv', 1, ?)", (upload.id, sha("x")))
    assert contagem(cru, "arquivos_upload") == 3


def test_dataclasses_sao_imutaveis(meta):
    upload = registrar_upload(meta, arquivos())
    with pytest.raises(AttributeError):
        upload.estado = "pre_validada"
    with pytest.raises(AttributeError):
        listar_arquivos(meta, upload.id)[0].sha256 = sha("outro")


# --- fechamento das conexões ------------------------------------------------------------------

@pytest.fixture
def conexoes_abertas(monkeypatch):
    """Registra toda conexão aberta por conectar() para conferir que foi fechada."""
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


def _cenarios_de_fechamento():
    def ok_registrar(m):
        registrar_upload(m, arquivos())

    def erro_registrar(m):
        registrar_upload(m, arquivos(produtos={"sha256": "x"}))

    def ok_registrar_com_id(m):
        registrar_upload(m, arquivos(), upload_id=str(uuid.uuid4()))

    def erro_registrar_id_invalido(m):
        registrar_upload(m, arquivos(), upload_id="nao-e-uuid")

    def erro_registrar_id_duplicado(m):
        upload = registrar_upload(m, arquivos())
        registrar_upload(m, arquivos(), upload_id=upload.id)

    def ok_buscar(m):
        buscar_upload(m, registrar_upload(m, arquivos()).id)

    def erro_buscar(m):
        buscar_upload(m, UUID_AUSENTE)

    def ok_listar(m):
        listar_arquivos(m, registrar_upload(m, arquivos()).id)

    def erro_listar(m):
        listar_arquivos(m, UUID_AUSENTE)

    def ok_pre_validar(m):
        marcar_pre_validada(m, registrar_upload(m, arquivos()).id, lidas=1, aprovadas=1, rejeitadas=0)

    def erro_pre_validar_check(m):
        marcar_pre_validada(m, registrar_upload(m, arquivos()).id, lidas=1, aprovadas=0, rejeitadas=0)

    def erro_pre_validar_inexistente(m):
        marcar_pre_validada(m, UUID_AUSENTE, lidas=1, aprovadas=1, rejeitadas=0)

    def ok_descartar(m):
        descartar_upload(m, registrar_upload(m, arquivos()).id, "usuario")

    def erro_descartar_transicao(m):
        upload = registrar_upload(m, arquivos())
        descartar_upload(m, upload.id, "usuario")
        descartar_upload(m, upload.id, "usuario")

    return {f.__name__: f for f in (ok_registrar, erro_registrar, ok_registrar_com_id,
                                    erro_registrar_id_invalido, erro_registrar_id_duplicado,
                                    ok_buscar, erro_buscar, ok_listar, erro_listar,
                                    ok_pre_validar, erro_pre_validar_check, erro_pre_validar_inexistente,
                                    ok_descartar, erro_descartar_transicao)}


CENARIOS_FECHAMENTO = _cenarios_de_fechamento()


@pytest.mark.parametrize("cenario", CENARIOS_FECHAMENTO, ids=list(CENARIOS_FECHAMENTO))
def test_toda_conexao_aberta_e_fechada(meta, conexoes_abertas, cenario):
    try:
        CENARIOS_FECHAMENTO[cenario](meta)
    except (sqlite3.Error, NaoEncontrado, TransicaoInvalida):
        assert cenario.startswith("erro_")
    else:
        assert cenario.startswith("ok_")

    assert conexoes_abertas, "o cenário deveria ter aberto ao menos uma conexão"
    assert all(fechada(c) for c in conexoes_abertas)


def test_falha_nao_deixa_lock_de_escrita_preso(meta, cru):
    """Depois de um rollback, outra conexão consegue escrever imediatamente."""
    with pytest.raises(sqlite3.IntegrityError):
        registrar_upload(meta, arquivos(vendas={"sha256": "x"}))

    cru.execute("BEGIN IMMEDIATE")
    cru.execute("ROLLBACK")
    assert registrar_upload(meta, arquivos(), timeout=0.1).estado == "recebida"


def test_usa_somente_o_banco_de_metadados_do_settings(meta, tmp_path):
    registrar_upload(meta, arquivos())
    arquivos_criados = {p.name for p in tmp_path.iterdir()}
    assert "app_meta.db" in arquivos_criados
    assert arquivos_criados <= {"app_meta.db", "app_meta.db-wal", "app_meta.db-shm"}
    assert not (tmp_path / "salesflow.db").exists()


# === P4.4.2: transições na transação de quem chama =========================================
# As variantes `_na_transacao` não abrem nem confirmam transação: o commit é de quem chama
# (ex.: `trava.liberar(ao_liberar=...)`, que confirma a transição e a liberação juntas).

import threading
from contextlib import contextmanager

from api.meta import repositorio
from api.meta.conexao import conectar, transacao
from api.meta.repositorio import descartar_upload_na_transacao, marcar_pre_validada_na_transacao
from api.meta.trava import ConfigTrava, TravaPerdida, adquirir

CONFIG_TRAVA = ConfigTrava(prazo_s=30, renovacao_s=10, timeout_aquisicao_s=0.3)
PASSADO = ("2000-01-01T00:00:00.000Z", "2000-01-01T00:00:01.000Z", "2000-01-01T00:01:00.000Z")


@contextmanager
def transacao_aberta(meta):
    with conectar(meta.banco_meta) as conn, transacao(conn):
        yield conn


@pytest.fixture
def travas(meta):
    """`adquirir` que encerra a renovação das travas criadas ao fim do teste."""
    criadas = []

    def _adquirir(referencia, operacao="pre_validacao"):
        trava = adquirir(meta, operacao, referencia, instancia=str(uuid.uuid4()), config=CONFIG_TRAVA)
        criadas.append(trava)
        return trava

    yield _adquirir
    for trava in criadas:
        trava._encerrar_renovacao()


def marcar_conn(conn, upload_id, lidas=10, aprovadas=8, rejeitadas=2):
    marcar_pre_validada_na_transacao(conn, upload_id, lidas=lidas, aprovadas=aprovadas, rejeitadas=rejeitadas)


def estado(cru, upload_id):
    return linha_upload(cru, upload_id)["estado"]


# --- atomicidade e commit de quem chama ---------------------------------------------------

def test_marcar_na_transacao_so_fica_visivel_depois_do_commit(meta, cru):
    upload = registrar_upload(meta, arquivos())

    with transacao_aberta(meta) as conn:
        assert marcar_conn(conn, upload.id) is None
        assert conn.in_transaction
        assert estado(cru, upload.id) == "recebida"  # outra conexão ainda não vê

    linha = linha_upload(cru, upload.id)
    assert linha["estado"] == "pre_validada"
    assert (linha["pre_lidas"], linha["pre_aprovadas"], linha["pre_rejeitadas"]) == (10, 8, 2)
    assert linha["pre_validado_em"] == linha["atualizado_em"]


def test_descartar_na_transacao_so_fica_visivel_depois_do_commit(meta, cru):
    upload = registrar_upload(meta, arquivos())

    with transacao_aberta(meta) as conn:
        assert descartar_upload_na_transacao(conn, upload.id, "pre_validacao_falhou", "coluna ausente") is None
        assert estado(cru, upload.id) == "recebida"

    linha = linha_upload(cru, upload.id)
    assert (linha["estado"], linha["motivo_descarte"], linha["mensagem"]) == (
        "descartada", "pre_validacao_falhou", "coluna ausente")
    assert linha["pre_validado_em"] is None


@pytest.mark.parametrize("transicao", ["marcar", "descartar"])
def test_rollback_de_quem_chama_desfaz_a_transicao(meta, cru, transicao):
    upload = registrar_upload(meta, arquivos())
    antes = dict(linha_upload(cru, upload.id))

    with pytest.raises(RuntimeError, match="falha depois da transição"):
        with transacao_aberta(meta) as conn:
            if transicao == "marcar":
                marcar_conn(conn, upload.id)
            else:
                descartar_upload_na_transacao(conn, upload.id, "usuario")
            raise RuntimeError("falha depois da transição")

    assert dict(linha_upload(cru, upload.id)) == antes


def test_transicao_e_outra_escrita_da_mesma_transacao_sao_atomicas(meta, cru):
    upload = registrar_upload(meta, arquivos())

    with pytest.raises(sqlite3.IntegrityError):
        with transacao_aberta(meta) as conn:
            marcar_conn(conn, upload.id)
            # segunda escrita inválida (operação fora do CHECK da trava)
            conn.execute("INSERT INTO trava VALUES (1, ?, 'outra', ?, ?, 1, ?, ?, ?)",
                         (str(uuid.uuid4()), upload.id, str(uuid.uuid4()), agora_utc(), agora_utc(), agora_utc()))

    assert estado(cru, upload.id) == "recebida"
    assert contagem(cru, "trava") == 0


@pytest.mark.parametrize("transicao", ["marcar", "descartar"])
def test_sem_transacao_aberta_e_recusado_e_nada_muda(meta, cru, transicao):
    upload = registrar_upload(meta, arquivos())
    antes = dict(linha_upload(cru, upload.id))

    with conectar(meta.banco_meta) as conn:
        assert not conn.in_transaction
        with pytest.raises(RuntimeError, match="transação aberta"):
            if transicao == "marcar":
                marcar_conn(conn, upload.id)
            else:
                descartar_upload_na_transacao(conn, upload.id, "usuario")
        assert conn.total_changes == 0

    assert dict(linha_upload(cru, upload.id)) == antes


# --- CAS e erros: nada da chamada fica aplicado, e a transação continua utilizável ---------

def _upload_no_estado(meta, origem):
    upload = registrar_upload(meta, arquivos())
    if origem == "pre_validada":
        marcar_pre_validada(meta, upload.id, lidas=1, aprovadas=1, rejeitadas=0)
    elif origem == "descartada":
        descartar_upload(meta, upload.id, "usuario")
    return upload.id


@pytest.mark.parametrize("chamada, origem, erro", [
    ("marcar", "pre_validada", TransicaoInvalida),
    ("marcar", "descartada", TransicaoInvalida),
    ("falhou", "pre_validada", TransicaoInvalida),
    ("falhou", "descartada", TransicaoInvalida),
    ("usuario", "descartada", TransicaoInvalida),
    ("marcar", "inexistente", NaoEncontrado),
    ("falhou", "inexistente", NaoEncontrado),
    ("marcar", "id_invalido", NaoEncontrado),
    ("usuario", "id_invalido", NaoEncontrado),
    ("marcar", "contagens_incoerentes", sqlite3.IntegrityError),
    ("falhou_sem_mensagem", "recebida", sqlite3.IntegrityError),
])
def test_erro_na_transicao_nao_aplica_nada_e_a_transacao_segue_utilizavel(meta, cru, chamada, origem, erro):
    if origem == "inexistente":
        upload_id = UUID_AUSENTE
    elif origem == "id_invalido":
        upload_id = "../nao-e-uuid"
    elif origem == "contagens_incoerentes":
        upload_id = _upload_no_estado(meta, "recebida")
    else:
        upload_id = _upload_no_estado(meta, origem)
    outro = registrar_upload(meta, arquivos()).id
    antes = dict(linha_upload(cru, upload_id)) if linha_upload(cru, upload_id) else None

    with transacao_aberta(meta) as conn:
        with pytest.raises(erro):
            if chamada == "marcar":
                aprovadas = 9 if origem == "contagens_incoerentes" else 8
                marcar_conn(conn, upload_id, aprovadas=aprovadas)
            elif chamada == "falhou":
                descartar_upload_na_transacao(conn, upload_id, "pre_validacao_falhou", "m")
            elif chamada == "falhou_sem_mensagem":
                descartar_upload_na_transacao(conn, upload_id, "pre_validacao_falhou")
            else:
                descartar_upload_na_transacao(conn, upload_id, "usuario")
        assert conn.in_transaction
        marcar_conn(conn, outro)  # a mesma transação ainda grava e confirma

    depois = linha_upload(cru, upload_id)
    assert (dict(depois) if depois else None) == antes
    assert estado(cru, outro) == "pre_validada"


@pytest.mark.parametrize("motivo", ["expirada", "qualquer", None])
def test_motivo_fora_desta_camada_e_recusado_sem_executar_sql(motivo):
    # conn=None: qualquer SQL viraria AttributeError, não ValueError
    with pytest.raises(ValueError, match="motivo de descarte"):
        descartar_upload_na_transacao(None, UUID_AUSENTE, motivo)


def test_upload_com_execucao_nao_pode_ser_descartado_na_transacao(meta, cru):
    upload = pre_validado(meta)
    com_execucao(meta, cru, upload.id)

    with transacao_aberta(meta) as conn:
        with pytest.raises(TransicaoInvalida, match="já tem execução"):
            descartar_upload_na_transacao(conn, upload.id, "usuario")

    assert estado(cru, upload.id) == "pre_validada"


# --- delegação: as funções antigas usam as variantes e mantêm o contrato -------------------

@pytest.mark.parametrize("funcao, variante", [
    ("marcar_pre_validada", "marcar_pre_validada_na_transacao"),
    ("descartar_upload", "descartar_upload_na_transacao"),
])
def test_funcao_antiga_delega_a_variante_dentro_da_propria_transacao(meta, monkeypatch, funcao, variante):
    upload = registrar_upload(meta, arquivos())
    original = getattr(repositorio, variante)
    chamadas = []

    def espiar(conn, *args, **kwargs):
        chamadas.append((conn.in_transaction, args, kwargs))
        return original(conn, *args, **kwargs)

    monkeypatch.setattr(repositorio, variante, espiar)
    if funcao == "marcar_pre_validada":
        resultado = marcar_pre_validada(meta, upload.id, lidas=3, aprovadas=2, rejeitadas=1)
        assert chamadas == [(True, (upload.id,), {"lidas": 3, "aprovadas": 2, "rejeitadas": 1})]
        assert resultado.estado == "pre_validada"
    else:
        resultado = descartar_upload(meta, upload.id, "pre_validacao_falhou", "m")
        assert chamadas == [(True, (upload.id, "pre_validacao_falhou", "m"), {})]
        assert resultado.estado == "descartada"


@pytest.mark.parametrize("funcao", ["marcar", "descartar"])
def test_funcao_antiga_le_o_upload_depois_do_commit(meta, cru, monkeypatch, funcao):
    # contrato preservado: uma falha na leitura final não desfaz a transição já confirmada
    upload = registrar_upload(meta, arquivos())
    ler = repositorio._ler_upload

    def ler_falhando(conn, upload_id):
        if not conn.in_transaction:
            raise DadoCorrompido("data fora do contrato")
        return ler(conn, upload_id)

    monkeypatch.setattr(repositorio, "_ler_upload", ler_falhando)

    with pytest.raises(DadoCorrompido):
        if funcao == "marcar":
            marcar_pre_validada(meta, upload.id, lidas=1, aprovadas=1, rejeitadas=0)
        else:
            descartar_upload(meta, upload.id, "usuario")

    assert estado(cru, upload.id) == ("pre_validada" if funcao == "marcar" else "descartada")


def test_funcao_antiga_continua_recusando_motivo_sem_abrir_o_banco(meta, monkeypatch):
    def proibido(*_, **__):
        raise AssertionError("abriu o banco")

    monkeypatch.setattr(repositorio, "conectar", proibido)
    with pytest.raises(ValueError):
        descartar_upload(meta, UUID_AUSENTE, "expirada")


# --- com a trava: transição e liberação no MESMO commit (D3) ------------------------------

def test_liberar_com_marcar_aplica_transicao_e_apaga_a_trava_juntas(meta, cru, travas):
    upload = registrar_upload(meta, arquivos())
    trava = travas(upload.id)

    assert trava.liberar(ao_liberar=lambda conn: marcar_conn(conn, upload.id)) is True

    assert estado(cru, upload.id) == "pre_validada"
    assert contagem(cru, "trava") == 0


def test_liberar_com_descartar_aplica_transicao_e_apaga_a_trava_juntas(meta, cru, travas):
    upload = registrar_upload(meta, arquivos())
    trava = travas(upload.id)

    trava.liberar(ao_liberar=lambda conn: descartar_upload_na_transacao(
        conn, upload.id, "pre_validacao_falhou", "vendas.csv está vazio"))

    linha = linha_upload(cru, upload.id)
    assert (linha["estado"], linha["mensagem"]) == ("descartada", "vendas.csv está vazio")
    assert contagem(cru, "trava") == 0


def test_falha_depois_da_transicao_mantem_upload_e_trava(meta, cru, travas):
    upload = registrar_upload(meta, arquivos())
    trava = travas(upload.id)

    def marcar_e_falhar(conn):
        marcar_conn(conn, upload.id)
        raise OSError("falha simulada antes do commit")

    with pytest.raises(OSError):
        trava.liberar(ao_liberar=marcar_e_falhar)

    assert estado(cru, upload.id) == "recebida"
    assert cru.execute("SELECT token FROM trava").fetchone()["token"] == trava.token
    # nada mudou: dá para tentar de novo
    assert trava.liberar(ao_liberar=lambda conn: marcar_conn(conn, upload.id)) is True
    assert estado(cru, upload.id) == "pre_validada"


def test_transicao_invalida_dentro_da_liberacao_mantem_a_trava(meta, cru, travas):
    upload = pre_validado(meta)
    trava = travas(upload.id)

    with pytest.raises(TransicaoInvalida):
        trava.liberar(ao_liberar=lambda conn: marcar_conn(conn, upload.id))

    assert contagem(cru, "trava") == 1
    assert trava.liberar() is True


@pytest.mark.parametrize("perda", ["tomada", "expirada"])
def test_sem_posse_da_trava_a_transicao_nao_acontece(meta, cru, travas, perda):
    upload = registrar_upload(meta, arquivos())
    trava = travas(upload.id)
    trava._encerrar_renovacao()
    if perda == "tomada":
        cru.execute("UPDATE trava SET token = ? WHERE id = 1", (str(uuid.uuid4()),))
    else:
        cru.execute("UPDATE trava SET adquirida_em = ?, renovada_em = ?, expira_em = ?",
                    PASSADO)
    chamadas = []

    with pytest.raises(TravaPerdida):
        trava.liberar(ao_liberar=lambda conn: (chamadas.append(1), marcar_conn(conn, upload.id)))

    assert chamadas == [] and estado(cru, upload.id) == "recebida"


def test_dono_antigo_nao_marca_depois_que_outro_assumiu_a_trava(meta, cru, travas):
    upload = registrar_upload(meta, arquivos())
    antiga = travas(upload.id)
    antiga._encerrar_renovacao()
    cru.execute("UPDATE trava SET adquirida_em = ?, renovada_em = ?, expira_em = ?", PASSADO)
    nova = travas(upload.id)  # a trava expirada é substituída

    with pytest.raises(TravaPerdida):
        antiga.liberar(ao_liberar=lambda conn: marcar_conn(conn, upload.id, lidas=1, aprovadas=1, rejeitadas=0))
    nova.liberar(ao_liberar=lambda conn: marcar_conn(conn, upload.id))

    linha = linha_upload(cru, upload.id)
    assert (linha["estado"], linha["pre_lidas"]) == ("pre_validada", 10)
    assert contagem(cru, "trava") == 0


# --- concorrência --------------------------------------------------------------------------

def _em_paralelo(funcoes):
    """Roda as funções em threads, soltas juntas por uma barreira. Devolve resultado ou exceção."""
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
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads)
    return saidas


def test_marcar_simultaneo_do_mesmo_upload_tem_um_unico_vencedor(meta, cru):
    upload = registrar_upload(meta, arquivos())
    funcoes = [lambda i=i: marcar_pre_validada(meta, upload.id, lidas=i, aprovadas=i, rejeitadas=0)
               for i in range(1, 7)]

    saidas = _em_paralelo(funcoes)

    vencedores = [s for s in saidas if isinstance(s, Upload)]
    assert len(vencedores) == 1
    assert all(isinstance(s, TransicaoInvalida) for s in saidas if s not in vencedores)
    assert linha_upload(cru, upload.id)["pre_lidas"] == vencedores[0].pre_lidas


def test_marcar_e_descartar_simultaneos_tem_um_unico_vencedor(meta, cru):
    for _ in range(15):
        upload = registrar_upload(meta, arquivos())
        saidas = _em_paralelo([
            lambda: marcar_pre_validada(meta, upload.id, lidas=1, aprovadas=1, rejeitadas=0),
            lambda: descartar_upload(meta, upload.id, "pre_validacao_falhou", "m"),
        ])

        vencedores = [s for s in saidas if isinstance(s, Upload)]
        assert len(vencedores) == 1, saidas
        assert all(isinstance(s, TransicaoInvalida) for s in saidas if s not in vencedores)
        assert estado(cru, upload.id) == vencedores[0].estado


def test_transicao_pendente_bloqueia_outra_escrita_ate_o_fim_da_transacao(meta, cru):
    upload = registrar_upload(meta, arquivos())

    with pytest.raises(RuntimeError):
        with transacao_aberta(meta) as conn:
            marcar_conn(conn, upload.id)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                descartar_upload(meta, upload.id, "usuario", timeout=0.2)
            raise RuntimeError("desiste: ROLLBACK")

    # depois do ROLLBACK, o lock foi solto e o upload voltou a estar livre
    assert descartar_upload(meta, upload.id, "usuario", timeout=0.2).estado == "descartada"
