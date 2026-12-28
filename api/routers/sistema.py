"""Endpoints de sistema.

- `/api/ping` só indica que a aplicação está respondendo (liveness). Ele NÃO verifica banco,
  arquivos ou ETL;
- `/api/saude` (P6.2, decisão 4 da P4.1) é o health check de PRONTIDÃO (readiness): diz se o
  serviço pode atender consultas agora. Durante cada promoção ele responde 503 por alguns
  instantes; por isso NUNCA deve ser usado para reiniciar o processo (um reinício no meio da
  promoção perde a execução). Para "o processo está vivo?", use o `/api/ping`.

Verificações de `/api/saude`, em ordem; na primeira falha, as seguintes ficam
`nao_verificado` (Q2):

| # | nome                   | confere                                                   | códigos se falhar |
|---|------------------------|-----------------------------------------------------------|-------------------|
| 1 | `aplicacao`            | a subida terminou (metadados e catálogo publicados)       | `servico_indisponivel` |
| 2 | `metadados`            | a situação do operacional pode ser lida no app_meta        | `banco_ocupado`, `servico_indisponivel` |
| 3 | `situacao_operacional` | nenhuma promoção em curso ou pendente (porta e revalidação com o lock) | `promocao_em_andamento`, `recuperacao_pendente`, `banco_ocupado`, `servico_indisponivel` |
| 4 | `conexao_operacional`  | o operacional existe, abre `mode=ro` e responde `SELECT 1`  | `operacional_ausente`, `servico_indisponivel` |
| 5 | `tabela_vendas`        | a tabela `vendas` existe                                   | `esquema_invalido` |
| 6 | `colunas_vendas`       | as quatro colunas que as consultas usam existem           | `esquema_invalido` |

2 e 3 são a porta da P4.6 (só app_meta, SEM o lock de leitura). 4, 5 e 6 acontecem dentro de
UMA única `leitura_coordenada`: mesma conexão, mesma transação, lock de leitura segurado do
começo ao fim. A falha de cada etapa é atribuída pela `fase` que `api.disponibilidade` marca
na exceção; a revalidação da situação dentro da leitura conta como `situacao_operacional`, e
uma escrita segurando o lock também. A saúde só lê: não cria bancos, não recupera, não
restaura e não roda `integrity_check`.

Respostas (Q1, Q3), sempre com `Cache-Control: no-store`:
- 200 `{"status": "ok", "verificacoes": [{"nome", "status": "ok"}, ...]}`;
- 503 `{"detail": {"codigo", "mensagem", "verificacoes": [...]}}`, o mesmo envelope dos demais
  erros, com `codigo`/`mensagem` da primeira falha e cada verificação como `ok`, `falhou`
  (com `codigo`) ou `nao_verificado`; `Retry-After` quando o código o usa. Nunca caminhos,
  exceções ou traceback: o detalhe técnico vai para o log.
"""
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from api import __version__
from api import disponibilidade
from api.consultas import diagnosticar_esquema
from api.routers.uploads import RETRY_AFTER_S

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["sistema"])

VERIFICACOES = ("aplicacao", "metadados", "situacao_operacional", "conexao_operacional",
                "tabela_vendas", "colunas_vendas")
SEM_CACHE = {"Cache-Control": "no-store"}

# fase marcada por `api.disponibilidade` → verificação a que a falha pertence
_VERIFICACAO_DA_FASE = {
    disponibilidade.FASE_METADADOS: "metadados",
    disponibilidade.FASE_SITUACAO: "situacao_operacional",
    disponibilidade.FASE_LOCK: "situacao_operacional",           # uma escrita segura o lock
    disponibilidade.FASE_REVALIDACAO: "situacao_operacional",    # condição 2 da P6.2
    disponibilidade.FASE_COORDENACAO: "conexao_operacional",
    disponibilidade.FASE_ABERTURA: "conexao_operacional",
}

MENSAGEM_INDISPONIVEL = "a aplicação não pode atender agora; tente novamente"
MENSAGEM_ESQUEMA = "o banco operacional não tem a estrutura esperada"


class RespostaPing(BaseModel):
    status: str
    versao: str


class Verificacao(BaseModel):
    nome: str
    status: Literal["ok", "falhou", "nao_verificado"]
    codigo: str | None = None


class RespostaSaude(BaseModel):
    status: Literal["ok"]
    verificacoes: list[Verificacao]


@router.get("/ping", response_model=RespostaPing, summary="Disponibilidade da aplicação")
def ping():
    """Confirma que a API está no ar. Não substitui o health check."""
    return RespostaPing(status="ok", versao=__version__)


