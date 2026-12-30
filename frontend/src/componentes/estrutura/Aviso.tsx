import type { ReactNode } from 'react'

import estilos from './Aviso.module.css'

export type TomAviso = 'info' | 'sucesso' | 'alerta' | 'erro'

interface Props {
  tom: TomAviso
  titulo: string
  children?: ReactNode
  acoes?: ReactNode
  /**
   * Aviso que ocupa o lugar do conteúdo (ex.: o Painel sem dados para mostrar): maior,
   * centralizado e com o ícone em destaque. Mesmo papel e mesmo texto do aviso comum.
   */
  destaque?: boolean
}

const ICONE = { info: 'i', sucesso: '✓', alerta: '!', erro: '×' } as const
const ROTULO = { info: 'Informação', sucesso: 'Sucesso', alerta: 'Atenção', erro: 'Erro' } as const

/**
 * Aviso dentro do fluxo da página (nunca sobreposto ao conteúdo). O tom não depende só
 * da cor: há ícone e rótulo textual. Erros usam `role="alert"`; os demais, `role="status"`.
 */
export function Aviso({ tom, titulo, children, acoes, destaque = false }: Props) {
  return (
    <div
      className={estilos.aviso}
      data-tom={tom}
      data-destaque={destaque || undefined}
      role={tom === 'erro' ? 'alert' : 'status'}
    >
      <span className={estilos.icone} aria-hidden="true">
        {ICONE[tom]}
      </span>
      <div className={estilos.corpo}>
        <p className={estilos.titulo}>
          <span className="somente-leitor-de-tela">{ROTULO[tom]}: </span>
          {titulo}
        </p>
        {children && <div className={estilos.texto}>{children}</div>}
        {acoes && <div className={estilos.acoes}>{acoes}</div>}
      </div>
    </div>
  )
}
