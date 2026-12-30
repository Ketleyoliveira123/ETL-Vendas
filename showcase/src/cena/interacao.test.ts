import { Vector3 } from 'three'
import { describe, expect, it } from 'vitest'

import { alvoNoProgresso, ehAlvo, ORDEM_ALVOS, type IdAlvo } from './alvos.ts'
import {
  alvoDoCartao,
  alvoEnquadrado,
  aproximar,
  deslocamentoParalaxe,
  escalaDaLuz,
  faixa,
  indiceAlcancado,
  INTERACAO_INICIAL,
  ladoDoCartao,
  LUZ,
  ponteiroNormalizado,
  realceDe,
  reduzirInteracao,
  type AcaoInteracao,
  type EstadoInteracao,
} from './interacao.ts'

function aplicar(...acoes: AcaoInteracao[]): EstadoInteracao {
  return acoes.reduce(reduzirInteracao, INTERACAO_INICIAL)
}

describe('alvos da cena', () => {
  it('percorre o fluxo dos CSVs ao painel, passando pelas seis etapas em ordem', () => {
    expect(ORDEM_ALVOS).toEqual(['entrada', 'limpeza', 'integracao', 'carga', 'validacao_staging', 'backup', 'promocao', 'painel'])
  })

  it('reconhece só os alvos conhecidos', () => {
    expect(ehAlvo('backup')).toBe(true)
    expect(ehAlvo('painel')).toBe(true)
    expect(ehAlvo('pre_validacao')).toBe(false)
    expect(ehAlvo(3)).toBe(false)
  })
})

describe('cursor e seleção', () => {
  it('passar o cursor marca o elemento; sair dele desmarca', () => {
    expect(aplicar({ tipo: 'entrar', alvo: 'carga' }).sobre).toBe('carga')
    expect(aplicar({ tipo: 'entrar', alvo: 'carga' }, { tipo: 'sair', alvo: 'carga' }).sobre).toBeNull()
  })

  it('a saída atrasada de um elemento não apaga o que está sob o cursor agora', () => {
    const estado = aplicar({ tipo: 'entrar', alvo: 'carga' }, { tipo: 'entrar', alvo: 'backup' }, { tipo: 'sair', alvo: 'carga' })
    expect(estado.sobre).toBe('backup')
  })

  it('escolher seleciona; escolher o mesmo de novo volta para a cena inteira', () => {
    expect(aplicar({ tipo: 'escolher', alvo: 'promocao' }).selecionado).toBe('promocao')
    expect(aplicar({ tipo: 'escolher', alvo: 'promocao' }, { tipo: 'escolher', alvo: 'promocao' }).selecionado).toBeNull()
  })

  it('escolher outro elemento troca a seleção', () => {
    expect(aplicar({ tipo: 'escolher', alvo: 'promocao' }, { tipo: 'escolher', alvo: 'entrada' }).selecionado).toBe('entrada')
  })

  it('limpar desfaz a seleção, mas não mexe no cursor', () => {
    const estado = aplicar({ tipo: 'entrar', alvo: 'painel' }, { tipo: 'escolher', alvo: 'painel' }, { tipo: 'limpar' })
    expect(estado).toEqual({ sobre: 'painel', selecionado: null })
  })

  it('ações que não mudam nada devolvem o mesmo objeto (sem renderização à toa)', () => {
    const estado = aplicar({ tipo: 'entrar', alvo: 'carga' })
    expect(reduzirInteracao(estado, { tipo: 'entrar', alvo: 'carga' })).toBe(estado)
    expect(reduzirInteracao(estado, { tipo: 'sair', alvo: 'backup' })).toBe(estado)
    expect(reduzirInteracao(estado, { tipo: 'limpar' })).toBe(estado)
  })

  it('a câmera enquadra a seleção; sem ela, o foco vindo de fora', () => {
    expect(alvoEnquadrado(INTERACAO_INICIAL, null)).toBeNull()
    expect(alvoEnquadrado(INTERACAO_INICIAL, 'carga')).toBe('carga')
    expect(alvoEnquadrado(aplicar({ tipo: 'escolher', alvo: 'backup' }), 'carga')).toBe('backup')
    // passar o cursor não move a câmera
    expect(alvoEnquadrado(aplicar({ tipo: 'entrar', alvo: 'backup' }), null)).toBeNull()
  })

  it('o cartão mostra o elemento sob o cursor e, sem cursor (toque), o selecionado', () => {
    expect(alvoDoCartao(INTERACAO_INICIAL)).toBeNull()
    expect(alvoDoCartao(aplicar({ tipo: 'escolher', alvo: 'backup' }))).toBe('backup')
    expect(alvoDoCartao(aplicar({ tipo: 'escolher', alvo: 'backup' }, { tipo: 'entrar', alvo: 'carga' }))).toBe('carga')
  })
})

