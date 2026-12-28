import type { Painel } from '../api/tipos'

/** Corpo de `GET /api/consultas/painel` no formato da API, para os testes. */
export function painelDeExemplo(sobrescrever: Partial<Record<string, unknown>> = {}): Painel {
  const dados: Record<string, unknown> = {
    'total-vendas': 30,
    'faturamento-total': 1234.5,
    'faturamento-por-cidade': [{ cidade: 'cidade 1', faturamento_total: 1000 }],
    'produtos-mais-vendidos': [{ nome_produto: 'produto 1', total_vendido: 7 }],
    ...sobrescrever,
  }
  const titulos: Record<string, string> = {
    'total-vendas': 'Total de vendas',
    'faturamento-total': 'Faturamento total',
    'faturamento-por-cidade': 'Faturamento por cidade',
    'produtos-mais-vendidos': 'Produtos mais vendidos',
  }
  return {
    consultas: Object.keys(titulos).map((slug) => ({ slug, titulo: titulos[slug], dados: dados[slug] })),
  } as Painel
}
