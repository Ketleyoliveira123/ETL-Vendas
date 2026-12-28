import { larguraBarra } from './larguraBarra'
import estilos from './painel.module.css'

export interface ItemBarra {
  chave: string
  rotulo: string
  valor: number
  valorFormatado: string
  /** Posição a exibir (ranking, com empates). */
  posicao?: number
}

interface Props {
  /** Nome acessível da lista (ex.: "Faturamento por cidade"). */
  rotulo: string
  itens: ItemBarra[]
  /** Ranking: lista ordenada com a posição de cada item. */
  ranking?: boolean
  /** Texto quando a API devolve a lista vazia. */
  vazio: string
}

/**
 * Barras horizontais em HTML e CSS. O texto (rótulo e valor) carrega a informação; a
 * barra é só reforço visual (`aria-hidden`).
 */
export function BarrasHorizontais({ rotulo, itens, ranking = false, vazio }: Props) {
  if (itens.length === 0) return <p className={estilos.vazio}>{vazio}</p>

  const maximo = Math.max(...itens.map((i) => i.valor))
  const Lista = ranking ? 'ol' : 'ul'
  return (
    <Lista className={estilos.barras} aria-label={rotulo}>
      {itens.map((item) => (
        <li key={item.chave} className={estilos.linhaBarra}>
          <div className={estilos.textosBarra}>
            {ranking && item.posicao !== undefined && (
              <span className={estilos.posicao}>
                <span className="somente-leitor-de-tela">Posição </span>
                {item.posicao}º
              </span>
            )}
            <span className={estilos.rotuloBarra}>{item.rotulo}</span>
            <span className={estilos.valorBarra}>{item.valorFormatado}</span>
          </div>
          <div className={estilos.trilho} aria-hidden="true">
            <div
              className={estilos.preenchimento}
              data-testid="barra"
              style={{ width: `${larguraBarra(item.valor, maximo)}%` }}
            />
          </div>
        </li>
      ))}
    </Lista>
  )
}
