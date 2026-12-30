import { useId, type ReactNode } from 'react'

import estilos from './estrutura.module.css'

interface Props {
  titulo?: string
  /** Complemento curto do título, à direita dele (ex.: quantos itens a seção mostra). */
  detalhe?: ReactNode
  children: ReactNode
}

/** Bloco de conteúdo sobre a superfície grafite; com título, vira uma região nomeada. */
export function Secao({ titulo, detalhe, children }: Props) {
  const idTitulo = useId()
  return (
    <section className={estilos.secao} aria-labelledby={titulo ? idTitulo : undefined}>
      {titulo && !detalhe && (
        <h2 id={idTitulo} className={estilos.tituloSecao}>
          {titulo}
        </h2>
      )}
      {titulo && detalhe && (
        <div className={estilos.topoSecao}>
          <h2 id={idTitulo} className={estilos.tituloSecao}>
            {titulo}
          </h2>
          <p className={estilos.detalheSecao}>{detalhe}</p>
        </div>
      )}
      {children}
    </section>
  )
}
