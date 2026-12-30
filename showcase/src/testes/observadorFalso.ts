import { act } from '@testing-library/react'

/**
 * IntersectionObserver controlado pelos testes. `mostrarTodos` avisa todos os observadores
 * de todos os seus alvos; `mostrar` avisa só quem observa um elemento.
 */
export class ObservadorFalso {
  static instancias: ObservadorFalso[] = []
  readonly alvos = new Set<Element>()

  constructor(
    readonly aviso: IntersectionObserverCallback,
    readonly opcoes?: IntersectionObserverInit,
  ) {
    ObservadorFalso.instancias.push(this)
  }

  observe(alvo: Element) {
    this.alvos.add(alvo)
  }

  unobserve(alvo: Element) {
    this.alvos.delete(alvo)
  }

  disconnect() {
    this.alvos.clear()
  }

  takeRecords() {
    return []
  }

  static reiniciar() {
    ObservadorFalso.instancias = []
  }

  /** Avisa os observadores de `alvo`. `topo` é o boundingClientRect.top informado. */
  static mostrar(alvo: Element, visivel: boolean, topo = 0) {
    act(() => {
      for (const o of ObservadorFalso.instancias) {
        if (!o.alvos.has(alvo)) continue
        const entrada = {
          target: alvo,
          isIntersecting: visivel,
          boundingClientRect: { top: topo } as DOMRectReadOnly,
          rootBounds: { top: 0 } as DOMRectReadOnly,
        } as IntersectionObserverEntry
        o.aviso([entrada], o as unknown as IntersectionObserver)
      }
    })
  }

  /** Avisa todos os observadores, para todos os alvos. */
  static mostrarTodos(visivel: boolean) {
    for (const o of [...ObservadorFalso.instancias]) {
      for (const alvo of [...o.alvos]) ObservadorFalso.mostrar(alvo, visivel)
    }
  }
}
