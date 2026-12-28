import { act, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ContagemRegressiva } from './ContagemRegressiva'

beforeEach(() => vi.useFakeTimers({ now: 0 }))
afterEach(() => vi.useRealTimers())

describe('ContagemRegressiva', () => {
  it('o número visível diminui a cada segundo até "Tentando novamente…"', () => {
    render(<ContagemRegressiva ate={3_000} />)
    expect(screen.getByText('Nova tentativa automática em 3 s.')).toBeInTheDocument()
    act(() => vi.advanceTimersByTime(1_000))
    expect(screen.getByText('Nova tentativa automática em 2 s.')).toBeInTheDocument()
    act(() => vi.advanceTimersByTime(1_000))
    expect(screen.getByText('Nova tentativa automática em 1 s.')).toBeInTheDocument()
    act(() => vi.advanceTimersByTime(1_000))
    expect(screen.getByText('Tentando novamente…')).toBeInTheDocument()
  })

  it('arredonda para cima (4,5 s → 5 s)', () => {
    render(<ContagemRegressiva ate={4_500} />)
    expect(screen.getByText('Nova tentativa automática em 5 s.')).toBeInTheDocument()
  })

  it('o leitor de tela recebe uma frase fixa; o número que muda fica escondido dele', () => {
    render(<ContagemRegressiva ate={5_000} />)
    const visivel = screen.getByText('Nova tentativa automática em 5 s.')
    expect(visivel).toHaveAttribute('aria-hidden', 'true')
    act(() => vi.advanceTimersByTime(2_000))
    expect(screen.getByText('Nova tentativa automática em 5 segundos.')).toHaveClass('somente-leitor-de-tela')
  })

  it('desmontar para o relógio', () => {
    const { unmount } = render(<ContagemRegressiva ate={5_000} />)
    unmount()
    expect(vi.getTimerCount()).toBe(0)
  })
})
