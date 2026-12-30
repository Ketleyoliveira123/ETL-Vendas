import { act, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { PASSOS } from './narrativa.ts'
import { idDoPasso, useNarrativa } from './useNarrativa.ts'

/** Passos de 600 px; `rolagem` desloca todos para cima, como a rolagem da página. */
let rolagem = 0
const ALTURA_JANELA = 1000

function Narrativa() {
  const estado = useNarrativa(0.5)
  return (
    <>
      <p data-testid="estado">{estado ? `${estado.ativo}:${estado.progresso.toFixed(3)}` : 'nenhum'}</p>
      {PASSOS.map((p) => (
        <section key={p.id} id={idDoPasso(p.id)} />
      ))}
    </>
  )
}

async function rolarPara(y: number) {
  rolagem = y
  await act(async () => {
    window.dispatchEvent(new Event('scroll'))
    await new Promise((ok) => setTimeout(ok, 40))
  })
}

beforeEach(() => {
  rolagem = 0
  vi.spyOn(window, 'innerHeight', 'get').mockReturnValue(ALTURA_JANELA)
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    const indice = PASSOS.findIndex((p) => idDoPasso(p.id) === this.id)
    const topo = 1200 + indice * 600 - rolagem
    return { top: topo, bottom: topo + 600, left: 0, right: 0, width: 0, height: 600, x: 0, y: topo, toJSON: () => ({}) } as DOMRect
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('useNarrativa (rolagem real)', () => {
  it('sem rolar até os passos, não há narrativa', async () => {
    render(<Narrativa />)
    await rolarPara(0)
    expect(screen.getByTestId('estado')).toHaveTextContent('nenhum')
  })

  it('acompanha a rolagem: passo ativo e progresso', async () => {
    render(<Narrativa />)
    // âncora em 500 px: o 1º passo (topo em 1200) chega a ela com 700 px de rolagem
    await rolarPara(700)
    expect(screen.getByTestId('estado')).toHaveTextContent('0:0.000')
    await rolarPara(700 + 5 * 600)
    expect(screen.getByTestId('estado')).toHaveTextContent(`5:${(3 / 7).toFixed(3)}`)
    await rolarPara(100000)
    expect(screen.getByTestId('estado')).toHaveTextContent('9:1.000')
  })

  it('troca de passo na fronteira, mesmo quando o progresso quase não muda', async () => {
    render(<Narrativa />)
    // fim do passo 4: a transição já levou a câmera até a posição do passo 5
    await rolarPara(700 + 5 * 600 - 1)
    expect(screen.getByTestId('estado')).toHaveTextContent(`4:${(3 / 7).toFixed(3)}`)
    await rolarPara(700 + 5 * 600)
    expect(screen.getByTestId('estado')).toHaveTextContent(`5:${(3 / 7).toFixed(3)}`)
  })

  it('para de ouvir a rolagem ao desmontar', async () => {
    const remover = vi.spyOn(window, 'removeEventListener')
    const { unmount } = render(<Narrativa />)
    unmount()
    expect(remover).toHaveBeenCalledWith('scroll', expect.any(Function))
  })
})
