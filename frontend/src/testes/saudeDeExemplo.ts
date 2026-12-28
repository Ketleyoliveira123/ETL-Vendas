/** Respostas sintéticas de ping e saúde no formato da API, para os testes. */
import { VERIFICACOES } from '../api/tipos'
import { erroApi, resposta } from './apiFalsa'

export const PING = 'GET /api/ping'
export const SAUDE = 'GET /api/saude'

export const pingOk = (versao = '1.2.3') => resposta({ status: 'ok', versao })

export const saudeOk = () =>
  resposta({ status: 'ok', verificacoes: VERIFICACOES.map((nome) => ({ nome, status: 'ok' })) }, 200, {
    'cache-control': 'no-store',
  })

/** 503 com a falha na verificação `falhaEm` (índice), como a API monta. */
export function saude503(falhaEm: number, codigo: string, retryAfter?: string) {
  const verificacoes = VERIFICACOES.map((nome, i) =>
    i < falhaEm ? { nome, status: 'ok' } : i === falhaEm ? { nome, status: 'falhou', codigo } : { nome, status: 'nao_verificado' },
  )
  return erroApi(codigo, 503, { verificacoes }, { 'cache-control': 'no-store', ...(retryAfter ? { 'retry-after': retryAfter } : {}) })
}
