import { useId, type ReactNode } from 'react'

import estilos from './estrutura.module.css'

interface Props {
  titulo?: string
  children: ReactNode
}

/** Bloco de conteúdo sobre a superfície grafite; com título, vira uma região nomeada. */
export function Secao({ titulo, children }: Props) {
  const idTitulo = useId()
  return (
    <section className={estilos.secao} aria-labelledby={titulo ? idTitulo : undefined}>
      {titulo && (
        <h2 id={idTitulo} className={estilos.tituloSecao}>
          {titulo}
        </h2>
      )}
      {children}
    </section>
  )
}
