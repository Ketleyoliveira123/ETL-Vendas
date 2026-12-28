"""Execuções do ETL: consulta (P5.1) e início assíncrono (P5.4, D1).

- `GET /api/execucoes/{id}`: a execução pelo id;
- `GET /api/uploads/{id}/execucao`: a execução de um upload (no máximo uma, pelo UNIQUE
  do esquema), para quem não tem o id da execução;
- `POST /api/uploads/{id}/execucao`: cria a execução e entrega ao trabalhador (ver a tabela
  do início, abaixo da tabela das consultas).

As duas rotas só leem o app_meta (um SELECT, sem transação de escrita) e conferem
`app.state.meta` ANTES de consultar o banco: antes da subida, a conexão criaria um
app_meta vazio.

Resposta: campos opcionais só aparecem preenchidos (como nos uploads). `interrompida` é
sempre enviado: true quando a execução está `processando` sem trava de execução válida,
isto é, à espera da recuperação (subida ou próxima aquisição da trava).

Erros (D6): o texto gravado em `mensagem_erro` NUNCA é exposto (pode conter caminhos e
exceções). `codigo_erro` e `mensagem` vêm só dos campos estruturados (`tipo_erro` e
`banco_restaurado`), por uma tabela fixa (`erro_seguro`); o texto nunca é interpretado.

| HTTP | Código | Quando |
|------|--------|--------|
| 200  | —      | execução encontrada |
| 404  | `execucao_nao_encontrada` | id inexistente ou fora do formato; upload sem execução |
| 404  | `upload_nao_encontrado` | (só na rota por upload) upload inexistente ou fora do formato |
| 503  | `servico_indisponivel` | a aplicação ainda não subiu (Retry-After) |
| 503  | `banco_ocupado` | banco de metadados ocupado (Retry-After) |
| 500  | `erro_interno` | erro do banco ou inesperado (sem detalhes; o detalhe vai para o log) |

Início (`POST /api/uploads/{id}/execucao`, D1): responde 202 assim que a execução está
criada e o trabalhador iniciado; o andamento se acompanha pelo GET (`Location`). O corpo do
202 é montado só com o que já se sabe: nenhuma leitura do banco depois do commit. Função
síncrona (threadpool), como a pré-validação.

| HTTP | Código | Quando | Upload depois |
|------|--------|--------|---------------|
| 202  | —      | execução criada e trabalhador iniciado (`Location`) | consumido (D2) |
| 404  | `upload_nao_encontrado` | upload inexistente ou fora do formato | sem mudança |
| 409  | `execucao_existente` | o upload já tem execução (`execucao_id` no detail, `Location`) | sem mudança |
| 409  | `estado_invalido` | upload fora de `pre_validada` | sem mudança |
| 409  | `operacao_em_andamento` | outra operação segura a trava (Retry-After) | sem mudança |
| 409  | `arquivos_alterados` | os arquivos armazenados não conferem (pré-checagem) | sem mudança |
| 503  | `servico_indisponivel` | a aplicação ainda não subiu (Retry-After) | sem mudança |
| 503  | `servico_encerrando` | o encerramento já começou (Retry-After) | sem mudança |
| 503  | `recuperacao_pendente` | há execução anterior aguardando recuperação | sem mudança |
| 503  | `banco_ocupado` | banco de metadados ocupado (Retry-After) | sem mudança |
| 507  | `espaco_insuficiente` | conferência de disco 1 | sem mudança |
| 500  | `execucao_nao_iniciada` | criada, mas o trabalhador não subiu; `falhou` gravado e trava liberada (`Location`) | consumido, `falhou` |
| 500  | `execucao_nao_iniciada_pendente` | idem, mas o registro da falha não foi confirmado: aguarda a recuperação (`Location`) | consumido |
| 500  | `erro_interno` | qualquer outro erro (sem detalhes) | sem mudança |
"""
import logging
import sqlite3

from fastapi import APIRouter, Request
from pydantic import BaseModel
from starlette.responses import JSONResponse

