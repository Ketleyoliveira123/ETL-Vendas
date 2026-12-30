import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ProvedorIdioma } from '../idioma/ProvedorIdioma.tsx'
import { AreaFluxo } from './AreaFluxo.tsx'
import { CHAVE_LENTIDAO } from './capacidade.ts'
import type { PropsCena } from './CenaFluxo.tsx'
import type { IdAlvo } from './alvos.ts'

// a cena real precisa de WebGL; aqui entra um dublê que expõe as props e os avisos
const cenaFalha = vi.hoisted(() => ({ lancar: false }))
vi.mock('./CenaFluxo.tsx', () => ({
  default: ({ ativa, foco, progresso, ignorarDesempenho, aoSelecionar, palco, aoFicarPronta, aoFicarLenta, aoPerderContexto }: PropsCena) => {
    if (cenaFalha.lancar) throw new Error('falha simulada da cena')
    return (
      <div
        data-testid="cena-3d"
        data-ativa={String(ativa)}
        data-foco={foco ?? ''}
        data-progresso={progresso ?? ''}
        data-ignorar={String(ignorarDesempenho)}
        data-palco={palco?.current?.dataset.testid ?? ''}
      >
        <button onClick={() => aoSelecionar?.('backup')}>selecionar</button>
        <button onClick={aoFicarPronta}>pronta</button>
        <button onClick={aoFicarLenta}>lenta</button>
        <button onClick={aoPerderContexto}>contexto perdido</button>
      </div>
    )
  },
}))

// --- ambiente controlado -------------------------------------------------------------

class ObservadorFalso {
  static instancias: ObservadorFalso[] = []
  constructor(readonly aviso: IntersectionObserverCallback) {
    ObservadorFalso.instancias.push(this)
  }
  observe() {}
  disconnect() {}
  static mostrar(visivel: boolean) {
    act(() => {
      for (const o of ObservadorFalso.instancias) {
        o.aviso([{ isIntersecting: visivel } as IntersectionObserverEntry], o as unknown as IntersectionObserver)
      }
    })
  }
}

let movimentoReduzido = false
const avisosMovimento = new Set<() => void>()

function simularWebGL(disponivel: boolean) {
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation((() =>
    disponivel ? { getExtension: () => null } : null) as unknown as typeof HTMLCanvasElement.prototype.getContext)
}

