/**
 * Cliente HTTP único da aplicação.
 *
 * - Toda chamada passa por `requisitar`, que aplica prazo, cancelamento e o tratamento
 *   de erro centralizado.
 * - Resposta de erro da API (`{"detail": {codigo, mensagem, ...}}`) → `ErroApi`, com o
 *   `Retry-After` já convertido em segundos. Corpo fora desse formato vira
 *   `resposta_inesperada`, sem expor o texto recebido.
 * - Falha de rede ou prazo esgotado → `ErroConexao`.
 * - Cancelamento pelo chamador → o `AbortError` original (quem cancelou ignora).
 *
 * `api` reúne uma função por rota REAL da API; nenhuma rota é inventada aqui.
 */
import type {
  Catalogo,
  Consulta,
  DetalheErro,
  Execucao,
  ExecucaoAceita,
  Painel,
  Ping,
  PreValidacao,
  SaudeOk,
  SlugConsulta,
  TipoArquivo,
  Upload,
} from './tipos'

export const PREFIXO_API = '/api'

/** Prazo padrão de uma requisição. */
export const PRAZO_PADRAO_MS = 30_000
/** Pré-validação síncrona: até ~1 min com o upload máximo; a API pede ≥ 120 s. */
export const PRAZO_PRE_VALIDACAO_MS = 180_000
/** Envio de até 160 MiB. */
export const PRAZO_ENVIO_MS = 180_000

export const CODIGO_RESPOSTA_INESPERADA = 'resposta_inesperada'

/** Erro devolvido pela API (ou resposta HTTP fora do contrato). */
export class ErroApi extends Error {
  readonly status: number
  readonly codigo: string
  /** Segundos do `Retry-After`; `null` quando a API não pede espera (não repetir em laço). */
  readonly retryAfterS: number | null
  readonly detalhe: DetalheErro

  constructor(status: number, detalhe: DetalheErro, retryAfterS: number | null) {
    super(detalhe.mensagem)
    this.name = 'ErroApi'
    this.status = status
    this.codigo = detalhe.codigo
    this.retryAfterS = retryAfterS
    this.detalhe = detalhe
  }
}

/** A requisição não chegou a uma resposta: rede indisponível ou prazo esgotado. */
export class ErroConexao extends Error {
  readonly motivo: 'rede' | 'prazo_esgotado'

  constructor(motivo: 'rede' | 'prazo_esgotado') {
    super(
      motivo === 'prazo_esgotado'
        ? 'O servidor demorou demais para responder.'
        : 'Não foi possível falar com o servidor.',
    )
    this.name = 'ErroConexao'
    this.motivo = motivo
  }
}

/** true para o cancelamento feito pelo próprio chamador (não é erro a exibir). */
export function foiCancelada(erro: unknown): boolean {
  return erro instanceof DOMException && erro.name === 'AbortError'
}

/**
 * `Retry-After` em segundos: número inteiro ou data HTTP. Ausente ou inválido → `null`.
 * `agora` só existe para os testes.
 */
export function lerRetryAfter(valor: string | null, agora: number = Date.now()): number | null {
  if (valor === null) return null
  const texto = valor.trim()
  if (/^\d+$/.test(texto)) return Number(texto)
  const data = Date.parse(texto)
  if (Number.isNaN(data)) return null
  return Math.max(0, Math.ceil((data - agora) / 1000))
}

function ehDetalhe(valor: unknown): valor is DetalheErro {
  if (typeof valor !== 'object' || valor === null) return false
  const { codigo, mensagem } = valor as Record<string, unknown>
  return typeof codigo === 'string' && typeof mensagem === 'string'
}

async function lerJson(resposta: Response): Promise<unknown> {
  const tipo = resposta.headers.get('content-type') ?? ''
  if (!tipo.includes('application/json')) return undefined
  try {
    return await resposta.json()
  } catch {
    return undefined
  }
}

function inesperada(status: number): DetalheErro {
  return {
    codigo: CODIGO_RESPOSTA_INESPERADA,
    mensagem: `O servidor respondeu de forma inesperada (HTTP ${status}).`,
  }
}

async function erroDaResposta(resposta: Response): Promise<ErroApi> {
  const corpo = await lerJson(resposta)
  const detalhe =
    typeof corpo === 'object' && corpo !== null && ehDetalhe((corpo as { detail?: unknown }).detail)
      ? (corpo as { detail: DetalheErro }).detail
      : inesperada(resposta.status)
  return new ErroApi(resposta.status, detalhe, lerRetryAfter(resposta.headers.get('retry-after')))
}

