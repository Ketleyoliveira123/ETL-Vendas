import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ErroApi, ErroConexao } from '../../api/client'
import { VERIFICACOES } from '../../api/tipos'
import { adiar, criarApiFalsa, erroApi, resposta } from '../../testes/apiFalsa'
import { PING, pingOk, SAUDE, saude503, saudeOk } from '../../testes/saudeDeExemplo'
import {
  buscarSituacao,
  INTERVALO_SAUDE_MS,
  lerPing,
  lerProntidao,
  lerVerificacoes,
  proximaConsultaSaude,
  type SituacaoSaude,
} from './dadosSaude'

let api: ReturnType<typeof criarApiFalsa>
const sinal = () => new AbortController().signal

beforeEach(() => {
  api = criarApiFalsa()
  vi.stubGlobal('fetch', api.fetch)
})
afterEach(() => vi.unstubAllGlobals())

const seis = (status = 'ok') => VERIFICACOES.map((nome) => ({ nome, status }))

describe('lerVerificacoes', () => {
  it('as seis, na ordem, com o código só quando vem', () => {
    const lidas = lerVerificacoes([...seis().slice(0, 5), { nome: 'colunas_vendas', status: 'falhou', codigo: 'x' }])
    expect(lidas.map((v) => v.nome)).toEqual([...VERIFICACOES])
    expect(lidas[0]).toEqual({ nome: 'aplicacao', status: 'ok' })
    expect(lidas[5]).toEqual({ nome: 'colunas_vendas', status: 'falhou', codigo: 'x' })
  })

  it.each([
    ['não é lista', { a: 1 }],
    ['faltando uma', seis().slice(0, 5)],
    ['sobrando uma', [...seis(), { nome: 'aplicacao', status: 'ok' }]],
    ['fora de ordem', [seis()[1], seis()[0], ...seis().slice(2)]],
    ['estado desconhecido', [{ nome: 'aplicacao', status: 'talvez' }, ...seis().slice(1)]],
    ['item nulo', [null, ...seis().slice(1)]],
  ])('%s → resposta inesperada', (_nome, valor) => {
    expect(() => lerVerificacoes(valor)).toThrow(ErroApi)
    try {
      lerVerificacoes(valor)
    } catch (e) {
      expect((e as ErroApi).codigo).toBe('resposta_inesperada')
    }
  })
})

describe('lerProntidao', () => {
  it('200 com as seis ok: pronta, sem cache', async () => {
    api.responder(SAUDE, saudeOk())
    await expect(lerProntidao(sinal())).resolves.toEqual({ pronta: true, verificacoes: seis(), retryAfterS: null })
    expect(api.chamadas[0]?.cache).toBe('no-store')
  })

  it('200 com alguma não ok é contraditório: inesperada (nunca "pronta")', async () => {
    api.responder(SAUDE, resposta({ status: 'ok', verificacoes: [...seis().slice(0, 5), { nome: 'colunas_vendas', status: 'nao_verificado' }] }))
    await expect(lerProntidao(sinal())).rejects.toMatchObject({ codigo: 'resposta_inesperada' })
  })

  it('200 sem status ok: inesperada', async () => {
    api.responder(SAUDE, resposta({ status: 'quase', verificacoes: seis() }))
    await expect(lerProntidao(sinal())).rejects.toMatchObject({ codigo: 'resposta_inesperada' })
  })

  it('503 com verificações: indisponível, com código, mensagem e Retry-After', async () => {
    api.responder(SAUDE, saude503(2, 'promocao_em_andamento', '5'))
    const p = await lerProntidao(sinal())
    expect(p).toMatchObject({
      pronta: false,
      codigo: 'promocao_em_andamento',
      mensagem: 'mensagem segura de promocao_em_andamento',
      retryAfterS: 5,
    })
    expect(p.verificacoes.map((v) => v.status)).toEqual(['ok', 'ok', 'falhou', 'nao_verificado', 'nao_verificado', 'nao_verificado'])
  })

  it('503 com as seis ok é contraditório: inesperada', async () => {
    api.responder(SAUDE, erroApi('servico_indisponivel', 503, { verificacoes: seis() }))
    await expect(lerProntidao(sinal())).rejects.toMatchObject({ codigo: 'resposta_inesperada' })
  })

  it('503 sem verificações (ex.: proxy) continua erro', async () => {
    api.responder(SAUDE, erroApi('servico_indisponivel', 503))
    await expect(lerProntidao(sinal())).rejects.toMatchObject({ codigo: 'servico_indisponivel', status: 503 })
  })

  it('outro status com verificações não vira prontidão', async () => {
    api.responder(SAUDE, erroApi('erro_interno', 500, { verificacoes: seis() }))
    await expect(lerProntidao(sinal())).rejects.toMatchObject({ status: 500 })
  })

  it('sem conexão: ErroConexao', async () => {
    api.responder(SAUDE, new TypeError('Failed to fetch'))
    await expect(lerProntidao(sinal())).rejects.toBeInstanceOf(ErroConexao)
  })
})

