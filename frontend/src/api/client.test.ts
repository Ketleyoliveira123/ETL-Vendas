import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  CODIGO_RESPOSTA_INESPERADA,
  ErroApi,
  ErroConexao,
  api,
  foiCancelada,
  lerRetryAfter,
  requisitar,
} from './client'

function json(corpo: unknown, status = 200, cabecalhos: Record<string, string> = {}) {
  return new Response(JSON.stringify(corpo), {
    status,
    headers: { 'content-type': 'application/json', ...cabecalhos },
  })
}

function simularFetch(...respostas: (Response | Error)[]) {
  const fila = [...respostas]
  const fetchFalso = vi.fn(async () => {
    const proxima = fila.shift()
    if (!proxima) throw new Error('nenhuma resposta simulada')
    if (proxima instanceof Error) throw proxima
    return proxima
  })
  vi.stubGlobal('fetch', fetchFalso)
  return fetchFalso
}

async function capturar(promessa: Promise<unknown>): Promise<unknown> {
  try {
    await promessa
  } catch (erro) {
    return erro
  }
  throw new Error('a promessa deveria ter falhado')
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('requisitar: sucesso', () => {
  it('prefixa /api, pede JSON e devolve dados, status e cabeçalhos', async () => {
    const fetchFalso = simularFetch(json({ status: 'ok', versao: '0.1.0' }, 200, { 'x-teste': '1' }))
    const resposta = await requisitar('/ping')
    expect(resposta.dados).toEqual({ status: 'ok', versao: '0.1.0' })
    expect(resposta.status).toBe(200)
    expect(resposta.cabecalhos.get('x-teste')).toBe('1')
    const [url, init] = fetchFalso.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe('/api/ping')
    expect(init.method).toBe('GET')
    expect(init.headers).toEqual({ Accept: 'application/json' })
  })

  it('2xx sem JSON vira resposta_inesperada', async () => {
    simularFetch(new Response('<html></html>', { status: 200, headers: { 'content-type': 'text/html' } }))
    const erro = await capturar(requisitar('/ping'))
    expect(erro).toBeInstanceOf(ErroApi)
    expect((erro as ErroApi).codigo).toBe(CODIGO_RESPOSTA_INESPERADA)
  })
})

describe('requisitar: erros da API', () => {
  it('lê o envelope {detail} e o Retry-After', async () => {
    simularFetch(
      json({ detail: { codigo: 'promocao_em_andamento', mensagem: 'aguarde' } }, 503, { 'retry-after': '5' }),
    )
    const erro = (await capturar(requisitar('/consultas/painel'))) as ErroApi
    expect(erro).toBeInstanceOf(ErroApi)
    expect(erro.status).toBe(503)
    expect(erro.codigo).toBe('promocao_em_andamento')
    expect(erro.message).toBe('aguarde')
    expect(erro.retryAfterS).toBe(5)
  })

  it('sem Retry-After, retryAfterS é null (não repetir em laço)', async () => {
    simularFetch(json({ detail: { codigo: 'operacional_ausente', mensagem: 'sem dados' } }, 503))
    const erro = (await capturar(requisitar('/consultas/painel'))) as ErroApi
    expect(erro.retryAfterS).toBeNull()
  })

  it('preserva as chaves extras do detail (verificações da saúde)', async () => {
    const verificacoes = [
      { nome: 'aplicacao', status: 'ok' },
      { nome: 'metadados', status: 'ok' },
      { nome: 'situacao_operacional', status: 'ok' },
      { nome: 'conexao_operacional', status: 'falhou', codigo: 'operacional_ausente' },
      { nome: 'tabela_vendas', status: 'nao_verificado' },
      { nome: 'colunas_vendas', status: 'nao_verificado' },
    ]
    simularFetch(json({ detail: { codigo: 'operacional_ausente', mensagem: 'x', verificacoes } }, 503))
    const erro = (await capturar(api.saude())) as ErroApi
    expect(erro.detalhe.verificacoes).toEqual(verificacoes)
  })

  it('corpo fora do contrato vira resposta_inesperada, sem expor o texto recebido', async () => {
    simularFetch(
      new Response('Traceback (most recent call last): C:\\segredo', {
        status: 502,
        headers: { 'content-type': 'text/plain' },
      }),
    )
    const erro = (await capturar(requisitar('/saude'))) as ErroApi
    expect(erro.codigo).toBe(CODIGO_RESPOSTA_INESPERADA)
    expect(erro.status).toBe(502)
    expect(erro.message).not.toMatch(/Traceback|segredo/)
  })

  it.each([
    [{ codigo: 'banco_ocupado' }],
    [{ codigo: 5, mensagem: 'm' }],
    [{ mensagem: 'm' }],
    ['texto'],
  ])('detail incompleto (%j) vira resposta_inesperada, nunca mensagem indefinida', async (detail) => {
    simularFetch(json({ detail }, 503))
    const erro = (await capturar(requisitar('/saude'))) as ErroApi
    expect(erro.codigo).toBe(CODIGO_RESPOSTA_INESPERADA)
    expect(typeof erro.message).toBe('string')
    expect(erro.message).not.toBe('')
  })

  it('detail em outro formato (lista de validação) também vira resposta_inesperada', async () => {
    simularFetch(json({ detail: [{ loc: ['path', 'id'], msg: 'x' }] }, 422))
    const erro = (await capturar(requisitar('/uploads/x'))) as ErroApi
    expect(erro.codigo).toBe(CODIGO_RESPOSTA_INESPERADA)
  })
})

describe('requisitar: conexão e cancelamento', () => {
  it('falha de rede vira ErroConexao("rede")', async () => {
    simularFetch(new TypeError('Failed to fetch'))
    const erro = (await capturar(requisitar('/ping'))) as ErroConexao
    expect(erro).toBeInstanceOf(ErroConexao)
    expect(erro.motivo).toBe('rede')
  })

  it('prazo esgotado vira ErroConexao("prazo_esgotado")', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (_url: string, init: RequestInit) =>
          new Promise((_resolver, rejeitar) => {
            init.signal?.addEventListener('abort', () => rejeitar(new DOMException('abortada', 'AbortError')))
          }),
      ),
    )
    const erro = (await capturar(requisitar('/ping', { prazoMs: 10 }))) as ErroConexao
    expect(erro).toBeInstanceOf(ErroConexao)
    expect(erro.motivo).toBe('prazo_esgotado')
  })

  it('cancelamento pelo chamador devolve AbortError', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (_url: string, init: RequestInit) =>
          new Promise((_resolver, rejeitar) => {
            init.signal?.addEventListener('abort', () => rejeitar(new DOMException('abortada', 'AbortError')))
          }),
      ),
    )
    const controle = new AbortController()
    const promessa = capturar(requisitar('/ping', { sinal: controle.signal }))
    controle.abort()
    expect(foiCancelada(await promessa)).toBe(true)
  })

  it('sinal já cancelado não chega a chamar o fetch', async () => {
    const fetchFalso = simularFetch(json({}))
    const controle = new AbortController()
    controle.abort()
    expect(foiCancelada(await capturar(requisitar('/ping', { sinal: controle.signal })))).toBe(true)
    expect(fetchFalso).not.toHaveBeenCalled()
  })
})

