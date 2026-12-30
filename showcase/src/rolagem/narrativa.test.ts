import { describe, expect, it } from 'vitest'

import { alvoNoProgresso, ORDEM_ALVOS } from '../cena/alvos.ts'
import { ETAPAS } from '../conteudo/tipos.ts'
import { estadoDaNarrativa, INICIO_TRANSICAO, PASSOS, passoDoAlvo, transicaoNoPasso } from './narrativa.ts'

/** Passos de 600 px empilhados a partir de `inicio`. */
function topos(inicio: number) {
  return PASSOS.map((_, i) => inicio + i * 600)
}
const fim = (inicio: number) => inicio + PASSOS.length * 600
const ANCORA = 500

describe('passos da narrativa', () => {
  it('são dez, do upload ao painel, com as seis etapas na ordem', () => {
    expect(PASSOS.map((p) => p.id)).toEqual(['upload', 'pre_validacao', 'execucao', ...ETAPAS, 'painel'])
  })

  it('avançam sempre pelo percurso da cena, dos CSVs ao painel', () => {
    for (let i = 1; i < PASSOS.length; i += 1) expect(PASSOS[i]!.posicao).toBeGreaterThan(PASSOS[i - 1]!.posicao)
    expect(PASSOS[0]!.posicao).toBe(0)
    expect(PASSOS.at(-1)!.posicao).toBe(ORDEM_ALVOS.length - 1)
  })

  it('o elemento atual da cena é o que o passo apresenta', () => {
    for (const passo of PASSOS) expect(alvoNoProgresso(passo.posicao / (ORDEM_ALVOS.length - 1))).toBe(passo.alvo)
  })

  it('um clique na cena leva ao passo do elemento', () => {
    expect(PASSOS[passoDoAlvo('entrada')]!.id).toBe('upload')
    expect(PASSOS[passoDoAlvo('limpeza')]!.id).toBe('limpeza')
    expect(PASSOS[passoDoAlvo('backup')]!.id).toBe('backup')
    expect(PASSOS[passoDoAlvo('painel')]!.id).toBe('painel')
  })
})

describe('transição dentro do passo', () => {
  it('fica parada no começo do passo e chega ao próximo no fim', () => {
    expect(transicaoNoPasso(0)).toBe(0)
    expect(transicaoNoPasso(INICIO_TRANSICAO)).toBe(0)
    expect(transicaoNoPasso(1)).toBe(1)
    expect(transicaoNoPasso(2)).toBe(1)
    const meio = transicaoNoPasso((1 + INICIO_TRANSICAO) / 2)
    expect(meio).toBeCloseTo(0.5)
  })

  it('entra e sai devagar (curva suave, não linear)', () => {
    const quarto = INICIO_TRANSICAO + (1 - INICIO_TRANSICAO) / 4
    expect(transicaoNoPasso(quarto)).toBeCloseTo(0.15625)
    expect(transicaoNoPasso(1 - (1 - INICIO_TRANSICAO) / 4)).toBeCloseTo(0.84375)
  })

  it('é crescente', () => {
    let anterior = -1
    for (let f = 0; f <= 1; f += 0.02) {
      const v = transicaoNoPasso(f)
      expect(v).toBeGreaterThanOrEqual(anterior)
      anterior = v
    }
  })
})

describe('estado da narrativa a partir da rolagem', () => {
  it('antes de o primeiro passo chegar à âncora, não há narrativa', () => {
    expect(estadoDaNarrativa(topos(800), fim(800), ANCORA)).toBeNull()
    expect(estadoDaNarrativa([], 0, ANCORA)).toBeNull()
  })

  it('com o topo de um passo na âncora, ele está ativo e a câmera está nele', () => {
    PASSOS.forEach((passo, i) => {
      const estado = estadoDaNarrativa(topos(ANCORA - i * 600), fim(ANCORA - i * 600), ANCORA)!
      expect(estado.ativo).toBe(i)
      expect(estado.progresso).toBeCloseTo(passo.posicao / (ORDEM_ALVOS.length - 1))
    })
  })

  it('no começo do passo a câmera não se mexe; no fim, já chegou ao próximo', () => {
    // passo 4 (Integração) com 40% lido: ainda parada
    const inicio = ANCORA - 3 * 600 - 0.4 * 600
    expect(estadoDaNarrativa(topos(inicio), fim(inicio), ANCORA)!.progresso).toBeCloseTo(PASSOS[3]!.posicao / 7)
    // 99,9% lido: praticamente na Integração seguinte
    const quaseFim = ANCORA - 3 * 600 - 0.999 * 600
    const estado = estadoDaNarrativa(topos(quaseFim), fim(quaseFim), ANCORA)!
    expect(estado.ativo).toBe(3)
    expect(estado.progresso).toBeCloseTo(PASSOS[4]!.posicao / 7, 3)
  })

  it('depois do último passo, fica no painel', () => {
    const estado = estadoDaNarrativa(topos(-20000), fim(-20000), ANCORA)!
    expect(estado.ativo).toBe(PASSOS.length - 1)
    expect(estado.progresso).toBe(1)
  })

  it('passos de alturas diferentes: a fração usa a altura do passo ativo', () => {
    const t = [0, 100, 1100]
    const estado = estadoDaNarrativa(t, 1500, 600, [0, 1, 2])!
    // passo 1 vai de 100 a 1100: 50% lido, ainda antes da transição
    expect(estado.ativo).toBe(1)
    expect(estado.progresso).toBeCloseTo(1 / 7)
  })
})
