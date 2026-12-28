"""Testes da sentinela dos dados reais (P4.2, Etapa 9.1).

O comportamento é testado só em `tmp_path`: nenhum teste altera o data/ real para
provocar a detecção. O data/ real só é RETRATADO (os.stat), nunca aberto.
"""
import os
import sqlite3
import time

import pytest

import conftest
from conftest import DATA_REAL, Retrato, comparar_retratos, mensagem_sentinela, retratar_diretorio


@pytest.fixture
def pasta(tmp_path):
    """Diretório de dados simulado: um banco (bytes quaisquer), um arquivo e uma subpasta."""
    raiz = tmp_path / "dados"
    raiz.mkdir()
    (raiz / "salesflow.db").write_bytes(b"x" * 100)
    (raiz / "notas.txt").write_bytes(b"abc")
    (raiz / "raw").mkdir()
    (raiz / "raw" / "vendas.csv").write_bytes(b"conteudo interno")
    return raiz


def mudar_mtime(caminho, segundos=10):
    info = os.stat(caminho)
    os.utime(caminho, ns=(info.st_atime_ns, info.st_mtime_ns + segundos * 1_000_000_000))


# --- 1. retrato do estado inicial ---------------------------------------------------------

def test_retrato_registra_o_primeiro_nivel_com_stat(pasta):
    retrato = retratar_diretorio(pasta)

    assert retrato.existe and retrato.diretorio == pasta
    assert retrato.itens == ("notas.txt", "raw", "salesflow.db")
    for nome in retrato.itens:
        info = os.stat(pasta / nome)
        tipo, tamanho, mtime_ns, inode = retrato.entradas[nome]
        assert (tamanho, mtime_ns, inode) == (info.st_size, info.st_mtime_ns, info.st_ino)
    assert retrato.entradas["salesflow.db"][:2] == ("arquivo", 100)
    assert retrato.entradas["raw"][0] == "pasta"


def test_retrato_nao_percorre_subpastas(pasta):
    retrato = retratar_diretorio(pasta)

    assert "vendas.csv" not in retrato.itens
    assert all("vendas.csv" not in nome for nome in retrato.entradas)


def test_retrato_de_diretorio_ausente_nao_cria_nada(tmp_path):
    ausente = tmp_path / "nao_existe"

    retrato = retratar_diretorio(ausente)

    assert retrato == Retrato(ausente, existe=False)
    assert not ausente.exists()


def test_retrato_nao_abre_arquivos_nem_bancos(pasta, monkeypatch):
    def proibido(*args, **kwargs):
        raise AssertionError("a sentinela tentou abrir um arquivo")

    monkeypatch.setattr("builtins.open", proibido)
    monkeypatch.setattr("io.open", proibido)
    monkeypatch.setattr("os.open", proibido)
    monkeypatch.setattr("sqlite3.connect", proibido)

    retrato = retratar_diretorio(pasta)

    assert retrato.itens == ("notas.txt", "raw", "salesflow.db")


def test_retrato_nao_altera_o_diretorio(pasta):
    antes = retratar_diretorio(pasta)
    for _ in range(3):
        retratar_diretorio(pasta)

    assert comparar_retratos(antes, retratar_diretorio(pasta)) == []


# --- 2. arquivo criado ---------------------------------------------------------------------

@pytest.mark.parametrize("nome", ["app_meta.db", "app_meta.db-wal", "app_meta.db-shm", "qualquer.txt"])
def test_detecta_arquivo_criado(pasta, nome):
    antes = retratar_diretorio(pasta)
    (pasta / nome).write_bytes(b"novo")

    diferencas = comparar_retratos(antes, retratar_diretorio(pasta))

    assert f"criado: {nome} (arquivo, 4 bytes)" in diferencas


# --- 3. arquivo removido -------------------------------------------------------------------

def test_detecta_arquivo_removido(pasta):
    antes = retratar_diretorio(pasta)
    (pasta / "salesflow.db").unlink()

    diferencas = comparar_retratos(antes, retratar_diretorio(pasta))

    assert "removido: salesflow.db (arquivo, 100 bytes)" in diferencas


# --- 4. arquivo alterado -------------------------------------------------------------------

def test_detecta_alteracao_de_tamanho(pasta):
    antes = retratar_diretorio(pasta)
    with open(pasta / "salesflow.db", "ab") as arquivo:
        arquivo.write(b"y")

    diferencas = comparar_retratos(antes, retratar_diretorio(pasta))

    assert len(diferencas) == 1
    assert diferencas[0].startswith("alterado: salesflow.db (") and "tamanho 100 -> 101" in diferencas[0]


