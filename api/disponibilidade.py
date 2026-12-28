"""Porta e leitura coordenada do banco operacional (R4 em runtime, P4.5.5; coordenação, P4.6.3).

Uma rota que lê o operacional usa as DUAS peças:

    @router.get(..., dependencies=[Depends(exigir_operacional_disponivel)])
    def rota(request: Request):                      # síncrona: roda no threadpool
        with leitura_coordenada(request) as conn:
            return {...: conn.execute(...).fetchall()}   # tudo materializado DENTRO do bloco

- `exigir_operacional_disponivel` (pré-checagem, sem lock): só o app_meta. Depois que uma
  execução entra em `promocao`, as leituras novas param AQUI, sem tocar no lock de
  coordenação: é isso que deixa a escrita obter o lock exclusivo (o lock não tem
  preferência pelo escritor, P4.6.1);
- `leitura_coordenada` (P4.6.3): lock de LEITURA (`api.coordenacao_operacional`) → confere
  a situação de novo, JÁ com o lock → operacional aberto só para leitura (`mode=ro`, nunca
  cria o arquivo), numa transação única, com prazo de leitura → ao sair, fecha a conexão e
  só então solta o lock. Como promoção e restauração escrevem só com o lock EXCLUSIVO
  (P4.6.4), nenhuma leitura acontece durante elas: a corrida entre a porta e a leitura
  (P4.6) fica fechada pela revalidação sob o lock.

Respostas (formato `{"detail": {"codigo", "mensagem"}}`):

| status | codigo                  | quando                                              | Retry-After |
|--------|-------------------------|-----------------------------------------------------|-------------|
| 503    | `recuperacao_pendente`  | promoção interrompida sem restauração concluída (R4) | não         |
| 503    | `promocao_em_andamento` | uma promoção pode estar escrevendo no operacional;   | 5 s         |
|        |                         | ou a escrita segura o lock de coordenação            |             |
| 503    | `operacional_ausente`   | ainda não há banco operacional (antes da primeira    | não         |
|        |                         | execução) — só `leitura_coordenada`                  |             |
| 503    | `banco_ocupado`         | app_meta ocupado ao consultar                        | 5 s         |
| 503    | `servico_indisponivel`  | antes da subida, coordenação ou operacional          | 5 s         |
|        |                         | impossíveis de conferir, ou leitura além do prazo    |             |

Falha segura: qualquer erro ao conferir a situação FECHA a porta (503), sem detalhes na
resposta.

Fase da falha (P6.2): toda `HTTPException` daqui leva o atributo `fase`, que diz ONDE ela
nasceu, sem mudar status, código ou mensagem. Na porta: `metadados` (a situação não pôde ser
lida) ou `situacao` (lida, mas não disponível). Na `leitura_coordenada`: `lock` (a escrita
segura o lock), `coordenacao` (arquivo de coordenação inválido), `revalidacao` (a situação
conferida de novo COM o lock), `abertura` (o operacional não abriu) ou `leitura` (prazo
estourado dentro do bloco). O health check usa a fase para atribuir a falha à verificação
certa. Ficam livres, por decisão da P4.5: `/api/ping`, `POST /api/uploads` e
`GET /api/uploads/{id}` (não usam o operacional). A pré-validação já é bloqueada pela
própria aquisição da trava (`recuperacao_pendente`), que é também quem tenta recuperar.
A porta e a leitura só leem o app_meta: não recuperam nem restauram.
"""
import logging
import sqlite3
import time
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from fastapi import HTTPException, Request

from api.banco_operacional import OperacionalInconsistente, medir_stat
from api.coordenacao_operacional import CoordenacaoIndisponivel, LockIndisponivel, leitura_compartilhada
from api.meta.execucoes import situacao_do_operacional
from api.routers.uploads import RETRY_AFTER_S, _banco_ocupado, _erro, _erro_banco_ocupado

logger = logging.getLogger(__name__)

FASE_METADADOS = "metadados"
FASE_SITUACAO = "situacao"
FASE_LOCK = "lock"
FASE_COORDENACAO = "coordenacao"
FASE_REVALIDACAO = "revalidacao"
FASE_ABERTURA = "abertura"
FASE_LEITURA = "leitura"

__all__ = [
    "PRAZO_LEITURA_S",
    "PRAZO_LOCK_LEITURA_S",
    "TIMEOUT_CONSULTA_S",
    "exigir_operacional_disponivel",
    "leitura_coordenada",
]

TIMEOUT_CONSULTA_S = 1.0     # espera máxima por lock do SQLite ao consultar a situação
PRAZO_LOCK_LEITURA_S = 1.0   # espera máxima pelo lock de leitura da coordenação
PRAZO_LEITURA_S = 10.0       # duração máxima da leitura: menor que a espera da escrita pelo lock
TIMEOUT_OPERACIONAL_S = 0.1  # busy timeout da conexão de leitura (com o lock, ninguém coordenado escreve)
INSTRUCOES_POR_CONFERENCIA = 1000


def _na_fase(erro, fase):
    """Marca a `HTTPException` com a fase em que nasceu (ver o docstring do módulo)."""
    erro.fase = fase
    return erro


def _indisponivel():
    return _erro(503, "servico_indisponivel", "a aplicação não pode atender agora; tente novamente",
                 headers={"Retry-After": RETRY_AFTER_S})


def _recuperacao_pendente():
    return _erro(503, "recuperacao_pendente",
                 "o banco operacional aguarda a recuperação de uma execução interrompida; "
                 "a consulta não pode ser atendida")


