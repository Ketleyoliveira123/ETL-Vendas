import { describe, expect, it } from 'vitest'

import { API, EXEMPLO } from './dados.ts'
import { en } from './en.ts'
import { formatarMoeda, formatarNumero } from './formatacao.ts'
import { pt } from './pt.ts'
import { ETAPAS } from './tipos.ts'

/**
 * Formato do conteúdo: o TypeScript garante as mesmas chaves nos dois idiomas, mas não o
 * tamanho das listas. Aqui se compara a "forma" completa (chaves, listas e tipos).
 */
function forma(valor: unknown): unknown {
  if (Array.isArray(valor)) return valor.map(forma)
  if (typeof valor === 'function') return 'função'
  if (valor && typeof valor === 'object') {
    return Object.fromEntries(Object.entries(valor).sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => [k, forma(v)]))
  }
  return typeof valor
}

function textos(valor: unknown): string[] {
  if (typeof valor === 'string') return [valor]
  if (typeof valor === 'function') return [String((valor as (x: string) => string)('1'))]
  if (valor && typeof valor === 'object') return Object.values(valor).flatMap(textos)
  return []
}

describe('conteúdo bilíngue', () => {
  it('português e inglês têm exatamente a mesma estrutura', () => {
    expect(forma(en)).toEqual(forma(pt))
  })

  it('nenhum texto está vazio', () => {
    for (const conteudo of [pt, en]) {
      for (const texto of textos(conteudo)) expect(texto.trim()).not.toBe('')
    }
  })

  it('o inglês foi de fato traduzido: os textos longos diferem do português', () => {
    const longosPt = textos(pt).filter((t) => t.length > 40)
    const longosEn = new Set(textos(en))
    for (const texto of longosPt) expect(longosEn.has(texto)).toBe(false)
  })

  it('o aviso de dados de exemplo existe nos dois idiomas', () => {
    expect(pt.resultados.aviso).toMatch(/dados de exemplo/i)
    expect(pt.resultados.aviso).toMatch(/não são resultados de produção/i)
    expect(en.resultados.aviso).toMatch(/sample data/i)
    expect(en.resultados.aviso).toMatch(/not production results/i)
  })

  it('as etapas do conteúdo são as seis etapas da API', () => {
    expect(ETAPAS).toHaveLength(API.etapas)
    expect(Object.keys(pt.fluxo.etapas)).toEqual([...ETAPAS])
    expect(Object.keys(en.fluxo.etapas)).toEqual([...ETAPAS])
  })
})

describe('dados de exemplo (README, "Resultados esperados")', () => {
  it('as contagens fecham: lidas = processadas + rejeitadas', () => {
    expect(EXEMPLO.processadas + EXEMPLO.rejeitadas).toBe(EXEMPLO.lidas)
  })

  it('a soma por cidade é o faturamento total', () => {
    const soma = EXEMPLO.cidades.reduce((total, { valor }) => total + valor, 0)
    expect(soma).toBeCloseTo(EXEMPLO.faturamento, 2)
  })

  it('as cidades estão em ordem decrescente, com a líder primeiro', () => {
    const valores = EXEMPLO.cidades.map(({ valor }) => valor)
    expect(valores).toEqual([...valores].sort((a, b) => b - a))
    expect(EXEMPLO.cidades[0].cidade).toBe('Fortaleza')
  })
})

describe('formatação', () => {
  it('formata números e reais em cada idioma', () => {
    expect(formatarNumero(2023, 'pt-BR')).toBe('2.023')
    expect(formatarNumero(2023, 'en-US')).toBe('2,023')
    expect(formatarMoeda(18_884.7, 'pt-BR')).toBe('R$\u00a018.884,70')
    expect(formatarMoeda(960, 'en-US')).toBe('R$960.00')
  })
})
