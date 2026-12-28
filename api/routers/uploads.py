"""Endpoints de upload (P4.3.3) e o limitador de corpo da rota de envio.

- `POST /api/uploads`: recebe os três CSVs (`vendas`, `clientes`, `produtos`) em
  multipart/form-data e delega a gravação a `api.upload.gravar_upload`, numa thread;
- `GET /api/uploads/{id}`: metadados do upload e dos três arquivos;
- `POST /api/uploads/{id}/pre-validacao` (P4.4.4): pré-valida o conteúdo, síncrono
  numa thread (ver tabela própria abaixo).

As respostas de upload trazem os campos de pré-validação e de descarte só quando estão
preenchidos: um upload `recebida` continua com exatamente os campos da P4.3.

Erros seguem um formato só: `{"detail": {"codigo": ..., "mensagem": ...}}`. As
mensagens nunca trazem caminhos, exceções ou detalhes internos: isso vai para o log.
A pré-validação acrescenta chaves opcionais ao `detail` (`erros`, `avisos`, `estado`).

| HTTP | Quando |
|------|--------|
| 400  | multipart malformado, campo de texto, mais de 3 arquivos, Content-Length inválido |
| 413  | corpo acima do limite total, ou arquivo acima do limite individual |
| 415  | corpo que não é multipart/form-data |
| 422  | campo ausente, duplicado ou com outro nome; nome de arquivo inválido; arquivo vazio |
| 503  | banco de metadados ocupado (Retry-After) |
| 507  | espaço em disco insuficiente |
| 500  | falha de armazenamento, registro indeterminado ou erro inesperado |

Pré-validação (`POST /api/uploads/{id}/pre-validacao`). Falha de infraestrutura nunca
descarta o upload: só o 422 corresponde a um descarte.

| HTTP | Quando | Upload depois |
|------|--------|---------------|
| 200  | conteúdo aprovado | `pre_validada` |
| 422  | erro de conteúdo comprovado (`pre_validacao_falhou`, com `erros`) | `descartada` |
| 404  | upload inexistente ou id inválido | — |
| 409  | `estado_invalido`, `operacao_em_andamento` (Retry-After), `arquivos_alterados` | sem mudança |
| 503  | `banco_ocupado` (Retry-After), `recuperacao_pendente`, `servico_indisponivel` | sem mudança |
| 503  | `desfecho_confirmado_sem_leitura`: o desfecho JÁ foi gravado (`estado` no detail), só a releitura falhou; consulte o GET | `pre_validada` ou `descartada` |
| 507  | espaço em disco insuficiente para a área temporária | sem mudança |
| 500  | falha interna, trava perdida ou erro inesperado (sem detalhes) | sem mudança |

O ensaio pode levar ~1 minuto com o upload máximo: o proxy de produção precisa aceitar
pelo menos 120 s (ver `api.pre_validacao`).

Por que um limitador ASGI: o Starlette lê o corpo INTEIRO (arquivos em
SpooledTemporaryFile, que transborda para a pasta temporária do sistema sem limite)
antes de o endpoint rodar. Só um middleware enxerga os bytes antes do parser.
"""
import logging
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from starlette.datastructures import Headers, UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse

from api.meta.execucoes import RecuperacaoPendente
from api.meta.repositorio import TIPOS_ARQUIVO, NaoEncontrado, TransicaoInvalida, buscar_upload, listar_arquivos
from api.meta.trava import TravaOcupada, TravaPerdida
from api.pre_validacao import ArquivosAlterados, FalhaInterna
from api.pre_validacao import EspacoInsuficiente as EspacoInsuficientePreValidacao
from api.pre_validacao_upload import DesfechoConfirmadoSemLeitura, pre_validar_upload
from api.upload import (
    LIMITE_ARQUIVO,
    ArquivoGrandeDemais,
    ArquivoRecebido,
    EspacoInsuficiente,
    FalhaNoArmazenamento,
    RegistroIndeterminado,
    UploadRecusado,
    gravar_upload,
)

