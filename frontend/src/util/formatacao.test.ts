import { describe, expect, it } from 'vitest'

import { larguraBarra } from '../componentes/painel/larguraBarra'
import { formatarInteiro, formatarMoeda } from './formatacao'

/** O Intl usa espaço não separável entre "R$" e o número. */
const normal = (texto: string) => texto.replace(/\s/g, ' ')

describe('formatação pt-BR', () => {
  it('inteiros com separador de milhar', () => {
    expect(formatarInteiro(1234567)).toBe('1.234.567')
    expect(formatarInteiro(0)).toBe('0')
  })

  it('moeda em reais, com duas casas', () => {
    expect(normal(formatarMoeda(18884.7))).toBe('R$ 18.884,70')
    expect(normal(formatarMoeda(0))).toBe('R$ 0,00')
  })
})

describe('larguraBarra', () => {
  it.each([
    [50, 100, 50],
    [100, 100, 100],
    [0, 100, 0],
    [-5, 100, 0],
    [10, 0, 0],
    [10, Number.NaN, 0],
    [150, 100, 100],
  ])('valor %d, máximo %d → %d%%', (valor, maximo, esperado) => {
    expect(larguraBarra(valor, maximo)).toBe(esperado)
  })
})
