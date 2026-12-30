/**
 * `fetch` falso para os testes das páginas de carga e execução: responde por método e
 * caminho, com respostas no formato da API. Não substitui a API na aplicação; só existe
 * dentro dos testes.
 */
import { vi } from 'vitest'

/** Objeto com o que o cliente lê de uma Response (sem streams: funciona com relógio falso). */
export function resposta(corpo: unknown, status = 200, cabecalhos: Record<string, string> = {}): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ 'content-type': 'application/json', ...cabecalhos }),
    json: async () => corpo,
  } as Response
}

/** Resposta de erro com `detail` como a API envia. */
export function erroApi(
  codigo: string,
  status: number,
  extras: Record<string, unknown> = {},
  cabecalhos: Record<string, string> = {},
): Response {
  return resposta({ detail: { codigo, mensagem: `mensagem segura de ${codigo}`, ...extras } }, status, cabecalhos)
}

/** Resposta que só chega quando o teste mandar. */
export interface Adiada {
  promessa: Promise<Response>
  entregar: (r: Response | Error) => void
}

export function adiar(): Adiada {
  let entregar!: (r: Response | Error) => void
  const promessa = new Promise<Response>((ok, falha) => {
    entregar = (r) => (r instanceof Error ? falha(r) : ok(r))
  })
  return { promessa, entregar }
}

/** `pendente`: nunca responde, mas termina em AbortError quando cancelada, como o fetch real. */
export type Roteiro = Response | Error | Adiada | 'pendente'

export interface Chamada {
  metodo: string
  url: string
  corpo: BodyInit | null | undefined
  cache: RequestCache | undefined
  /** O sinal entregue ao fetch (para conferir cancelamentos). */
  sinal: AbortSignal | undefined
}

export function criarApiFalsa() {
  const roteiros = new Map<string, Roteiro[]>()
  const chamadas: Chamada[] = []

  const fetch = vi.fn(async (url: string, init?: RequestInit): Promise<Response> => {
    const metodo = init?.method ?? 'GET'
    chamadas.push({ metodo, url, corpo: init?.body, cache: init?.cache, sinal: init?.signal ?? undefined })
    const fila = roteiros.get(`${metodo} ${url}`)
    if (!fila || fila.length === 0) throw new Error(`sem resposta para ${metodo} ${url}`)
    const proxima = fila.length > 1 ? fila.shift()! : fila[0]!
    const sinal = init?.signal
    const abortada = new Promise<never>((_ok, falha) =>
      sinal?.addEventListener('abort', () => falha(new DOMException('abortada', 'AbortError'))),
    )
    if (proxima === 'pendente') return abortada
    if (proxima instanceof Error) throw proxima
    if ('promessa' in proxima) return Promise.race([proxima.promessa, abortada])
    return proxima
  })

  return {
    fetch,
    chamadas,
    /** Respostas de `METODO /api/...`, em ordem; a última se repete. */
    responder(rota: string, ...respostas: Roteiro[]) {
      roteiros.set(rota, respostas)
    },
    /** Quantas chamadas a uma rota (`METODO /api/...`). */
    quantas(rota: string) {
      return chamadas.filter((c) => `${c.metodo} ${c.url}` === rota).length
    },
  }
}