logger = logging.getLogger(__name__)

CAMINHO_ENVIO = "/api/uploads"
MIB = 1024 * 1024

# SQLITE_BUSY (5) e SQLITE_LOCKED (6), no código primário
_CODIGOS_OCUPADO = {5, 6}
RETRY_AFTER_S = "5"


# --- limites ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LimitesUpload:
    """Limites do upload (D2), injetáveis em `create_app(..., limites=...)`.

    - `corpo_total`: bytes do corpo HTTP inteiro (3 × 50 MiB + margem do multipart);
    - `por_arquivo`: bytes de cada CSV (o mesmo padrão de `api.upload`);
    - `margem_disco`: espaço livre exigido além do tamanho dos arquivos (D7).
    """
    corpo_total: int = 160 * MIB
    por_arquivo: int = LIMITE_ARQUIVO
    margem_disco: int = 100 * MIB

    def __post_init__(self):
        for campo in ("corpo_total", "por_arquivo", "margem_disco"):
            valor = getattr(self, campo)
            if not isinstance(valor, int) or isinstance(valor, bool) or valor < 0:
                raise ValueError(f"limite inválido em {campo}: {valor!r}")
        if self.corpo_total == 0 or self.por_arquivo == 0:
            raise ValueError("corpo_total e por_arquivo precisam ser maiores que zero")


# --- formato dos erros ------------------------------------------------------------------

def _detalhe(codigo, mensagem):
    return {"codigo": codigo, "mensagem": mensagem}


def _erro(status, codigo, mensagem, headers=None):
    return HTTPException(status_code=status, detail=_detalhe(codigo, mensagem), headers=headers)


async def _responder(scope, receive, send, status, codigo, mensagem):
    """Resposta do próprio limitador. `Connection: close`: o resto do corpo não foi lido."""
    resposta = JSONResponse({"detail": _detalhe(codigo, mensagem)}, status_code=status,
                            headers={"Connection": "close"})
    await resposta(scope, receive, send)


# --- limitador ASGI ---------------------------------------------------------------------

class _CorpoGrandeDemais(Exception):
    """Lançada dentro do `receive` quando o corpo passa do limite. Uso interno."""


class LimitadorCorpoUpload:
    """Middleware ASGI que só age em `POST /api/uploads`; as demais rotas passam direto.

    1. Content-Type diferente de multipart/form-data → 415, sem ler o corpo;
    2. Content-Length inválido → 400; acima do limite → 413, sem ler o corpo;
    3. conta os bytes que de fato chegam (chunked, Content-Length falso) e, ao passar
       do limite, interrompe a leitura e responde 413.
    Nada é acumulado aqui: cada pedaço só é contado e repassado.
    """

    def __init__(self, app, *, limite_total, caminho=CAMINHO_ENVIO):
        self.app = app
        self.limite_total = limite_total
        self.caminho = caminho

    def _alvo(self, scope):
        return (scope["type"] == "http" and scope["method"] == "POST"
                and scope["path"].rstrip("/") == self.caminho)

    async def __call__(self, scope, receive, send):
        if not self._alvo(scope):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        tipo = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if tipo != "multipart/form-data":
            await _responder(scope, receive, send, 415, "tipo_de_midia_nao_suportado",
                             "o envio deve ser multipart/form-data")
            return

        declarado = headers.get("content-length")
        if declarado is not None:
            # isascii: '²' e outros dígitos Unicode passam em isdigit(), mas int() os recusa
            if not (declarado.isascii() and declarado.strip().isdigit()):
                await _responder(scope, receive, send, 400, "content_length_invalido",
                                 "o cabeçalho Content-Length é inválido")
                return
            if int(declarado) > self.limite_total:
                await _responder(scope, receive, send, 413, "corpo_grande_demais",
                                 f"o envio passa do limite de {self.limite_total} bytes")
                return

        recebidos = 0
        resposta_iniciada = False

        async def receive_contado():
            nonlocal recebidos
            mensagem = await receive()
            if mensagem["type"] == "http.request":
                recebidos += len(mensagem.get("body", b""))
                if recebidos > self.limite_total:
                    raise _CorpoGrandeDemais()
            return mensagem

        async def send_observado(mensagem):
            nonlocal resposta_iniciada
            if mensagem["type"] == "http.response.start":
                resposta_iniciada = True
            await send(mensagem)

        try:
            await self.app(scope, receive_contado, send_observado)
        except _CorpoGrandeDemais:
            if resposta_iniciada:
                raise
            logger.warning("upload recusado: corpo passou de %d bytes durante a leitura", self.limite_total)
            await _responder(scope, receive, send, 413, "corpo_grande_demais",
                             f"o envio passa do limite de {self.limite_total} bytes")


