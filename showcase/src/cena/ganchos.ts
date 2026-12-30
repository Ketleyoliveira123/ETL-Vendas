import { useCallback, useEffect, useState, useSyncExternalStore, type RefObject } from 'react'

const CONSULTA_MOVIMENTO = '(prefers-reduced-motion: reduce)'

function assinarMovimento(aviso: () => void) {
  if (typeof window.matchMedia !== 'function') return () => {}
  const consulta = window.matchMedia(CONSULTA_MOVIMENTO)
  consulta.addEventListener('change', aviso)
  return () => consulta.removeEventListener('change', aviso)
}

/** `prefers-reduced-motion: reduce`, acompanhando mudanças feitas com a página aberta. */
export function useMovimentoReduzido(): boolean {
  return useSyncExternalStore(
    assinarMovimento,
    () => typeof window.matchMedia === 'function' && window.matchMedia(CONSULTA_MOVIMENTO).matches,
  )
}

/** Uma media query qualquer, acompanhando mudanças (ex.: girar o tablet). Sem matchMedia, false. */
export function useConsultaMidia(consulta: string): boolean {
  const assinar = useCallback(
    (aviso: () => void) => {
      if (typeof window.matchMedia !== 'function') return () => {}
      const lista = window.matchMedia(consulta)
      lista.addEventListener('change', aviso)
      return () => lista.removeEventListener('change', aviso)
    },
    [consulta],
  )
  return useSyncExternalStore(
    assinar,
    () => typeof window.matchMedia === 'function' && window.matchMedia(consulta).matches,
  )
}

function assinarVisibilidade(aviso: () => void) {
  document.addEventListener('visibilitychange', aviso)
  return () => document.removeEventListener('visibilitychange', aviso)
}

/** A aba está visível (não minimizada nem em segundo plano). */
export function useAbaVisivel(): boolean {
  return useSyncExternalStore(assinarVisibilidade, () => document.visibilityState !== 'hidden')
}

/**
 * Se o elemento está na área visível (com margem) e se já esteve alguma vez: a cena só é
 * baixada quando a área aparece, e depois disso só pausa e retoma. Sem IntersectionObserver,
 * considera visível: melhor animar à toa do que nunca mostrar a cena.
 */
export function useNaTela(ref: RefObject<Element | null>, margem = '0px'): { naTela: boolean; jaApareceu: boolean } {
  const [estado, setEstado] = useState(() => {
    const semObservador = typeof IntersectionObserver === 'undefined'
    return { naTela: semObservador, jaApareceu: semObservador }
  })

  useEffect(() => {
    const elemento = ref.current
    if (!elemento || typeof IntersectionObserver === 'undefined') return
    const observador = new IntersectionObserver(
      (entradas) => {
        const ultima = entradas[entradas.length - 1]
        if (!ultima) return
        setEstado((anterior) => ({
          naTela: ultima.isIntersecting,
          jaApareceu: anterior.jaApareceu || ultima.isIntersecting,
        }))
      },
      { rootMargin: margem },
    )
    observador.observe(elemento)
    return () => observador.disconnect()
  }, [ref, margem])

  return estado
}
