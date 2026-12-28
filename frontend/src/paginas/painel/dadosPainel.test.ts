import { describe, expect, it } from 'vitest'

import { CODIGO_RESPOSTA_INESPERADA, ErroApi } from '../../api/client'
import type { Painel } from '../../api/tipos'
import { painelDeExemplo } from '../../testes/painelDeExemplo'
import { lerPainel, ordenarParaExibicao } from './dadosPainel'

function inesperado(acao: () => unknown) {
  try {
    acao()
  } catch (erro) {
    expect(erro).toBeInstanceOf(ErroApi)
    expect((erro as ErroApi).codigo).toBe(CODIGO_RESPOSTA_INESPERADA)
    return
  }
  throw new Error('deveria ter lançado')
}

describe('lerPainel', () => {
  it('lê as quatro consultas com os títulos e valores da API, sem recalcular nada', () => {
    const dados = lerPainel(painelDeExemplo())
    expect(dados.totalVendas).toEqual({ titulo: 'Total de vendas', valor: 30 })
    expect(dados.faturamentoTotal).toEqual({ titulo: 'Faturamento total', valor: 1234.5 })
    expect(dados.faturamentoPorCidade.itens).toEqual([{ cidade: 'cidade 1', faturamento_total: 1000 }])
    expect(dados.produtosMaisVendidos.itens).toEqual([{ nome_produto: 'produto 1', total_vendido: 7 }])
  })

  it('aceita zeros e listas vazias (banco sem vendas)', () => {
    const dados = lerPainel(
      painelDeExemplo({
        'total-vendas': 0,
        'faturamento-total': 0,
        'faturamento-por-cidade': [],
        'produtos-mais-vendidos': [],
      }),
    )
    expect(dados.totalVendas.valor).toBe(0)
    expect(dados.faturamentoPorCidade.itens).toEqual([])
  })

  it('consulta ausente → resposta inesperada', () => {
    const painel = painelDeExemplo()
    painel.consultas = painel.consultas.filter((c) => c.slug !== 'faturamento-total')
    inesperado(() => lerPainel(painel))
  })

  it.each([
    ['total não numérico', { 'total-vendas': '30' }],
    ['total null', { 'total-vendas': null }],
    ['faturamento NaN', { 'faturamento-total': Number.NaN }],
    ['cidades não é lista', { 'faturamento-por-cidade': {} }],
    ['cidade sem valor', { 'faturamento-por-cidade': [{ cidade: 'x' }] }],
    ['produto com nome numérico', { 'produtos-mais-vendidos': [{ nome_produto: 1, total_vendido: 1 }] }],
  ])('%s → resposta inesperada', (_nome, sobrescrever) => {
    inesperado(() => lerPainel(painelDeExemplo(sobrescrever)))
  })

  it('corpo sem a lista de consultas → resposta inesperada', () => {
    inesperado(() => lerPainel({} as Painel))
  })
})

describe('ordenarParaExibicao', () => {
  const valor = (p: { v: number }) => p.v
  const nome = (p: { n: string }) => p.n

  it('mantém a ordem da API quando não há empate', () => {
    const itens = [
      { n: 'b', v: 9 },
      { n: 'a', v: 5 },
    ]
    expect(ordenarParaExibicao(itens, valor, nome).map((x) => x.item.n)).toEqual(['b', 'a'])
  })

  it('empate: desempata pelo nome e compartilha a posição (1, 2, 2, 4)', () => {
    const itens = [
      { n: 'produto 9', v: 10 },
      { n: 'produto 3', v: 7 },
      { n: 'produto 10', v: 7 },
      { n: 'produto 1', v: 2 },
    ]
    const ordenados = ordenarParaExibicao(itens, valor, nome)
    expect(ordenados.map((x) => [x.posicao, x.item.n])).toEqual([
      [1, 'produto 9'],
      [2, 'produto 3'],
      [2, 'produto 10'], // ordem numérica do nome: 3 antes de 10
      [4, 'produto 1'],
    ])
  })

  it('o nome é comparado em pt-BR, sem diferenciar acentos e maiúsculas', () => {
    const itens = [
      { n: 'Ética', v: 1 },
      { n: 'agua', v: 1 },
      { n: 'Banana', v: 1 },
    ]
    expect(ordenarParaExibicao(itens, valor, nome).map((x) => x.item.n)).toEqual(['agua', 'Banana', 'Ética'])
  })

  it('não altera a lista recebida', () => {
    const itens = [
      { n: 'b', v: 1 },
      { n: 'a', v: 1 },
    ]
    ordenarParaExibicao(itens, valor, nome)
    expect(itens.map((x) => x.n)).toEqual(['b', 'a'])
  })
})
