import type { ButtonHTMLAttributes } from 'react'

import estilos from './Botao.module.css'

interface Props extends ButtonHTMLAttributes<HTMLButtonElement> {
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
