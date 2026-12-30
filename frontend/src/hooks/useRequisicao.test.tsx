import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ErroApi } from '../api/client'
import { useRequisicao } from './useRequisicao'

/** Promessa controlada pelo teste. */
function controlavel<T>() {
  let resolver!: (valor: T) => void
  let rejeitar!: (erro: unknown) => void
  const promessa = new Promise<T>((r, j) => {
    resolver = r
    rejeitar = j
  })
  return { promessa, resolver, rejeitar }
}

const ocupado = (retryAfterS: number | null) =>
  new ErroApi(503, { codigo: 'promocao_em_andamento', mensagem: 'aguarde' }, retryAfterS)

/** Deixa as promessas já resolvidas chegarem ao React. */
const assentar = () => act(async () => {})

afterEach(() => {
  vi.useRealTimers()
})

describe('useRequisicao: estados', () => {
  it('chave null: ocioso e nenhuma busca', () => {
    const buscar = vi.fn()
    const { result } = renderHook(() => useRequisicao(null, buscar))
    expect(result.current.estado).toEqual({ fase: 'ocioso' })
    expect(result.current.anterior).toBeNull()
    expect(buscar).not.toHaveBeenCalled()
  })

  it('carregando → sucesso, com o instante da consulta', async () => {
    vi.useFakeTimers({ now: new Date('2026-12-28T12:00:00Z') })
    const p = controlavel<number>()
    const { result } = renderHook(() => useRequisicao('a', () => p.promessa))
    expect(result.current.estado).toEqual({ fase: 'carregando' })
    await act(async () => p.resolver(42))
    expect(result.current.estado).toEqual({ fase: 'sucesso', dados: 42, obtidoEm: Date.parse('2026-12-28T12:00:00Z') })
  })

  it('carregando → erro, sem nova tentativa por padrão', async () => {
    const p = controlavel<number>()
    const { result } = renderHook(() => useRequisicao('a', () => p.promessa))
    const falha = new Error('x')
    await act(async () => p.rejeitar(falha))
    expect(result.current.estado).toEqual({ fase: 'erro', erro: falha, novaTentativaEmS: null })
  })

  it('trocar a chave cancela a busca anterior e descarta a resposta atrasada', async () => {
    const primeira = controlavel<string>()
    const segunda = controlavel<string>()
    const sinais: AbortSignal[] = []
    const buscar = vi.fn((sinal: AbortSignal) => {
      sinais.push(sinal)
      return sinais.length === 1 ? primeira.promessa : segunda.promessa
    })
    const { result, rerender } = renderHook(({ chave }) => useRequisicao(chave, buscar), {
      initialProps: { chave: 'a' },
    })
    rerender({ chave: 'b' })
    expect(sinais[0]?.aborted).toBe(true)
    expect(result.current.estado).toEqual({ fase: 'carregando' })

    await act(async () => segunda.resolver('de b'))
    await act(async () => primeira.resolver('de a, atrasada'))
    expect(result.current.estado).toMatchObject({ fase: 'sucesso', dados: 'de b' })
  })

  it('desmontar cancela a busca em curso', () => {
    let sinal: AbortSignal | undefined
    const { unmount } = renderHook(() =>
      useRequisicao('a', (s) => {
        sinal = s
        return new Promise<never>(() => {})
      }),
    )
    unmount()
    expect(sinal?.aborted).toBe(true)
  })
})

describe('useRequisicao: recarregar e anterior', () => {
  it('recarregar repete a busca e mantém o sucesso anterior enquanto carrega', async () => {
    const respostas = [controlavel<number>(), controlavel<number>()]
    let n = 0
    const buscar = vi.fn(() => respostas[n++]!.promessa)
    const { result } = renderHook(() => useRequisicao('a', buscar))
    await act(async () => respostas[0]!.resolver(1))

    act(() => result.current.recarregar())
    expect(result.current.estado).toEqual({ fase: 'carregando' })
    expect(result.current.anterior?.dados).toBe(1)

    await act(async () => respostas[1]!.resolver(2))
    expect(result.current.estado).toMatchObject({ fase: 'sucesso', dados: 2 })
    expect(buscar).toHaveBeenCalledTimes(2)
  })

  it('depois de uma falha, o anterior continua disponível', async () => {
    let n = 0
    const buscar = vi.fn(async () => {
      n += 1
      if (n === 2) throw new Error('caiu')
      return n
    })
    const { result } = renderHook(() => useRequisicao('a', buscar))
    await assentar()
    act(() => result.current.recarregar())
    await assentar()
    expect(result.current.estado.fase).toBe('erro')
    expect(result.current.anterior?.dados).toBe(1)
  })

  it('o anterior é da chave: outra chave começa sem anterior', async () => {
    const buscar = vi.fn(async () => 'x')
    const { result, rerender } = renderHook(({ chave }) => useRequisicao(chave, buscar), {
      initialProps: { chave: 'a' },
    })
    await assentar()
    expect(result.current.anterior?.dados).toBe('x')
    rerender({ chave: 'b' })
    expect(result.current.anterior).toBeNull()
  })
})

