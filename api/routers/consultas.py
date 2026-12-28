"""Consultas analíticas do banco operacional (P6.1; decisões 2, 3 e 5 da P4.1).

- `GET /api/consultas`: o catálogo (slug e título); não toca em banco algum;
- `GET /api/consultas/painel`: as quatro consultas numa ÚNICA leitura coordenada e numa
  única transação (Q3 + condição da P6): o painel nunca mistura dados de antes e de depois
  de uma promoção;
- `GET /api/consultas/{slug}`: uma consulta.

As rotas que leem o operacional seguem a P4.6 (`api.disponibilidade`): primeiro a porta
(`exigir_operacional_disponivel`, só app_meta), depois a `leitura_coordenada` (lock de
leitura, revalidação, `mode=ro`, transação única, prazo). Dentro da leitura, o esquema é
conferido (tabela `vendas` e as quatro colunas) ANTES das consultas. O slug é conferido
antes da porta: slug desconhecido é 404 mesmo durante uma promoção. Funções síncronas
(threadpool), como as demais rotas que usam o SQLite.

Resposta de uma consulta (Q1): `{slug, titulo, dados}`; `dados` depende do slug (ver
`api.consultas`). O painel: `{consultas: [...]}`, na ordem do catálogo.

| HTTP | Código | Quando |
|------|--------|--------|
| 200  | —      | consulta feita |
| 503  | `servico_indisponivel` | (também no catálogo) a aplicação ainda não subiu (Retry-After) |
| 404  | `consulta_nao_encontrada` | slug fora do catálogo (o slug pedido não é ecoado) |
| 503  | `servico_indisponivel` | antes da subida; coordenação ou operacional impossíveis de conferir; leitura além do prazo (Retry-After) |
| 503  | `recuperacao_pendente` | promoção interrompida aguardando recuperação |
| 503  | `promocao_em_andamento` | uma promoção pode estar escrevendo (Retry-After) |
| 503  | `operacional_ausente` | ainda não há banco operacional |
| 503  | `banco_ocupado` | app_meta ocupado (Retry-After) |
| 503  | `esquema_invalido` | falta a tabela `vendas` ou uma das colunas necessárias |
| 500  | `erro_interno` | qualquer outro erro (sem detalhes; o detalhe vai para o log) |
"""
import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from api.consultas import EsquemaInvalido, conferir_esquema, executar
from api.disponibilidade import exigir_operacional_disponivel, leitura_coordenada
from api.routers.uploads import RETRY_AFTER_S, _erro

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["consultas"])


# --- modelos de resposta ------------------------------------------------------------------

class ItemCatalogo(BaseModel):
    slug: str
    titulo: str


class RespostaCatalogo(BaseModel):
    consultas: list[ItemCatalogo]


class FaturamentoCidade(BaseModel):
    cidade: str
    faturamento_total: float


class ProdutoVendido(BaseModel):
    nome_produto: str
    total_vendido: int


class RespostaConsulta(BaseModel):
    slug: str
    titulo: str
    dados: int | float | list[FaturamentoCidade] | list[ProdutoVendido]


class RespostaPainel(BaseModel):
    consultas: list[RespostaConsulta]


# --- auxiliares ---------------------------------------------------------------------------

def _catalogo(request):
    """O catálogo carregado na subida; antes dela (ou sem lifespan), 503."""
    catalogo = request.app.state.consultas
    if catalogo is None:
        raise _erro(503, "servico_indisponivel", "a aplicação ainda não está pronta; tente novamente",
                    headers={"Retry-After": RETRY_AFTER_S})
    return catalogo


def _resposta(consulta, dados):
    return RespostaConsulta(slug=consulta.slug, titulo=consulta.titulo, dados=dados)


def _ler(request, consultas):
    """As consultas dadas numa única leitura coordenada (e transação), com o esquema
    conferido antes. Devolve as respostas na mesma ordem."""
    exigir_operacional_disponivel(request)
    try:
        with leitura_coordenada(request) as conn:
            conferir_esquema(conn)
            return [_resposta(c, executar(conn, c)) for c in consultas]
    except HTTPException:
        raise
    except EsquemaInvalido as erro:
        logger.error("consulta recusada: esquema do operacional inválido: %s", erro)
        raise _erro(503, "esquema_invalido",
                    "o banco operacional não tem a estrutura esperada; a consulta não pode ser atendida") from erro
    except Exception as erro:
        logger.exception("consulta ao operacional falhou")
        raise _erro(500, "erro_interno", "erro interno ao consultar os dados") from erro


# --- endpoints ----------------------------------------------------------------------------

@router.get("/consultas", response_model=RespostaCatalogo, summary="Catálogo das consultas")
def listar(request: Request):
    """Os slugs e títulos das consultas disponíveis (carregados na subida). Não acessa banco algum."""
    return RespostaCatalogo(consultas=[ItemCatalogo(slug=c.slug, titulo=c.titulo)
                                       for c in _catalogo(request).values()])


# declarada ANTES de `/consultas/{slug}`: "painel" não é um slug
@router.get("/consultas/painel", response_model=RespostaPainel, summary="As quatro consultas de uma vez")
def painel(request: Request):
    """As quatro consultas numa única leitura coordenada: todas veem a mesma versão do banco."""
    return RespostaPainel(consultas=_ler(request, list(_catalogo(request).values())))


@router.get("/consultas/{slug}", response_model=RespostaConsulta, summary="Uma consulta")
def consultar(slug: str, request: Request):
    """Uma consulta pelo slug fixo."""
    consulta = _catalogo(request).get(slug)
    if consulta is None:
        raise _erro(404, "consulta_nao_encontrada", "consulta não encontrada")
    return _ler(request, [consulta])[0]
