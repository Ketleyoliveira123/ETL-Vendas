import estilos from './painel.module.css'

interface Props {
  titulo: string
  valor: string
}

/** Um número de destaque com o seu rótulo. */
export function Indicador({ titulo, valor }: Props) {
  return (
    <div className={estilos.indicador}>
      <dt className={estilos.tituloIndicador}>{titulo}</dt>
      <dd className={estilos.valorIndicador}>{valor}</dd>
    </div>
  )
}