describe('useRequisicao: nova tentativa automática (Retry-After)', () => {
  it('com Retry-After, agenda a nova tentativa no tempo pedido', async () => {
    vi.useFakeTimers()
    let n = 0
    const buscar = vi.fn(async () => {
      n += 1
      if (n === 1) throw ocupado(5)
      return 'ok'
    })
    const { result } = renderHook(() => useRequisicao('a', buscar, { maxTentativasAuto: 3 }))
    await assentar()
    expect(result.current.estado).toMatchObject({ fase: 'erro', novaTentativaEmS: 5 })

    await act(() => vi.advanceTimersByTimeAsync(4_999))
    expect(buscar).toHaveBeenCalledTimes(1)
    await act(() => vi.advanceTimersByTimeAsync(1))
    expect(buscar).toHaveBeenCalledTimes(2)
    expect(result.current.estado).toMatchObject({ fase: 'sucesso', dados: 'ok' })
  })

  it('sem Retry-After, nunca repete sozinho', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn(async () => {
      throw ocupado(null)
    })
    const { result } = renderHook(() => useRequisicao('a', buscar, { maxTentativasAuto: 3 }))
    await assentar()
    expect(result.current.estado).toMatchObject({ fase: 'erro', novaTentativaEmS: null })
    await act(() => vi.advanceTimersByTimeAsync(600_000))
    expect(buscar).toHaveBeenCalledTimes(1)
  })

  it('erro que não é da API (ex.: rede) não repete sozinho', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn(async () => {
      throw new TypeError('rede')
    })
    renderHook(() => useRequisicao('a', buscar, { maxTentativasAuto: 3 }))
    await act(() => vi.advanceTimersByTimeAsync(600_000))
    expect(buscar).toHaveBeenCalledTimes(1)
  })

  it('Retry-After 0 espera pelo menos 1 s', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn(async () => {
      throw ocupado(0)
    })
    const { result } = renderHook(() => useRequisicao('a', buscar, { maxTentativasAuto: 1 }))
    await assentar()
    expect(result.current.estado).toMatchObject({ novaTentativaEmS: 1 })
    await act(() => vi.advanceTimersByTimeAsync(999))
    expect(buscar).toHaveBeenCalledTimes(1)
  })

  it('para depois do máximo de tentativas seguidas; recarregar recomeça a contagem', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn(async () => {
      throw ocupado(5)
    })
    const { result } = renderHook(() => useRequisicao('a', buscar, { maxTentativasAuto: 2 }))
    await assentar()
    const esperar = async (vezes: number) => {
      // um act por espera: o React só renderiza (e dispara a próxima busca) ao fim de cada act
      for (let i = 0; i < vezes; i++) await act(() => vi.advanceTimersByTimeAsync(5_000))
    }
    await esperar(6)
    expect(buscar).toHaveBeenCalledTimes(3) // a inicial + 2 automáticas
    expect(result.current.estado).toMatchObject({ fase: 'erro', novaTentativaEmS: null })

    act(() => result.current.recarregar())
    await assentar()
    expect(result.current.estado).toMatchObject({ novaTentativaEmS: 5 })
    await esperar(6)
    expect(buscar).toHaveBeenCalledTimes(6)
  })

  it('depois de um sucesso, uma nova falha volta a ter tentativas automáticas', async () => {
    vi.useFakeTimers()
    // falha, sucesso, depois falhas seguidas: as automáticas recomeçam do zero
    const roteiro = ['falha', 'ok', 'falha', 'falha', 'falha']
    let n = 0
    const buscar = vi.fn(async () => {
      const passo = roteiro[n++] ?? 'falha'
      if (passo === 'falha') throw ocupado(5)
      return passo
    })
    const { result } = renderHook(() => useRequisicao('a', buscar, { maxTentativasAuto: 1 }))
    await assentar()
    await act(() => vi.advanceTimersByTimeAsync(5_000)) // 1 automática → ok
    expect(result.current.estado).toMatchObject({ fase: 'sucesso' })
    act(() => result.current.recarregar()) // falha → 1 automática de novo
    await assentar()
    expect(result.current.estado).toMatchObject({ novaTentativaEmS: 5 })
  })

  it('trocar a chave cancela a tentativa agendada da chave anterior', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn((sinal: AbortSignal) => {
      if (buscar.mock.calls.length === 1) return Promise.reject(ocupado(5))
      return new Promise<never>((_r, rejeitar) => sinal.addEventListener('abort', () => rejeitar(new DOMException('x', 'AbortError'))))
    })
    const { rerender } = renderHook(({ chave }) => useRequisicao(chave, buscar, { maxTentativasAuto: 3 }), {
      initialProps: { chave: 'a' },
    })
    await assentar()
    rerender({ chave: 'b' })
    for (let i = 0; i < 4; i++) await act(() => vi.advanceTimersByTimeAsync(5_000))
    expect(buscar).toHaveBeenCalledTimes(2) // a e b; nenhuma busca extra disparada pelo timer de a
  })

  it('desmontar cancela a tentativa agendada', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn(async () => {
      throw ocupado(5)
    })
    const { unmount } = renderHook(() => useRequisicao('a', buscar, { maxTentativasAuto: 3 }))
    await assentar()
    unmount()
    await act(() => vi.advanceTimersByTimeAsync(60_000))
    expect(buscar).toHaveBeenCalledTimes(1)
  })
})

