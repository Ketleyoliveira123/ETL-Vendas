import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './Rodape.module.css'

export function Rodape() {
  const { rodape } = useIdioma().textos

  return (
    <footer className={estilos.rodape}>
      <p>{rodape.texto}</p>
      <p>{rodape.aviso}</p>
    </footer>
  )
}