# --- modelos de resposta ------------------------------------------------------------------

class RespostaArquivo(BaseModel):
    tipo: str
    nome_original: str
    tamanho_bytes: int
    sha256: str


class RespostaUpload(BaseModel):
    """Campos opcionais (D9) só aparecem preenchidos: as rotas usam `exclude_none`."""
    id: str
    estado: str
    criado_em: str
    arquivos: list[RespostaArquivo]
    pre_validado_em: str | None = None
    pre_lidas: int | None = None
    pre_aprovadas: int | None = None
    pre_rejeitadas: int | None = None
    descartado_em: str | None = None
    motivo_descarte: str | None = None
    mensagem: str | None = None


class RespostaOcorrencia(BaseModel):
    codigo: str
    mensagem: str
    arquivo: str | None = None
    linha: int | None = None


class RespostaPreValidacao(BaseModel):
    upload: RespostaUpload
    rejeicoes_por_motivo: dict[str, int]
    avisos: list[RespostaOcorrencia]


def _data(valor):
    """datetime UTC → contrato do app_meta (AAAA-MM-DDTHH:MM:SS.mmmZ)."""
    return valor.strftime("%Y-%m-%dT%H:%M:%S") + f".{valor.microsecond // 1000:03d}Z"


def _data_opcional(valor):
    return None if valor is None else _data(valor)


def _resposta(upload, arquivos):
    return RespostaUpload(
        id=upload.id,
        estado=upload.estado,
        criado_em=_data(upload.criado_em),
        arquivos=[RespostaArquivo(tipo=a.tipo, nome_original=a.nome_original,
                                  tamanho_bytes=a.tamanho_bytes, sha256=a.sha256)
                  for a in sorted(arquivos, key=lambda a: a.tipo)],
        pre_validado_em=_data_opcional(upload.pre_validado_em),
        pre_lidas=upload.pre_lidas,
        pre_aprovadas=upload.pre_aprovadas,
        pre_rejeitadas=upload.pre_rejeitadas,
        descartado_em=_data_opcional(upload.descartado_em),
        motivo_descarte=upload.motivo_descarte,
        mensagem=upload.mensagem,
    )


def _ocorrencias(ocorrencias):
    return [RespostaOcorrencia(codigo=o.codigo, mensagem=o.mensagem, arquivo=o.arquivo, linha=o.linha)
            .model_dump(exclude_none=True) for o in ocorrencias]


def _banco_ocupado(erro):
    return isinstance(erro, sqlite3.OperationalError) and \
        (getattr(erro, "sqlite_errorcode", 0) & 0xFF) in _CODIGOS_OCUPADO


def _erro_banco_ocupado():
    return _erro(503, "banco_ocupado", "o banco de metadados está ocupado; tente novamente em instantes",
                 headers={"Retry-After": RETRY_AFTER_S})


# --- endpoints ----------------------------------------------------------------------------

router = APIRouter(prefix="/api", tags=["uploads"])

