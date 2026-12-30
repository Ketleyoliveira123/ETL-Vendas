import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { IdAlvo } from '../cena/alvos.ts'
import { en } from '../conteudo/en.ts'
import { pt } from '../conteudo/pt.ts'
import { ProvedorIdioma } from '../idioma/ProvedorIdioma.tsx'
import type { EstadoNarrativa } from '../rolagem/narrativa.ts'
import { Fluxo } from './Fluxo.tsx'

// a narrativa vem da rolagem (testada à parte); aqui ela é controlada pelo teste
const controle = vi.hoisted(() => ({ estado: null as EstadoNarrativa | null, avisar: () => {} }))
vi.mock('../rolagem/useNarrativa.ts', async (original) => {
  const { useSyncExternalStore } = await import('react')
  const ouvintes = new Set<() => void>()
  controle.avisar = () => ouvintes.forEach((o) => o())
  return {
    ...(await original<typeof import('../rolagem/useNarrativa.ts')>()),
    useNarrativa: () =>
      useSyncExternalStore(
        (o) => {
          ouvintes.add(o)
          return () => ouvintes.delete(o)
        },
        () => controle.estado,
      ),
  }
})

// a área visual é um dublê que expõe o progresso e permite "clicar" num elemento da cena
vi.mock('../cena/AreaFluxo.tsx', () => ({
  AreaFluxo: (props: { progresso?: number | null; modoSelecao?: string; aoSelecionar?: (alvo: IdAlvo | null) => void }) => (
    <div data-testid="area-fluxo" data-progresso={props.progresso ?? ''} data-modo-selecao={props.modoSelecao}>
      <button onClick={() => props.aoSelecionar?.('backup')}>cena: backup</button>
    </div>
  ),
}))

function narrativa(estado: EstadoNarrativa | null) {
  act(() => {
    controle.estado = estado
    controle.avisar()
  })
}

const rolar = vi.fn()

beforeEach(() => {
  controle.estado = null
  window.history.replaceState(null, '', '/?lang=pt')
  vi.stubGlobal('scrollTo', rolar)
  rolar.mockClear()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function renderizar(idioma: 'pt' | 'en' = 'pt') {
  window.history.replaceState(null, '', `/?lang=${idioma}`)
  return render(
    <ProvedorIdioma>
      <Fluxo />
    </ProvedorIdioma>,
  )
}

const explorador = () => screen.getByRole('navigation', { name: pt.fluxo.narrativa.rotulo })
const botao = (nome: string) => within(explorador()).getByRole('button', { name: nome })

describe('narrativa do fluxo', () => {
  it('antes da narrativa: o explorador anuncia os dez passos e só deixa avançar', () => {
    renderizar()
    expect(explorador()).toHaveTextContent('10 passos, do upload ao painel')
    expect(botao(pt.fluxo.narrativa.anterior)).toHaveAttribute('aria-disabled', 'true')
    expect(botao(pt.fluxo.narrativa.proximo)).not.toHaveAttribute('aria-disabled')
    expect(screen.getByTestId('area-fluxo')).toHaveAttribute('data-progresso', '')
    expect(screen.getByRole('list').querySelector('[aria-current]')).toBeNull()
  })

  it('o passo ativo é marcado (aria-current) e o explorador mostra onde a pessoa está', () => {
    renderizar()
    narrativa({ ativo: 5, progresso: 3 / 7 })
    const passos = within(screen.getByRole('list')).getAllByRole('listitem')
    expect(passos[5]).toHaveAttribute('aria-current', 'step')
    expect(passos.filter((p) => p.hasAttribute('aria-current'))).toHaveLength(1)
    expect(explorador()).toHaveTextContent('Passo 6 de 10')
    expect(explorador()).toHaveTextContent('Carga')
    expect(screen.getByTestId('area-fluxo')).toHaveAttribute('data-progresso', String(3 / 7))
  })

  it('os botões levam ao passo vizinho e anunciam para onde foram, sem tirar o foco do botão', () => {
    renderizar()
    narrativa({ ativo: 2, progresso: 0.1 })
    const proximo = botao(pt.fluxo.narrativa.proximo)
    proximo.focus()
    fireEvent.click(proximo)
    expect(rolar).toHaveBeenCalledTimes(1)
    expect(document.activeElement).toBe(proximo)
    expect(screen.getByText('Passo 4 de 10: Limpeza')).toHaveAttribute('aria-live', 'polite')
    fireEvent.click(botao(pt.fluxo.narrativa.anterior))
    expect(screen.getByText('Passo 2 de 10: Pré-validação')).toBeInTheDocument()
  })

  it('no primeiro e no último passo, o botão daquele lado fica indisponível e não rola', () => {
    renderizar()
    narrativa({ ativo: 9, progresso: 1 })
    expect(botao(pt.fluxo.narrativa.proximo)).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(botao(pt.fluxo.narrativa.proximo))
    expect(rolar).not.toHaveBeenCalled()
    narrativa({ ativo: 0, progresso: 0 })
    fireEvent.click(botao(pt.fluxo.narrativa.anterior))
    expect(rolar).not.toHaveBeenCalled()
  })

  it('sem narrativa, "próximo" leva ao primeiro passo', () => {
    renderizar()
    fireEvent.click(botao(pt.fluxo.narrativa.proximo))
    expect(screen.getByText('Passo 1 de 10: Upload')).toBeInTheDocument()
  })

  it('um clique num elemento da cena leva ao passo dele (sem aproximar a câmera)', () => {
    renderizar()
    expect(screen.getByTestId('area-fluxo')).toHaveAttribute('data-modo-selecao', 'avisar')
    fireEvent.click(screen.getByText('cena: backup'))
    expect(rolar).toHaveBeenCalledTimes(1)
    expect(screen.getByText('Passo 8 de 10: Backup')).toBeInTheDocument()
  })

  it('com movimento reduzido, o salto é instantâneo', () => {
    vi.stubGlobal('matchMedia', (consulta: string) => ({
      matches: consulta.includes('reduce'),
      addEventListener: () => {},
      removeEventListener: () => {},
    }))
    renderizar()
    fireEvent.click(botao(pt.fluxo.narrativa.proximo))
    expect(rolar).toHaveBeenCalledWith(expect.objectContaining({ behavior: 'auto' }))
  })

  it('em inglês, o explorador e os passos vêm traduzidos', () => {
    renderizar('en')
    const nav = screen.getByRole('navigation', { name: en.fluxo.narrativa.rotulo })
    expect(nav).toHaveTextContent('10 steps, from upload to dashboard')
    narrativa({ ativo: 0, progresso: 0 })
    expect(nav).toHaveTextContent('Step 1 of 10')
  })
})
