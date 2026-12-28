"""Configuração centralizada de caminhos da API.

Este módulo apenas CALCULA caminhos: não cria diretórios, não abre arquivos
e não conecta a bancos. Quem precisar de um diretório ou banco deve criá-lo
explicitamente, no momento certo.

`data/raw` não faz parte da configuração de propósito: a API nunca lê nem
grava os CSVs originais (os uploads ficam isolados em `runs_dir`).
"""
import os
from dataclasses import dataclass
from pathlib import Path

ENV_DATA_DIR = "SALESFLOW_DATA_DIR"

# Raiz do projeto (pasta acima de api/), independente do diretório de trabalho
BASE_DIR = Path(__file__).resolve().parent.parent


def _normalizar(caminho):
    """Torna o caminho absoluto sem acessar o disco.

    Caminhos relativos são resolvidos a partir da raiz do projeto, e não do
    diretório de trabalho atual.
    """
    caminho = Path(caminho).expanduser()
    if not caminho.is_absolute():
        caminho = BASE_DIR / caminho
    return Path(os.path.normpath(caminho))


@dataclass(frozen=True)
class Settings:
    base_dir: Path
    data_dir: Path
    banco_operacional: Path
    banco_meta: Path
    runs_dir: Path
    backups_dir: Path
    queries_sql: Path

    @classmethod
    def padrao(cls):
        """Configuração padrão: data/ do projeto, salvo SALESFLOW_DATA_DIR."""
        return cls._montar(None)

    @classmethod
    def para_diretorio(cls, data_dir):
        """Configuração com outro diretório de dados, salvo SALESFLOW_DATA_DIR.

        Precedência: variável de ambiente > `data_dir` informado > padrão.
        """
        return cls._montar(data_dir)

    @classmethod
    def _montar(cls, data_dir):
        do_ambiente = os.environ.get(ENV_DATA_DIR, "").strip()
        if do_ambiente:
            escolhido = do_ambiente
        elif data_dir is not None:
            escolhido = data_dir
        else:
            escolhido = BASE_DIR / "data"

        data = _normalizar(escolhido)
        return cls(
            base_dir=BASE_DIR,
            data_dir=data,
            banco_operacional=data / "salesflow.db",
            banco_meta=data / "app_meta.db",
            runs_dir=data / "runs",
            backups_dir=data / "backups",
            # Sempre o arquivo original do ETL, mesmo com outro data_dir
            queries_sql=BASE_DIR / "src" / "queries.sql",
        )
