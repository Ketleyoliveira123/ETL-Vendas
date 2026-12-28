"""Ponto de entrada da API (Uvicorn: `api.main:app`).

Montar a aplicação não faz I/O: não cria diretórios, arquivos ou bancos, não
configura logging e não importa o ETL (`src/`).

O I/O acontece só no ciclo de vida (lifespan), quando o servidor sobe: com
`inicializar_meta=True` (padrão), a subida inicializa o banco de metadados
(app_meta.db) em `settings.banco_meta`, garante o arquivo de coordenação do operacional
(`coordenacao_operacional.db`, P4.6.3: criado se faltar, conferido se existir; nunca é
alterado), recupera as execuções abandonadas e só então publica o estado em
`app.state.meta`. O uvicorn só aceita conexões depois
que a subida termina; se ela falhar (ex.: restauração necessária e não concluída),
o servidor não sobe. Este módulo não toca no banco operacional (salesflow.db): a
restauração, quando necessária, é do `restaurador` injetado. A aplicação padrão
(`app`) injeta o restaurador real (`api.banco_operacional.RestauradorOperacional`).

R4 em runtime (P4.5.5): se uma restauração falhar durante uma promoção
(`RestauracaoFalhou` em `promover_execucao`), a execução fica pendente no app_meta e:
- as operações são recusadas com 503 `recuperacao_pendente` pela própria aquisição da
  trava, que tenta recuperar de novo a cada aquisição (e a subida também);
- as rotas que leem o operacional usam `api.disponibilidade.exigir_operacional_disponivel`
  e `api.disponibilidade.leitura_coordenada` (P4.6.3) e respondem 503 enquanto a pendência
  existir;
- `/api/ping`, `POST /api/uploads` e `GET /api/uploads/{id}` continuam livres.

Consultas (P6.1): a subida lê o catálogo de `settings.queries_sql` (`api.consultas`) ANTES de
tocar em qualquer banco e o publica em `app.state.consultas`; catálogo inválido → o servidor
não sobe. O import de `src.run_queries` acontece só aí: montar a aplicação continua sem `src/`.

Execuções (P5.4, D1/D3): a subida cria o `GerenciadorExecucoes` (`app.state.execucoes`),
dono das threads NÃO daemon do trabalhador. No encerramento, ele recusa execuções novas e
espera as atuais até `limite_encerramento_s` (padrão 30 s); nunca libera nem abandona a trava.
`app.state.meta` só volta a None quando não resta trabalhador ativo: se o limite passar, isso
acontece no fim do último trabalhador.

O que acontece com o processo depois do limite depende de COMO o encerramento começou
(comprovado no Windows com Uvicorn 0.58 na P5.5; o Uvicorn relança o sinal recebido depois
do próprio shutdown):
- sem sinal (ex.: `--limit-max-requests`) ou com SIGINT (Ctrl+C): o lifespan termina, a porta
  fecha e o processo continua vivo, renovando a trava, até o trabalhador terminar;
- com SIGBREAK (Ctrl+Break): o limite funciona como JANELA DE GRAÇA. Uma execução que não
  termina dentro dele morre junto com o processo (código de saída 3). Não verificado aqui:
  o SIGTERM do Linux (docker stop, systemd) tem a mesma ação padrão e deve se comportar igual.
Se o processo morrer antes de o ETL terminar, a trava NÃO é liberada: ela fica até expirar e
a recuperação (subida seguinte ou próxima aquisição, D8) marca a execução como `falhou` (ou
restaura o operacional, se ela estava na promoção). Como a execução consome o upload (D2),
esse upload precisa ser reenviado depois da recuperação.
"""
import logging
import math
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool

from api import __version__
from api.config import Settings
from api.coordenacao_operacional import CoordenacaoIndisponivel, preparar_coordenacao
from api.meta.conexao import agora_utc
from api.meta.esquema import inicializar_banco_meta
from api.meta.execucoes import RecuperacaoPendente, recuperar
from api.consultas import CatalogoInvalido, carregar_catalogo
from api.routers import consultas, execucoes, sistema, uploads
from api.routers.uploads import CAMINHO_ENVIO, LimitadorCorpoUpload, LimitesUpload
from api.trabalhador_execucao import GerenciadorExecucoes

logger = logging.getLogger(__name__)

DESCRICAO = "API do SalesFlow para orquestrar o ETL de vendas e consultar seus resultados."
LIMITE_ENCERRAMENTO_S = 30   # Q3 da P5.4


@dataclass(frozen=True)
class EstadoMeta:
    """Estado dos metadados durante a vida da aplicação (`app.state.meta`).

    - `instancia`: UUID v4 desta subida; identifica a instância nas travas;
    - `iniciado_em`: data da subida, no formato do contrato (UTC, ms, sufixo Z);
    - `versao_esquema`: versão do app_meta.db após a inicialização;
    - `recuperadas`: execuções abandonadas tratadas na subida (`ExecucaoRecuperada`),
      na ordem em que a recuperação as devolveu; vazio se não havia nenhuma.

    Antes da subida, sem lifespan e depois do encerramento, `app.state.meta` é None. No
    encerramento, ele só volta a None quando não resta trabalhador de execução ativo.
    """
    instancia: str
    iniciado_em: str
    versao_esquema: int
    recuperadas: tuple = ()