_CORPO_OPENAPI = {
    "requestBody": {
        "required": True,
        "content": {"multipart/form-data": {"schema": {
            "type": "object",
            "required": list(TIPOS_ARQUIVO),
            "properties": {t: {"type": "string", "format": "binary"} for t in TIPOS_ARQUIVO},
        }}},
    }
}


def _conferir_campos(itens):
    """Exatamente um arquivo em cada campo vendas, clientes e produtos → senão 422."""
    nomes = [nome for nome, _ in itens]
    faltando = [t for t in TIPOS_ARQUIVO if t not in nomes]
    duplicados = sorted({n for n in nomes if nomes.count(n) > 1})
    inesperados = sorted({n for n in nomes if n not in TIPOS_ARQUIVO})
    if faltando or duplicados or inesperados:
        partes = []
        if faltando:
            partes.append(f"ausentes: {', '.join(faltando)}")
        if duplicados:
            partes.append(f"duplicados: {', '.join(duplicados)}")
        if inesperados:
            partes.append(f"inesperados: {', '.join(inesperados)}")
        raise _erro(422, "campos_invalidos",
                    f"envie exatamente os arquivos {', '.join(TIPOS_ARQUIVO)} ({'; '.join(partes)})")
    for nome, valor in itens:
        if not isinstance(valor, UploadFile):
            raise _erro(400, "campo_de_texto", f"o campo {nome} deve ser um arquivo")


def _pasta_existente(caminho):
    """O ancestral mais próximo que existe (runs/ pode ainda não ter sido criada)."""
    caminho = Path(caminho)
    while not caminho.exists() and caminho.parent != caminho:
        caminho = caminho.parent
    return caminho


def _conferir_espaco(settings, necessario):
    livre = shutil.disk_usage(_pasta_existente(settings.runs_dir)).free
    if livre < necessario:
        logger.error("upload recusado por espaço: livre=%d, necessário=%d", livre, necessario)
        raise _erro(507, "espaco_insuficiente", "não há espaço em disco suficiente para receber o upload")


@router.post("/uploads", status_code=201, response_model=RespostaUpload,
             summary="Envia os três CSVs do ETL", openapi_extra=_CORPO_OPENAPI)
async def criar_upload(request: Request):
    settings = request.app.state.settings
    limites = request.app.state.limites

    try:
        formulario = request.form(max_files=len(TIPOS_ARQUIVO), max_fields=0)
        async with formulario as form:
            itens = list(form.multi_items())
            _conferir_campos(itens)
            arquivos = {nome: valor for nome, valor in itens}

            for tipo in TIPOS_ARQUIVO:
                if arquivos[tipo].size is not None and arquivos[tipo].size > limites.por_arquivo:
                    raise _erro(413, ArquivoGrandeDemais.codigo,
                                f"o arquivo de {tipo} passa do limite de {limites.por_arquivo} bytes")
            total = sum(arquivos[t].size or 0 for t in TIPOS_ARQUIVO)
            await run_in_threadpool(_conferir_espaco, settings, total + limites.margem_disco)

            recebidos = [ArquivoRecebido(t, arquivos[t].filename, arquivos[t].file) for t in TIPOS_ARQUIVO]
            gravado = await run_in_threadpool(gravar_upload, settings, recebidos,
                                              limite_arquivo=limites.por_arquivo)
    except HTTPException:
        raise
    except StarletteHTTPException as erro:
        # O Starlette converte erros do parser (MultiPartException) em 400 com texto próprio
        logger.info("multipart recusado pelo parser: %s", erro.detail)
        raise _erro(400, "multipart_invalido",
                    "o corpo não é um multipart válido, tem campos de texto ou mais de três arquivos")
    except ArquivoGrandeDemais as erro:
        raise _erro(413, erro.codigo, erro.mensagem)
    except UploadRecusado as erro:
        raise _erro(422, erro.codigo, erro.mensagem)
    except EspacoInsuficiente:
        logger.exception("upload: disco cheio durante a gravação")
        raise _erro(507, "espaco_insuficiente", "não há espaço em disco suficiente para receber o upload")
    except FalhaNoArmazenamento:
        logger.exception("upload: falha de armazenamento")
        raise _erro(500, "falha_armazenamento", "não foi possível gravar o upload; tente novamente")
    except RegistroIndeterminado as erro:
        logger.exception("upload: registro indeterminado")
        raise _erro(500, "registro_indeterminado",
                    f"não foi possível confirmar o registro do upload {erro.upload_id}; "
                    "consulte-o antes de reenviar")
    except sqlite3.Error as erro:
        if _banco_ocupado(erro):
            logger.warning("upload: banco de metadados ocupado: %s", erro)
            raise _erro_banco_ocupado()
        logger.exception("upload: erro do banco de metadados")
        raise _erro(500, "erro_interno", "erro interno ao registrar o upload")
    except _CorpoGrandeDemais:
        raise
    except Exception:
        logger.exception("upload: erro inesperado")
        raise _erro(500, "erro_interno", "erro interno ao registrar o upload")

    upload_id = gravado.upload.id
    return JSONResponse(
        _resposta(gravado.upload, gravado.arquivos).model_dump(exclude_none=True),
        status_code=201,
        headers={"Location": f"{CAMINHO_ENVIO}/{upload_id}"},
    )


