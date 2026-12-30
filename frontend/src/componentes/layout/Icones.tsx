import type { SVGProps } from 'react'

import type { IdModulo } from '../../navegacao'

type PropsIcone = SVGProps<SVGSVGElement>

function Base(props: PropsIcone) {
  return (
    <svg
      viewBox="0 0 24 24"
      width="20"
      height="20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...props}
    />
  )
}

export function IconePainel(props: PropsIcone) {
  return (
    <Base {...props}>
      <path d="M4 20V10M10 20V4M16 20v-7M22 20H2" />
    </Base>
  )
}

export function IconeCarga(props: PropsIcone) {
  return (
    <Base {...props}>
      <path d="M12 15V3M7 8l5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4" />
    </Base>
  )
}

export function IconeSaude(props: PropsIcone) {
  return (
    <Base {...props}>
      <path d="M2 12h4l3-8 6 16 3-8h4" />
    </Base>
  )
}

export function IconeMenu(props: PropsIcone) {
  return (
    <Base {...props}>
      <path d="M4 6h16M4 12h16M4 18h16" />
    </Base>
  )
}

export function IconeFechar(props: PropsIcone) {
  return (
    <Base {...props}>
      <path d="M6 6l12 12M18 6L6 18" />
    </Base>
  )
}

export function IconeMarca(props: PropsIcone) {
  return (
    <Base {...props}>
      <path d="M3 6h7l4 6h7M3 18h7l4-6" />
      <circle cx="20" cy="12" r="1.6" fill="currentColor" stroke="none" />
    </Base>
  )
}

export function IconeModulo({ id, ...props }: PropsIcone & { id: IdModulo }) {
  if (id === 'painel') return <IconePainel {...props} />
  if (id === 'carga') return <IconeCarga {...props} />
  return <IconeSaude {...props} />
}

/** Gráfico vazio (estado sem itens nos gráficos do Painel). */
export function IconeGrafico(props: PropsIcone) {
  return (
    <Base {...props}>
      <path d="M3 3v18h18M7 16h4M7 11h8M7 6h11" />
    </Base>
  )
}

/** Vendas registradas (indicador do Painel). */
export function IconeVendas(props: PropsIcone) {
  return (
    <Base {...props}>
      <path d="M6 2h12v20l-3-2-3 2-3-2-3 2V2zM9 7h6M9 11h6M9 15h4" />
    </Base>
  )
}

/** Faturamento (indicador do Painel). */
export function IconeFaturamento(props: PropsIcone) {
  return (
    <Base {...props}>
      <path d="M2 7h20v10H2zM12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5zM5.5 7v10M18.5 7v10" />
    </Base>
  )
}