describe('realce dos elementos', () => {
  const contexto = (interacao = INTERACAO_INICIAL, focoExterno: IdAlvo | null = null, progresso: number | null = null) => ({
    interacao,
    focoExterno,
    progresso,
  })

  it('sem interação nem narrativa, tudo fica normal', () => {
    for (const alvo of ORDEM_ALVOS) expect(realceDe(alvo, contexto())).toBe('normal')
  })

  it('o cursor destaca o elemento sem apagar os outros', () => {
    const c = contexto(aplicar({ tipo: 'entrar', alvo: 'carga' }))
    expect(realceDe('carga', c)).toBe('foco')
    expect(realceDe('backup', c)).toBe('normal')
  })

  it('com um elemento enquadrado, os outros recuam; o cursor ainda destaca outro', () => {
    const c = contexto(aplicar({ tipo: 'escolher', alvo: 'backup' }, { tipo: 'entrar', alvo: 'promocao' }))
    expect(realceDe('backup', c)).toBe('foco')
    expect(realceDe('promocao', c)).toBe('foco')
    expect(realceDe('carga', c)).toBe('apagado')
    expect(realceDe('carga', contexto(INTERACAO_INICIAL, 'limpeza'))).toBe('apagado')
  })

  it('na narrativa, o elemento atual acende e o que ainda não foi alcançado fica apagado', () => {
    const c = contexto(INTERACAO_INICIAL, null, 0.3)
    // 0,3 × 7 = 2,1: alcançou CSVs, Limpeza e Integração; a Integração é a atual
    expect(indiceAlcancado(0.3)).toBe(2)
    expect(realceDe('limpeza', c)).toBe('normal')
    expect(realceDe('integracao', c)).toBe('foco')
    expect(realceDe('carga', c)).toBe('apagado')
    expect(realceDe('painel', c)).toBe('apagado')
  })

  it('o progresso conta um elemento quando a câmera passou da metade do caminho até ele', () => {
    const passo = 1 / (ORDEM_ALVOS.length - 1)
    expect(indiceAlcancado(0)).toBe(0)
    expect(indiceAlcancado(passo * 0.49)).toBe(0)
    expect(indiceAlcancado(passo * 0.5)).toBe(1)
    expect(indiceAlcancado(1)).toBe(ORDEM_ALVOS.length - 1)
    // fora do intervalo ou inválido
    expect(indiceAlcancado(-2)).toBe(0)
    expect(indiceAlcancado(7)).toBe(ORDEM_ALVOS.length - 1)
    expect(indiceAlcancado(Number.NaN)).toBe(0)
  })

  it('progresso no fim: tudo aceso, com o painel como elemento atual', () => {
    for (const alvo of ORDEM_ALVOS) {
      expect(realceDe(alvo, contexto(INTERACAO_INICIAL, null, 1))).toBe(alvo === 'painel' ? 'foco' : 'normal')
    }
  })

  it('o elemento atual da narrativa vem do progresso (e não existe sem narrativa)', () => {
    expect(alvoNoProgresso(null)).toBeNull()
    expect(alvoNoProgresso(0)).toBe('entrada')
    expect(alvoNoProgresso(3 / 7)).toBe('carga')
    expect(alvoNoProgresso(1)).toBe('painel')
  })
})

