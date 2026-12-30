import { Vector3 } from 'three'
import { describe, expect, it } from 'vitest'

import { EXEMPLO } from '../conteudo/dados.ts'
import { ETAPAS } from '../conteudo/tipos.ts'
import {
  aleatorioComSemente,
  avancar,
  BARRAS,
  blocosNoPortal,
  calcularVisual,
  criarBlocos,
  CURVAS_FAIXAS,
  faseDoBloco,
  FRACAO_REJEITADA,
  novoBloco,
  novoEstadoVisual,
  pontoNoTrajeto,
  PORTAIS,
  quantidadeDeBlocos,
  S_FIM,
  S_JUNCAO,
  S_PORTAL,
  S_SUMICO_REJEITADO,
  type Bloco,
} from './simulacao.ts'

function bloco(parcial: Partial<Bloco>): Bloco {
  return { ...novoBloco(aleatorioComSemente(1)), rejeitado: false, ...parcial }
}

describe('geometria do fluxo', () => {
  it('há um portal por etapa, na ordem real, descendo e avançando no trajeto', () => {
    expect(PORTAIS.map((p) => p.etapa)).toEqual([...ETAPAS])
    const alturas = PORTAIS.map((p) => p.posicao.y)
    expect(alturas).toEqual([...alturas].sort((a, b) => b - a))
    const progresso = ETAPAS.map((etapa) => S_PORTAL[etapa])
    expect(progresso).toEqual([...progresso].sort((a, b) => a - b))
  })

  it('as três faixas cruzam a Limpeza na mesma altura e se juntam na Integração', () => {
    const naLimpeza = [0, 1, 2].map((faixa) => pontoNoTrajeto(faixa, S_PORTAL.limpeza, new Vector3()))
    for (const ponto of naLimpeza) expect(ponto.y).toBeCloseTo(PORTAIS[0]!.posicao.y, 5)
    expect(new Set(naLimpeza.map((p) => p.x.toFixed(2))).size).toBe(3)

    const naJuncao = [0, 1, 2].map((faixa) => pontoNoTrajeto(faixa, S_JUNCAO, new Vector3()))
    for (const ponto of naJuncao) expect(ponto.distanceTo(PORTAIS[1]!.posicao)).toBeLessThan(1e-6)
  })

  it('o portal da Limpeza é largo o bastante para as três faixas', () => {
    const maiorX = Math.max(...CURVAS_FAIXAS.map((curva) => Math.abs(curva.getPoint(1 / 3).x)))
    expect(PORTAIS[0]!.raio[0]).toBeGreaterThan(maiorX)
  })

  it('as barras do resultado seguem as proporções do faturamento por cidade, com a líder mais alta', () => {
    expect(BARRAS).toHaveLength(EXEMPLO.cidades.length)
    const alturas = BARRAS.map((b) => b.altura)
    expect(alturas).toEqual([...alturas].sort((a, b) => b - a))
    expect(alturas[0]).toBeCloseTo(0.8, 5)
  })
})

describe('ciclo de um bloco', () => {
  it('um bloco aprovado passa por todas as fases, em ordem', () => {
    const fases = [0.05, 0.2, 0.5, 0.65, 0.9, 1.02].map((s) => faseDoBloco({ s, rejeitado: false }))
    expect(fases).toEqual(['bruto', 'limpo', 'carregado', 'validado', 'promovido', 'chegada'])
  })

  it('um bloco rejeitado sai do fluxo na Limpeza', () => {
    expect(faseDoBloco({ s: S_PORTAL.limpeza - 0.01, rejeitado: true })).toBe('bruto')
    expect(faseDoBloco({ s: S_PORTAL.limpeza + 0.01, rejeitado: true })).toBe('rejeitado')
  })

  it('o rejeitado recomeça no CSV depois de sumir; o aprovado, depois de chegar ao resultado', () => {
    const aleatorio = aleatorioComSemente(3)
    const rejeitado = bloco({ s: S_PORTAL.limpeza, rejeitado: true })
    avancar(rejeitado, S_SUMICO_REJEITADO * 0.5, aleatorio)
    expect(rejeitado.s).toBeGreaterThan(S_PORTAL.limpeza)
    avancar(rejeitado, S_SUMICO_REJEITADO, aleatorio)
    expect(rejeitado.s).toBe(0)

    const aprovado = bloco({ s: S_PORTAL.limpeza + S_SUMICO_REJEITADO })
    avancar(aprovado, 0.01, aleatorio)
    expect(aprovado.s).toBeGreaterThan(S_PORTAL.limpeza + S_SUMICO_REJEITADO)
    avancar(aprovado, S_FIM, aleatorio)
    expect(aprovado.s).toBe(0)
  })

  it('cerca de 18% dos blocos são rejeitados', () => {
    const aleatorio = aleatorioComSemente(42)
    const blocos = Array.from({ length: 5000 }, () => novoBloco(aleatorio))
    const fracao = blocos.filter((b) => b.rejeitado).length / blocos.length
    expect(fracao).toBeGreaterThan(FRACAO_REJEITADA - 0.02)
    expect(fracao).toBeLessThan(FRACAO_REJEITADA + 0.02)
  })

  it('os blocos começam espalhados pelo trajeto inteiro', () => {
    const blocos = criarBlocos(72, aleatorioComSemente(1))
    expect(Math.min(...blocos.map((b) => b.s))).toBe(0)
    expect(Math.max(...blocos.map((b) => b.s))).toBeGreaterThan(1)
  })

  it('o gerador com semente é determinístico e fica em [0, 1)', () => {
    const a = aleatorioComSemente(9)
    const b = aleatorioComSemente(9)
    const valores = Array.from({ length: 1000 }, () => a())
    expect(valores).toEqual(Array.from({ length: 1000 }, () => b()))
    expect(Math.min(...valores)).toBeGreaterThanOrEqual(0)
    expect(Math.max(...valores)).toBeLessThan(1)
  })
})

