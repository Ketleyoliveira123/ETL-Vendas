import { Secao } from '../componentes/Secao.tsx'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './secoes.module.css'

export function Autora() {
  const { autora } = useIdioma().textos

  return (
    <Secao id="autora" titulo={autora.titulo}>
      <div className={estilos.autora}>
        <p className={estilos.autoraNome}>{autora.nome}</p>
        <p className={estilos.textoSuave}>{autora.descricao}</p>
      </div>
    </Secao>
  )
}