from api.execucao import ExecucaoExistente, iniciar_execucao
from api.meta.execucoes import NaoEncontrado, RecuperacaoPendente, consultar_execucao, consultar_execucao_do_upload
from api.meta.repositorio import TransicaoInvalida
from api.meta.trava import TravaOcupada
from api.pre_validacao import ArquivosAlterados, EspacoInsuficiente
from api.routers.uploads import (
    RETRY_AFTER_S,
    _banco_ocupado,
    _data,
    _data_opcional,
    _detalhe,
    _erro,
    _erro_banco_ocupado,
)
from api.trabalhador_execucao import Encerrando, TrabalhadorNaoIniciado

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["execucoes"])


# --- erros seguros (D6) -------------------------------------------------------------------

FALHA_DADOS = ("falha_dados", "os dados do upload foram recusados durante a execução")
FALHA_TECNICA = ("falha_tecnica",
                 "a execução falhou por um problema técnico; não há confirmação de restauração "
                 "do banco operacional")
FALHA_TECNICA_RESTAURADO = (
    "falha_tecnica_banco_restaurado",
    "a execução falhou por um problema técnico; o banco operacional consta como restaurado ao "
    "estado anterior, por restauração automática ou por resolução manual registrada (a consulta "
    "não distingue as duas)",
)
FALHA_INTERVENCAO_MANUAL = ("falha_tecnica_intervencao_manual",
                            "a execução falhou por um problema técnico e o banco operacional não foi "
                            "restaurado; é necessária verificação manual")


def erro_seguro(execucao):
    """`(codigo_erro, mensagem)` de uma execução `falhou`; `(None, None)` nos demais estados.

    Só usa campos estruturados. A restauração tem precedência sobre o tipo do erro:
    - `banco_restaurado = 1` → restaurado (automática ou declaração manual: o banco não
      guarda a diferença em campo estruturado);
    - `banco_restaurado = 0` → intervenção manual (o esquema aceita; o código atual não grava);
    - NULL + `dados` → falha de dados; NULL + `tecnico` → técnica, sem confirmação de nada.
    """
    if execucao.estado != "falhou":
        return None, None
    if execucao.banco_restaurado == 1:
        return FALHA_TECNICA_RESTAURADO
    if execucao.banco_restaurado == 0:
        return FALHA_INTERVENCAO_MANUAL
    if execucao.tipo_erro == "dados":
        return FALHA_DADOS
    return FALHA_TECNICA


# --- modelo de resposta -------------------------------------------------------------------

class RespostaExecucao(BaseModel):
    """Campos opcionais só aparecem preenchidos: as rotas usam `exclude_none`."""
    id: str
    upload_id: str
    estado: str
    etapa: str
    iniciado_em: str
    atualizado_em: str
    interrompida: bool
    finalizado_em: str | None = None
    lidas: int | None = None
    aprovadas: int | None = None
    rejeitadas: int | None = None
    integradas: int | None = None
    carregadas: int | None = None
    tipo_erro: str | None = None
    banco_restaurado: bool | None = None
    codigo_erro: str | None = None
    mensagem: str | None = None


def _resposta(consulta):
    execucao = consulta.execucao
    codigo_erro, mensagem = erro_seguro(execucao)
    return RespostaExecucao(
        id=execucao.id,
        upload_id=execucao.upload_id,
        estado=execucao.estado,
        etapa=execucao.etapa,
        iniciado_em=_data(execucao.iniciado_em),
        atualizado_em=_data(execucao.atualizado_em),
        interrompida=consulta.interrompida,
        finalizado_em=_data_opcional(execucao.finalizado_em),
        lidas=execucao.lidas,
        aprovadas=execucao.aprovadas,
        rejeitadas=execucao.rejeitadas,
        integradas=execucao.integradas,
        carregadas=execucao.carregadas,
        tipo_erro=execucao.tipo_erro,
        banco_restaurado=None if execucao.banco_restaurado is None else execucao.banco_restaurado == 1,
        codigo_erro=codigo_erro,
        mensagem=mensagem,
    )