describe('aparência (a história da transformação)', () => {
  const visual = novoEstadoVisual()

  it('bruto: gira solto e sai da linha; depois da Limpeza: alinhado e na linha', () => {
    const b = bloco({ s: 0.03, jx: 1, jz: 1 })
    calcularVisual(b, 2, visual)
    expect(Math.abs(visual.rotacao.x) + Math.abs(visual.rotacao.y)).toBeGreaterThan(0.1)
    const naLinha = pontoNoTrajeto(b.faixa, b.s, new Vector3())
    expect(visual.posicao.distanceTo(naLinha)).toBeGreaterThan(0.05)

    b.s = S_PORTAL.integracao
    calcularVisual(b, 2, visual)
    expect(visual.rotacao.x).toBeCloseTo(0, 6)
    expect(visual.rotacao.y).toBeCloseTo(0, 6)
    expect(visual.posicao.distanceTo(pontoNoTrajeto(b.faixa, b.s, new Vector3()))).toBeLessThan(1e-6)
  })

  it('blocos brutos variam de tamanho; limpos têm todos o mesmo tamanho', () => {
    const pequeno = calcularVisual(bloco({ s: 0.02, tamanho: 0 }), 0, novoEstadoVisual()).escala.x
    const grande = calcularVisual(bloco({ s: 0.02, tamanho: 1 }), 0, novoEstadoVisual()).escala.x
    expect(grande).toBeGreaterThan(pequeno)

    const limpo1 = calcularVisual(bloco({ s: 0.25, tamanho: 0 }), 0, novoEstadoVisual()).escala.x
    const limpo2 = calcularVisual(bloco({ s: 0.25, tamanho: 1 }), 0, novoEstadoVisual()).escala.x
    expect(limpo1).toBeCloseTo(limpo2, 6)
  })

  it('depois da Carga o bloco vira uma linha de tabela: achatado', () => {
    calcularVisual(bloco({ s: S_PORTAL.carga + 0.05 }), 0, visual)
    expect(visual.escala.y).toBeLessThan(visual.escala.x / 2)
  })

  it('o rejeitado escurece, se afasta do fluxo e encolhe até sumir', () => {
    const b = bloco({ s: S_PORTAL.limpeza + S_SUMICO_REJEITADO * 0.5, rejeitado: true, faixa: 2 })
    calcularVisual(b, 0, visual)
    expect(visual.posicao.x).toBeGreaterThan(pontoNoTrajeto(2, S_PORTAL.limpeza, new Vector3()).x)
    expect(visual.cor.getHSL({ h: 0, s: 0, l: 0 }).l).toBeLessThan(0.35)

    b.s = S_PORTAL.limpeza + S_SUMICO_REJEITADO * 0.999
    calcularVisual(b, 0, visual)
    expect(visual.escala.x).toBeLessThan(0.001)
  })

  it('na chegada o bloco vai até o topo da sua barra e some', () => {
    const b = bloco({ s: S_FIM - 1e-9, barra: 2 })
    calcularVisual(b, 0, visual)
    expect(visual.posicao.distanceTo(BARRAS[2]!.topo)).toBeLessThan(1e-3)
    expect(visual.escala.x).toBeLessThan(1e-3)
  })
})

describe('auxiliares da cena', () => {
  it('conta os blocos que atravessam um portal; rejeitados só contam na Limpeza', () => {
    const blocos = [
      bloco({ s: S_PORTAL.carga }),
      bloco({ s: S_PORTAL.carga + 0.01 }),
      bloco({ s: S_PORTAL.carga + 0.2 }),
      bloco({ s: S_PORTAL.limpeza, rejeitado: true }),
    ]
    expect(blocosNoPortal(blocos, 'carga')).toBe(2)
    expect(blocosNoPortal(blocos, 'limpeza')).toBe(1)
  })

  it('usa menos blocos em telas pequenas', () => {
    expect(quantidadeDeBlocos(390)).toBeLessThan(quantidadeDeBlocos(1280))
  })
})
