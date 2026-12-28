import { formatarInteiro } from '../../util/formatacao'
import estilos from './Contagens.module.css'

export interface Contagem {
  rotulo: string
  /** `undefined`: a API não informou (o item não aparece). */
  valor: number | undefined
}

/** Contagens lado a lado (lista de definições); só as que a API informou. */
export function Contagens({ itens, rotulo }: { itens: Contagem[]; rotulo: string }) {
  const presentes = itens.filter((i): i is { rotulo: string; valor: number } => typeof i.valor === 'number')
  if (presentes.length === 0) return null
  return (
    <dl className={estilos.contagens} aria-label={rotulo}>
      {presentes.map((item) => (
        <div key={item.rotulo} className={estilos.item}>
          <dt className={estilos.rotulo}>{item.rotulo}</dt>
          <dd className={estilos.valor}>{formatarInteiro(item.valor)}</dd>
        </div>
      ))}
    </dl>
  )
}
