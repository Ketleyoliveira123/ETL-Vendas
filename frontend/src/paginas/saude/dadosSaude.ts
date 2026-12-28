/**
 * Leitura de `GET /api/ping` (vitalidade) e `GET /api/saude` (prontidão), a partir do
 * contrato real em `api/routers/sistema.py`:
 *
 * - saúde 200: `{status: 'ok', verificacoes}` com as seis `ok`;
 * - saúde 503: `detail.verificacoes`, com a primeira falha `falhou` e as seguintes
 *   `nao_verificado`. É uma resposta de saúde válida (não uma falha da consulta) e NUNCA é
 *   motivo para reiniciar o processo: durante a troca do banco ela é esperada.
 *
 * Nada é deduzido: só se mostram verificações que a API devolveu, no formato esperado.
 */
import { api, CODIGO_RESPOSTA_INESPERADA, ErroApi, foiCancelada } from '../../api/client'
import { VERIFICACOES, type NomeVerificacao, type Verificacao } from '../../api/tipos'
import type { DesfechoBusca } from '../../hooks/useRequisicao'

/** Intervalo da atualização automática (o pedido é de 10 s ou mais). */
export const INTERVALO_SAUDE_MS = 10_000

export const ROTULO_VERIFICACAO: Record<NomeVerificacao, string> = {
  aplicacao: 'Aplicação',
  metadados: 'Metadados',
  situacao_operacional: 'Situação operacional',
  conexao_operacional: 'Conexão operacional',
  tabela_vendas: 'Tabela de vendas',
  colunas_vendas: 'Colunas de vendas',
}

export interface Prontidao {
  /** 200: todas as verificações passaram. */
  pronta: boolean
  /** As seis, na ordem da API. */
  verificacoes: Verificacao[]
  /** Na indisponibilidade (503): código e mensagem segura da primeira falha. */
  codigo?: string
  mensagem?: string
  /** `Retry-After` do 503, quando a API o envia. */
  retryAfterS: number | null
}

export type Parte<T> = { ok: true; dados: T } | { ok: false; erro: unknown }

export interface SituacaoSaude {
  ping: Parte<{ versao: string }>
  prontidao: Parte<Prontidao>
}

const inesperada = () =>
  new ErroApi(200, { codigo: CODIGO_RESPOSTA_INESPERADA, mensagem: 'A API respondeu num formato inesperado.' }, null)

const STATUS = ['ok', 'falhou', 'nao_verificado'] as const

/** As seis verificações, exatamente na ordem do contrato; qualquer outra coisa é inesperada. */
export function lerVerificacoes(valor: unknown): Verificacao[] {
  if (!Array.isArray(valor) || valor.length !== VERIFICACOES.length) throw inesperada()
  return valor.map((item: unknown, i) => {
    if (typeof item !== 'object' || item === null) throw inesperada()
    const { nome, status, codigo } = item as Record<string, unknown>
    if (nome !== VERIFICACOES[i] || !STATUS.includes(status as (typeof STATUS)[number])) throw inesperada()
    const verificacao: Verificacao = { nome: nome as NomeVerificacao, status: status as Verificacao['status'] }
    if (typeof codigo === 'string') verificacao.codigo = codigo
    return verificacao
  })
}

export async function lerProntidao(sinal: AbortSignal): Promise<Prontidao> {
  try {
    const resposta = await api.saude(sinal)
    const verificacoes = lerVerificacoes(resposta?.verificacoes)
    // 200 só vale como "pronta" se tudo passou; o contrário seria contraditório
    if (resposta.status !== 'ok' || verificacoes.some((v) => v.status !== 'ok')) throw inesperada()
    return { pronta: true, verificacoes, retryAfterS: null }
  } catch (erro) {
    if (erro instanceof ErroApi && erro.status === 503 && erro.detalhe.verificacoes !== undefined) {
      const verificacoes = lerVerificacoes(erro.detalhe.verificacoes)
      if (verificacoes.every((v) => v.status === 'ok')) throw inesperada()
      return { pronta: false, verificacoes, codigo: erro.codigo, mensagem: erro.message, retryAfterS: erro.retryAfterS }
    }
    throw erro
  }
}

export async function lerPing(sinal: AbortSignal): Promise<{ versao: string }> {
  const resposta = await api.ping(sinal)
  if (resposta?.status !== 'ok' || typeof resposta.versao !== 'string') throw inesperada()
  return { versao: resposta.versao }
}

const parte = <T>(r: PromiseSettledResult<T>): Parte<T> =>
  r.status === 'fulfilled' ? { ok: true, dados: r.value } : { ok: false, erro: r.reason }

/** Uma rodada: ping e saúde ao mesmo tempo, cada um com o próprio desfecho. */
export async function buscarSituacao(sinal: AbortSignal): Promise<SituacaoSaude> {
  const [ping, prontidao] = await Promise.allSettled([lerPing(sinal), lerProntidao(sinal)])
  // cancelada (saiu da página, nova rodada): descartar, não mostrar como falha
  for (const r of [ping, prontidao]) if (r.status === 'rejected' && foiCancelada(r.reason)) throw r.reason
  return { ping: parte(ping), prontidao: parte(prontidao) }
}

/** Sempre continua consultando: 10 s, ou o `Retry-After` do 503 se ele pedir mais. */
export function proximaConsultaSaude(desfecho: DesfechoBusca<SituacaoSaude>): number {
  if (desfecho.fase === 'sucesso' && desfecho.dados.prontidao.ok) {
    const pedida = desfecho.dados.prontidao.dados.retryAfterS
    if (pedida !== null) return Math.max(INTERVALO_SAUDE_MS, pedida * 1000)
  }
  return INTERVALO_SAUDE_MS
}
