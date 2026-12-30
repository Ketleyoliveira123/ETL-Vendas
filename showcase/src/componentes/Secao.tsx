import type { ReactNode } from 'react'

import { SECOES, type IdSecao } from '../conteudo/tipos.ts'
import estilos from '../secoes/secoes.module.css'

interface Props {
  id: IdSecao
  titulo: string
  introducao?: string
  children: ReactNode
}

/** Seção da página: âncora, região nomeada pelo título (h2) e numeração decorativa. */
export function Secao({ id, titulo, introducao, children }: Props) {
  const idTitulo = `${id}-titulo`
  const numero = String(SECOES.indexOf(id) + 1).padStart(2, '0')

  return (
    <section id={id} className={estilos.secao} aria-labelledby={idTitulo}>
      <div className={estilos.cabecalhoSecao} data-revelar>
        <span className={estilos.numero} aria-hidden="true">
          {numero}
        </span>
        <h2 id={idTitulo} className={estilos.titulo}>
          {titulo}
        </h2>
        {introducao && <p className={estilos.introducao}>{introducao}</p>}
      </div>
      <div data-revelar>{children}</div>
    </section>
  )
}
