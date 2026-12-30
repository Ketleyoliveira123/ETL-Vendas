import { useEffect, useState } from 'react'

/**
 * Faixa horizontal da tela que define o item "ativo": de 40% a 45% da altura (a partir do
 * topo). Um item fica ativo quando entra nela e continua ativo até outro entrar. Acima do
 * primeiro item (ao rolar para cima e sair dele por baixo), nenhum fica ativo.
 */
export const FAIXA_ATIVA = '-40% 0px -55% 0px'

/**
 * Qual dos elementos (pelos ids, na ordem da página) está na faixa ativa da tela. Sem
 * IntersectionObserver, nenhum: a página continua completa e navegável, só sem o destaque.
 */
export function useItemAtivo<T extends string>(ids: readonly T[], idDoElemento: (id: T) => string = (id) => id): T | null {
  const [ativo, setAtivo] = useState<T | null>(null)
  const chave = ids.join('|')

  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return
    const porElemento = new Map<Element, T>()
    for (const id of ids) {
      const elemento = document.getElementById(idDoElemento(id))
      if (elemento) porElemento.set(elemento, id)
    }
    const primeiro = ids[0]
    const observador = new IntersectionObserver(
      (entradas) => {
        for (const entrada of entradas) {
          const id = porElemento.get(entrada.target)
          if (id === undefined) continue
          if (entrada.isIntersecting) {
            setAtivo(id)
          } else if (id === primeiro && entrada.boundingClientRect.top > (entrada.rootBounds?.top ?? 0)) {
            // o primeiro saiu da faixa por baixo: a pessoa voltou para antes da lista
            setAtivo((atual) => (atual === primeiro ? null : atual))
          }
        }
      },
      { rootMargin: FAIXA_ATIVA },
    )
    porElemento.forEach((_, elemento) => observador.observe(elemento))
    return () => observador.disconnect()
    // `chave` resume `ids`; idDoElemento é estável por uso
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chave])

  return ativo
}
