"""Testes da fundação da API (P4.1) e do ciclo de vida com o banco de metadados (P4.2, Etapa 9.2).

Nenhum teste deste arquivo executa o ETL ou acessa data/raw. Bancos SQLite só são
criados e abertos dentro de diretórios temporários (o app_meta.db criado pela subida);
o data/ real só é inspecionado por os.stat/os.listdir.
"""
import dataclasses
import uuid
from pathlib import Path

import pytest

import api
from api.config import ENV_DATA_DIR, Settings

RAIZ_PROJETO = Path(__file__).resolve().parent.parent
CAMPOS_DE_DADOS = ("data_dir", "banco_operacional", "banco_meta", "runs_dir", "backups_dir")


@pytest.fixture(autouse=True)
def sem_variavel_de_ambiente(monkeypatch):
    """Garante que SALESFLOW_DATA_DIR do ambiente de quem roda os testes não interfira."""
    monkeypatch.delenv(ENV_DATA_DIR, raising=False)


def caminhos(settings):
    return {campo.name: getattr(settings, campo.name) for campo in dataclasses.fields(settings)}


# --- versão --------------------------------------------------------------------

def test_versao_da_api():
    assert api.__version__ == "0.1.0"


# --- configuração: caminhos padrão ---------------------------------------------

def test_settings_padrao_usa_caminhos_absolutos():
    for nome, caminho in caminhos(Settings.padrao()).items():
        assert isinstance(caminho, Path), nome
        assert caminho.is_absolute(), nome


def test_settings_padrao_aponta_para_o_projeto():
    s = Settings.padrao()

    assert s.base_dir == RAIZ_PROJETO
    assert s.data_dir == RAIZ_PROJETO / "data"
    assert s.banco_operacional == RAIZ_PROJETO / "data" / "salesflow.db"
    assert s.banco_meta == RAIZ_PROJETO / "data" / "app_meta.db"
    assert s.runs_dir == RAIZ_PROJETO / "data" / "runs"
    assert s.backups_dir == RAIZ_PROJETO / "data" / "backups"
    assert s.queries_sql == RAIZ_PROJETO / "src" / "queries.sql"


def test_settings_independe_do_diretorio_de_trabalho(tmp_path, monkeypatch):
    esperado = Settings.padrao()
    monkeypatch.chdir(tmp_path)

    assert Settings.padrao() == esperado


def test_settings_e_imutavel():
    s = Settings.padrao()
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.data_dir = Path("outro")


def test_settings_nao_inclui_data_raw():
    raw = RAIZ_PROJETO / "data" / "raw"
    for nome, caminho in caminhos(Settings.padrao()).items():
        assert "raw" not in nome
        assert caminho != raw and raw not in caminho.parents, nome


# --- configuração: override de diretório ---------------------------------------

def test_para_diretorio_redireciona_todos_os_caminhos_de_dados(tmp_path):
    s = Settings.para_diretorio(tmp_path)

    assert s.data_dir == tmp_path
    assert s.banco_operacional == tmp_path / "salesflow.db"
    assert s.banco_meta == tmp_path / "app_meta.db"
    assert s.runs_dir == tmp_path / "runs"
    assert s.backups_dir == tmp_path / "backups"


def test_para_diretorio_mantem_queries_sql_original(tmp_path):
    s = Settings.para_diretorio(tmp_path)

    assert s.queries_sql == RAIZ_PROJETO / "src" / "queries.sql"
    assert s.base_dir == RAIZ_PROJETO


def test_para_diretorio_aceita_string(tmp_path):
    assert Settings.para_diretorio(str(tmp_path)) == Settings.para_diretorio(tmp_path)


