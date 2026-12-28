import { Link } from 'react-router'

import { CabecalhoPagina } from '../componentes/estrutura/CabecalhoPagina'
import { Secao } from '../componentes/estrutura/Secao'

/** Erro inesperado ao renderizar uma página: mensagem genérica, sem detalhes técnicos. */
export function ErroRota() {
  return (
    <>
      <CabecalhoPagina titulo="Algo deu errado" />
      <Secao>
        <p>
          A página não pôde ser exibida. <Link to="/painel">Voltar ao painel</Link>
        </p>
      </Secao>
    </>
  )
}
