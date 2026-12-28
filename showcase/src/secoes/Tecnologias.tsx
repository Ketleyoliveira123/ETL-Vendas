import { Secao } from '../componentes/Secao.tsx'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './secoes.module.css'

export function Tecnologias() {
  const { tecnologias } = useIdioma().textos

  return (
    <Secao id="tecnologias" titulo={tecnologias.titulo}>
      <div className={estilos.tecnologias}>
        {tecnologias.grupos.map((grupo) => (
          <div key={grupo.nome}>
            <h3 className={estilos.tituloItem}>{grupo.nome}</h3>
            <ul className={estilos.chips}>
              {grupo.itens.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </Secao>
  )
}