describe('luz, escala e suavização', () => {
  it('a faixa passa pelos três pontos e interpola entre eles', () => {
    expect(faixa(LUZ.apagado, 0.1, 0.4, 1)).toBeCloseTo(0.1)
    expect(faixa(LUZ.normal, 0.1, 0.4, 1)).toBeCloseTo(0.4)
    expect(faixa(LUZ.foco, 0.1, 0.4, 1)).toBeCloseTo(1)
    expect(faixa(LUZ.normal / 2, 0.1, 0.4, 1)).toBeCloseTo(0.25)
    expect(faixa(0.7, 0.1, 0.4, 1)).toBeCloseTo(0.7)
    // fora de [0, 1] fica nos extremos
    expect(faixa(-1, 0.1, 0.4, 1)).toBeCloseTo(0.1)
    expect(faixa(3, 0.1, 0.4, 1)).toBeCloseTo(1)
  })

  it('o elemento só cresce acima do normal, até 8%', () => {
    expect(escalaDaLuz(LUZ.apagado)).toBe(1)
    expect(escalaDaLuz(LUZ.normal)).toBe(1)
    expect(escalaDaLuz(LUZ.foco)).toBeCloseTo(1.08)
  })

  it('a aproximação é gradual, converge e não salta com intervalos enormes', () => {
    const umQuadro = aproximar(0, 1, 1 / 60, 6)
    expect(umQuadro).toBeGreaterThan(0)
    expect(umQuadro).toBeLessThan(0.15)
    let v = 0
    for (let i = 0; i < 120; i += 1) v = aproximar(v, 1, 1 / 60, 6)
    expect(v).toBeGreaterThan(0.999)
    expect(aproximar(0, 1, 5, 6)).toBeCloseTo(aproximar(0, 1, 0.1, 6))
  })
})

describe('paralaxe e cartão', () => {
  const caixa = { left: 100, top: 50, width: 400, height: 600 }

  it('normaliza o ponteiro de -1 a 1, com y para cima', () => {
    expect(ponteiroNormalizado(300, 350, caixa)).toEqual({ x: 0, y: 0 })
    expect(ponteiroNormalizado(100, 50, caixa)).toEqual({ x: -1, y: 1 })
    expect(ponteiroNormalizado(500, 650, caixa)).toEqual({ x: 1, y: -1 })
  })

  it('limita o ponteiro às bordas e tolera área sem tamanho', () => {
    expect(ponteiroNormalizado(-900, 5000, caixa)).toEqual({ x: -1, y: -1 })
    expect(ponteiroNormalizado(10, 10, { left: 0, top: 0, width: 0, height: 0 })).toEqual({ x: 0, y: 0 })
  })

  it('o deslocamento é proporcional à distância: o ângulo fica pequeno e igual', () => {
    const perto = deslocamentoParalaxe({ x: 1, y: 1 }, 5, new Vector3())
    const longe = deslocamentoParalaxe({ x: 1, y: 1 }, 15, new Vector3())
    expect(longe.x / 15).toBeCloseTo(perto.x / 5)
    // no máximo cerca de 2° de giro
    expect(Math.atan(perto.x / 5) * (180 / Math.PI)).toBeLessThan(2.5)
    expect(perto.z).toBe(0)
    expect(deslocamentoParalaxe({ x: 0, y: 0 }, 15, new Vector3()).length()).toBe(0)
  })

  it('o cartão fica do lado oposto ao elemento', () => {
    expect(ladoDoCartao('entrada')).toBe('base')
    expect(ladoDoCartao('carga')).toBe('base')
    expect(ladoDoCartao('validacao_staging')).toBe('topo')
    expect(ladoDoCartao('painel')).toBe('topo')
  })
})
