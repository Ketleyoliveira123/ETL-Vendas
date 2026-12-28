import { Link } from 'react-router'

import { CabecalhoPagina } from '../componentes/estrutura/CabecalhoPagina'
import { Secao } from '../componentes/estrutura/Secao'

export function NaoEncontrada() {
  return (
    <>
      <CabecalhoPagina titulo="Página não encontrada" />
      <Secao>
        <p>
          Este endereço não existe. <Link to="/painel">Voltar ao painel</Link>
        </p>
      </Secao>
    </>
  )
}
