import { render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ObservadorFalso } from '../testes/observadorFalso.ts'
import { FAIXA_ATIVA, useItemAtivo } from './useItemAtivo.ts'
import { useRevelarAoRolar } from './useRevelarAoRolar.ts'

const IDS = ['a', 'b', 'c'] as const

function Lista() {
  const ativo = useItemAtivo(IDS, (id) => `item-${id}`)
  return (
    <>
      <p data-testid="ativo">{ativo ?? 'nenhum'}</p>
      {IDS.map((id) => (
        <section key={id} id={`item-${id}`} />
      ))}
    </>
  )
}

function Revelaveis() {
  useRevelarAoRolar()
  return (
    <>
      <div data-testid="um" data-revelar />
      <div data-testid="dois" data-revelar />
      <div data-testid="fixo" />
    </>
  )
}

const elemento = (id: string) => document.getElementById(id)!
const ativo = () => screen.getByTestId('ativo').textContent

describe('useItemAtivo', () => {
  beforeEach(() => {
    ObservadorFalso.reiniciar()
    vi.stubGlobal('IntersectionObserver', ObservadorFalso)
  })
  afterEach(() => vi.unstubAllGlobals())

  it('observa a faixa do meio da tela', () => {
    render(<Lista />)
    expect(ObservadorFalso.instancias[0]?.opcoes?.rootMargin).toBe(FAIXA_ATIVA)
    expect(ObservadorFalso.instancias[0]?.alvos.size).toBe(3)
  })

  it('o item que entra na faixa fica ativo e continua até outro entrar', () => {
    render(<Lista />)
    expect(ativo()).toBe('nenhum')
    ObservadorFalso.mostrar(elemento('item-a'), true)
    expect(ativo()).toBe('a')
    // saiu por cima (rolando para baixo), no vão antes do próximo: continua o mesmo
    ObservadorFalso.mostrar(elemento('item-a'), false, -200)
    expect(ativo()).toBe('a')
    ObservadorFalso.mostrar(elemento('item-b'), true)
    expect(ativo()).toBe('b')
  })

  it('ao voltar para antes do primeiro (ele sai por baixo), nenhum fica ativo', () => {
    render(<Lista />)
    ObservadorFalso.mostrar(elemento('item-a'), true)
    ObservadorFalso.mostrar(elemento('item-a'), false, 500)
    expect(ativo()).toBe('nenhum')
  })

  it('a saída por baixo de outro item que não o primeiro não apaga o ativo', () => {
    render(<Lista />)
    ObservadorFalso.mostrar(elemento('item-b'), true)
    ObservadorFalso.mostrar(elemento('item-c'), false, 500)
    expect(ativo()).toBe('b')
  })

  it('sem IntersectionObserver, nenhum item fica ativo e nada quebra', () => {
    vi.stubGlobal('IntersectionObserver', undefined)
    render(<Lista />)
    expect(ativo()).toBe('nenhum')
  })
})

describe('useRevelarAoRolar', () => {
  beforeEach(() => {
    ObservadorFalso.reiniciar()
    vi.stubGlobal('IntersectionObserver', ObservadorFalso)
  })
  afterEach(() => vi.unstubAllGlobals())

  it('revela cada elemento quando ele entra na tela, uma vez só', () => {
    render(<Revelaveis />)
    const um = screen.getByTestId('um')
    expect(um).not.toHaveAttribute('data-visivel')
    ObservadorFalso.mostrar(um, true)
    expect(um).toHaveAttribute('data-visivel')
    expect(screen.getByTestId('dois')).not.toHaveAttribute('data-visivel')
    // depois de revelado, deixa de ser observado: sair da tela não o esconde
    expect(ObservadorFalso.instancias[0]?.alvos.has(um)).toBe(false)
  })

  it('só observa o que está marcado com data-revelar', () => {
    render(<Revelaveis />)
    expect(ObservadorFalso.instancias[0]?.alvos.has(screen.getByTestId('fixo'))).toBe(false)
  })

  it('sem IntersectionObserver, revela tudo de imediato', () => {
    vi.stubGlobal('IntersectionObserver', undefined)
    render(<Revelaveis />)
    expect(screen.getByTestId('um')).toHaveAttribute('data-visivel')
    expect(screen.getByTestId('dois')).toHaveAttribute('data-visivel')
  })
})
