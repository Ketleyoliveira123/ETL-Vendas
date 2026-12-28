"""Testes do serviço de gravação de uploads (api/upload.py) — P4.3.2.

Tudo roda em `tmp_path` (settings_tmp): banco de metadados e `runs/` temporários.
Toda falha injetada termina conferindo o INVARIANTE: cada linha em `uploads` tem
`runs/<id>/raw/` com os três arquivos completos, e tamanhos e hashes conferem.
"""
import errno
import hashlib
import io
import logging
import sqlite3
import uuid

import pytest

from api import upload as servico
from api.meta.conexao import ConfiguracaoBancoInvalida
from api.meta.esquema import inicializar_banco_meta
from api.meta.repositorio import TIPOS_ARQUIVO, ArquivoUpload, buscar_upload, registrar_upload
from api.upload import (
    ArquivoGrandeDemais,
    ArquivoRecebido,
    ArquivoVazio,
    ConjuntoInvalido,
    EspacoInsuficiente,
    ExtensaoInvalida,
    FalhaNoArmazenamento,
    NomeInvalido,
    RegistroIndeterminado,
    UploadGravado,
    gravar_upload,
    sanitizar_nome,
)
from src.clean_data import limpar_dados

# CSVs no formato que o ETL espera (mesmo padrão de tests/test_etl.py)
CONTEUDOS = {
    "vendas": (
        "id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda\n"
        "1,1,101,2,250.0,2026-11-01\n"
        "2,1,101,tres,250.0,2026-11-02\n"
        "3,1,101,0,250.0,2026-11-03\n"
    ).encode("utf-8"),
    "clientes": "id_cliente,nome,cidade,estado\n1,  Ana   Souza ,rio de janeiro, rj\n".encode("utf-8"),
    "produtos": "id_produto,nome_produto,categoria,preco_referencia\n101,Teclado,Perifericos,250.0\n".encode("utf-8"),
}


# --- infraestrutura ------------------------------------------------------------------

