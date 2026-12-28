import { Secao } from '../componentes/Secao.tsx'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './secoes.module.css'

export function Garantias() {
  const { garantias } = useIdioma().textos

  return (
    <Secao id="garantias" titulo={garantias.titulo} introducao={garantias.introducao}>
      <ul className={estilos.garantias}>
        {garantias.itens.map((item) => (
          <li key={item.titulo} className={estilos.garantia}>
            <h3 className={estilos.tituloItem}>{item.titulo}</h3>
            <p className={estilos.textoSuave}>{item.descricao}</p>
          </li>
        ))}
      </ul>
    </Secao>
  )
}