describe('useRequisicao: acompanhamento (proximaBuscaEmMs)', () => {
  it('depois de um sucesso, consulta de novo no intervalo pedido, sem sobreposição', async () => {
    vi.useFakeTimers()
    const respostas = [controlavel<string>(), controlavel<string>()]
    let n = 0
    const buscar = vi.fn(() => respostas[n++]!.promessa)
    const proxima = vi.fn(() => 2_000)
    const { result } = renderHook(() => useRequisicao('a', buscar, { proximaBuscaEmMs: proxima }))

    // enquanto a primeira não responde, nada é agendado
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(buscar).toHaveBeenCalledTimes(1)

    await act(async () => respostas[0]!.resolver('primeira'))
    expect(proxima).toHaveBeenCalledWith({ fase: 'sucesso', dados: 'primeira' })
    await act(() => vi.advanceTimersByTimeAsync(1_999))
    expect(buscar).toHaveBeenCalledTimes(1)
    await act(() => vi.advanceTimersByTimeAsync(1))
    expect(buscar).toHaveBeenCalledTimes(2)
    // enquanto a nova consulta corre, o último sucesso continua disponível
    expect(result.current.estado).toEqual({ fase: 'carregando' })
    expect(result.current.anterior?.dados).toBe('primeira')
  })

  it('null para o acompanhamento', async () => {
    vi.useFakeTimers()
    let n = 0
    const buscar = vi.fn(async () => ++n)
    renderHook(() => useRequisicao('a', buscar, { proximaBuscaEmMs: (d) => (d.fase === 'sucesso' && d.dados < 3 ? 1_000 : null) }))
    for (let i = 0; i < 6; i++) await act(() => vi.advanceTimersByTimeAsync(1_000))
    expect(buscar).toHaveBeenCalledTimes(3)
  })

  it('erro sem Retry-After: pergunta o intervalo e mostra a espera em segundos', async () => {
    vi.useFakeTimers()
    const falha = new Error('rede')
    const buscar = vi.fn(async () => {
      throw falha
    })
    const proxima = vi.fn(() => 4_500)
    const { result } = renderHook(() => useRequisicao('a', buscar, { proximaBuscaEmMs: proxima }))
    await assentar()
    expect(proxima).toHaveBeenCalledWith({ fase: 'erro', erro: falha })
    expect(result.current.estado).toEqual({ fase: 'erro', erro: falha, novaTentativaEmS: 5 })
    await act(() => vi.advanceTimersByTimeAsync(4_499))
    expect(buscar).toHaveBeenCalledTimes(1)
    await act(() => vi.advanceTimersByTimeAsync(1))
    expect(buscar).toHaveBeenCalledTimes(2)
  })

  it('intervalo curto mostra pelo menos 1 s', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn(async () => {
      throw new Error('x')
    })
    const { result } = renderHook(() => useRequisicao('a', buscar, { proximaBuscaEmMs: () => 10 }))
    await assentar()
    expect(result.current.estado).toMatchObject({ novaTentativaEmS: 1 })
  })

  it('erro com Retry-After segue o Retry-After, não o intervalo', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn(async () => {
      throw ocupado(8)
    })
    const proxima = vi.fn(() => 1_000)
    const { result } = renderHook(() =>
      useRequisicao('a', buscar, { maxTentativasAuto: 2, proximaBuscaEmMs: proxima }),
    )
    await assentar()
    expect(result.current.estado).toMatchObject({ novaTentativaEmS: 8 })
    expect(proxima).not.toHaveBeenCalled()
  })

  it('Retry-After esgotado não cai no intervalo: para', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn(async () => {
      throw ocupado(1)
    })
    const proxima = vi.fn(() => 1_000)
    const { result } = renderHook(() =>
      useRequisicao('a', buscar, { maxTentativasAuto: 1, proximaBuscaEmMs: proxima }),
    )
    for (let i = 0; i < 5; i++) await act(() => vi.advanceTimersByTimeAsync(1_000))
    expect(buscar).toHaveBeenCalledTimes(2)
    expect(proxima).not.toHaveBeenCalled()
    expect(result.current.estado).toMatchObject({ fase: 'erro', novaTentativaEmS: null })
  })

  it('desmontar cancela o acompanhamento agendado', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn(async () => 'x')
    const { unmount } = renderHook(() => useRequisicao('a', buscar, { proximaBuscaEmMs: () => 1_000 }))
    await assentar()
    unmount()
    await act(() => vi.advanceTimersByTimeAsync(5_000))
    expect(buscar).toHaveBeenCalledTimes(1)
  })
})