@router.get("/uploads/{upload_id}", response_model=RespostaUpload, response_model_exclude_none=True,
            summary="Metadados de um upload")
def obter_upload(upload_id: str, request: Request):
    """404 tanto para id inexistente quanto fora do formato: não revela a diferença.

    Função síncrona de propósito: o FastAPI a executa numa thread, fora do event loop.
    """
    settings = request.app.state.settings
    try:
        upload = buscar_upload(settings, upload_id)
        arquivos = listar_arquivos(settings, upload_id)
    except NaoEncontrado:
        raise _erro(404, "upload_nao_encontrado", "upload não encontrado")
    except sqlite3.Error as erro:
        if _banco_ocupado(erro):
            raise _erro_banco_ocupado()
        logger.exception("consulta de upload: erro do banco de metadados")
        raise _erro(500, "erro_interno", "erro interno ao consultar o upload")
    except Exception:
        logger.exception("consulta de upload: erro inesperado")
        raise _erro(500, "erro_interno", "erro interno ao consultar o upload")
    return _resposta(upload, arquivos)


# --- pré-validação (P4.4.4) ---------------------------------------------------------------

def _caminho_upload(upload_id):
    return f"{CAMINHO_ENVIO}/{upload_id}"


def _desfecho_sem_leitura(upload_id, estado):
    """O desfecho JÁ está gravado; só a releitura falhou. Nada é desfeito nem reclassificado."""
    return JSONResponse(
        {"detail": {**_detalhe(
            "desfecho_confirmado_sem_leitura",
            f"a pré-validação foi concluída e o upload já está '{estado}', mas não foi possível "
            "lê-lo agora; consulte o upload antes de tentar de novo"), "estado": estado}},
        status_code=503,
        headers={"Retry-After": RETRY_AFTER_S, "Location": _caminho_upload(upload_id)},
    )


