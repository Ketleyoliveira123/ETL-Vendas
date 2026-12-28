"""Fixtures compartilhadas dos testes e sentinela dos dados reais.

As importações da API ficam dentro das fixtures: assim, os testes do ETL
(test_etl.py) continuam sendo coletados mesmo se a API tiver algum problema.
Nenhuma fixture executa o ETL nem toca no data/ real. A fixture `client` sobe a
aplicação (lifespan): isso cria e inicializa o app_meta.db DENTRO do tmp_path do
teste (Etapa 9.2); `settings_tmp` sozinha não cria nada.

Sentinela (P4.2, Etapa 9.1): no início da sessão, tira um retrato do diretório
real `data/` só com `os.stat` (nunca abre arquivos nem bancos); no fim, compara
com um novo retrato e falha a sessão se algo mudou.
"""
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

import pytest

# --- sentinela dos dados reais ------------------------------------------------------------

# Caminho fixo, calculado a partir deste arquivo: não usa Settings nem SALESFLOW_DATA_DIR,
# para que nenhuma configuração consiga desviar a vigilância para outro diretório.
DATA_REAL = Path(__file__).resolve().parent.parent / "data"


@dataclass(frozen=True)
class Retrato:
    """Estado do primeiro nível de um diretório, obtido só com `os.stat`.

    `itens` é a listagem de primeiro nível (nomes, ordenados). `entradas` guarda, por
    nome, `(tipo, tamanho, mtime_ns, inode)`. Subpastas entram pelo próprio stat: o
    conteúdo delas não é listado (ex.: data/raw/ não é percorrido).
    """
    diretorio: Path
    existe: bool
    itens: tuple = ()
    entradas: dict = field(default_factory=dict)


def _tipo(info):
    if stat.S_ISDIR(info.st_mode):
        return "pasta"
    if stat.S_ISREG(info.st_mode):
        return "arquivo"
    return "outro"


def retratar_diretorio(diretorio):
    """Retrato do primeiro nível de `diretorio`. Não abre nenhum arquivo."""
    diretorio = Path(diretorio)
    try:
        nomes = sorted(os.listdir(diretorio))
    except FileNotFoundError:
        return Retrato(diretorio, existe=False)

    entradas = {}
    for nome in nomes:
        try:
            # os.stat por caminho (e não DirEntry.stat): no Windows só assim vem o inode
            info = os.stat(diretorio / nome, follow_symlinks=False)
        except FileNotFoundError:  # sumiu entre a listagem e o stat
            continue
        entradas[nome] = (_tipo(info), info.st_size, info.st_mtime_ns, info.st_ino)
    return Retrato(diretorio, existe=True, itens=tuple(sorted(entradas)), entradas=entradas)


def comparar_retratos(antes, depois):
    """Lista legível das diferenças entre dois retratos do mesmo diretório ([] = igual)."""
    if antes.existe != depois.existe:
        return [f"o diretório passou de {'existente' if antes.existe else 'ausente'} para "
                f"{'existente' if depois.existe else 'ausente'}"]

    diferencas = []
    if antes.itens != depois.itens:
        diferencas.append(f"listagem de primeiro nível mudou: {list(antes.itens)} -> {list(depois.itens)}")
    for nome in sorted(set(depois.entradas) - set(antes.entradas)):
        tipo, tamanho, _, _ = depois.entradas[nome]
        diferencas.append(f"criado: {nome} ({tipo}, {tamanho} bytes)")
    for nome in sorted(set(antes.entradas) - set(depois.entradas)):
        tipo, tamanho, _, _ = antes.entradas[nome]
        diferencas.append(f"removido: {nome} ({tipo}, {tamanho} bytes)")
    for nome in sorted(set(antes.entradas) & set(depois.entradas)):
        if antes.entradas[nome] != depois.entradas[nome]:
            rotulos = ("tipo", "tamanho", "mtime_ns", "inode")
            mudancas = [f"{rotulo} {a} -> {d}" for rotulo, a, d
                        in zip(rotulos, antes.entradas[nome], depois.entradas[nome]) if a != d]
            diferencas.append(f"alterado: {nome} ({'; '.join(mudancas)})")
    return diferencas


def mensagem_sentinela(diretorio, diferencas):
    linhas = "\n".join(f"  - {d}" for d in diferencas)
    return (f"SENTINELA: o diretório de dados real {diretorio} mudou durante os testes.\n"
            f"{linhas}\n"
            "Algum teste usou o data/ real em vez de um diretório temporário.")


_RETRATO_INICIAL = pytest.StashKey[Retrato]()


def pytest_sessionstart(session):
    """Retrato inicial antes da coleta: cobre também o que for feito ao importar os testes."""
    session.config.stash[_RETRATO_INICIAL] = retratar_diretorio(DATA_REAL)


@pytest.fixture(scope="session", autouse=True)
def sentinela_dados_reais(request):
    """Ao fim da sessão, compara o data/ real com o retrato inicial; diferença = ERROR."""
    yield
    antes = request.config.stash.get(_RETRATO_INICIAL, None)
    if antes is None:
        pytest.fail("SENTINELA: o retrato inicial do data/ real não foi tirado", pytrace=False)
    diferencas = comparar_retratos(antes, retratar_diretorio(DATA_REAL))
    if diferencas:
        pytest.fail(mensagem_sentinela(DATA_REAL, diferencas), pytrace=False)


# --- fixtures da API -------------------------------------------------------------------------

@pytest.fixture
def settings_tmp(tmp_path, monkeypatch):
    """Configuração com todos os caminhos de dados dentro de `tmp_path`.

    Remove SALESFLOW_DATA_DIR do ambiente: como a variável tem precedência sobre
    `para_diretorio()`, uma variável definida na máquina faria o teste usar
    um diretório de dados real.
    """
    from api.config import ENV_DATA_DIR, Settings

    monkeypatch.delenv(ENV_DATA_DIR, raising=False)
    return Settings.para_diretorio(tmp_path)


@pytest.fixture
def client(settings_tmp):
    """TestClient da aplicação montada com `settings_tmp`, fechado ao fim do teste."""
    from fastapi.testclient import TestClient

    from api.main import create_app

    with TestClient(create_app(settings_tmp)) as test_client:
        yield test_client