# --- /api/saude -------------------------------------------------------------------------------

class _Falha(Exception):
    """A primeira verificação que falhou (uso interno)."""

    def __init__(self, nome, codigo, mensagem, headers=None):
        super().__init__(codigo)
        self.nome, self.codigo, self.mensagem, self.headers = nome, codigo, mensagem, headers


def _da_excecao(nome, erro):
    """`_Falha` a partir de uma `HTTPException` segura de `api.disponibilidade`."""
    return _Falha(nome, erro.detail["codigo"], erro.detail["mensagem"], erro.headers)


def _indisponivel(nome):
    return _Falha(nome, "servico_indisponivel", MENSAGEM_INDISPONIVEL, {"Retry-After": RETRY_AFTER_S})


def _verificar(request):
    """Roda as verificações em ordem; levanta `_Falha` na primeira falha. Como a ordem é
    estrita, a falha na verificação N implica que as anteriores passaram. Uma verificação já
    aprovada pela porta pode falhar depois: a revalidação dentro da leitura reprova
    `situacao_operacional` (condição 2)."""
    # 1. subida
    if request.app.state.meta is None or getattr(request.app.state, "consultas", None) is None:
        raise _indisponivel("aplicacao")

    # 2 e 3. a porta (só app_meta, sem o lock de leitura)
    try:
        disponibilidade.exigir_operacional_disponivel(request)
    except HTTPException as erro:
        raise _da_excecao(_VERIFICACAO_DA_FASE.get(getattr(erro, "fase", None), "metadados"), erro) from erro

    # 4, 5 e 6. UMA leitura coordenada: mesma conexão, transação e posse do lock
    etapa = "conexao_operacional"
    try:
        with disponibilidade.leitura_coordenada(request) as conn:
            if conn.execute("SELECT 1").fetchone() != (1,):
                raise _indisponivel(etapa)
            etapa = "tabela_vendas"
            diagnostico = diagnosticar_esquema(conn)
            if not diagnostico.tabela:
                logger.error("saúde: a tabela vendas não existe no operacional")
                raise _Falha(etapa, "esquema_invalido", MENSAGEM_ESQUEMA)
            etapa = "colunas_vendas"
            if diagnostico.faltando:
                logger.error("saúde: faltam colunas em vendas: %s", list(diagnostico.faltando))
                raise _Falha(etapa, "esquema_invalido", MENSAGEM_ESQUEMA)
    except _Falha:
        raise
    except HTTPException as erro:
        # fase fora do mapa (`leitura`: prazo estourado) → a verificação em curso
        raise _da_excecao(_VERIFICACAO_DA_FASE.get(getattr(erro, "fase", None), etapa), erro) from erro
    except Exception as erro:
        logger.exception("saúde: a verificação %s falhou", etapa)
        raise _indisponivel(etapa) from erro


def _verificacoes(falha=None):
    """Sem falha: todas ok. Com falha: as anteriores ok, a dela falhou, as seguintes nao_verificado."""
    if falha is None:
        return [Verificacao(nome=nome, status="ok") for nome in VERIFICACOES]
    i = VERIFICACOES.index(falha.nome)
    return ([Verificacao(nome=nome, status="ok") for nome in VERIFICACOES[:i]]
            + [Verificacao(nome=falha.nome, status="falhou", codigo=falha.codigo)]
            + [Verificacao(nome=nome, status="nao_verificado") for nome in VERIFICACOES[i + 1:]])


@router.get("/saude", response_model=RespostaSaude, response_model_exclude_none=True,
            summary="Prontidão do serviço (readiness)",
            responses={503: {"description": "alguma verificação falhou (`detail.verificacoes`)"}})
def saude(request: Request, response: Response):
    """Prontidão: 200 só se todas as verificações passarem; 503 na primeira falha. Não usar
    para reiniciar o processo (ver o docstring do módulo)."""
    try:
        _verificar(request)
    except _Falha as falha:
        if falha.codigo != "esquema_invalido":
            logger.warning("saúde: %s falhou (%s)", falha.nome, falha.codigo)
        verificacoes = [v.model_dump(exclude_none=True) for v in _verificacoes(falha)]
        raise HTTPException(
            status_code=503,
            detail={"codigo": falha.codigo, "mensagem": falha.mensagem, "verificacoes": verificacoes},
            headers={**(falha.headers or {}), **SEM_CACHE},
        ) from falha
    response.headers.update(SEM_CACHE)
    return RespostaSaude(status="ok", verificacoes=_verificacoes())
