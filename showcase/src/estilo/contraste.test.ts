import { describe, expect, it } from 'vitest'

import tokens from './tokens.css?raw'

/** Lê `--nome: #rrggbb;` de tokens.css: o teste confere o arquivo real, não uma cópia. */
function cor(nome: string): string {
  const achado = new RegExp(`--${nome}:\\s*(#[0-9a-f]{6})\\s*;`, 'i').exec(tokens)
  if (!achado?.[1]) throw new Error(`token --${nome} não encontrado em tokens.css`)
  return achado[1]
}

function luminancia(hex: string): number {
  const canais = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
  const [r = 0, g = 0, b = 0] = canais.map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

/** Razão de contraste WCAG 2. */
function contraste(a: string, b: string): number {
  const [claro, escuro] = [luminancia(a), luminancia(b)].sort((x, y) => y - x) as [number, number]
  return (claro + 0.05) / (escuro + 0.05)
}

const AA_TEXTO = 4.5

describe('contraste dos tokens (WCAG 2, nível AA para texto normal)', () => {
  const fundos = ['cor-fundo', 'cor-superficie', 'cor-superficie-elevada', 'cor-roxo-profundo']
  const textos = ['cor-texto', 'cor-texto-suave', 'cor-texto-fraco', 'cor-lilas', 'cor-lilas-claro']

  for (const fundo of fundos) {
    for (const texto of textos) {
      it(`--${texto} sobre --${fundo} atinge ${AA_TEXTO}:1`, () => {
        expect(contraste(cor(texto), cor(fundo))).toBeGreaterThanOrEqual(AA_TEXTO)
      })
    }
  }

  it('branco sobre o roxo dos botões e do link "pular" atinge 4,5:1, inclusive no hover', () => {
    expect(contraste('#ffffff', cor('cor-roxo-forte'))).toBeGreaterThanOrEqual(AA_TEXTO)
    expect(contraste('#ffffff', '#6d28d9')).toBeGreaterThanOrEqual(AA_TEXTO)
  })

  it('o anel de foco (lilás) se destaca do fundo com pelo menos 3:1', () => {
    expect(contraste(cor('cor-lilas'), cor('cor-fundo'))).toBeGreaterThanOrEqual(3)
  })
})