beforeEach(() => {
  ObservadorFalso.instancias = []
  vi.stubGlobal('IntersectionObserver', ObservadorFalso)
  movimentoReduzido = false
  avisosMovimento.clear()
  vi.stubGlobal('matchMedia', (consulta: string) => ({
    get matches() {
      return consulta.includes('reduce') && movimentoReduzido
    },
    addEventListener: (_: string, aviso: () => void) => avisosMovimento.add(aviso),
    removeEventListener: (_: string, aviso: () => void) => avisosMovimento.delete(aviso),
  }))
  vi.spyOn(window.navigator, 'hardwareConcurrency', 'get').mockReturnValue(8)
  window.history.replaceState(null, '', '/')
  window.sessionStorage.clear()
  cenaFalha.lancar = false
  simularWebGL(true)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function renderizar(
  foco: IdAlvo | null = null,
  extras: { progresso?: number | null; aoSelecionar?: (alvo: IdAlvo | null) => void; camada?: HTMLElement | null } = {},
) {
  return render(
    <ProvedorIdioma>
      <AreaFluxo foco={foco} {...extras} />
    </ProvedorIdioma>,
  )
}

const area = () => screen.getByTestId('area-fluxo')

// --- testes ----------------------------------------------------------------------------

describe('AreaFluxo: quando usar a cena 3D', () => {
  it('com WebGL, baixa a cena só quando a área aparece; até lá mostra o diagrama', async () => {
    renderizar()
    // dá tempo de sobra para um import dinâmico já disparado se resolver
    await act(() => new Promise((ok) => setTimeout(ok, 100)))
    expect(area()).toHaveAttribute('data-modo', '3d')
    expect(screen.getByTestId('fluxo-estatico')).toBeInTheDocument()
    expect(screen.queryByTestId('cena-3d')).toBeNull()

    ObservadorFalso.mostrar(true)
    expect(await screen.findByTestId('cena-3d')).toHaveAttribute('data-ativa', 'true')
    expect(screen.queryByTestId('fluxo-estatico')).toBeNull()
  })

  it('sem WebGL fica só o diagrama, e a cena nunca é baixada', () => {
    simularWebGL(false)
    renderizar()
    ObservadorFalso.mostrar(true)
    expect(area()).toHaveAttribute('data-modo', 'estatico')
    expect(area()).toHaveAttribute('data-motivo', 'sem_webgl')
    expect(screen.getByTestId('fluxo-estatico')).toBeInTheDocument()
    expect(screen.queryByTestId('cena-3d')).toBeNull()
  })

  it('?cena=estatica força o diagrama', () => {
    window.history.replaceState(null, '', '/?cena=estatica')
    renderizar()
    ObservadorFalso.mostrar(true)
    expect(area()).toHaveAttribute('data-motivo', 'pedido_na_url')
    expect(screen.queryByTestId('cena-3d')).toBeNull()
  })

  it('?cena=3d pede à cena que não se troque por lentidão', async () => {
    window.history.replaceState(null, '', '/?cena=3d')
    renderizar()
    ObservadorFalso.mostrar(true)
    expect(await screen.findByTestId('cena-3d')).toHaveAttribute('data-ignorar', 'true')
  })

  it('repassa a etapa em foco para a cena 3D', async () => {
    renderizar('validacao_staging')
    ObservadorFalso.mostrar(true)
    expect(await screen.findByTestId('cena-3d')).toHaveAttribute('data-foco', 'validacao_staging')
    expect(area()).toHaveAttribute('data-foco', 'validacao_staging')
  })

  it('repassa o progresso da narrativa para a cena 3D', async () => {
    renderizar(null, { progresso: 0.4 })
    ObservadorFalso.mostrar(true)
    expect(await screen.findByTestId('cena-3d')).toHaveAttribute('data-progresso', '0.4')
    expect(area()).toHaveAttribute('data-progresso', '0.4')
  })

  it('avisa quem usa a área quando a pessoa seleciona um elemento na cena', async () => {
    const aoSelecionar = vi.fn()
    renderizar(null, { aoSelecionar })
    ObservadorFalso.mostrar(true)
    await screen.findByTestId('cena-3d')
    fireEvent.click(screen.getByText('selecionar'))
    expect(aoSelecionar).toHaveBeenCalledWith('backup')
  })

  describe('versão imersiva (com camada)', () => {
    function criarCamada() {
      const camada = document.createElement('div')
      camada.dataset.testid = 'camada'
      document.body.append(camada)
      return camada
    }

    it('a cena vai para a camada e é composta no palco (esta área)', async () => {
      const camada = criarCamada()
      renderizar(null, { camada })
      ObservadorFalso.mostrar(true)
      const cena = await screen.findByTestId('cena-3d')
      expect(camada).toContainElement(cena)
      expect(area()).not.toContainElement(cena)
      expect(cena).toHaveAttribute('data-palco', 'area-fluxo')
      expect(area()).toHaveAttribute('data-camada', '')
      camada.remove()
    })

    it('o diagrama segura o palco até a cena ficar pronta', async () => {
      const camada = criarCamada()
      renderizar(null, { camada })
      ObservadorFalso.mostrar(true)
      await screen.findByTestId('cena-3d')
      expect(area()).toContainElement(screen.getByTestId('fluxo-estatico'))
      fireEvent.click(screen.getByText('pronta'))
      expect(screen.queryByTestId('fluxo-estatico')).toBeNull()
      camada.remove()
    })

    it('nos fallbacks, nada vai para a camada: o diagrama fica no palco', async () => {
      const camada = criarCamada()
      renderizar(null, { camada })
      ObservadorFalso.mostrar(true)
      await screen.findByTestId('cena-3d')
      fireEvent.click(screen.getByText('lenta'))
      expect(camada).toBeEmptyDOMElement()
      expect(area()).toContainElement(screen.getByTestId('fluxo-estatico'))
      expect(area()).toHaveAttribute('data-motivo', 'desempenho_baixo')
      camada.remove()
    })

    it('sem camada (celular), a cena fica dentro da área e ocupa a área toda', async () => {
      renderizar()
      ObservadorFalso.mostrar(true)
      const cena = await screen.findByTestId('cena-3d')
      expect(area()).toContainElement(cena)
      expect(cena).toHaveAttribute('data-palco', '')
      expect(area()).not.toHaveAttribute('data-camada')
    })
  })

  it('no diagrama estático, o foco também destaca os CSVs e o painel', () => {
    movimentoReduzido = true
    const { rerender } = renderizar('painel')
    const destacado = () => screen.getByTestId('fluxo-estatico').querySelector('[data-em-foco]')
    expect(destacado()).toHaveAttribute('data-alvo', 'painel')
    rerender(
      <ProvedorIdioma>
        <AreaFluxo foco="entrada" />
      </ProvedorIdioma>,
    )
    expect(destacado()).toHaveAttribute('data-alvo', 'entrada')
  })

  it('a área inteira é decorativa: oculta do leitor de tela', () => {
    renderizar()
    expect(area()).toHaveAttribute('aria-hidden', 'true')
  })
})

describe('AreaFluxo: movimento reduzido', () => {
  it('com movimento reduzido mostra o diagrama, mesmo com WebGL', () => {
    movimentoReduzido = true
    renderizar()
    ObservadorFalso.mostrar(true)
    expect(area()).toHaveAttribute('data-motivo', 'movimento_reduzido')
    expect(screen.queryByTestId('cena-3d')).toBeNull()
  })

  it('acompanha a preferência mudando com a página aberta', async () => {
    renderizar()
    ObservadorFalso.mostrar(true)
    await screen.findByTestId('cena-3d')

    movimentoReduzido = true
    act(() => avisosMovimento.forEach((aviso) => aviso()))
    expect(screen.queryByTestId('cena-3d')).toBeNull()
    expect(screen.getByTestId('fluxo-estatico')).toBeInTheDocument()

    movimentoReduzido = false
    act(() => avisosMovimento.forEach((aviso) => aviso()))
    expect(await screen.findByTestId('cena-3d')).toBeInTheDocument()
  })
})

describe('AreaFluxo: pausa', () => {
  it('pausa fora da tela e retoma ao voltar', async () => {
    renderizar()
    ObservadorFalso.mostrar(true)
    const cena = await screen.findByTestId('cena-3d')
    ObservadorFalso.mostrar(false)
    expect(cena).toHaveAttribute('data-ativa', 'false')
    ObservadorFalso.mostrar(true)
    expect(cena).toHaveAttribute('data-ativa', 'true')
  })

  it('pausa com a aba oculta e retoma quando ela volta', async () => {
    let estado: DocumentVisibilityState = 'visible'
    vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => estado)
    renderizar()
    ObservadorFalso.mostrar(true)
    const cena = await screen.findByTestId('cena-3d')

    estado = 'hidden'
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    expect(cena).toHaveAttribute('data-ativa', 'false')

    estado = 'visible'
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    expect(cena).toHaveAttribute('data-ativa', 'true')
  })
})

describe('AreaFluxo: falhas viram o diagrama', () => {
  it('quadros lentos: troca pelo diagrama e lembra durante a sessão', async () => {
    renderizar()
    ObservadorFalso.mostrar(true)
    fireEvent.click(await screen.findByRole('button', { name: 'lenta', hidden: true }))
    expect(screen.queryByTestId('cena-3d')).toBeNull()
    expect(area()).toHaveAttribute('data-motivo', 'desempenho_baixo')
    expect(window.sessionStorage.getItem(CHAVE_LENTIDAO)).toBe('1')
  })

  it('a primeira falha prevalece: avisos que chegam depois não trocam o motivo', async () => {
    renderizar()
    ObservadorFalso.mostrar(true)
    const lenta = await screen.findByRole('button', { name: 'lenta', hidden: true })
    const contexto = screen.getByRole('button', { name: 'contexto perdido', hidden: true })
    // os dois avisos no mesmo lote, como quando a troca libera o contexto logo em seguida
    act(() => {
      lenta.click()
      contexto.click()
    })
    expect(area()).toHaveAttribute('data-motivo', 'desempenho_baixo')
  })

  it('perda do contexto WebGL: troca pelo diagrama', async () => {
    renderizar()
    ObservadorFalso.mostrar(true)
    fireEvent.click(await screen.findByRole('button', { name: 'contexto perdido', hidden: true }))
    expect(screen.queryByTestId('cena-3d')).toBeNull()
    expect(area()).toHaveAttribute('data-motivo', 'erro_na_cena')
  })

  it('erro ao montar a cena: o limite de erro mostra o diagrama', async () => {
    cenaFalha.lancar = true
    const erroNoConsole = vi.spyOn(console, 'error').mockImplementation(() => {})
    renderizar()
    ObservadorFalso.mostrar(true)
    expect(await screen.findByTestId('fluxo-estatico')).toBeInTheDocument()
    expect(area()).toHaveAttribute('data-motivo', 'erro_na_cena')
    expect(erroNoConsole).toHaveBeenCalled()
  })
})