describe('lerPing', () => {
  it('ok: a versão, sem cache', async () => {
    api.responder(PING, pingOk('9.9.9'))
    await expect(lerPing(sinal())).resolves.toEqual({ versao: '9.9.9' })
    expect(api.chamadas[0]?.cache).toBe('no-store')
  })

  it.each([
    ['status diferente', { status: 'meh', versao: '1' }],
    ['sem versão', { status: 'ok' }],
  ])('%s → inesperada', async (_n, corpo) => {
    api.responder(PING, resposta(corpo))
    await expect(lerPing(sinal())).rejects.toMatchObject({ codigo: 'resposta_inesperada' })
  })
})

describe('buscarSituacao', () => {
  it('ping e saúde ao mesmo tempo, cada um com o próprio desfecho', async () => {
    const ping = adiar()
    api.responder(PING, ping)
    api.responder(SAUDE, saude503(3, 'operacional_ausente'))
    const rodada = buscarSituacao(sinal())
    await Promise.resolve()
    expect(api.chamadas.map((c) => c.url)).toEqual(['/api/ping', '/api/saude'])
    ping.entregar(pingOk())
    const s = await rodada
    expect(s.ping).toEqual({ ok: true, dados: { versao: '1.2.3' } })
    expect(s.prontidao).toMatchObject({ ok: true, dados: { pronta: false, codigo: 'operacional_ausente' } })
  })

  it('processo vivo e prontidão sem conexão são independentes', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, new TypeError('Failed to fetch'))
    const s = await buscarSituacao(sinal())
    expect(s.ping.ok).toBe(true)
    expect(s.prontidao.ok).toBe(false)
  })

  it('cancelada: rejeita (o hook descarta), não vira falha exibida', async () => {
    api.responder(PING, 'pendente')
    api.responder(SAUDE, 'pendente')
    const controle = new AbortController()
    const rodada = buscarSituacao(controle.signal)
    controle.abort()
    await expect(rodada).rejects.toMatchObject({ name: 'AbortError' })
  })
})

describe('proximaConsultaSaude', () => {
  const com = (prontidao: SituacaoSaude['prontidao']) =>
    ({ fase: 'sucesso', dados: { ping: { ok: true, dados: { versao: '1' } }, prontidao } }) as const
  const indisponivel = (retryAfterS: number | null) =>
    com({ ok: true, dados: { pronta: false, verificacoes: [], retryAfterS } })

  it('10 s por padrão (pronta, falha de consulta ou erro inesperado)', () => {
    expect(INTERVALO_SAUDE_MS).toBe(10_000)
    expect(proximaConsultaSaude(com({ ok: true, dados: { pronta: true, verificacoes: [], retryAfterS: null } }))).toBe(10_000)
    expect(proximaConsultaSaude(com({ ok: false, erro: new ErroConexao('rede') }))).toBe(10_000)
    expect(proximaConsultaSaude({ fase: 'erro', erro: new Error('x') })).toBe(10_000)
    expect(proximaConsultaSaude(indisponivel(null))).toBe(10_000)
  })

  it('Retry-After menor que 10 s não acelera; maior, espera o pedido', () => {
    expect(proximaConsultaSaude(indisponivel(5))).toBe(10_000)
    expect(proximaConsultaSaude(indisponivel(30))).toBe(30_000)
  })
})