def _pre_validar(request, upload_id):
    """Chama a orquestração e traduz as exceções. Devolve `PreValidacaoConcluida`."""
    meta = request.app.state.meta
    if meta is None:
        raise _erro(503, "servico_indisponivel", "a aplicação ainda não está pronta; tente novamente",
                    headers={"Retry-After": RETRY_AFTER_S})
    try:
        return pre_validar_upload(request.app.state.settings, upload_id, instancia=meta.instancia,
                                  restaurador=request.app.state.restaurador)
    except DesfechoConfirmadoSemLeitura:
        raise
    except NaoEncontrado:
        raise _erro(404, "upload_nao_encontrado", "upload não encontrado")
    except TransicaoInvalida:
        raise _erro(409, "estado_invalido",
                    "o upload não está aguardando pré-validação; consulte o estado atual")
    except TravaOcupada:
        raise _erro(409, "operacao_em_andamento",
                    "outra operação está em andamento; tente novamente em instantes",
                    headers={"Retry-After": RETRY_AFTER_S})
    except ArquivosAlterados as erro:
        logger.error("pré-validação do upload %s: arquivos alterados no armazenamento: %s", upload_id, erro)
        raise _erro(409, "arquivos_alterados",
                    "os arquivos armazenados não conferem com os registrados no upload")
    except RecuperacaoPendente as erro:
        logger.error("pré-validação do upload %s: recuperação pendente: %s", upload_id, erro)
        raise _erro(503, "recuperacao_pendente",
                    "há uma execução anterior aguardando recuperação; a operação não pode começar")
    except EspacoInsuficientePreValidacao as erro:
        logger.error("pré-validação do upload %s: %s", upload_id, erro)
        raise _erro(507, "espaco_insuficiente",
                    "não há espaço em disco suficiente para pré-validar o upload")
    except FalhaInterna:
        # o detalhe (traceback) já foi registrado pela orquestração
        raise _erro(500, "erro_interno", "erro interno na pré-validação; o upload não foi alterado")
    except TravaPerdida as erro:
        logger.error("pré-validação do upload %s: trava perdida antes da confirmação: %s", upload_id, erro)
        raise _erro(500, "erro_interno", "erro interno na pré-validação; o upload não foi alterado")
    except sqlite3.Error as erro:
        if _banco_ocupado(erro):
            logger.warning("pré-validação do upload %s: banco de metadados ocupado: %s", upload_id, erro)
            raise _erro_banco_ocupado()
        logger.exception("pré-validação do upload %s: erro do banco de metadados", upload_id)
        raise _erro(500, "erro_interno", "erro interno na pré-validação; o upload não foi alterado")
    except Exception:
        logger.exception("pré-validação do upload %s: erro inesperado", upload_id)
        raise _erro(500, "erro_interno", "erro interno na pré-validação; o upload não foi alterado")


@router.post("/uploads/{upload_id}/pre-validacao", response_model=RespostaPreValidacao,
             response_model_exclude_none=True, summary="Pré-valida o conteúdo dos três CSVs")
def pre_validar(upload_id: str, request: Request):
    """Função síncrona de propósito: o FastAPI a executa numa thread (D4).

    200 com o upload `pre_validada`; 422 com o upload `descartada`. Os demais códigos
    estão na tabela do módulo e nunca alteram o upload, exceto
    `desfecho_confirmado_sem_leitura`, que informa um desfecho já gravado.
    """
    try:
        concluida = _pre_validar(request, upload_id)
    except DesfechoConfirmadoSemLeitura as erro:
        return _desfecho_sem_leitura(upload_id, erro.estado)

    resultado = concluida.resultado
    if not resultado.aprovado:
        return JSONResponse(
            {"detail": {**_detalhe("pre_validacao_falhou", resultado.mensagem),
                        "erros": _ocorrencias(resultado.erros),
                        "avisos": _ocorrencias(resultado.avisos)}},
            status_code=422,
            headers={"Location": _caminho_upload(upload_id)},
        )

    try:
        arquivos = listar_arquivos(request.app.state.settings, upload_id)
    except Exception as erro:  # releitura depois do commit: o desfecho já está gravado
        logger.error("pré-validação do upload %s: desfecho confirmado, releitura falhou: %s", upload_id, erro)
        return _desfecho_sem_leitura(upload_id, "pre_validada")
    return RespostaPreValidacao(
        upload=_resposta(concluida.upload, arquivos),
        rejeicoes_por_motivo=resultado.rejeicoes_por_motivo,
        avisos=_ocorrencias(resultado.avisos),
    )