describe('lerRetryAfter', () => {
  const agora = Date.parse('2026-12-28T12:00:00Z')

  it.each([
    ['5', 5],
    [' 12 ', 12],
    ['0', 0],
  ])('segundos: %j → %d', (valor, esperado) => {
    expect(lerRetryAfter(valor, agora)).toBe(esperado)
  })

  it('data HTTP futura → segundos até ela; passada → 0', () => {
    expect(lerRetryAfter('Mon, 28 Dec 2026 12:00:07 GMT', agora)).toBe(7)
    expect(lerRetryAfter('Mon, 28 Dec 2026 11:00:00 GMT', agora)).toBe(0)
  })

  it('ausente ou inválido → null', () => {
    expect(lerRetryAfter(null, agora)).toBeNull()
    expect(lerRetryAfter('amanhã', agora)).toBeNull()
  })
})

describe('api: uma função por rota real', () => {
  it('codifica ids no caminho e usa POST nas ações', async () => {
    const fetchFalso = simularFetch(json({}), json({}), json({}), json({}))
    await api.obterExecucao('a/b?c')
    await api.preValidar('u 1')
    await api.iniciarExecucao('u1')
    await api.obterExecucaoDoUpload('u1')
    const chamadas = fetchFalso.mock.calls as unknown as [string, RequestInit][]
    expect(chamadas.map(([url, init]) => `${init.method} ${url}`)).toEqual([
      'GET /api/execucoes/a%2Fb%3Fc',
      'POST /api/uploads/u%201/pre-validacao',
      'POST /api/uploads/u1/execucao',
      'GET /api/uploads/u1/execucao',
    ])
  })

  it('o envio monta o multipart com os três campos esperados pela API', async () => {
    const fetchFalso = simularFetch(json({}, 201))
    const arquivo = (nome: string) => new File(['a,b\n'], nome, { type: 'text/csv' })
    await api.enviarUpload({
      vendas: arquivo('vendas.csv'),
      clientes: arquivo('clientes.csv'),
      produtos: arquivo('produtos.csv'),
    })
    const [url, init] = fetchFalso.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe('/api/uploads')
    expect(init.method).toBe('POST')
    const corpo = init.body as FormData
    expect([...corpo.keys()].sort()).toEqual(['clientes', 'produtos', 'vendas'])
    expect((corpo.get('vendas') as File).name).toBe('vendas.csv')
  })
})