export interface OpcoesRequisicao {
  metodo?: 'GET' | 'POST'
  corpo?: BodyInit
  /** Cancelamento pelo chamador (ex.: componente desmontado). */
  sinal?: AbortSignal
  prazoMs?: number
  /** `no-store` nas rotas que a API marca com `Cache-Control: no-store` (ping e saúde). */
  cache?: RequestCache
}

export interface RespostaApi<T> {
  status: number
  dados: T
  cabecalhos: Headers
}

/** Uma requisição à API. Sucesso (2xx) com JSON → `dados`; o resto → erro tipado. */
export async function requisitar<T>(caminho: string, opcoes: OpcoesRequisicao = {}): Promise<RespostaApi<T>> {
  const { metodo = 'GET', corpo, sinal, prazoMs = PRAZO_PADRAO_MS, cache } = opcoes
  if (sinal?.aborted) throw new DOMException('Requisição cancelada.', 'AbortError')

  const controle = new AbortController()
  let esgotou = false
  const prazo = setTimeout(() => {
    esgotou = true
    controle.abort()
  }, prazoMs)
  const cancelar = () => controle.abort()
  sinal?.addEventListener('abort', cancelar, { once: true })

  try {
    let resposta: Response
    try {
      resposta = await fetch(`${PREFIXO_API}${caminho}`, {
        method: metodo,
        body: corpo,
        signal: controle.signal,
        headers: { Accept: 'application/json' },
        ...(cache ? { cache } : {}),
      })
    } catch (erro) {
      if (esgotou) throw new ErroConexao('prazo_esgotado')
      // cancelamento pelo chamador: o abort interno faz o fetch rejeitar com AbortError
      if (foiCancelada(erro)) throw erro
      throw new ErroConexao('rede')
    }

    if (!resposta.ok) throw await erroDaResposta(resposta)
    const dados = await lerJson(resposta)
    if (dados === undefined) throw new ErroApi(resposta.status, inesperada(resposta.status), null)
    return { status: resposta.status, dados: dados as T, cabecalhos: resposta.headers }
  } finally {
    clearTimeout(prazo)
    sinal?.removeEventListener('abort', cancelar)
  }
}

async function obter<T>(caminho: string, sinal?: AbortSignal, prazoMs?: number): Promise<T> {
  return (await requisitar<T>(caminho, { sinal, prazoMs })).dados
}

async function enviar<T>(caminho: string, corpo?: BodyInit, sinal?: AbortSignal, prazoMs?: number): Promise<T> {
  return (await requisitar<T>(caminho, { metodo: 'POST', corpo, sinal, prazoMs })).dados
}

const id = (valor: string) => encodeURIComponent(valor)

/** Uma função por rota real da API. */
export const api = {
  ping: async (sinal?: AbortSignal) => (await requisitar<Ping>('/ping', { sinal, cache: 'no-store' })).dados,
  saude: async (sinal?: AbortSignal) => (await requisitar<SaudeOk>('/saude', { sinal, cache: 'no-store' })).dados,

  catalogo: (sinal?: AbortSignal) => obter<Catalogo>('/consultas', sinal),
  painel: (sinal?: AbortSignal) => obter<Painel>('/consultas/painel', sinal),
  consulta: (slug: SlugConsulta, sinal?: AbortSignal) => obter<Consulta>(`/consultas/${id(slug)}`, sinal),

  enviarUpload: (arquivos: Record<TipoArquivo, File>, sinal?: AbortSignal) => {
    const formulario = new FormData()
    for (const [tipo, arquivo] of Object.entries(arquivos)) formulario.append(tipo, arquivo)
    return enviar<Upload>('/uploads', formulario, sinal, PRAZO_ENVIO_MS)
  },
  obterUpload: (uploadId: string, sinal?: AbortSignal) => obter<Upload>(`/uploads/${id(uploadId)}`, sinal),
  preValidar: (uploadId: string, sinal?: AbortSignal) =>
    enviar<PreValidacao>(`/uploads/${id(uploadId)}/pre-validacao`, undefined, sinal, PRAZO_PRE_VALIDACAO_MS),

  iniciarExecucao: (uploadId: string, sinal?: AbortSignal) =>
    enviar<ExecucaoAceita>(`/uploads/${id(uploadId)}/execucao`, undefined, sinal),
  obterExecucao: (execucaoId: string, sinal?: AbortSignal) =>
    obter<Execucao>(`/execucoes/${id(execucaoId)}`, sinal),
  obterExecucaoDoUpload: (uploadId: string, sinal?: AbortSignal) =>
    obter<Execucao>(`/uploads/${id(uploadId)}/execucao`, sinal),
}