def test_detecta_alteracao_com_mesmo_tamanho(pasta):
    antes = retratar_diretorio(pasta)
    (pasta / "salesflow.db").write_bytes(b"z" * 100)
    mudar_mtime(pasta / "salesflow.db")  # não depende da resolução do relógio do sistema de arquivos

    diferencas = comparar_retratos(antes, retratar_diretorio(pasta))

    assert len(diferencas) == 1 and "mtime_ns" in diferencas[0] and "tamanho" not in diferencas[0]


def test_detecta_substituicao_por_arquivo_identico_em_tamanho_e_data(pasta):
    """Apagar e recriar com o mesmo tamanho e a mesma data: só o inode denuncia."""
    alvo = pasta / "salesflow.db"
    info = os.stat(alvo)
    antes = retratar_diretorio(pasta)
    alvo.unlink()
    alvo.write_bytes(b"x" * 100)
    os.utime(alvo, ns=(info.st_atime_ns, info.st_mtime_ns))

    diferencas = comparar_retratos(antes, retratar_diretorio(pasta))

    assert len(diferencas) == 1 and "inode" in diferencas[0]


def test_detecta_arquivo_trocado_por_pasta(pasta):
    antes = retratar_diretorio(pasta)
    (pasta / "notas.txt").unlink()
    (pasta / "notas.txt").mkdir()

    diferencas = comparar_retratos(antes, retratar_diretorio(pasta))

    assert any(d.startswith("alterado: notas.txt (tipo arquivo -> pasta") for d in diferencas)


# --- 5. listagem de primeiro nível -----------------------------------------------------------

@pytest.mark.parametrize("pasta_nova", ["runs", "backups"])
def test_detecta_pasta_criada_na_listagem(pasta, pasta_nova):
    antes = retratar_diretorio(pasta)
    (pasta / pasta_nova).mkdir()

    diferencas = comparar_retratos(antes, retratar_diretorio(pasta))

    assert any(d.startswith("listagem de primeiro nível mudou:") and pasta_nova in d for d in diferencas)
    assert any(d.startswith(f"criado: {pasta_nova} (pasta") for d in diferencas)


def test_detecta_pasta_removida_na_listagem(pasta):
    antes = retratar_diretorio(pasta)
    (pasta / "raw" / "vendas.csv").unlink()
    (pasta / "raw").rmdir()

    diferencas = comparar_retratos(antes, retratar_diretorio(pasta))

    assert ("listagem de primeiro nível mudou: ['notas.txt', 'raw', 'salesflow.db'] -> "
            "['notas.txt', 'salesflow.db']") in diferencas
    assert any(d.startswith("removido: raw (pasta") for d in diferencas)


def test_detecta_diretorio_que_sumiu_ou_apareceu(tmp_path):
    raiz = tmp_path / "dados"
    ausente = retratar_diretorio(raiz)
    raiz.mkdir()
    presente = retratar_diretorio(raiz)

    assert comparar_retratos(ausente, presente) == ["o diretório passou de ausente para existente"]
    assert comparar_retratos(presente, ausente) == ["o diretório passou de existente para ausente"]


def test_mensagem_identifica_o_diretorio_e_cada_diferenca(pasta):
    antes = retratar_diretorio(pasta)
    (pasta / "app_meta.db").write_bytes(b"1")
    (pasta / "notas.txt").unlink()

    diferencas = comparar_retratos(antes, retratar_diretorio(pasta))
    mensagem = mensagem_sentinela(pasta, diferencas)

    assert str(pasta) in mensagem and mensagem.startswith("SENTINELA:")
    for diferenca in diferencas:
        assert f"  - {diferenca}" in mensagem
    assert "criado: app_meta.db" in mensagem and "removido: notas.txt" in mensagem


# --- 6. sem falso positivo com diretórios temporários ------------------------------------------

def test_atividade_em_tmp_path_nao_altera_o_retrato_do_data_real(tmp_path):
    antes = retratar_diretorio(DATA_REAL)

    # tudo o que os testes costumam fazer, só que no diretório temporário
    for nome in ("salesflow.db", "app_meta.db"):
        conn = sqlite3.connect(tmp_path / nome)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE t (x)")
        conn.commit()
        conn.close()
    (tmp_path / "runs").mkdir()
    (tmp_path / "backups").mkdir()
    (tmp_path / "processed").mkdir()

    assert comparar_retratos(antes, retratar_diretorio(DATA_REAL)) == []


def test_dois_retratos_seguidos_do_mesmo_diretorio_sao_iguais(pasta):
    primeiro = retratar_diretorio(pasta)
    time.sleep(0.05)

    assert comparar_retratos(primeiro, retratar_diretorio(pasta)) == []


