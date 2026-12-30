import { useId, useState, type CSSProperties } from 'react'

import { IconeGrafico } from '../layout/Icones'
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

/** Quantos itens aparecem antes de "Mostrar todos" (a API devolve a lista inteira, sem limite). */
export const ITENS_INICIAIS = 8

interface Props {
  /** Nome acessível da lista (ex.: "Faturamento por cidade"). */
  rotulo: string
  itens: ItemBarra[]
  /** Ranking: lista ordenada com a posição de cada item. */
  ranking?: boolean
  /** Texto quando a API devolve a lista vazia. */
  vazio: string
  /** Textos do botão que alterna entre os primeiros e a lista inteira (concordam com o item). */
  rotulosBotao: { todos: (total: number) => string; primeiros: (quantos: number) => string }
}

/**
 * Gráfico de barras horizontais em HTML e CSS: uma série, uma cor, todas as barras a
 * partir da mesma base e proporcionais ao maior valor. O texto (posição, rótulo e valor
 * na ponta da barra) carrega a informação; a barra é só reforço visual (`aria-hidden`).
 *
 * Com muitos itens, mostra os primeiros e um botão para ver todos (só apresentação: os
 * dados são os da API, na ordem dela).
 */
export function BarrasHorizontais({ rotulo, itens, ranking = false, vazio, rotulosBotao }: Props) {
  const [todos, setTodos] = useState(false)
  const idLista = useId()

  if (itens.length === 0) {
    return (
      <div className={estilos.vazio}>
        <IconeGrafico className={estilos.iconeVazio} />
        <p>{vazio}</p>
      </div>
    )
  }

  const maximo = Math.max(...itens.map((i) => i.valor))
  const visiveis = todos ? itens : itens.slice(0, ITENS_INICIAIS)
  // espaço reservado para o valor na ponta da maior barra (medido em caracteres)
  const maiorValor = Math.max(...visiveis.map((i) => i.valorFormatado.length))
  const Lista = ranking ? 'ol' : 'ul'

  return (
    <div className={estilos.grafico}>
      <Lista
        id={idLista}
        className={estilos.barras}
        aria-label={rotulo}
        data-ranking={ranking || undefined}
        style={{ '--reserva-valor': `calc(${maiorValor}ch + var(--espaco-2))` } as CSSProperties}
      >
        {visiveis.map((item) => {
          const largura = larguraBarra(item.valor, maximo)
          return (
            <li key={item.chave} className={estilos.linhaBarra}>
              {ranking && item.posicao !== undefined && (
                <span className={estilos.posicao}>
                  <span className="somente-leitor-de-tela">Posição </span>
                  {item.posicao}º
                </span>
              )}
              <span className={estilos.rotuloBarra}>{item.rotulo}</span>
              <span className={estilos.areaBarra} style={{ '--proporcao': largura / 100 } as CSSProperties}>
                <span className={estilos.trilho} aria-hidden="true">
                  <span className={estilos.preenchimento} data-testid="barra" style={{ width: `${largura}%` }} />
                </span>
                <span className={estilos.valorBarra}>{item.valorFormatado}</span>
              </span>
            </li>
          )
        })}
      </Lista>

      {itens.length > ITENS_INICIAIS && (
        <button
          type="button"
          className={estilos.botaoTodos}
          aria-expanded={todos}
          aria-controls={idLista}
          onClick={() => setTodos((atual) => !atual)}
        >
          {todos ? rotulosBotao.primeiros(ITENS_INICIAIS) : rotulosBotao.todos(itens.length)}
        </button>
      )}
    </div>
  )
}