def test_diretorio_relativo_e_resolvido_pela_raiz_do_projeto(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    s = Settings.para_diretorio("dados_alternativos")

    assert s.data_dir == RAIZ_PROJETO / "dados_alternativos"


# --- configuração: precedência da variável de ambiente -------------------------

def test_variavel_de_ambiente_tem_precedencia_sobre_o_padrao(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_DATA_DIR, str(tmp_path))

    assert Settings.padrao().data_dir == tmp_path


def test_variavel_de_ambiente_tem_precedencia_sobre_diretorio_explicito(tmp_path, monkeypatch):
    pela_variavel = tmp_path / "pela_variavel"
    monkeypatch.setenv(ENV_DATA_DIR, str(pela_variavel))

    s = Settings.para_diretorio(tmp_path / "explicito")

    assert s.data_dir == pela_variavel
    assert s.banco_operacional == pela_variavel / "salesflow.db"


def test_variavel_de_ambiente_vazia_e_ignorada(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_DATA_DIR, "   ")

    assert Settings.padrao().data_dir == RAIZ_PROJETO / "data"
    assert Settings.para_diretorio(tmp_path).data_dir == tmp_path


# --- configuração: ausência de I/O ---------------------------------------------

def test_configuracao_nao_cria_diretorios_nem_arquivos(tmp_path):
    destino = tmp_path / "inexistente"

    s = Settings.para_diretorio(destino)

    assert not destino.exists()
    assert list(tmp_path.iterdir()) == []
    assert not s.banco_meta.exists()


# --- aplicação FastAPI ---------------------------------------------------------

def test_api_main_pode_ser_importado():
    import api.main  # noqa: F401


def test_app_e_instancia_de_fastapi():
    from fastapi import FastAPI

    from api.main import app

    assert isinstance(app, FastAPI)


def test_metadados_da_aplicacao():
    from api.main import app

    assert app.title == "SalesFlow API"
    assert app.description.strip() != ""
    assert app.version == api.__version__


def test_create_app_usa_a_configuracao_fornecida(tmp_path):
    from api.main import create_app

    settings = Settings.para_diretorio(tmp_path)
    app = create_app(settings)

    assert app.state.settings is settings


def test_create_app_usa_configuracao_padrao_sem_argumento():
    from api.main import create_app

    assert create_app().state.settings == Settings.padrao()


def test_create_app_gera_instancias_independentes(tmp_path):
    from api.main import create_app

    a = create_app(Settings.para_diretorio(tmp_path / "a"))
    b = create_app(Settings.para_diretorio(tmp_path / "b"))

    assert a is not b
    assert a.state.settings != b.state.settings


# --- endpoint /api/ping --------------------------------------------------------

def test_testclient_inicializa_a_aplicacao(tmp_path):
    from fastapi.testclient import TestClient

    from api.main import create_app

    with TestClient(create_app(Settings.para_diretorio(tmp_path))) as client:
        assert client is not None


def test_ping_responde_200_com_contrato(tmp_path):
    from fastapi.testclient import TestClient

    from api.main import create_app

    with TestClient(create_app(Settings.para_diretorio(tmp_path))) as client:
        resposta = client.get("/api/ping")

    assert resposta.status_code == 200
    assert resposta.json() == {"status": "ok", "versao": "0.1.0"}


def test_ping_retorna_a_versao_da_api(tmp_path):
    from fastapi.testclient import TestClient

    from api.main import create_app

    with TestClient(create_app(Settings.para_diretorio(tmp_path))) as client:
        assert client.get("/api/ping").json()["versao"] == api.__version__


# --- isolamento do ETL ---------------------------------------------------------

MODULOS_DO_ETL = ("src", "src.run_etl", "src.clean_data", "src.merge_data", "src.load_data", "src.run_queries")


def rodar_em_subprocesso(codigo, ambiente_extra=None):
    """Executa `codigo` num Python limpo, na raiz do projeto e sem SALESFLOW_DATA_DIR
    (salvo se `ambiente_extra` a definir, sempre apontando para um diretório temporário).

    Retorna a última linha impressa, decodificada como JSON.
    """
    import json
    import os
    import subprocess
    import sys

    ambiente = {k: v for k, v in os.environ.items() if k != ENV_DATA_DIR}
    ambiente.update(ambiente_extra or {})
    resultado = subprocess.run(
        [sys.executable, "-c", codigo],
        cwd=RAIZ_PROJETO,
        env=ambiente,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert resultado.returncode == 0, resultado.stderr
    return json.loads(resultado.stdout.strip().splitlines()[-1])


def test_importar_a_api_nao_importa_o_etl():
    """Subprocesso limpo: os testes do ETL já importam src.* neste processo,
    o que daria falso positivo se a verificação fosse feita aqui."""
    codigo = (
        "import json, sys\n"
        "import api.main\n"
        f"alvos = {MODULOS_DO_ETL!r}\n"
        "print(json.dumps(sorted(m for m in alvos if m in sys.modules)))\n"
    )

    assert rodar_em_subprocesso(codigo) == []


# --- fixtures compartilhadas (tests/conftest.py) ------------------------------

def conteudo(diretorio):
    """Tudo o que existe dentro do diretório, em qualquer nível."""
    return sorted(diretorio.rglob("*"))


def test_settings_tmp_aponta_somente_para_o_diretorio_temporario(settings_tmp, tmp_path):
    assert settings_tmp.data_dir == tmp_path
    for campo in CAMPOS_DE_DADOS:
        caminho = getattr(settings_tmp, campo)
        assert caminho == tmp_path or tmp_path in caminho.parents, campo


def test_settings_tmp_mantem_queries_sql_original(settings_tmp):
    assert settings_tmp.queries_sql == RAIZ_PROJETO / "src" / "queries.sql"


def test_settings_tmp_nao_cria_nada(settings_tmp, tmp_path):
    assert conteudo(tmp_path) == []


def test_settings_tmp_ignora_variavel_de_ambiente_da_maquina(tmp_path, monkeypatch, request):
    """Mesmo com SALESFLOW_DATA_DIR definida, a fixture usa só o tmp_path."""
    monkeypatch.setenv(ENV_DATA_DIR, str(tmp_path / "diretorio_real_simulado"))

    settings = request.getfixturevalue("settings_tmp")

    assert settings.data_dir == tmp_path


def test_fixture_client_responde_ping(client):
    assert client.get("/api/ping").status_code == 200


def test_fixture_client_usa_settings_tmp(client, settings_tmp):
    assert client.app.state.settings is settings_tmp


# --- ausência de I/O -------------------------------------------------------------

def test_criar_aplicacao_nao_cria_arquivos_nem_diretorios(settings_tmp, tmp_path):
    from api.main import create_app

    create_app(settings_tmp)

    assert conteudo(tmp_path) == []


ARQUIVOS_DO_META = {"app_meta.db", "app_meta.db-wal", "app_meta.db-shm"}
# P4.6.3: a subida também garante o arquivo de coordenação do operacional
ARQUIVOS_DA_SUBIDA = ARQUIVOS_DO_META | {"coordenacao_operacional.db"}


def test_inicializar_testclient_nao_cria_arquivos_nem_diretorios(settings_tmp, tmp_path):
    """Intenção original (P4.1): subir a aplicação, por si só, não cria nada. Desde a
    Etapa 9.2 a subida padrão inicializa o app_meta.db (ver os testes do ciclo de vida);
    sem a inicialização dos metadados, continua não criando absolutamente nada."""
    from fastapi.testclient import TestClient

    from api.main import create_app

    with TestClient(create_app(settings_tmp, inicializar_meta=False)):
        assert conteudo(tmp_path) == []

    assert conteudo(tmp_path) == []


def test_ping_nao_cria_arquivos_nem_bancos(client, settings_tmp, tmp_path):
    """Intenção original (P4.1): o ping não faz I/O. Com a subida já tendo criado o
    app_meta.db, o ping não acrescenta nem altera nada e nunca cria o banco operacional."""
    depois_da_subida = {p: p.stat().st_mtime_ns for p in conteudo(tmp_path)}
    assert {p.name for p in depois_da_subida} <= ARQUIVOS_DA_SUBIDA

    for _ in range(3):
        assert client.get("/api/ping").status_code == 200

    assert {p: p.stat().st_mtime_ns for p in conteudo(tmp_path)} == depois_da_subida
    assert not settings_tmp.banco_operacional.exists()
    assert not settings_tmp.runs_dir.exists()
    assert not settings_tmp.backups_dir.exists()


# --- banco operacional real: só metadados do sistema de arquivos -----------------

def metadados(caminho):
    """Existência, tamanho e mtime_ns via os.stat; nunca abre o arquivo."""
    import os

    try:
        info = os.stat(caminho)
    except FileNotFoundError:
        return None
    return (info.st_size, info.st_mtime_ns)


def itens_de(diretorio):
    """Nomes no nível do diretório (sem descer em subpastas), ou None se não existir."""
    import os

    return sorted(os.listdir(diretorio)) if os.path.isdir(diretorio) else None


def test_aplicacao_padrao_nao_altera_o_banco_operacional():
    """Intenção original (P4.1), parte 1: a app padrão (a mesma que o uvicorn sobe) aponta
    para o data/ do projeto e importá-la/montá-la não toca em nada. O lifespan NÃO é
    executado aqui: ele criaria o data/app_meta.db real (a parte 2 cobre a subida)."""
    data_dir = RAIZ_PROJETO / "data"
    banco = data_dir / "salesflow.db"
    banco_antes, data_antes = metadados(banco), itens_de(data_dir)

    # Importação + montagem da app padrão, num Python limpo (sem ETL e sem subida)
    codigo = (
        "import json\n"
        "import api.main\n"
        "s = api.main.app.state.settings\n"
        "print(json.dumps([str(s.banco_operacional), str(s.banco_meta), api.main.app.state.meta is None]))\n"
    )
    banco_configurado, meta_configurado, sem_estado = rodar_em_subprocesso(codigo)

    assert Path(banco_configurado) == banco
    assert Path(meta_configurado) == data_dir / "app_meta.db"
    assert sem_estado
    assert metadados(banco) == banco_antes
    assert itens_de(data_dir) == data_antes


def test_aplicacao_padrao_sobe_somente_no_diretorio_configurado(tmp_path):
    """Intenção original (P4.1), parte 2: a app padrão sobe de verdade (lifespan + ping)
    sem alterar o data/ real. SALESFLOW_DATA_DIR aponta a subida para o tmp_path, que é
    onde o app_meta.db deve aparecer."""
    data_dir = RAIZ_PROJETO / "data"
    banco = data_dir / "salesflow.db"
    banco_antes, data_antes = metadados(banco), itens_de(data_dir)
    destino = tmp_path / "dados_da_subida"

    codigo = (
        "import json\n"
        "import api.main\n"
        "from fastapi.testclient import TestClient\n"
        "with TestClient(api.main.app) as c:\n"
        "    r = c.get('/api/ping')\n"
        "    instancia = api.main.app.state.meta.instancia\n"
        "s = api.main.app.state.settings\n"
        "print(json.dumps([r.status_code, str(s.data_dir), instancia, api.main.app.state.meta is None]))\n"
    )
    status, data_configurado, instancia, limpo = rodar_em_subprocesso(
        codigo, ambiente_extra={ENV_DATA_DIR: str(destino)})

    assert status == 200
    assert Path(data_configurado) == destino
    assert uuid.UUID(instancia).version == 4 and limpo
    assert {p.name for p in destino.iterdir()} <= ARQUIVOS_DA_SUBIDA
    assert (destino / "app_meta.db").exists()
    assert metadados(banco) == banco_antes
    assert itens_de(data_dir) == data_antes


# =====================================================================================
# Ciclo de vida (lifespan) com o banco de metadados — P4.2, Etapa 9.2
# =====================================================================================

TABELAS_DO_META = {"uploads", "arquivos_upload", "execucoes", "trava"}


def nomes_em(diretorio):
    return {p.name for p in diretorio.iterdir()} if diretorio.exists() else set()


def test_create_app_tem_a_assinatura_aprovada():
    import inspect

    from api.main import create_app

    parametros = inspect.signature(create_app).parameters
    # `limites` entrou na P4.3.3 (limites do upload, injetáveis); `limite_encerramento_s` na
    # P5.4 (D3: quanto o encerramento espera as execuções)
    assert list(parametros) == ["settings", "inicializar_meta", "restaurador", "limites",
                                "limite_encerramento_s"]
    assert parametros["limite_encerramento_s"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parametros["limite_encerramento_s"].default == 30
    assert parametros["settings"].default is None
    assert parametros["inicializar_meta"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parametros["inicializar_meta"].default is True
    assert parametros["restaurador"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parametros["restaurador"].default is None
    assert parametros["limites"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parametros["limites"].default is None


def test_create_app_guarda_o_restaurador_sem_usa_lo(settings_tmp, tmp_path):
    from api.main import create_app

    restaurador = object()
    app = create_app(settings_tmp, restaurador=restaurador)

    assert app.state.restaurador is restaurador
    assert create_app(settings_tmp).state.restaurador is None
    assert app.state.meta is None and conteudo(tmp_path) == []


def test_subida_cria_somente_o_banco_de_metadados(settings_tmp, tmp_path):
    from fastapi.testclient import TestClient

    from api.main import create_app

    with TestClient(create_app(settings_tmp)):
        assert {"app_meta.db", "coordenacao_operacional.db"} <= nomes_em(tmp_path)
        assert nomes_em(tmp_path) <= ARQUIVOS_DA_SUBIDA

    assert nomes_em(tmp_path) <= ARQUIVOS_DA_SUBIDA
    assert not settings_tmp.banco_operacional.exists()
    assert not settings_tmp.runs_dir.exists() and not settings_tmp.backups_dir.exists()


def test_subida_cria_o_diretorio_de_dados_se_nao_existir(tmp_path):
    from fastapi.testclient import TestClient

    from api.main import create_app

    settings = Settings.para_diretorio(tmp_path / "ainda" / "nao" / "existe")
    with TestClient(create_app(settings)):
        assert settings.banco_meta.exists()


def test_subida_aplica_o_esquema_e_a_versao(settings_tmp):
    from fastapi.testclient import TestClient

    from api.main import create_app
    from api.meta.conexao import conectar
    from api.meta.esquema import VERSAO_ESQUEMA

    app = create_app(settings_tmp)
    with TestClient(app):
        assert app.state.meta.versao_esquema == VERSAO_ESQUEMA == 3
        with conectar(settings_tmp.banco_meta) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == VERSAO_ESQUEMA
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            tabelas = {linha[0] for linha in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
            gatilhos = conn.execute("SELECT count(*) FROM sqlite_master WHERE type = 'trigger'").fetchone()[0]
    assert tabelas == TABELAS_DO_META
    assert gatilhos == 12


def test_instancia_e_um_uuid_v4_e_a_subida_tem_data(settings_tmp):
    import re
    from datetime import datetime, timedelta, timezone

    from fastapi.testclient import TestClient

    from api.main import EstadoMeta, create_app
    from api.meta.conexao import ler_data
    from api.meta.esquema import PADRAO_UUID

    app = create_app(settings_tmp)
    with TestClient(app):
        meta = app.state.meta

    assert isinstance(meta, EstadoMeta)
    assert re.fullmatch(PADRAO_UUID, meta.instancia)
    assert uuid.UUID(meta.instancia).version == 4
    assert abs(datetime.now(timezone.utc) - ler_data(meta.iniciado_em)) < timedelta(minutes=1)
    assert meta.recuperadas == ()


def test_estado_meta_e_imutavel(settings_tmp):
    from fastapi.testclient import TestClient

    from api.main import create_app

    app = create_app(settings_tmp)
    with TestClient(app):
        with pytest.raises(dataclasses.FrozenInstanceError):
            app.state.meta.instancia = str(uuid.uuid4())


def test_estado_meta_existe_so_durante_a_vida_da_aplicacao(settings_tmp):
    from fastapi.testclient import TestClient

    from api.main import create_app

    app = create_app(settings_tmp)
    assert app.state.meta is None  # montada, ainda não subiu

    with TestClient(app):
        assert app.state.meta is not None

    assert app.state.meta is None  # encerrada
    assert app.state.settings is settings_tmp  # o resto do estado continua


def test_banco_persiste_depois_do_encerramento(settings_tmp):
    from fastapi.testclient import TestClient

    from api.main import create_app
    from api.meta.conexao import conectar

    with TestClient(create_app(settings_tmp)):
        pass

    assert settings_tmp.banco_meta.exists()
    with conectar(settings_tmp.banco_meta) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3


def test_subidas_sucessivas_preservam_os_dados_e_trocam_a_instancia(settings_tmp):
    import hashlib

    from fastapi.testclient import TestClient

    from api.main import create_app
    from api.meta.repositorio import TIPOS_ARQUIVO, ArquivoUpload, buscar_upload, registrar_upload

    app = create_app(settings_tmp)
    with TestClient(app):
        primeira = app.state.meta.instancia
        upload = registrar_upload(settings_tmp, [
            ArquivoUpload(tipo, f"{tipo}.csv", 10, hashlib.sha256(tipo.encode()).hexdigest())
            for tipo in TIPOS_ARQUIVO
        ])

    with TestClient(app):
        segunda = app.state.meta.instancia
        assert buscar_upload(settings_tmp, upload.id) == upload

    assert primeira != segunda


def test_inicializar_meta_false_nao_cria_nem_publica_estado(settings_tmp, tmp_path):
    from fastapi.testclient import TestClient

    from api.main import create_app

    app = create_app(settings_tmp, inicializar_meta=False)
    with TestClient(app) as client:
        assert client.get("/api/ping").status_code == 200
        assert app.state.meta is None

    assert conteudo(tmp_path) == []
    assert app.state.settings is settings_tmp


def test_testclient_sem_with_nao_executa_a_subida(settings_tmp, tmp_path):
    """Sem o gerenciador de contexto, o TestClient não roda o lifespan: a aplicação
    atende, mas sem metadados. Quem depender de `app.state.meta` precisa tratar None."""
    from fastapi.testclient import TestClient

    from api.main import create_app

    app = create_app(settings_tmp)
    client = TestClient(app)
    resposta = client.get("/api/ping")

    assert resposta.status_code == 200
    assert app.state.meta is None
    assert conteudo(tmp_path) == []


def test_duas_aplicacoes_independentes(tmp_path):
    from fastapi.testclient import TestClient

    from api.main import create_app

    a = create_app(Settings.para_diretorio(tmp_path / "a"))
    b = create_app(Settings.para_diretorio(tmp_path / "b"))

    with TestClient(a):
        with TestClient(b):
            meta_a, meta_b = a.state.meta, b.state.meta
            assert meta_a.instancia != meta_b.instancia
            assert nomes_em(tmp_path / "a") <= ARQUIVOS_DA_SUBIDA
            assert nomes_em(tmp_path / "b") <= ARQUIVOS_DA_SUBIDA
        assert b.state.meta is None
        assert a.state.meta is meta_a  # encerrar B não afeta A

    assert (tmp_path / "a" / "app_meta.db").exists() and (tmp_path / "b" / "app_meta.db").exists()
    assert a.state.meta is None


def test_encerramento_nao_deixa_conexoes_nem_threads(settings_tmp, tmp_path):
    import os
    import threading
    import time

    from fastapi.testclient import TestClient

    from api.main import create_app

    antes = set(threading.enumerate())
    with TestClient(create_app(settings_tmp)) as client:
        client.get("/api/ping")

    prazo = time.monotonic() + 5
    while set(threading.enumerate()) - antes and time.monotonic() < prazo:
        time.sleep(0.05)
    sobras = set(threading.enumerate()) - antes
    assert not sobras, f"threads que sobraram: {[t.name for t in sobras]}"
    assert not [t for t in threading.enumerate() if t.name.startswith("renovacao-trava")]

    # no Windows, um arquivo com conexão aberta não pode ser apagado: remover prova
    # que nenhuma conexão com o app_meta.db (nem com o arquivo de coordenação, P4.6.3)
    # ficou aberta depois do encerramento
    for nome in ARQUIVOS_DA_SUBIDA & nomes_em(tmp_path):
        os.remove(tmp_path / nome)
    assert conteudo(tmp_path) == []


# =====================================================================================
# Recuperação na subida — P4.2, Etapa 9.3
# =====================================================================================

PASSADO = ("2020-01-01T00:00:00.000Z", "2020-01-01T00:00:00.000Z", "2020-01-01T00:01:00.000Z")
ORIGINAL, PROMOVIDO = b"operacional-original", b"operacional-promovido"


class RestauradorDeTeste:
    """Restaurador simulado: registra as chamadas; restaurar = regravar o original."""

    def __init__(self, arquivo=None, backup_ok=True, restaurou=True):
        self.arquivo, self.backup_ok, self.restaurou = arquivo, backup_ok, restaurou
        self.chamadas = []

    def verificar_backup(self, execucao):
        self.chamadas.append(("verificar_backup", execucao.id))
        return self.backup_ok

    def restaurar(self, execucao):
        self.chamadas.append(("restaurar", execucao.id))
        if self.restaurou is True and self.arquivo is not None:
            self.arquivo.write_bytes(ORIGINAL)
        return self.restaurou


class PromotorQueFalha:
    def __init__(self, arquivo):
        self.arquivo = arquivo

    def promover(self, execucao):
        self.arquivo.write_bytes(PROMOVIDO)  # altera o operacional e não confirma
        return False


@pytest.fixture
def banco(settings_tmp):
    """app_meta.db inicializado no tmp_path; encerra a renovação das travas criadas."""
    from api.meta.esquema import inicializar_banco_meta

    inicializar_banco_meta(settings_tmp)
    travas = []
    yield settings_tmp, travas
    for trava in travas:
        trava._encerrar_renovacao()


def execucao_em(banco, etapa):
    """Trava de execução VIVA (renovando) com a execução levada até `etapa`."""
    from api.meta.esquema import ETAPAS
    from api.meta.execucoes import (adquirir_com_recuperacao, avancar_etapa, criar_execucao,
                                    registrar_backup_verificado, registrar_contagens)
    from api.meta.repositorio import TIPOS_ARQUIVO, ArquivoUpload, marcar_pre_validada, registrar_upload
    from api.meta.trava import ConfigTrava

    settings, travas = banco
    arquivos = [ArquivoUpload(t, f"{t}.csv", 10, uuid.uuid4().hex * 2) for t in TIPOS_ARQUIVO]
    upload = registrar_upload(settings, arquivos)
    marcar_pre_validada(settings, upload.id, lidas=10, aprovadas=8, rejeitadas=2)
    trava = adquirir_com_recuperacao(settings, "execucao", str(uuid.uuid4()), instancia=str(uuid.uuid4()),
                                     config=ConfigTrava(prazo_s=30, renovacao_s=10, timeout_aquisicao_s=0.3))
    travas.append(trava)
    criar_execucao(trava, upload.id)
    if etapa == "promocao":
        registrar_contagens(trava, lidas=10, aprovadas=8, rejeitadas=2, integradas=8, carregadas=8)
    for proxima in ETAPAS[1:ETAPAS.index(etapa) + 1]:
        if proxima == "promocao":
            registrar_backup_verificado(trava, backup_sha256="b" * 64)
        else:
            avancar_etapa(trava, proxima)
    return trava


def matar(banco, trava):
    """O dono morreu e o prazo venceu: renovação parada e horários da trava no passado."""
    from api.meta.conexao import conectar, transacao

    settings, _ = banco
    trava._encerrar_renovacao()
    with conectar(settings.banco_meta) as conn, transacao(conn):
        conn.execute("UPDATE trava SET adquirida_em = ?, renovada_em = ?, expira_em = ? WHERE token = ?",
                     (*PASSADO, trava.token))


def registro(banco, execucao_id):
    from api.meta.conexao import conectar

    with conectar(banco[0].banco_meta) as conn:
        execucao = dict(conn.execute("SELECT * FROM execucoes WHERE id = ?", (execucao_id,)).fetchone())
        trava = conn.execute("SELECT * FROM trava WHERE id = 1").fetchone()
        return execucao, dict(trava) if trava else None


def subir(banco, restaurador=None):
    """Sobe e encerra a aplicação; devolve o `EstadoMeta` publicado durante a vida dela."""
    from fastapi.testclient import TestClient

    from api.main import create_app

    app = create_app(banco[0], restaurador=restaurador)
    with TestClient(app):
        estado = app.state.meta
    assert app.state.meta is None
    return estado


def subida_falha(banco, excecao, restaurador=None):
    from fastapi.testclient import TestClient

    from api.main import create_app

    app = create_app(banco[0], restaurador=restaurador)
    with pytest.raises(excecao) as info:
        with TestClient(app):
            pytest.fail("a subida não deveria ter concluído")
    assert app.state.meta is None
    return info.value


def test_subida_recupera_e_expoe_as_execucoes_abandonadas(banco, caplog):
    from api.meta.execucoes import ExecucaoRecuperada

    orfa = execucao_em(banco, "carga")
    matar(banco, orfa)

    with caplog.at_level("WARNING", logger="api.main"):
        estado = subir(banco)

    execucao, trava = registro(banco, orfa.referencia)
    assert (execucao["estado"], execucao["etapa"], execucao["tipo_erro"]) == ("falhou", "carga", "tecnico")
    assert trava is None
    assert estado.recuperadas == (ExecucaoRecuperada(orfa.referencia, "carga", None, execucao["mensagem_erro"]),)
    assert orfa.referencia in caplog.text


def test_subida_sem_nada_a_recuperar_expoe_tupla_vazia(banco):
    assert subir(banco).recuperadas == ()


def test_subida_com_promocao_pendente_sem_restaurador_nao_conclui(banco, caplog):
    from api.meta.execucoes import RecuperacaoPendente

    orfa = execucao_em(banco, "promocao")
    matar(banco, orfa)
    antes = registro(banco, orfa.referencia)

    with caplog.at_level("ERROR", logger="api.main"):
        for _ in range(2):  # persiste entre reinicializações
            erro = subida_falha(banco, RecuperacaoPendente)
            assert type(erro) is RecuperacaoPendente and erro.execucao_id == orfa.referencia

    assert registro(banco, orfa.referencia) == antes
    assert "subida interrompida" in caplog.text


def test_subida_com_restaurador_que_falha_nao_conclui_e_depois_conclui(banco):
    from api.meta.execucoes import RestauracaoFalhou

    orfa = execucao_em(banco, "promocao")
    matar(banco, orfa)
    antes = registro(banco, orfa.referencia)

    for falho in (RestauradorDeTeste(backup_ok=False), RestauradorDeTeste(restaurou=False)):
        erro = subida_falha(banco, RestauracaoFalhou, falho)
        assert erro.execucao_id == orfa.referencia and falho.chamadas
    assert registro(banco, orfa.referencia) == antes  # nada gravado: continua pendente

    bom = RestauradorDeTeste()
    estado = subir(banco, bom)

    assert bom.chamadas == [("verificar_backup", orfa.referencia), ("restaurar", orfa.referencia)]
    assert [(r.execucao_id, r.banco_restaurado) for r in estado.recuperadas] == [(orfa.referencia, 1)]
    execucao, trava = registro(banco, orfa.referencia)
    assert (execucao["estado"], execucao["banco_restaurado"]) == ("falhou", 1) and trava is None
    assert subir(banco).recuperadas == ()  # resolvido: sobe até sem restaurador


def test_subida_depois_da_declaracao_manual_conclui_sem_restaurador(banco):
    from api.meta.execucoes import RestauracaoFalhou, declarar_restauracao_manual

    orfa = execucao_em(banco, "promocao")
    matar(banco, orfa)
    subida_falha(banco, RestauracaoFalhou, RestauradorDeTeste(backup_ok=False))

    declarar_restauracao_manual(banco[0], orfa.referencia, responsavel="suporte",
                                descricao="operacional recuperado por fora")

    assert subir(banco).recuperadas == ()
    execucao, _ = registro(banco, orfa.referencia)
    assert execucao["banco_restaurado"] == 1 and "RESOLUÇÃO MANUAL" in execucao["mensagem_erro"]


def test_subida_com_promocao_e_trava_viva_nao_conclui(banco):
    from api.meta.execucoes import PromocaoComTravaViva

    viva = execucao_em(banco, "promocao")
    antes = registro(banco, viva.referencia)
    restaurador = RestauradorDeTeste()

    erro = subida_falha(banco, PromocaoComTravaViva, restaurador)

    assert erro.execucao_id == viva.referencia and erro.expira_em == antes[1]["expira_em"]
    assert restaurador.chamadas == []
    assert registro(banco, viva.referencia) == antes  # trava e execução intactas
    viva.renovar_agora()  # o dono segue normalmente

    viva.liberar()  # a trava deixa de valer (sem finalizar): a próxima subida recupera
    estado = subir(banco, restaurador)
    assert [(r.execucao_id, r.banco_restaurado) for r in estado.recuperadas] == [(viva.referencia, 1)]


def test_subida_com_trava_viva_em_carga_conclui_sem_tocar_nela(banco):
    viva = execucao_em(banco, "carga")
    antes = registro(banco, viva.referencia)

    assert subir(banco).recuperadas == ()

    assert registro(banco, viva.referencia) == antes


def test_reinicio_imediato_depois_de_falha_na_promocao_tenta_restaurar(banco, tmp_path):
    """Cenário da revisão: a restauração falha durante a promoção e a aplicação reinicia na
    hora, dentro do prazo original da trava (30 s). A trava foi invalidada no abandono (G1),
    então a subida já tenta restaurar em vez de considerar a trava válida."""
    from api.meta.execucoes import RestauracaoFalhou
    from api.meta.promocao import promover_execucao

    operacional = tmp_path / "operacional_simulado.bin"
    operacional.write_bytes(ORIGINAL)
    trava = execucao_em(banco, "promocao")

    def medir():
        return (operacional.stat().st_size, operacional.stat().st_mtime_ns)

    with pytest.raises(RestauracaoFalhou):
        promover_execucao(trava, stat_referencia=medir(), medir_stat=medir, promotor=PromotorQueFalha(operacional),
                          restaurador=RestauradorDeTeste(operacional, restaurou=False))
    execucao, trava_no_banco = registro(banco, trava.referencia)
    assert (execucao["estado"], execucao["etapa"]) == ("processando", "promocao") and trava_no_banco is None
    assert operacional.read_bytes() == PROMOVIDO

    ainda_falhando = RestauradorDeTeste(operacional, restaurou=False)
    subida_falha(banco, RestauracaoFalhou, ainda_falhando)
    assert ainda_falhando.chamadas == [("verificar_backup", trava.referencia), ("restaurar", trava.referencia)]

    estado = subir(banco, RestauradorDeTeste(operacional))
    assert [(r.execucao_id, r.banco_restaurado) for r in estado.recuperadas] == [(trava.referencia, 1)]
    assert operacional.read_bytes() == ORIGINAL
