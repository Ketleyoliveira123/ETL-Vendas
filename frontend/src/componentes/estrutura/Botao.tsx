import type { ComponentProps } from 'react'

import estilos from './Botao.module.css'

/** Os atributos de um `<button>` (inclusive `ref`, que o React 19 repassa como prop). */
interface Props extends ComponentProps<'button'> {
  variante?: 'principal' | 'secundario'
}

export function Botao({ variante = 'secundario', className, type = 'button', ...props }: Props) {
  return (
    <button
      type={type}
      className={[estilos.botao, estilos[variante], className].filter(Boolean).join(' ')}
      {...props}
    />
  )
}
