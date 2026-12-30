import type { ReactNode } from 'react'

import estilos from './painel.module.css'

interface Props {
  titulo: string
  valor: string
  /** Ícone decorativo (já `aria-hidden`). */
  icone?: ReactNode
}

/** Um número de destaque com o seu rótulo (cartão de indicador). */
export function Indicador({ titulo, valor, icone }: Props) {
  return (
    <div className={estilos.indicador}>
      <dt className={estilos.tituloIndicador}>
        {icone && <span className={estilos.iconeIndicador}>{icone}</span>}
        {titulo}
      </dt>
      <dd className={estilos.valorIndicador}>{valor}</dd>
    </div>
  )
}
