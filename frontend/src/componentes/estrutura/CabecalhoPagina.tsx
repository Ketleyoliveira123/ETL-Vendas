import type { ReactNode } from 'react'

import estilos from './estrutura.module.css'

interface Props {
  titulo: string
  descricao?: ReactNode
  /** Ações da página (botões), à direita do título. */
  acoes?: ReactNode
}

/** Título da página (um `h1` por página) e o título da aba do navegador. */
export function CabecalhoPagina({ titulo, descricao, acoes }: Props) {
  return (
    <header className={estilos.cabecalho}>
      <title>{`${titulo} · SalesFlow`}</title>
      <div className={estilos.textosCabecalho}>
        {/* tabIndex -1: recebe o foco na troca de página (ver Layout), sem entrar na ordem do Tab */}
        <h1 className={estilos.titulo} tabIndex={-1}>
          {titulo}
        </h1>
        {descricao && <p className={estilos.descricao}>{descricao}</p>}
      </div>
      {acoes && <div className={estilos.acoes}>{acoes}</div>}
    </header>
  )
}
