import { Vector3 } from 'three'
import { describe, expect, it } from 'vitest'

import { ETAPAS } from '../conteudo/tipos.ts'
import { ORDEM_ALVOS } from './alvos.ts'
import {
  afastar,
  calcularPalco,
  CENTRO_Y,
  DESLOCAMENTO_X,
  distanciaCompleta,
  enquadrar,
  enquadrarProgresso,
  FOLGA_ROTULO_IMERSIVA,
  normalizarProgresso,
  novoEnquadramento,
  REGIOES,
  suavizar,
} from './enquadramento.ts'
import { PORTAIS, POSICAO_COFRE, Y_BASE_BARRAS, Y_CSV } from './simulacao.ts'

const ASPECTO = 2 / 3

describe('enquadramento da câmera', () => {
  it('sem foco, mostra a cena inteira, centrada', () => {
    const e = enquadrar(null, ASPECTO, novoEnquadramento())
    expect(e.alvo.toArray()).toEqual([0, CENTRO_Y, 0])
    expect(e.posicao.z).toBeCloseTo(distanciaCompleta(ASPECTO), 6)
  })

  it('em telas mais estreitas a câmera se afasta para a largura caber', () => {
    expect(distanciaCompleta(0.4)).toBeGreaterThan(distanciaCompleta(0.8))
  })

  it('com foco, olha para a etapa e se aproxima dela', () => {
    for (const etapa of ETAPAS) {
      const portal = PORTAIS.find((p) => p.etapa === etapa)!
      const e = enquadrar(etapa, ASPECTO, novoEnquadramento())
      // o backup é enquadrado junto com o cofre (teste abaixo); as outras, no próprio portal
      const centro = etapa === 'backup' ? REGIOES.backup.centro : portal.posicao
      expect(e.alvo.y).toBeCloseTo(centro.y, 6)
      // o elemento fica à esquerda do centro: o alvo está à direita dele
      expect(e.alvo.x).toBeGreaterThan(centro.x + DESLOCAMENTO_X)
      expect(e.posicao.distanceTo(e.alvo)).toBeLessThanOrEqual(distanciaCompleta(ASPECTO) + 1e-6)
    }
  })

  it('aproxima mais dos portais pequenos do que da Limpeza, que é larga', () => {
    const limpeza = enquadrar('limpeza', ASPECTO, novoEnquadramento())
    const carga = enquadrar('carga', ASPECTO, novoEnquadramento())
    expect(carga.posicao.distanceTo(carga.alvo)).toBeLessThan(limpeza.posicao.distanceTo(limpeza.alvo))
    expect(carga.posicao.distanceTo(carga.alvo)).toBeLessThan(distanciaCompleta(ASPECTO) * 0.6)
  })

  it('a transição é suave e converge para o enquadramento desejado', () => {
    const atual = enquadrar(null, ASPECTO, novoEnquadramento())
    const desejado = enquadrar('backup', ASPECTO, novoEnquadramento())
    const inicio = atual.posicao.clone()
    suavizar(atual, desejado, 1 / 60)
    const passo = atual.posicao.distanceTo(inicio)
    expect(passo).toBeGreaterThan(0)
    expect(passo).toBeLessThan(inicio.distanceTo(desejado.posicao) * 0.1)
    for (let i = 0; i < 300; i += 1) suavizar(atual, desejado, 1 / 60)
    expect(atual.posicao.distanceTo(desejado.posicao)).toBeLessThan(1e-3)
    expect(atual.alvo.distanceTo(desejado.alvo)).toBeLessThan(1e-3)
  })

  it('um intervalo enorme (aba que voltou) não faz a câmera pular de uma vez', () => {
    const atual = enquadrar(null, ASPECTO, novoEnquadramento())
    const desejado = enquadrar('promocao', ASPECTO, novoEnquadramento())
    const inicio = new Vector3().copy(atual.posicao)
    suavizar(atual, desejado, 5)
    expect(atual.posicao.distanceTo(desejado.posicao)).toBeGreaterThan(inicio.distanceTo(desejado.posicao) * 0.5)
  })

  it('também aproxima dos CSVs (no alto) e do painel (embaixo)', () => {
    const entrada = enquadrar('entrada', ASPECTO, novoEnquadramento())
    const painel = enquadrar('painel', ASPECTO, novoEnquadramento())
    expect(entrada.alvo.y).toBeCloseTo(Y_CSV + 0.38, 6)
    expect(painel.alvo.y).toBeCloseTo(Y_BASE_BARRAS + 0.4, 6)
    for (const e of [entrada, painel]) expect(e.posicao.distanceTo(e.alvo)).toBeLessThan(distanciaCompleta(ASPECTO))
  })

  it('na versão imersiva (folga menor para o rótulo) a aproximação é mais forte, mesmo num palco estreito', () => {
    const estreito = 0.46
    for (const alvo of ORDEM_ALVOS) {
      const normal = enquadrar(alvo, estreito, novoEnquadramento())
      const imersiva = enquadrar(alvo, estreito, novoEnquadramento(), FOLGA_ROTULO_IMERSIVA)
      expect(imersiva.posicao.distanceTo(imersiva.alvo)).toBeLessThanOrEqual(normal.posicao.distanceTo(normal.alvo) + 1e-9)
    }
    // o backup (portal + cofre) precisa de fato aproximar: com a folga normal, num palco
    // estreito, quase não saía do lugar
    const backup = enquadrar('backup', estreito, novoEnquadramento(), FOLGA_ROTULO_IMERSIVA)
    const backupNormal = enquadrar('backup', estreito, novoEnquadramento())
    expect(backup.posicao.distanceTo(backup.alvo)).toBeLessThan(backupNormal.posicao.distanceTo(backupNormal.alvo) * 0.85)
    expect(backup.posicao.distanceTo(backup.alvo)).toBeLessThan(distanciaCompleta(estreito) * 0.7)
  })

  it('o enquadramento do backup inclui o cofre', () => {
    const portal = PORTAIS.find((p) => p.etapa === 'backup')!
    const { centro, largura } = REGIOES.backup
    expect(centro.x).toBeLessThan(portal.posicao.x)
    expect(centro.x - largura / 2).toBeLessThan(POSICAO_COFRE.x)
  })
})

