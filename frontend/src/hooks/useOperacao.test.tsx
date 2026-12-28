import { act, renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { useOperacao } from './useOperacao'

function controlavel<T>() {
  let resolver!: (valor: T) => void
  let rejeitar!: (erro: unknown) => void
  const promessa = new Promise<T>((r, j) => {
    resolver = r
    rejeitar = j
  })
  return { promessa, resolver, rejeitar }
}

describe('useOperacao', () => {
  it('começa sem nada em curso', () => {
    const { result } = renderHook(() => useOperacao())
    expect(result.current.emCurso).toBeNull()
  })

  it('marca a ação em curso e devolve o valor', async () => {
    const { result } = renderHook(() => useOperacao())
    const p = controlavel<number>()
    let fim: Promise<unknown> = Promise.resolve()
    act(() => {
      fim = result.current.executar('envio', () => p.promessa)
    })
    expect(result.current.emCurso).toBe('envio')
    await act(async () => p.resolver(7))
    expect(await fim).toEqual({ ok: true, valor: 7 })
    expect(result.current.emCurso).toBeNull()
  })

  it('falha vira { ok: false } e libera a trava', async () => {
    const { result } = renderHook(() => useOperacao())
    const falha = new Error('x')
    let r: unknown
    await act(async () => {
      r = await result.current.executar('envio', async () => {
        throw falha
      })
    })
    expect(r).toEqual({ ok: false, erro: falha })
    expect(result.current.emCurso).toBeNull()
  })

  it('clique duplo no mesmo instante: a segunda ação não roda', async () => {
    const { result } = renderHook(() => useOperacao())
    const p = controlavel<string>()
    let chamadas = 0
    const acao = () => {
      chamadas += 1
      return p.promessa
    }
    let segunda: unknown = 'não chamada'
    act(() => {
      void result.current.executar('a', acao)
      // mesmo render, antes do React atualizar emCurso
      segunda = result.current.executar('b', acao)
    })
    expect(await segunda).toBeNull()
    expect(chamadas).toBe(1)
    expect(result.current.emCurso).toBe('a')
    await act(async () => p.resolver('ok'))

    // depois de terminar, uma nova ação roda
    let terceira: unknown
    await act(async () => {
      terceira = await result.current.executar('c', async () => 'de novo')
    })
    expect(terceira).toEqual({ ok: true, valor: 'de novo' })
  })

  it('desmontar cancela o sinal da ação em curso', () => {
    const { result, unmount } = renderHook(() => useOperacao())
    let sinal: AbortSignal | undefined
    act(() => {
      void result.current.executar('a', (s) => {
        sinal = s
        return new Promise(() => {})
      })
    })
    expect(sinal?.aborted).toBe(false)
    unmount()
    expect(sinal?.aborted).toBe(true)
  })
})
