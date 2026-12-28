import { Secao } from '../componentes/Secao.tsx'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './secoes.module.css'

export function Problema() {
  const { problema } = useIdioma().textos

  return (
    <Secao id="problema" titulo={problema.titulo} introducao={problema.introducao}>
      <ul className={estilos.perguntas}>
        {problema.perguntas.map((pergunta) => (
          <li key={pergunta}>{pergunta}</li>
        ))}
      </ul>
      <p className={estilos.resposta}>{problema.resposta}</p>
    </Secao>
  )
}
