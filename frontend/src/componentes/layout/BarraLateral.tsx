import { Link, useLocation } from 'react-router'

import { MODULOS, moduloAtivo } from '../../navegacao'
import estilos from './BarraLateral.module.css'
import { IconeMarca, IconeModulo } from './Icones'

interface Props {
  id: string
  /** Só no celular: a gaveta está aberta. */
  aberta: boolean
  aoNavegar: () => void
}

export function BarraLateral({ id, aberta, aoNavegar }: Props) {
  const { pathname } = useLocation()
  const ativo = moduloAtivo(pathname)

  return (
    <aside id={id} className={estilos.barra} data-aberta={aberta} aria-label="Barra lateral">
      <Link to="/painel" className={estilos.marca} onClick={aoNavegar}>
        <IconeMarca className={estilos.iconeMarca} />
        <span>
          SalesFlow <span className={estilos.sufixo}>ETL</span>
        </span>
      </Link>

      <nav aria-label="Módulos">
        <ul className={estilos.lista}>
          {MODULOS.map((modulo) => {
            const atual = modulo.id === ativo?.id
            return (
              <li key={modulo.id}>
                <Link
                  to={modulo.caminho}
                  className={estilos.item}
                  aria-current={atual ? 'page' : undefined}
                  onClick={aoNavegar}
                >
                  <IconeModulo id={modulo.id} />
                  <span>{modulo.rotulo}</span>
                </Link>
              </li>
            )
          })}
        </ul>
      </nav>
    </aside>
  )
}