def _promocao_em_andamento():
    return _erro(503, "promocao_em_andamento",
                 "uma atualização do banco operacional está em andamento; tente novamente em instantes",
                 headers={"Retry-After": RETRY_AFTER_S})


def _operacional_ausente():
    return _erro(503, "operacional_ausente",
                 "ainda não há dados carregados no banco operacional; a consulta não pode ser atendida")


def _exigir_disponivel(settings):
    """Situação SÓ pelo app_meta; levanta o 503 correspondente se não estiver disponível."""
    try:
        situacao = situacao_do_operacional(settings, timeout=TIMEOUT_CONSULTA_S)
    except Exception as erro:
        if _banco_ocupado(erro):
            raise _na_fase(_erro_banco_ocupado(), FASE_METADADOS) from erro
        logger.error("situação do banco operacional não pôde ser conferida: %r", erro)
        raise _na_fase(_indisponivel(), FASE_METADADOS) from erro

    if situacao.situacao == "disponivel":
        return
    if situacao.situacao == "recuperacao_pendente":
        logger.error("acesso ao operacional bloqueado: execução %s aguarda recuperação", situacao.execucao_id)
        raise _na_fase(_recuperacao_pendente(), FASE_SITUACAO)
    if situacao.situacao == "promocao_em_andamento":
        raise _na_fase(_promocao_em_andamento(), FASE_SITUACAO)
    logger.error("situação desconhecida do banco operacional: %r", situacao.situacao)
    raise _na_fase(_indisponivel(), FASE_SITUACAO)


def exigir_operacional_disponivel(request: Request):
    """Dependência FastAPI (síncrona: roda no threadpool). Retorna None se a rota pode seguir."""
    if request.app.state.meta is None:
        raise _indisponivel()
    _exigir_disponivel(request.app.state.settings)


def _escrita_com_o_lock(settings):
    """O lock de leitura não veio no prazo: uma escrita (promoção ou restauração) o segura.
    A situação escolhe o código; se nem ela puder ser lida, vale `promocao_em_andamento`."""
    try:
        situacao = situacao_do_operacional(settings, timeout=TIMEOUT_CONSULTA_S).situacao
    except Exception:  # noqa: BLE001 — a escrita em curso já é motivo suficiente para recusar
        situacao = None
    return _recuperacao_pendente() if situacao == "recuperacao_pendente" else _promocao_em_andamento()


def _abrir_operacional(settings):
    """Abre só para leitura, numa transação já com o lock SHARED do arquivo."""
    operacional = Path(settings.banco_operacional)
    try:
        if medir_stat(operacional) is None:
            raise _operacional_ausente()
    except OperacionalInconsistente as erro:
        logger.error("leitura recusada: %s", erro)
        raise _indisponivel() from erro
    uri = operacional.resolve().as_uri() + "?mode=ro"
    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=TIMEOUT_OPERACIONAL_S, autocommit=True)
        conn.execute("BEGIN")
        conn.execute("SELECT count(*) FROM sqlite_schema").fetchone()   # o SHARED vem aqui
        return conn
    except sqlite3.Error as erro:
        if conn is not None:
            conn.close()
        logger.error("o banco operacional não pôde ser aberto para leitura: %r", erro)
        raise _indisponivel() from erro


@contextmanager
def leitura_coordenada(request: Request):
    """Conexão SOMENTE LEITURA ao operacional, numa transação única, com o lock de leitura da
    coordenação segurado do começo ao fim. Ver o docstring do módulo.

    Levanta `HTTPException` 503 (códigos da tabela) antes de entregar a conexão. Dentro do
    bloco, uma consulta que passe de `PRAZO_LEITURA_S` é interrompida → 503
    `servico_indisponivel`. Outras exceções do bloco propagam; em todos os casos a conexão é
    fechada e o lock solto.
    """
    if request.app.state.meta is None:
        raise _indisponivel()
    settings = request.app.state.settings
    with ExitStack() as pilha:
        try:
            pilha.enter_context(leitura_compartilhada(settings, prazo_s=PRAZO_LOCK_LEITURA_S))
        except LockIndisponivel as erro:
            raise _na_fase(_escrita_com_o_lock(settings), FASE_LOCK) from erro
        except CoordenacaoIndisponivel as erro:
            logger.error("leitura recusada: coordenação indisponível: %s", erro)
            raise _na_fase(_indisponivel(), FASE_COORDENACAO) from erro

        try:
            _exigir_disponivel(settings)        # revalidação COM o lock: fecha a corrida da P4.6
        except HTTPException as erro:
            _na_fase(erro, FASE_REVALIDACAO)
            raise
        try:
            conn = _abrir_operacional(settings)
        except HTTPException as erro:
            _na_fase(erro, FASE_ABERTURA)
            raise
        try:
            prazo = time.monotonic() + PRAZO_LEITURA_S
            conn.set_progress_handler(lambda: 1 if time.monotonic() >= prazo else 0, INSTRUCOES_POR_CONFERENCIA)
            try:
                yield conn
            except sqlite3.OperationalError as erro:
                if (getattr(erro, "sqlite_errorcode", 0) or 0) & 0xFF == sqlite3.SQLITE_INTERRUPT:
                    logger.warning("leitura do operacional interrompida: passou de %s s", PRAZO_LEITURA_S)
                    raise _na_fase(_indisponivel(), FASE_LEITURA) from erro
                raise
        finally:
            with suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            conn.close()                         # fecha ANTES de soltar o lock (saída do ExitStack)