# --- endpoints ----------------------------------------------------------------------------

def _exigir_meta(request):
    """Antes de qualquer acesso ao banco: sem a subida, não há app_meta inicializado."""
    if request.app.state.meta is None:
        raise _erro(503, "servico_indisponivel", "a aplicação ainda não está pronta; tente novamente",
                    headers={"Retry-After": RETRY_AFTER_S})


def _consultar(funcao, request, identificador):
    """Chama a consulta e traduz erros do banco. `NaoEncontrado` passa para a rota."""
    _exigir_meta(request)
    try:
        return funcao(request.app.state.settings, identificador)
    except NaoEncontrado:
        raise
    except sqlite3.Error as erro:
        if _banco_ocupado(erro):
            logger.warning("consulta de execução: banco de metadados ocupado: %s", erro)
            raise _erro_banco_ocupado()
        logger.exception("consulta de execução: erro do banco de metadados")
        raise _erro(500, "erro_interno", "erro interno ao consultar a execução")
    except Exception:
        logger.exception("consulta de execução: erro inesperado")
        raise _erro(500, "erro_interno", "erro interno ao consultar a execução")


def _execucao_nao_encontrada():
    return _erro(404, "execucao_nao_encontrada", "execução não encontrada")


@router.get("/execucoes/{execucao_id}", response_model=RespostaExecucao, response_model_exclude_none=True,
            summary="Situação de uma execução do ETL")
def obter_execucao(execucao_id: str, request: Request):
    """Função síncrona de propósito: o FastAPI a executa numa thread, fora do event loop."""
    try:
        consulta = _consultar(consultar_execucao, request, execucao_id)
    except NaoEncontrado:
        raise _execucao_nao_encontrada()
    return _resposta(consulta)


@router.get("/uploads/{upload_id}/execucao", response_model=RespostaExecucao,
            response_model_exclude_none=True, summary="Situação da execução de um upload")
def obter_execucao_do_upload(upload_id: str, request: Request):
    """404 `upload_nao_encontrado` sem o upload; 404 `execucao_nao_encontrada` sem execução."""
    try:
        consulta = _consultar(consultar_execucao_do_upload, request, upload_id)
    except NaoEncontrado:
        raise _erro(404, "upload_nao_encontrado", "upload não encontrado")
    if consulta is None:
        raise _execucao_nao_encontrada()
    return _resposta(consulta)


# --- início (P5.4) ------------------------------------------------------------------------

class RespostaExecucaoAceita(BaseModel):
    """Corpo do 202: só o que já se sabe, sem reler o banco (o andamento vem do GET)."""
    id: str
    upload_id: str
    estado: str


def _caminho_execucao(execucao_id):
    return f"{router.prefix}/execucoes/{execucao_id}"


def _nao_iniciada(erro):
    """A execução existe, mas o trabalhador não subiu. O código diz se a falha foi confirmada."""
    if erro.desfecho.motivo == "falha_tecnica":
        codigo, mensagem = ("execucao_nao_iniciada",
                            "a execução foi criada, mas não pôde ser iniciada; ela foi registrada como falha")
    else:
        codigo, mensagem = ("execucao_nao_iniciada_pendente",
                            "a execução foi criada, mas não pôde ser iniciada e o registro da falha não foi "
                            "confirmado; ela aguarda a recuperação automática")
    return JSONResponse({"detail": {**_detalhe(codigo, mensagem), "execucao_id": erro.execucao_id}},
                        status_code=500, headers={"Location": _caminho_execucao(erro.execucao_id)})


