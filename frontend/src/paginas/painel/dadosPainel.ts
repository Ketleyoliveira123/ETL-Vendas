/**
 * Leitura da resposta de `GET /api/consultas/painel` para a tela.
 *
 * Nenhum cálculo de negócio acontece aqui: os valores são os da API. A única
 * transformação é a ordem de exibição em caso de empate (nome, só na apresentação).
 */
import { CODIGO_RESPOSTA_INESPERADA, ErroApi } from '../../api/client'
import type { Consulta, FaturamentoCidade, Painel, ProdutoVendido, SlugConsulta } from '../../api/tipos'

export interface DadosPainel {
  totalVendas: { titulo: string; valor: number }
  faturamentoTotal: { titulo: string; valor: number }
  faturamentoPorCidade: { titulo: string; itens: FaturamentoCidade[] }
  produtosMaisVendidos: { titulo: string; itens: ProdutoVendido[] }
}

function formatoInesperado(): ErroApi {
  return new ErroApi(
    200,
    { codigo: CODIGO_RESPOSTA_INESPERADA, mensagem: 'O painel chegou num formato inesperado.' },
    null,
  )
}

function consulta<S extends SlugConsulta>(painel: Painel, slug: S): Extract<Consulta, { slug: S }> {
  const encontrada = Array.isArray(painel?.consultas)
    ? painel.consultas.find((c) => c?.slug === slug)
    : undefined
  if (!encontrada || typeof encontrada.titulo !== 'string') throw formatoInesperado()
  return encontrada as Extract<Consulta, { slug: S }>
}

const ehNumero = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

/** As quatro consultas do painel, conferidas. Formato fora do contrato → `ErroApi` inesperada. */
export function lerPainel(painel: Painel): DadosPainel {
  const total = consulta(painel, 'total-vendas')
  const faturamento = consulta(painel, 'faturamento-total')
  const cidades = consulta(painel, 'faturamento-por-cidade')
  const produtos = consulta(painel, 'produtos-mais-vendidos')

  const cidadesOk =
    Array.isArray(cidades.dados) &&
    cidades.dados.every((c) => typeof c?.cidade === 'string' && ehNumero(c.faturamento_total))
  const produtosOk =
    Array.isArray(produtos.dados) &&
    produtos.dados.every((p) => typeof p?.nome_produto === 'string' && ehNumero(p.total_vendido))
  if (!ehNumero(total.dados) || !ehNumero(faturamento.dados) || !cidadesOk || !produtosOk) {
    throw formatoInesperado()
  }

  return {
    totalVendas: { titulo: total.titulo, valor: total.dados },
    faturamentoTotal: { titulo: faturamento.titulo, valor: faturamento.dados },
    faturamentoPorCidade: { titulo: cidades.titulo, itens: cidades.dados },
    produtosMaisVendidos: { titulo: produtos.titulo, itens: produtos.dados },
  }
}

export interface ItemOrdenado<T> {
  item: T
  /** Posição com empates compartilhados (1, 2, 2, 4). */
  posicao: number
}

const comparadorNome = new Intl.Collator('pt-BR', { sensitivity: 'base', numeric: true })

/**
 * A ordem da API (valor decrescente), com desempate pelo nome só para a exibição.
 * A posição é a mesma para valores iguais.
 */
export function ordenarParaExibicao<T>(
  itens: readonly T[],
  valor: (item: T) => number,
  nome: (item: T) => string,
): ItemOrdenado<T>[] {
  const ordenados = [...itens].sort((a, b) => valor(b) - valor(a) || comparadorNome.compare(nome(a), nome(b)))
  let posicao = 0
  return ordenados.map((item, i) => {
    const anterior = ordenados[i - 1]
    if (anterior === undefined || valor(anterior) !== valor(item)) posicao = i + 1
    return { item, posicao }
  })
}