describe('useRequisicao: erroAnterior e tentativaEm', () => {
  it('na nova tentativa, o erro anterior fica disponível até a resposta', async () => {
    vi.useFakeTimers({ now: new Date('2026-12-28T12:00:00Z') })
    const falha = ocupado(5)
    const segunda = controlavel<string>()
    let n = 0
    const buscar = vi.fn(() => (++n === 1 ? Promise.reject(falha) : segunda.promessa))
    const { result } = renderHook(() => useRequisicao('a', buscar, { maxTentativasAuto: 2 }))
    await assentar()
    expect(result.current.estado.fase).toBe('erro')
    expect(result.current.erroAnterior).toBeNull()
    expect(result.current.tentativaEm).toBe(Date.parse('2026-12-28T12:00:05Z'))

    await act(() => vi.advanceTimersByTimeAsync(5_000))
    expect(result.current.estado).toEqual({ fase: 'carregando' })
    expect(result.current.erroAnterior).toBe(falha)
    expect(result.current.tentativaEm).toBeNull()

    await act(async () => segunda.resolver('ok'))
    expect(result.current.erroAnterior).toBeNull()
  })

  it('tentativaEm segue o intervalo de acompanhamento', async () => {
    vi.useFakeTimers({ now: new Date('2026-12-28T12:00:00Z') })
    const buscar = vi.fn(async () => {
      throw new Error('rede')
    })
    const { result } = renderHook(() => useRequisicao('a', buscar, { proximaBuscaEmMs: () => 4_500 }))
    await assentar()
    expect(result.current.tentativaEm).toBe(Date.parse('2026-12-28T12:00:04.500Z'))
  })

  it('sem nova tentativa: tentativaEm null', async () => {
    const buscar = vi.fn(async () => {
      throw new Error('x')
    })
    const { result } = renderHook(() => useRequisicao('a', buscar))
    await assentar()
    expect(result.current.tentativaEm).toBeNull()
  })

  it('erro de outra chave não vira erroAnterior', async () => {
    const segunda = controlavel<string>()
    const buscar = vi.fn<(sinal: AbortSignal) => Promise<string>>().mockRejectedValueOnce(new Error('a')).mockReturnValue(segunda.promessa)
    const { result, rerender } = renderHook(({ chave }) => useRequisicao(chave, buscar), { initialProps: { chave: 'a' } })
    await assentar()
    rerender({ chave: 'b' })
    expect(result.current.estado).toEqual({ fase: 'carregando' })
    expect(result.current.erroAnterior).toBeNull()
  })

  it('depois de um sucesso, a nova busca não traz erroAnterior', async () => {
    const segunda = controlavel<string>()
    let n = 0
    const buscar = vi.fn(() => (++n === 1 ? Promise.resolve('x') : segunda.promessa))
    const { result } = renderHook(() => useRequisicao('a', buscar))
    await assentar()
    act(() => result.current.recarregar())
    expect(result.current.estado).toEqual({ fase: 'carregando' })
    expect(result.current.erroAnterior).toBeNull()
  })
})

