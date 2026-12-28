"""Catálogo das quatro consultas analíticas (P6.1; decisões 2, 3 e 5 da P4.1).

O SQL vem SÓ de `src/queries.sql`, lido por `src.run_queries.carregar_consultas()` (uma fonte
única: a API não copia o SQL). A API identifica cada consulta por um slug fixo, ligado ao
título do comentário `-- Título` do arquivo:

| slug                     | título no queries.sql  | `dados`                                        |
|--------------------------|------------------------|------------------------------------------------|
| `total-vendas`           | Total de vendas        | inteiro (0 sem vendas)                         |
| `faturamento-total`      | Faturamento total      | número (0 sem vendas: decisão 5)               |
| `faturamento-por-cidade` | Faturamento por cidade | lista de `{cidade, faturamento_total}`         |
| `produtos-mais-vendidos` | Produtos mais vendidos | lista de `{nome_produto, total_vendido}`       |

`carregar_catalogo(settings.queries_sql)` roda uma vez, na SUBIDA (lifespan): se o arquivo não
tiver EXATAMENTE os quatro títulos (nem mais, nem menos) ou alguma consulta vier vazia, a
aplicação não sobe (`CatalogoInvalido`). É melhor falhar cedo do que servir a consulta errada.
Não roda em `create_app`: montar a aplicação (e importar `api.main`) não importa `src/`
(contrato da P4.1, `test_importar_a_api_nao_importa_o_etl`); o import de `src.run_queries` é
tardio, dentro de `carregar_catalogo`.

Na leitura, `executar(conn, consulta)` confere as colunas devolvidas pelo SQL contra as
esperadas (uma mudança no arquivo que troque colunas vira erro, não um JSON diferente) e
monta `dados`. `conferir_esquema(conn)` confere, na MESMA transação, que a tabela `vendas`
existe com as quatro colunas que as consultas usam; senão, `EsquemaInvalido`.

Este módulo não abre conexões: quem chama entrega a conexão da `leitura_coordenada`.
`src.run_queries` só usa a stdlib e importá-lo não toca em banco algum (o caminho padrão
dele não é usado aqui).
"""
from dataclasses import dataclass

__all__ = [
    "COLUNAS_NECESSARIAS",
    "CatalogoInvalido",
    "Consulta",
    "DiagnosticoEsquema",
    "EsquemaInvalido",
    "ResultadoInesperado",
    "carregar_catalogo",
    "conferir_esquema",
    "diagnosticar_esquema",
    "executar",
]

TABELA = "vendas"
# as colunas que as quatro consultas usam (decisão 4 da P4.1; a P6.2 reaproveita)
COLUNAS_NECESSARIAS = ("quantidade", "preco_unitario", "cidade", "nome_produto")


class CatalogoInvalido(Exception):
    """`src/queries.sql` não tem exatamente as quatro consultas esperadas."""


class EsquemaInvalido(Exception):
    """A tabela `vendas` ou uma das colunas necessárias não existe no operacional."""


class ResultadoInesperado(Exception):
    """O SQL devolveu colunas ou linhas fora do formato esperado para o slug."""


@dataclass(frozen=True)
class _Definicao:
    slug: str
    titulo: str
    colunas: tuple
    forma: str          # "escalar_int", "escalar_num" ou "lista"


DEFINICOES = (
    _Definicao("total-vendas", "Total de vendas", ("total_vendas",), "escalar_int"),
    _Definicao("faturamento-total", "Faturamento total", ("faturamento_total",), "escalar_num"),
    _Definicao("faturamento-por-cidade", "Faturamento por cidade", ("cidade", "faturamento_total"), "lista"),
    _Definicao("produtos-mais-vendidos", "Produtos mais vendidos", ("nome_produto", "total_vendido"), "lista"),
)


@dataclass(frozen=True)
class Consulta:
    slug: str
    titulo: str
    sql: str
    colunas: tuple
    forma: str


def carregar_catalogo(caminho):
    """Devolve `{slug: Consulta}` na ordem de `DEFINICOES`; `CatalogoInvalido` se o arquivo
    não tiver exatamente os quatro títulos, cada um com SQL."""
    from src.run_queries import carregar_consultas   # tardio: ver o docstring do módulo

    try:
        lidas = carregar_consultas(caminho)
    except (OSError, UnicodeDecodeError) as erro:
        raise CatalogoInvalido(f"não foi possível ler as consultas: {erro}") from erro
    esperados = {d.titulo for d in DEFINICOES}
    if set(lidas) != esperados:
        raise CatalogoInvalido(f"títulos em queries.sql: {sorted(lidas)}; esperados: {sorted(esperados)}")
    catalogo = {}
    for d in DEFINICOES:
        sql = lidas[d.titulo].strip()
        if not sql:
            raise CatalogoInvalido(f"a consulta {d.titulo!r} está vazia")
        catalogo[d.slug] = Consulta(d.slug, d.titulo, sql, d.colunas, d.forma)
    return catalogo


@dataclass(frozen=True)
class DiagnosticoEsquema:
    tabela: bool          # a tabela `vendas` existe
    faltando: tuple       # colunas necessárias ausentes (vazio se a tabela não existe)


def diagnosticar_esquema(conn):
    """A regra única do esquema (consultas e health check, Q4 da P6.2): um `PRAGMA
    table_info`, na conexão (e transação) dada."""
    colunas = {linha[1] for linha in conn.execute(f"PRAGMA table_info({TABELA})").fetchall()}
    if not colunas:
        return DiagnosticoEsquema(False, ())
    return DiagnosticoEsquema(True, tuple(c for c in COLUNAS_NECESSARIAS if c not in colunas))


def conferir_esquema(conn):
    """`EsquemaInvalido` se faltar a tabela `vendas` ou uma das colunas necessárias."""
    diagnostico = diagnosticar_esquema(conn)
    if not diagnostico.tabela:
        raise EsquemaInvalido(f"a tabela {TABELA} não existe")
    if diagnostico.faltando:
        raise EsquemaInvalido(f"faltam colunas em {TABELA}: {list(diagnostico.faltando)}")


def executar(conn, consulta):
    """Roda a consulta na conexão dada e devolve `dados` no formato do slug."""
    cursor = conn.execute(consulta.sql)
    colunas = tuple(c[0] for c in cursor.description or ())
    if colunas != consulta.colunas:
        raise ResultadoInesperado(f"{consulta.slug}: colunas {colunas}, esperadas {consulta.colunas}")
    linhas = cursor.fetchall()
    if consulta.forma == "lista":
        return [dict(zip(colunas, linha)) for linha in linhas]
    if len(linhas) != 1:
        raise ResultadoInesperado(f"{consulta.slug}: {len(linhas)} linhas, esperada 1")
    valor = linhas[0][0]
    if consulta.forma == "escalar_int":
        return int(valor or 0)
    return float(valor or 0)    # SUM sem linhas é NULL: a API devolve 0 (decisão 5)