def _iniciar(request, upload_id):
    """Admite, cria a execução e lança o trabalhador. Devolve `ExecucaoIniciada`.

    `iniciar_execucao` e `lancar` ficam DENTRO do mesmo `admitir()`: o encerramento espera
    os inícios em andamento, e uma execução criada sempre recebe o seu trabalhador.
    """
    _exigir_meta(request)
    meta = request.app.state.meta
    gerenciador = request.app.state.execucoes
    if gerenciador is None:
        raise _erro(503, "servico_indisponivel", "a aplicação ainda não está pronta; tente novamente",
                    headers={"Retry-After": RETRY_AFTER_S})
    try:
        with gerenciador.admitir():
            iniciada = iniciar_execucao(request.app.state.settings, upload_id, instancia=meta.instancia,
                                        restaurador=request.app.state.restaurador)
            gerenciador.lancar(iniciada)
            return iniciada
    except TrabalhadorNaoIniciado:
        raise
    except Encerrando:
        raise _erro(503, "servico_encerrando",
                    "a aplicação está encerrando e não aceita novas execuções; tente novamente",
                    headers={"Retry-After": RETRY_AFTER_S})
    except NaoEncontrado:
        raise _erro(404, "upload_nao_encontrado", "upload não encontrado")
    except ExecucaoExistente as erro:
        raise _ExecucaoExistenteHttp(erro.execucao_id)
    except TransicaoInvalida:
        raise _erro(409, "estado_invalido", "o upload não está pré-validado; consulte o estado atual")
    except TravaOcupada:
        raise _erro(409, "operacao_em_andamento", "outra operação está em andamento; tente novamente em instantes",
                    headers={"Retry-After": RETRY_AFTER_S})
    except ArquivosAlterados as erro:
        logger.error("execução do upload %s: arquivos alterados no armazenamento: %s", upload_id, erro)
        raise _erro(409, "arquivos_alterados", "os arquivos armazenados não conferem com os registrados no upload")
    except RecuperacaoPendente as erro:
        logger.error("execução do upload %s: recuperação pendente: %s", upload_id, erro)
        raise _erro(503, "recuperacao_pendente",
                    "há uma execução anterior aguardando recuperação; a operação não pode começar")
    except EspacoInsuficiente as erro:
        logger.error("execução do upload %s: %s", upload_id, erro)
        raise _erro(507, "espaco_insuficiente", "não há espaço em disco suficiente para executar o upload")
    except sqlite3.Error as erro:
        if _banco_ocupado(erro):
            logger.warning("execução do upload %s: banco de metadados ocupado: %s", upload_id, erro)
            raise _erro_banco_ocupado()
        logger.exception("execução do upload %s: erro do banco de metadados", upload_id)
        raise _erro(500, "erro_interno", "erro interno ao iniciar a execução; o upload não foi alterado")
    except Exception:
        logger.exception("execução do upload %s: erro inesperado", upload_id)
        raise _erro(500, "erro_interno", "erro interno ao iniciar a execução; o upload não foi alterado")


class _ExecucaoExistenteHttp(Exception):
    def __init__(self, execucao_id):
        self.execucao_id = execucao_id


@router.post("/uploads/{upload_id}/execucao", status_code=202, response_model=RespostaExecucaoAceita,
             summary="Inicia a execução do ETL de um upload pré-validado")
def iniciar(upload_id: str, request: Request):
    """Função síncrona de propósito: o FastAPI a executa numa thread, fora do event loop."""
    try:
        iniciada = _iniciar(request, upload_id)
    except TrabalhadorNaoIniciado as erro:
        return _nao_iniciada(erro)
    except _ExecucaoExistenteHttp as erro:
        return JSONResponse(
            {"detail": {**_detalhe("execucao_existente",
                                   "o upload já tem uma execução; para executar de novo, envie um novo upload"),
                        "execucao_id": erro.execucao_id}},
            status_code=409, headers={"Location": _caminho_execucao(erro.execucao_id)})
    corpo = RespostaExecucaoAceita(id=iniciada.execucao_id, upload_id=iniciada.upload_id, estado="processando")
    return JSONResponse(corpo.model_dump(), status_code=202,
                        headers={"Location": _caminho_execucao(iniciada.execucao_id)})