describe('useRequisicao: aba oculta', () => {
  let oculta = false
  const definirOculta = (valor: boolean) => {
    oculta = valor
    document.dispatchEvent(new Event('visibilitychange'))
  }

  beforeEach(() => {
    oculta = false
    vi.spyOn(document, 'hidden', 'get').mockImplementation(() => oculta)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('o acompanhamento não consulta com a aba oculta; consulta assim que ela volta', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn(async () => 'ok')
    renderHook(() => useRequisicao('a', buscar, { proximaBuscaEmMs: () => 2_000 }))
    await assentar()
    expect(buscar).toHaveBeenCalledTimes(1)

    act(() => definirOculta(true))
    await act(() => vi.advanceTimersByTimeAsync(60_000))
    expect(buscar).toHaveBeenCalledTimes(1)

    await act(async () => definirOculta(false))
    expect(buscar).toHaveBeenCalledTimes(2)
    // e o ritmo normal volta
    await act(() => vi.advanceTimersByTimeAsync(2_000))
    expect(buscar).toHaveBeenCalledTimes(3)
  })

  it('a nova tentativa do Retry-After também espera a aba voltar', async () => {
    vi.useFakeTimers()
    let n = 0
    const buscar = vi.fn(async () => {
      n += 1
      if (n === 1) throw ocupado(5)
      return 'ok'
    })
    const { result } = renderHook(() => useRequisicao('a', buscar, { maxTentativasAuto: 3 }))
    await assentar()
    act(() => definirOculta(true))
    await act(() => vi.advanceTimersByTimeAsync(30_000))
    expect(buscar).toHaveBeenCalledTimes(1)
    await act(async () => definirOculta(false))
    expect(buscar).toHaveBeenCalledTimes(2)
    await assentar()
    expect(result.current.estado).toMatchObject({ fase: 'sucesso', dados: 'ok' })
  })

  it('voltar à aba antes da hora marcada não antecipa a consulta', async () => {
    vi.useFakeTimers()
    const buscar = vi.fn(async () => 'ok')
    renderHook(() => useRequisicao('a', buscar, { proximaBuscaEmMs: () => 10_000 }))
    await assentar()
    act(() => definirOculta(true))
    await act(() => vi.advanceTimersByTimeAsync(3_000))
    await act(async () => definirOculta(false))
    expect(buscar).toHaveBeenCalledTimes(1)
    await act(() => vi.advanceTimersByTimeAsync(7_000))
    expect(buscar).toHaveBeenCalledTimes(2)
  })

  it('desmontar com a consulta à espera da aba remove a escuta', async () => {
    vi.useFakeTimers()
    const remover = vi.spyOn(document, 'removeEventListener')
    const buscar = vi.fn(async () => 'ok')
    const { unmount } = renderHook(() => useRequisicao('a', buscar, { proximaBuscaEmMs: () => 1_000 }))
    await assentar()
    act(() => definirOculta(true))
    await act(() => vi.advanceTimersByTimeAsync(1_000))
    unmount()
    expect(remover).toHaveBeenCalledWith('visibilitychange', expect.any(Function))
    await act(async () => definirOculta(false))
    expect(buscar).toHaveBeenCalledTimes(1)
  })
})