def test_data_real_e_o_do_projeto_e_nao_um_temporario(tmp_path):
    from api.config import BASE_DIR

    assert DATA_REAL == BASE_DIR / "data"
    assert DATA_REAL.is_absolute()
    assert DATA_REAL not in tmp_path.parents and tmp_path not in DATA_REAL.parents
    assert DATA_REAL != tmp_path


def test_data_real_ignora_salesflow_data_dir(tmp_path, monkeypatch):
    """A variável redireciona a API, mas nunca a sentinela."""
    import importlib.util

    from api.config import ENV_DATA_DIR

    monkeypatch.setenv(ENV_DATA_DIR, str(tmp_path))
    caminho = importlib.util.spec_from_file_location("conftest_copia", conftest.__file__)
    copia = importlib.util.module_from_spec(caminho)
    caminho.loader.exec_module(copia)

    assert copia.DATA_REAL == DATA_REAL


def test_retrato_inicial_da_sessao_e_do_data_real_e_ainda_confere(request):
    """Ponto de controle no meio da sessão: o retrato inicial existe, é do data/ real e
    nada mudou até aqui."""
    inicial = request.config.stash[conftest._RETRATO_INICIAL]

    assert inicial.diretorio == DATA_REAL
    assert comparar_retratos(inicial, retratar_diretorio(DATA_REAL)) == []


# --- ponta a ponta: uma sessão de pytest de verdade, num projeto temporário ---------------------
# O conftest é COPIADO para tmp_path/projeto/tests/: o DATA_REAL dele passa a ser
# tmp_path/projeto/data. Assim a falha da sessão é provada sem tocar no data/ real.

def rodar_sessao(tmp_path, corpo_do_teste):
    import shutil
    import subprocess
    import sys

    projeto = tmp_path / "projeto"
    (projeto / "tests").mkdir(parents=True)
    (projeto / "data").mkdir()
    (projeto / "data" / "salesflow.db").write_bytes(b"x" * 10)
    (projeto / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    shutil.copy(conftest.__file__, projeto / "tests" / "conftest.py")
    (projeto / "tests" / "test_simulado.py").write_text(corpo_do_teste, encoding="utf-8")

    resultado = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(projeto)],
        cwd=projeto, capture_output=True, text=True, timeout=120,
    )
    return resultado, projeto


def test_sessao_falha_quando_um_teste_altera_o_diretorio_vigiado(tmp_path):
    corpo = (
        "from pathlib import Path\n"
        "DATA = Path(__file__).resolve().parent.parent / 'data'\n"
        "def test_escreve_no_data_vigiado():\n"
        "    (DATA / 'app_meta.db').write_bytes(b'acidente')\n"
        "    with open(DATA / 'salesflow.db', 'ab') as f:\n"
        "        f.write(b'y')\n"
    )
    resultado, projeto = rodar_sessao(tmp_path, corpo)
    saida = resultado.stdout + resultado.stderr

    assert resultado.returncode != 0, saida
    assert "1 passed, 1 error" in saida, saida
    assert "SENTINELA" in saida and str(projeto / "data") in saida
    assert "criado: app_meta.db (arquivo, 8 bytes)" in saida
    assert "alterado: salesflow.db (tamanho 10 -> 11" in saida


def test_sessao_detecta_alteracao_feita_durante_a_coleta(tmp_path):
    """O retrato inicial é tirado antes da coleta: escrever ao importar o módulo também conta."""
    corpo = (
        "from pathlib import Path\n"
        "(Path(__file__).resolve().parent.parent / 'data' / 'ao_importar.txt').write_bytes(b'1')\n"
        "def test_nada():\n"
        "    pass\n"
    )
    resultado, _ = rodar_sessao(tmp_path, corpo)
    saida = resultado.stdout + resultado.stderr

    assert resultado.returncode != 0, saida
    assert "criado: ao_importar.txt" in saida, saida


def test_sessao_passa_quando_os_testes_usam_so_tmp_path(tmp_path):
    corpo = (
        "import sqlite3\n"
        "def test_usa_tmp_path(tmp_path):\n"
        "    conn = sqlite3.connect(tmp_path / 'app_meta.db')\n"
        "    conn.execute('CREATE TABLE t (x)')\n"
        "    conn.close()\n"
        "    (tmp_path / 'salesflow.db').write_bytes(b'z')\n"
    )
    resultado, projeto = rodar_sessao(tmp_path, corpo)
    saida = resultado.stdout + resultado.stderr

    assert resultado.returncode == 0, saida
    assert "1 passed" in saida and "SENTINELA" not in saida
    assert sorted(p.name for p in (projeto / "data").iterdir()) == ["salesflow.db"]