@pytest.fixture
def meta(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    return settings_tmp


@pytest.fixture
def cru(meta):
    conn = sqlite3.connect(meta.banco_meta, autocommit=True)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


@pytest.fixture
def sem_espera(monkeypatch):
    monkeypatch.setattr(servico, "ESPERA_DISCO", 0)


def recebidos(conteudos=None, nomes=None):
    conteudos = {**CONTEUDOS, **(conteudos or {})}
    nomes = {**{t: f"{t}.csv" for t in TIPOS_ARQUIVO}, **(nomes or {})}
    return [ArquivoRecebido(t, nomes[t], io.BytesIO(conteudos[t])) for t in TIPOS_ARQUIVO]


def sha(dados):
    return hashlib.sha256(dados).hexdigest()


def conteudo_de_runs(meta):
    """Todo caminho (pastas e arquivos) dentro de runs/, relativo, ordenado."""
    runs = meta.runs_dir
    if not runs.exists():
        return []
    return sorted(p.relative_to(runs).as_posix() for p in runs.rglob("*"))


def contagem(cru, tabela):
    return cru.execute(f"SELECT count(*) FROM {tabela}").fetchone()[0]


def conferir_invariante(meta, cru):
    """Linha no banco ⇒ pasta completa, com tamanhos e hashes iguais aos registrados."""
    for (upload_id,) in cru.execute("SELECT id FROM uploads").fetchall():
        raw = meta.runs_dir / upload_id / "raw"
        assert sorted(p.name for p in raw.iterdir()) == ["clientes.csv", "produtos.csv", "vendas.csv"]
        for linha in cru.execute(
            "SELECT tipo, tamanho_bytes, sha256 FROM arquivos_upload WHERE upload_id = ?", (upload_id,)
        ):
            dados = (raw / f"{linha['tipo']}.csv").read_bytes()
            assert len(dados) == linha["tamanho_bytes"]
            assert sha(dados) == linha["sha256"]


def nada_gravado(meta, cru):
    assert conteudo_de_runs(meta) == []
    assert contagem(cru, "uploads") == 0
    assert contagem(cru, "arquivos_upload") == 0


class LeitorQueFalha:
    """Entrega `blocos_ok` blocos e depois lança `erro`."""

    def __init__(self, dados, erro, blocos_ok=1):
        self._origem = io.BytesIO(dados)
        self._erro = erro
        self._restantes = blocos_ok

    def read(self, n):
        if self._restantes == 0:
            raise self._erro
        self._restantes -= 1
        return self._origem.read(n)


class LeitorQueConta:
    """Registra o tamanho de cada leitura pedida e o total entregue."""

    def __init__(self, dados):
        self._origem = io.BytesIO(dados)
        self.pedidos = []
        self.entregue = 0

    def read(self, n):
        self.pedidos.append(n)
        bloco = self._origem.read(n)
        self.entregue += len(bloco)
        return bloco


def forcar_uuid(monkeypatch, valor):
    monkeypatch.setattr(servico.uuid, "uuid4", lambda: uuid.UUID(valor))


# --- caminho feliz -----------------------------------------------------------------------

def test_grava_os_tres_arquivos_com_nomes_canonicos_e_confirma(meta, cru):
    resultado = gravar_upload(meta, recebidos(nomes={"vendas": "Vendas Dezembro.CSV"}))

    assert isinstance(resultado, UploadGravado)
    upload_id = resultado.upload.id
    assert uuid.UUID(upload_id).version == 4 and str(uuid.UUID(upload_id)) == upload_id
    assert resultado.upload.estado == "recebida"
    assert resultado.pasta == meta.runs_dir / upload_id
    assert conteudo_de_runs(meta) == [
        upload_id, f"{upload_id}/raw", f"{upload_id}/raw/clientes.csv",
        f"{upload_id}/raw/produtos.csv", f"{upload_id}/raw/vendas.csv",
    ]
    for tipo in TIPOS_ARQUIVO:
        assert (resultado.pasta / "raw" / f"{tipo}.csv").read_bytes() == CONTEUDOS[tipo]
    conferir_invariante(meta, cru)


def test_hashes_tamanhos_e_nomes_iguais_no_retorno_e_no_banco(meta, cru):
    resultado = gravar_upload(meta, recebidos(nomes={"clientes": "C:\\dados\\Clientes Março.csv"}))

    esperados = tuple(sorted(
        (ArquivoUpload(t, "Clientes Março.csv" if t == "clientes" else f"{t}.csv",
                       len(CONTEUDOS[t]), sha(CONTEUDOS[t])) for t in TIPOS_ARQUIVO),
        key=lambda a: a.tipo,
    ))
    assert resultado.arquivos == esperados
    gravados = cru.execute(
        "SELECT tipo, nome_original, tamanho_bytes, sha256 FROM arquivos_upload "
        "WHERE upload_id = ? ORDER BY tipo", (resultado.upload.id,),
    ).fetchall()
    assert [ArquivoUpload(**dict(g)) for g in gravados] == list(esperados)
    assert buscar_upload(meta, resultado.upload.id) == resultado.upload


def test_copia_em_blocos_de_1_mib_com_hash_correto_para_arquivo_grande(meta, cru):
    grande = (b"id_venda,valor\n" + b"1,2.5\n" * 450_000)   # ~2,7 MiB
    leitor = LeitorQueConta(grande)
    arquivos = recebidos()
    arquivos[0] = ArquivoRecebido("vendas", "vendas.csv", leitor)

    resultado = gravar_upload(meta, arquivos)

    assert servico.TAMANHO_BLOCO == 1024 * 1024
    assert set(leitor.pedidos) == {1024 * 1024}
    assert len(leitor.pedidos) == 4          # 3 blocos com dados + a leitura vazia final
    vendas = next(a for a in resultado.arquivos if a.tipo == "vendas")
    assert (vendas.tamanho_bytes, vendas.sha256) == (len(grande), sha(grande))
    conferir_invariante(meta, cru)


def test_arquivos_podem_vir_em_qualquer_ordem(meta, cru):
    resultado = gravar_upload(meta, list(reversed(recebidos())))
    assert [a.tipo for a in resultado.arquivos] == sorted(TIPOS_ARQUIVO)
    conferir_invariante(meta, cru)


def test_cada_upload_tem_pasta_e_id_proprios(meta, cru):
    ids = {gravar_upload(meta, recebidos()).upload.id for _ in range(3)}
    assert len(ids) == 3
    assert {p.name for p in meta.runs_dir.iterdir()} == ids
    conferir_invariante(meta, cru)


def test_fsync_em_cada_arquivo(meta, monkeypatch):
    chamadas = []
    original = servico.os.fsync
    monkeypatch.setattr(servico.os, "fsync", lambda fd: chamadas.append(fd) or original(fd))
    gravar_upload(meta, recebidos())
    assert len(chamadas) == 3


def test_nada_e_gravado_fora_de_runs_nem_do_diretorio_de_dados(meta, tmp_path):
    gravar_upload(meta, recebidos(nomes={"vendas": "../../fora.csv", "produtos": "/tmp/p.csv"}))
    assert {p.name for p in tmp_path.iterdir()} <= {"runs", "app_meta.db", "app_meta.db-wal", "app_meta.db-shm"}
    assert not (tmp_path.parent / "fora.csv").exists()


def test_limites_padrao_aprovados(meta):
    assert servico.LIMITE_ARQUIVO == 50 * 1024 * 1024


# --- sanitização dos nomes ---------------------------------------------------------------

@pytest.mark.parametrize("enviado, guardado", [
    pytest.param("vendas.csv", "vendas.csv", id="simples"),
    pytest.param("VENDAS.CSV", "VENDAS.CSV", id="caixa_alta_preservada"),
    pytest.param("C:\\Users\\ana\\vendas.csv", "vendas.csv", id="caminho_windows"),
    pytest.param("../../etc/vendas.csv", "vendas.csv", id="travessia_posix"),
    pytest.param("..\\..\\vendas.csv", "vendas.csv", id="travessia_windows"),
    pytest.param("pasta/sub\\v.csv", "v.csv", id="separadores_misturados"),
    pytest.param("  vendas.csv  ", "vendas.csv", id="espacos_nas_pontas"),
    pytest.param("ven\x00das\x1f\x7f.csv", "vendas.csv", id="controle"),
    pytest.param("ven\u200bdas\u202e.csv", "vendas.csv", id="formato_invisivel"),
    pytest.param("Marc\u0327o.csv", "Março.csv", id="normalizacao_nfc"),
    pytest.param("Vendas Março 2026.csv", "Vendas Março 2026.csv", id="acentos_e_espacos"),
    pytest.param("a" * 251 + ".csv", "a" * 251 + ".csv", id="255_caracteres"),
])
def test_sanitizar_nome_aceita(enviado, guardado):
    assert sanitizar_nome(enviado) == guardado


@pytest.mark.parametrize("enviado, erro", [
    pytest.param("", NomeInvalido, id="vazio"),
    pytest.param("   ", NomeInvalido, id="so_espacos"),
    pytest.param("..", NomeInvalido, id="ponto_ponto"),
    pytest.param("vendas.csv/", NomeInvalido, id="termina_em_separador"),
    pytest.param("\x00\x01", NomeInvalido, id="so_controle"),
    pytest.param("a" * 252 + ".csv", NomeInvalido, id="256_caracteres"),
    pytest.param(None, NomeInvalido, id="none"),
    pytest.param(42, NomeInvalido, id="inteiro"),
    pytest.param("vendas.txt", ExtensaoInvalida, id="txt"),
    pytest.param("vendas", ExtensaoInvalida, id="sem_extensao"),
    pytest.param("vendas.csv.exe", ExtensaoInvalida, id="extensao_dupla"),
    pytest.param(".csv", ExtensaoInvalida, id="so_extensao"),
    pytest.param("  .csv", ExtensaoInvalida, id="espaco_e_extensao"),
])
def test_sanitizar_nome_recusa(enviado, erro):
    with pytest.raises(erro):
        sanitizar_nome(enviado)


@pytest.mark.parametrize("tipo", TIPOS_ARQUIVO)
def test_nome_invalido_recusa_antes_de_tocar_no_disco(meta, cru, tipo):
    with pytest.raises(ExtensaoInvalida) as info:
        gravar_upload(meta, recebidos(nomes={tipo: f"{tipo}.xlsx"}))
    assert info.value.tipo == tipo
    assert not meta.runs_dir.exists()
    nada_gravado(meta, cru)


# --- conjunto, vazio e limite --------------------------------------------------------------

@pytest.mark.parametrize("montar", [
    pytest.param(lambda r: r[:2], id="dois_arquivos"),
    pytest.param(lambda r: [], id="nenhum"),
    pytest.param(lambda r: r + r[:1], id="quatro_arquivos"),
    pytest.param(lambda r: r[:2] + r[:1], id="tipo_repetido"),
    pytest.param(lambda r: r[:2] + [ArquivoRecebido("pedidos", "p.csv", io.BytesIO(b"x"))], id="tipo_desconhecido"),
])
def test_conjunto_invalido_recusa_antes_de_tocar_no_disco(meta, cru, montar):
    with pytest.raises(ConjuntoInvalido):
        gravar_upload(meta, montar(recebidos()))
    assert not meta.runs_dir.exists()
    nada_gravado(meta, cru)


@pytest.mark.parametrize("tipo", TIPOS_ARQUIVO)
def test_arquivo_vazio_e_recusado_sem_deixar_resto(meta, cru, tipo):
    with pytest.raises(ArquivoVazio) as info:
        gravar_upload(meta, recebidos(conteudos={tipo: b""}))
    assert info.value.tipo == tipo
    nada_gravado(meta, cru)


def test_arquivo_exatamente_no_limite_e_aceito(meta, cru):
    resultado = gravar_upload(meta, recebidos(conteudos={"vendas": b"x" * 1000}), limite_arquivo=1000)
    assert next(a for a in resultado.arquivos if a.tipo == "vendas").tamanho_bytes == 1000
    conferir_invariante(meta, cru)


@pytest.mark.parametrize("tipo", TIPOS_ARQUIVO)
def test_arquivo_acima_do_limite_e_recusado_sem_deixar_resto(meta, cru, tipo):
    with pytest.raises(ArquivoGrandeDemais) as info:
        gravar_upload(meta, recebidos(conteudos={tipo: b"x" * 1001}), limite_arquivo=1000)
    assert (info.value.tipo, info.value.limite) == (tipo, 1000)
    nada_gravado(meta, cru)


def test_arquivo_grande_para_de_ser_lido_logo_depois_do_limite(meta, cru):
    """Não lê o arquivo inteiro para descobrir que passou: no máximo limite + 1 bloco."""
    leitor = LeitorQueConta(b"x" * 100_000)
    arquivos = recebidos()
    arquivos[0] = ArquivoRecebido("vendas", "vendas.csv", leitor)
    with pytest.raises(ArquivoGrandeDemais):
        gravar_upload(meta, arquivos, limite_arquivo=1000, tamanho_bloco=256)
    assert leitor.entregue <= 1000 + 256
    nada_gravado(meta, cru)


# --- falhas na cópia, no fsync e na renomeação ---------------------------------------------

@pytest.mark.parametrize("tipo", TIPOS_ARQUIVO)
def test_falha_de_leitura_no_meio_da_copia_remove_a_parcial(meta, cru, tipo):
    erro = OSError(errno.EIO, "falha de leitura simulada")
    arquivos = [a if a.tipo != tipo else ArquivoRecebido(tipo, f"{tipo}.csv",
                LeitorQueFalha(b"a,b\n" * 100, erro)) for a in recebidos()]

    with pytest.raises(FalhaNoArmazenamento) as info:
        gravar_upload(meta, arquivos, tamanho_bloco=64)
    assert info.value.__cause__ is erro
    assert not isinstance(info.value, EspacoInsuficiente)
    nada_gravado(meta, cru)


@pytest.mark.parametrize("erro", [RuntimeError("bug simulado"), KeyboardInterrupt()],
                         ids=["runtime_error", "keyboard_interrupt"])
def test_erro_que_nao_e_de_disco_propaga_como_veio_e_remove_a_parcial(meta, cru, erro):
    arquivos = recebidos()
    arquivos[2] = ArquivoRecebido("produtos", "produtos.csv", LeitorQueFalha(b"x" * 500, erro))
    with pytest.raises(type(erro)):
        gravar_upload(meta, arquivos, tamanho_bloco=64)
    nada_gravado(meta, cru)


def test_falha_no_fsync_remove_a_parcial(meta, cru, monkeypatch):
    chamadas = []

    def fsync_falha_no_segundo(fd):
        chamadas.append(fd)
        if len(chamadas) == 2:
            raise OSError(errno.EIO, "fsync simulado")

    monkeypatch.setattr(servico.os, "fsync", fsync_falha_no_segundo)
    with pytest.raises(FalhaNoArmazenamento):
        gravar_upload(meta, recebidos())
    nada_gravado(meta, cru)


def test_disco_cheio_vira_espaco_insuficiente(meta, cru, monkeypatch):
    def cheio(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(servico.os, "fsync", cheio)
    with pytest.raises(EspacoInsuficiente):
        gravar_upload(meta, recebidos())
    nada_gravado(meta, cru)


def test_falha_na_renomeacao_remove_a_parcial_e_nao_registra(meta, cru, monkeypatch):
    registros = []
    monkeypatch.setattr(servico, "registrar_upload", lambda *a, **k: registros.append(a))

    def rename_falha(origem, destino):
        raise OSError(errno.EIO, "rename simulado")

    monkeypatch.setattr(servico.os, "rename", rename_falha)
    with pytest.raises(FalhaNoArmazenamento):
        gravar_upload(meta, recebidos())
    assert registros == []
    nada_gravado(meta, cru)


def test_renomeacao_com_arquivo_preso_e_tentada_de_novo(meta, cru, monkeypatch, sem_espera):
    tentativas = []
    original = servico.os.rename

    def preso_duas_vezes(origem, destino):
        tentativas.append(1)
        if len(tentativas) <= 2:
            raise PermissionError(errno.EACCES, "arquivo em uso (simulado)")
        return original(origem, destino)

    monkeypatch.setattr(servico.os, "rename", preso_duas_vezes)
    resultado = gravar_upload(meta, recebidos())
    assert len(tentativas) == 3
    assert resultado.pasta.is_dir()
    conferir_invariante(meta, cru)


def test_renomeacao_sempre_presa_desiste_e_limpa(meta, cru, monkeypatch, sem_espera):
    tentativas = []

    def sempre_preso(origem, destino):
        tentativas.append(1)
        raise PermissionError(errno.EACCES, "arquivo em uso (simulado)")

    monkeypatch.setattr(servico.os, "rename", sempre_preso)
    with pytest.raises(FalhaNoArmazenamento):
        gravar_upload(meta, recebidos())
    assert len(tentativas) == servico.TENTATIVAS_DISCO
    nada_gravado(meta, cru)


def test_renomeacao_que_acontece_mas_lanca_erro_remove_o_destino(meta, cru, monkeypatch):
    original = servico.os.rename

    def renomeia_e_falha(origem, destino):
        original(origem, destino)
        raise OSError(errno.EIO, "erro depois de renomear (simulado)")

    monkeypatch.setattr(servico.os, "rename", renomeia_e_falha)
    with pytest.raises(FalhaNoArmazenamento):
        gravar_upload(meta, recebidos())
    nada_gravado(meta, cru)


# --- só a pasta da própria requisição é removida -------------------------------------------

def pasta_alheia(caminho):
    (caminho / "raw").mkdir(parents=True)
    (caminho / "raw" / "marca.txt").write_bytes(b"de outra requisicao")
    return caminho / "raw" / "marca.txt"


def test_colisao_com_parcial_alheia_nao_apaga_a_pasta_do_outro(meta, cru, monkeypatch):
    fixo = str(uuid.uuid4())
    forcar_uuid(monkeypatch, fixo)
    marca = pasta_alheia(meta.runs_dir / f".parcial-{fixo}")

    with pytest.raises(FalhaNoArmazenamento):
        gravar_upload(meta, recebidos())
    assert marca.read_bytes() == b"de outra requisicao"
    assert sorted(p.name for p in marca.parent.iterdir()) == ["marca.txt"]
    assert contagem(cru, "uploads") == 0


def test_colisao_com_destino_alheio_nao_apaga_a_pasta_do_outro(meta, cru, monkeypatch):
    fixo = str(uuid.uuid4())
    forcar_uuid(monkeypatch, fixo)
    marca = pasta_alheia(meta.runs_dir / fixo)

    with pytest.raises(FalhaNoArmazenamento):
        gravar_upload(meta, recebidos())
    assert marca.read_bytes() == b"de outra requisicao"
    assert not (meta.runs_dir / f".parcial-{fixo}").exists()
    assert contagem(cru, "uploads") == 0


@pytest.mark.parametrize("desfecho", ["sucesso", "falha"])
def test_parciais_de_outras_requisicoes_ficam_intactas(meta, cru, desfecho):
    marca = pasta_alheia(meta.runs_dir / f".parcial-{uuid.uuid4()}")
    if desfecho == "sucesso":
        gravar_upload(meta, recebidos())
    else:
        with pytest.raises(ArquivoVazio):
            gravar_upload(meta, recebidos(conteudos={"produtos": b""}))
    assert marca.read_bytes() == b"de outra requisicao"


def test_falha_ao_remover_a_parcial_nao_esconde_o_erro_original(meta, cru, monkeypatch, sem_espera, caplog):
    def rmtree_preso(caminho):
        raise PermissionError(errno.EACCES, "pasta em uso (simulado)")

    monkeypatch.setattr(servico.shutil, "rmtree", rmtree_preso)
    with caplog.at_level(logging.ERROR, logger="api.upload"):
        with pytest.raises(ArquivoVazio):
            gravar_upload(meta, recebidos(conteudos={"vendas": b""}))
    assert "não foi possível remover" in caplog.text
    # A sobra é uma parcial: nunca é apresentada como upload, e não há linha no banco
    assert all(p.name.startswith(".parcial-") for p in meta.runs_dir.iterdir())
    assert contagem(cru, "uploads") == 0


# --- falhas no registro ------------------------------------------------------------------

@pytest.mark.parametrize("erro", [
    sqlite3.IntegrityError("CHECK simulado"),
    ConfiguracaoBancoInvalida("pragmas simulados"),
], ids=["integrity_error", "configuracao_invalida"])
def test_falha_certa_no_registro_remove_a_pasta_sem_consultar(meta, cru, monkeypatch, erro):
    consultas = []

    def registrar_falha(*a, **k):
        raise erro

    monkeypatch.setattr(servico, "registrar_upload", registrar_falha)
    monkeypatch.setattr(servico, "buscar_upload", lambda *a, **k: consultas.append(a))
    with pytest.raises(type(erro)):
        gravar_upload(meta, recebidos())
    assert consultas == []
    nada_gravado(meta, cru)


def test_id_duplicado_real_no_banco_remove_so_a_pasta_desta_requisicao(meta, cru, monkeypatch):
    """O CHECK/PK reais recusam; a linha existente (sem pasta) continua intacta."""
    existente = registrar_upload(meta, [ArquivoUpload(t, f"{t}.csv", 1, sha(t.encode())) for t in TIPOS_ARQUIVO])
    forcar_uuid(monkeypatch, existente.id)

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        gravar_upload(meta, recebidos())
    assert conteudo_de_runs(meta) == []
    assert buscar_upload(meta, existente.id) == existente


def test_banco_travado_por_outro_escritor_falha_e_remove_a_pasta(meta, cru):
    """Ambíguo pela classe (OperationalError), mas a consulta mostra que não há linha."""
    cru.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            gravar_upload(meta, recebidos(), timeout=0.1)
    finally:
        cru.execute("ROLLBACK")
    nada_gravado(meta, cru)


def test_ambiguo_sem_confirmacao_remove_a_pasta_e_relanca(meta, cru, monkeypatch):
    erro = sqlite3.OperationalError("disk I/O error (simulado, antes do commit)")

    def registrar_falha(*a, **k):
        raise erro

    monkeypatch.setattr(servico, "registrar_upload", registrar_falha)
    with pytest.raises(sqlite3.OperationalError) as info:
        gravar_upload(meta, recebidos())
    assert info.value is erro
    nada_gravado(meta, cru)


def test_ambiguo_com_commit_feito_preserva_a_pasta_e_confirma(meta, cru, monkeypatch, caplog):
    """O erro veio DEPOIS do commit: apagar a pasta deixaria uma linha sem arquivos."""
    original = servico.registrar_upload

    def commit_e_falha(*a, **k):
        original(*a, **k)
        raise sqlite3.OperationalError("disk I/O error (simulado, depois do commit)")

    monkeypatch.setattr(servico, "registrar_upload", commit_e_falha)
    with caplog.at_level(logging.WARNING, logger="api.upload"):
        resultado = gravar_upload(meta, recebidos())

    assert "falhou depois do commit" in caplog.text
    assert resultado.pasta.is_dir()
    assert buscar_upload(meta, resultado.upload.id) == resultado.upload
    assert contagem(cru, "uploads") == 1
    conferir_invariante(meta, cru)


def test_ambiguo_com_consulta_impossivel_preserva_a_pasta(meta, cru, monkeypatch):
    def registrar_falha(*a, **k):
        raise sqlite3.OperationalError("disk I/O error (simulado)")

    def buscar_falha(*a, **k):
        raise sqlite3.OperationalError("banco inacessível (simulado)")

    monkeypatch.setattr(servico, "registrar_upload", registrar_falha)
    monkeypatch.setattr(servico, "buscar_upload", buscar_falha)
    with pytest.raises(RegistroIndeterminado) as info:
        gravar_upload(meta, recebidos())

    upload_id = info.value.upload_id
    assert isinstance(info.value.__cause__, sqlite3.OperationalError)
    # Pasta completa preservada; sem linha. O invariante continua valendo (pasta sem linha é lixo).
    assert sorted(p.name for p in (meta.runs_dir / upload_id / "raw").iterdir()) == [
        "clientes.csv", "produtos.csv", "vendas.csv"]
    assert contagem(cru, "uploads") == 0
    conferir_invariante(meta, cru)


def test_ambiguo_com_dado_corrompido_na_consulta_preserva_a_pasta(meta, cru, monkeypatch):
    """A linha existe mas não pôde ser lida: na dúvida, nada é apagado."""
    from api.meta.conexao import DadoCorrompido

    original = servico.registrar_upload

    def commit_e_falha(*a, **k):
        original(*a, **k)
        raise sqlite3.OperationalError("simulado")

    def buscar_corrompido(*a, **k):
        raise DadoCorrompido("simulado")

    monkeypatch.setattr(servico, "registrar_upload", commit_e_falha)
    monkeypatch.setattr(servico, "buscar_upload", buscar_corrompido)
    with pytest.raises(RegistroIndeterminado):
        gravar_upload(meta, recebidos())
    assert contagem(cru, "uploads") == 1
    conferir_invariante(meta, cru)


def test_interrupcao_no_registro_preserva_a_pasta_sem_consultar(meta, cru, monkeypatch):
    consultas = []

    def interrompido(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(servico, "registrar_upload", interrompido)
    monkeypatch.setattr(servico, "buscar_upload", lambda *a, **k: consultas.append(a))
    with pytest.raises(KeyboardInterrupt):
        gravar_upload(meta, recebidos())
    assert consultas == []
    pastas = list(meta.runs_dir.iterdir())
    assert len(pastas) == 1 and not pastas[0].name.startswith(".parcial-")
    assert contagem(cru, "uploads") == 0
    conferir_invariante(meta, cru)


@pytest.mark.parametrize("classe", [TypeError, ValueError], ids=["type_error", "value_error"])
def test_tipo_ou_valor_depois_do_commit_preserva_a_pasta_e_confirma(meta, cru, monkeypatch, classe):
    """Defeito A (P4.3.6): o erro surge na releitura, DEPOIS do commit. Antes da correção, a
    pasta era apagada e ficava uma linha sem arquivos. Agora o banco é consultado e o upload,
    que existe, é confirmado."""
    from api.meta import repositorio

    original = repositorio._ler_upload
    falhas = []

    def falha_so_na_primeira(conn, upload_id):
        if not falhas:
            falhas.append(1)
            original(conn, upload_id)
            raise classe("falha simulada na releitura, depois do commit")
        return original(conn, upload_id)

    monkeypatch.setattr(repositorio, "_ler_upload", falha_so_na_primeira)
    resultado = gravar_upload(meta, recebidos())

    assert falhas == [1]
    assert resultado.pasta.is_dir()
    assert buscar_upload(meta, resultado.upload.id) == resultado.upload
    assert contagem(cru, "uploads") == 1
    conferir_invariante(meta, cru)


@pytest.mark.parametrize("classe", [TypeError, ValueError], ids=["type_error", "value_error"])
def test_tipo_ou_valor_depois_do_commit_sem_consulta_possivel_preserva_a_pasta(meta, cru, monkeypatch, classe):
    """A releitura falha sempre (também na consulta): na dúvida, a pasta fica."""
    from api.meta import repositorio

    original = repositorio._ler_upload

    def sempre_falha(conn, upload_id):
        original(conn, upload_id)
        raise classe("releitura sempre falhando (simulado)")

    monkeypatch.setattr(repositorio, "_ler_upload", sempre_falha)
    with pytest.raises(RegistroIndeterminado):
        gravar_upload(meta, recebidos())

    assert contagem(cru, "uploads") == 1
    conferir_invariante(meta, cru)            # a linha existe, e a pasta completa também


@pytest.mark.parametrize("classe", [TypeError, ValueError], ids=["type_error", "value_error"])
def test_tipo_ou_valor_antes_do_commit_consulta_o_banco_e_remove_a_pasta(meta, cru, monkeypatch, classe):
    """Sem commit, a consulta mostra que não há linha: a pasta é removida e o erro original sai."""
    erro = classe("falha simulada antes do commit")
    consultas = []
    buscar_real = servico.buscar_upload

    def registrar_falha(*a, **k):
        raise erro

    def buscar_contando(*a, **k):
        consultas.append(1)
        return buscar_real(*a, **k)

    monkeypatch.setattr(servico, "registrar_upload", registrar_falha)
    monkeypatch.setattr(servico, "buscar_upload", buscar_contando)
    with pytest.raises(classe) as info:
        gravar_upload(meta, recebidos())

    assert info.value is erro
    assert consultas == [1]                   # passou pela consulta antes de apagar
    nada_gravado(meta, cru)


def test_registro_acontece_so_depois_da_renomeacao(meta, monkeypatch):
    vistos = []
    original = servico.registrar_upload

    def registrar_observando(settings, arquivos, *, upload_id, timeout):
        vistos.append(sorted(p.name for p in settings.runs_dir.iterdir()))
        return original(settings, arquivos, upload_id=upload_id, timeout=timeout)

    monkeypatch.setattr(servico, "registrar_upload", registrar_observando)
    resultado = gravar_upload(meta, recebidos())
    assert vistos == [[resultado.upload.id]]


# --- contrato com o ETL ------------------------------------------------------------------

def test_limpar_dados_le_os_arquivos_gravados_pelo_upload(meta, cru, tmp_path):
    """Os nomes canônicos são os que o ETL lê. Só diretórios temporários; src/ intacto."""
    resultado = gravar_upload(meta, recebidos(nomes={
        "vendas": "Relatório de Vendas.CSV", "clientes": "base clientes.csv", "produtos": "catalogo.csv"}))
    raw = resultado.pasta / "raw"
    processed = tmp_path / "saida_etl"

    resumo = limpar_dados(raw, processed)

    assert resumo == {"lidas": 3, "aprovadas": 2, "rejeitadas": 1}
    assert {p.name for p in processed.iterdir()} == {
        "vendas.csv", "clientes.csv", "produtos.csv", "vendas_rejeitadas.csv"}
    # O ETL só leu: os arquivos do upload continuam com o hash registrado
    conferir_invariante(meta, cru)
