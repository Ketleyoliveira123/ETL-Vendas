import sqlite3
from contextlib import closing
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "salesflow.db"
QUERIES_PATH = Path(__file__).resolve().parent / "queries.sql"


def carregar_consultas(caminho=QUERIES_PATH):
    """Lê queries.sql: cada consulta é precedida por um comentário '-- Título'."""
    consultas = {}
    titulo = None
    for linha in Path(caminho).read_text(encoding="utf-8").splitlines():
        if linha.startswith("--"):
            titulo = linha[2:].strip()
            consultas[titulo] = ""
        elif titulo:
            consultas[titulo] += linha + "\n"
    return consultas


def executar_consultas(db_path=DB_PATH):
    """Executa as consultas SÓ LENDO o banco (`mode=ro`: nunca o cria se faltar), numa única
    transação (todas as consultas veem a mesma versão) e sempre fecha a conexão.

    Fica fora da coordenação de leitura da API: não rodar com a API ou o ETL ativos.
    """
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.execute("BEGIN")
        try:
            for titulo, sql in carregar_consultas().items():
                print(f"\n--- {titulo} ---")
                for linha in conn.execute(sql).fetchall():
                    print(linha)
        finally:
            conn.rollback()


if __name__ == "__main__":
    executar_consultas()
