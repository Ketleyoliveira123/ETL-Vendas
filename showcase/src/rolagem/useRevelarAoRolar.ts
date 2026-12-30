import { useEffect } from 'react'

/**
 * Revela com uma transição suave os elementos marcados com `data-revelar` quando eles entram
 * na tela (uma vez só). O atributo `data-visivel` é posto direto no elemento: não depende de
 * novo render e o React não o remove depois.
 *
 * O CSS (estilo/global.css) só esconde o que ainda não foi revelado quando o movimento não
 * está reduzido. Sem IntersectionObserver, tudo é revelado de imediato.
 */
export function useRevelarAoRolar(): void {
  useEffect(() => {
    const elementos = [...document.querySelectorAll<HTMLElement>('[data-revelar]')]
    const revelar = (elemento: Element) => elemento.setAttribute('data-visivel', '')

    if (typeof IntersectionObserver === 'undefined') {
      elementos.forEach(revelar)
      return
    }
    const observador = new IntersectionObserver(
      (entradas) => {
        for (const entrada of entradas) {
          if (!entrada.isIntersecting) continue
          revelar(entrada.target)
          observador.unobserve(entrada.target)
        }
      },
      { rootMargin: '0px 0px -8% 0px' },
    )
    elementos.forEach((elemento) => observador.observe(elemento))
    return () => observador.disconnect()
  }, [])
}
