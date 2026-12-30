import { useEffect, useState } from 'react'

import { estadoDaNarrativa, PASSOS, type EstadoNarrativa, type IdPasso } from './narrativa.ts'

export const idDoPasso = (id: IdPasso) => `passo-${id}`

function iguais(a: EstadoNarrativa | null, b: EstadoNarrativa | null): boolean {
  if (a === null || b === null) return a === b
  return a.ativo === b.ativo && Math.abs(a.progresso - b.progresso) < 5e-4
}

/**
 * Passo ativo e progresso da cena conforme a rolagem. `fracaoAncora` é a altura da linha que
 * ativa os passos (0 no topo da janela, 1 na base). Mede no máximo uma vez por quadro, com
 * ouvinte passivo, e só gera novo render quando o estado muda.
 */
export function useNarrativa(fracaoAncora: number): EstadoNarrativa | null {
  const [estado, setEstado] = useState<EstadoNarrativa | null>(null)

  useEffect(() => {
    let quadro = 0
    const medir = () => {
      quadro = 0
      const caixas = PASSOS.map((p) => document.getElementById(idDoPasso(p.id))?.getBoundingClientRect())
      if (caixas.some((c) => c === undefined)) return
      const novo = estadoDaNarrativa(
        caixas.map((c) => c!.top),
        caixas.at(-1)!.bottom,
        window.innerHeight * fracaoAncora,
      )
      setEstado((atual) => (iguais(atual, novo) ? atual : novo))
    }
    const agendar = () => {
      if (!quadro) quadro = requestAnimationFrame(medir)
    }
    agendar()
    window.addEventListener('scroll', agendar, { passive: true })
    window.addEventListener('resize', agendar)
    return () => {
      cancelAnimationFrame(quadro)
      window.removeEventListener('scroll', agendar)
      window.removeEventListener('resize', agendar)
    }
  }, [fracaoAncora])

  return estado
}