describe('progresso da narrativa', () => {
  const passo = 1 / (ORDEM_ALVOS.length - 1)

  it('em cada parada, enquadra exatamente o elemento da vez', () => {
    ORDEM_ALVOS.forEach((alvo, i) => {
      const e = enquadrarProgresso(i * passo, ASPECTO, novoEnquadramento())
      const esperado = enquadrar(alvo, ASPECTO, novoEnquadramento())
      expect(e.alvo.distanceTo(esperado.alvo)).toBeLessThan(1e-6)
      expect(e.posicao.distanceTo(esperado.posicao)).toBeLessThan(1e-6)
    })
  })

  it('entre duas paradas, fica no meio do caminho', () => {
    const meio = enquadrarProgresso(passo * 2.5, ASPECTO, novoEnquadramento())
    const a = enquadrar(ORDEM_ALVOS[2]!, ASPECTO, novoEnquadramento())
    const b = enquadrar(ORDEM_ALVOS[3]!, ASPECTO, novoEnquadramento())
    expect(meio.alvo.distanceTo(a.alvo.clone().lerp(b.alvo, 0.5))).toBeLessThan(1e-6)
  })

  it('desce pela cena conforme avança', () => {
    let anterior = Number.POSITIVE_INFINITY
    for (let p = 0; p <= 1; p += 0.05) {
      const y = enquadrarProgresso(p, ASPECTO, novoEnquadramento()).alvo.y
      expect(y).toBeLessThanOrEqual(anterior + 1e-9)
      anterior = y
    }
  })

  it('valores fora de [0, 1] ou inválidos não quebram a câmera', () => {
    expect(normalizarProgresso(-1)).toBe(0)
    expect(normalizarProgresso(2)).toBe(1)
    expect(normalizarProgresso(Number.NaN)).toBe(0)
    const fim = enquadrarProgresso(5, ASPECTO, novoEnquadramento())
    expect(fim.alvo.distanceTo(enquadrar('painel', ASPECTO, novoEnquadramento()).alvo)).toBeLessThan(1e-6)
    expect(Number.isFinite(enquadrarProgresso(Number.NaN, ASPECTO, novoEnquadramento()).posicao.z)).toBe(true)
  })
})

describe('palco (cena imersiva)', () => {
  it('sem palco, o palco é o canvas inteiro: nada muda', () => {
    const p = calcularPalco(800, 600, null)
    expect(p).toEqual({ larguraTotal: 800, alturaTotal: 600, x: 0, y: 0, aspecto: 800 / 600, escala: 1 })
    expect(calcularPalco(800, 600, { x: 10, y: 10, largura: 0, altura: 0 }).escala).toBe(1)
  })

  it('palco à direita: o centro de projeção vai para o centro do palco', () => {
    // canvas 1200×800, palco na faixa x de 700 a 1100, altura inteira
    const p = calcularPalco(1200, 800, { x: 700, y: 0, largura: 400, altura: 800 })
    const centroNoCanvas = p.larguraTotal / 2 - p.x
    expect(centroNoCanvas).toBe(900)
    expect(p.alturaTotal).toBe(800)
    expect(p.y).toBe(0)
    expect(p.aspecto).toBe(0.5)
    expect(p.escala).toBe(1)
    // a imagem virtual contém o canvas inteiro
    expect(p.x).toBeGreaterThanOrEqual(0)
    expect(p.x + 1200).toBeLessThanOrEqual(p.larguraTotal)
  })

  it('palco mais baixo que o canvas: a câmera se afasta na mesma proporção', () => {
    const p = calcularPalco(1000, 1000, { x: 0, y: 250, largura: 1000, altura: 500 })
    expect(p.escala).toBe(2)
    const e = enquadrar(null, p.aspecto, novoEnquadramento())
    const antes = e.posicao.distanceTo(e.alvo)
    afastar(e, p.escala)
    expect(e.posicao.distanceTo(e.alvo)).toBeCloseTo(antes * 2, 6)
    expect(e.alvo.toArray()).toEqual([0, CENTRO_Y, 0])
  })
})