@asynccontextmanager
async def _ciclo_de_vida(app):
    """Subida: inicializa o app_meta.db, garante o arquivo de coordenação, recupera as
    abandonadas, cria o gerenciador das execuções e só então publica o estado.
    Encerramento (D3): recusa execuções novas, espera as atuais até o limite e limpa o estado
    só quando não resta trabalhador. Depois do limite, o processo pode continuar vivo (sem
    sinal ou SIGINT) ou morrer com a execução em curso (SIGBREAK): ver docstring do módulo.

    Qualquer exceção da subida propaga e o servidor não sobe; `app.state.meta` continua
    None. Um arquivo de coordenação inválido (`CoordenacaoIndisponivel`) também impede a
    subida: sem ele, nenhuma leitura nem escrita do operacional pode ser coordenada. Ele
    vem antes da recuperação, que restaura o operacional. Em especial, `RecuperacaoPendente`
    e suas subclasses (`RestauracaoFalhou`, `PromocaoComTravaViva`) significam que o banco
    operacional pode estar inconsistente.
    As chamadas ao SQLite são síncronas de propósito: durante a subida o servidor ainda
    não atende ninguém. Não há conexões abertas entre requests.
    """
    settings = app.state.settings
    try:
        # P6.1: o catálogo das consultas, ANTES de qualquer banco (falha cedo, sem efeito)
        catalogo = carregar_catalogo(settings.queries_sql)
    except CatalogoInvalido as erro:
        logger.error("subida interrompida: catálogo das consultas inválido: %s", erro)
        raise
    versao = inicializar_banco_meta(settings)
    try:
        preparar_coordenacao(settings)
    except CoordenacaoIndisponivel as erro:
        logger.error("subida interrompida: arquivo de coordenação do operacional inválido: %s", erro)
        raise
    try:
        recuperadas = recuperar(settings, app.state.restaurador)
    except RecuperacaoPendente as erro:
        logger.error("subida interrompida: recuperação pendente: %s", erro)
        raise
    for recuperada in recuperadas:
        logger.warning("execução %s recuperada na subida (etapa %s, banco_restaurado=%s): %s",
                       recuperada.execucao_id, recuperada.etapa, recuperada.banco_restaurado,
                       recuperada.mensagem)
    gerenciador = GerenciadorExecucoes(settings)
    app.state.execucoes = gerenciador
    app.state.consultas = catalogo
    app.state.meta = EstadoMeta(
        instancia=str(uuid.uuid4()),
        iniciado_em=agora_utc(),
        versao_esquema=versao,
        recuperadas=tuple(recuperadas),
    )
    try:
        yield
    finally:
        def limpar_estado():
            app.state.meta = None

        try:
            # numa thread: a espera não pode bloquear o event loop
            await run_in_threadpool(gerenciador.encerrar, app.state.limite_encerramento_s, limpar_estado)
        except Exception:
            # sem saber se resta trabalhador, o estado NÃO é limpo (cuidado 2 da P5.4)
            logger.exception("encerramento: a espera pelas execuções falhou; o estado foi mantido")


def create_app(settings=None, *, inicializar_meta=True, restaurador=None, limites=None,
               limite_encerramento_s=LIMITE_ENCERRAMENTO_S):
    """Cria uma aplicação independente; sem `settings`, usa `Settings.padrao()`.

    - `inicializar_meta=False`: sem lifespan; nada é criado nem aberto na subida;
    - `restaurador`: restauração do banco operacional, injetada pela camada que a
      implementa (P4.5); guardado em `app.state.restaurador` e usado pela recuperação
      da subida. Sem ele, uma execução abandonada na promoção impede a subida;
    - `limites`: `LimitesUpload` do envio de arquivos; sem ele, os padrões aprovados
      (160 MiB no corpo, 50 MiB por arquivo). O limite do corpo é aplicado por um
      middleware que só age em `POST /api/uploads`;
    - `limite_encerramento_s`: quanto o encerramento espera as execuções em andamento (D3)
      antes de seguir sem elas; a trava nunca é solta por causa dele.
    """
    limites = limites if limites is not None else LimitesUpload()
    if not isinstance(limites, LimitesUpload):
        raise TypeError(f"limites deve ser LimitesUpload, recebido {type(limites).__name__}")
    if (isinstance(limite_encerramento_s, bool) or not isinstance(limite_encerramento_s, (int, float))
            or not math.isfinite(limite_encerramento_s) or limite_encerramento_s < 0):
        raise ValueError(f"limite_encerramento_s inválido: {limite_encerramento_s!r}")
    app = FastAPI(
        title="SalesFlow API",
        description=DESCRICAO,
        version=__version__,
        lifespan=_ciclo_de_vida if inicializar_meta else None,
    )
    app.state.settings = settings if settings is not None else Settings.padrao()
    app.state.restaurador = restaurador
    app.state.meta = None
    app.state.limites = limites
    app.state.limite_encerramento_s = limite_encerramento_s
    app.state.execucoes = None
    app.state.consultas = None
    app.include_router(sistema.router)
    app.include_router(uploads.router)
    app.include_router(execucoes.router)
    app.include_router(consultas.router)
    app.add_middleware(LimitadorCorpoUpload, limite_total=limites.corpo_total, caminho=CAMINHO_ENVIO)
    return app


def _aplicacao_padrao():
    """A aplicação do Uvicorn em produção: o restaurador REAL do operacional (P4.5.5).

    `create_app` continua sem restaurador padrão (testes e fábricas injetam o seu). Montar o
    restaurador não faz I/O nem importa o ETL: `api.banco_operacional` só usa a stdlib.
    """
    from api.banco_operacional import RestauradorOperacional

    settings = Settings.padrao()
    return create_app(settings, restaurador=RestauradorOperacional(settings))


app = _aplicacao_padrao()
