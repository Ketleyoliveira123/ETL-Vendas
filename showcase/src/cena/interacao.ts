/**
 * Regras da interação com a cena, separadas do desenho para serem testadas sem WebGL:
 * cursor sobre um elemento, seleção por clique ou toque, realce, progresso narrativo,
 * suavização e paralaxe da câmera.
 */
import type { Vector3 } from 'three'

import { indiceAlcancado, ORDEM_ALVOS, type IdAlvo } from './alvos.ts'

export { indiceAlcancado }

export interface EstadoInteracao {
  /** elemento sob o cursor (só mouse: no toque não existe "passar por cima") */
  sobre: IdAlvo | null
  /** elemento escolhido por clique ou toque: a câmera se aproxima dele */
  selecionado: IdAlvo | null
}

export const INTERACAO_INICIAL: EstadoInteracao = { sobre: null, selecionado: null }

export type AcaoInteracao =
  | { tipo: 'entrar'; alvo: IdAlvo }
  | { tipo: 'sair'; alvo: IdAlvo }
  | { tipo: 'escolher'; alvo: IdAlvo }
  | { tipo: 'limpar' }

/** Devolve o mesmo objeto quando nada muda (evita renderizações à toa). */
export function reduzirInteracao(estado: EstadoInteracao, acao: AcaoInteracao): EstadoInteracao {
  switch (acao.tipo) {
    case 'entrar':
      return estado.sobre === acao.alvo ? estado : { ...estado, sobre: acao.alvo }
    case 'sair':
      // só limpa se ainda for o mesmo elemento: a saída de A pode chegar depois da entrada em B
      return estado.sobre === acao.alvo ? { ...estado, sobre: null } : estado
    case 'escolher':
      // escolher de novo o mesmo elemento volta para a cena inteira
      return { ...estado, selecionado: estado.selecionado === acao.alvo ? null : acao.alvo }
    case 'limpar':
      return estado.selecionado === null ? estado : { ...estado, selecionado: null }
  }
}

/** O que a câmera enquadra: a seleção tem prioridade sobre o foco vindo de fora. */
export function alvoEnquadrado(estado: EstadoInteracao, focoExterno: IdAlvo | null): IdAlvo | null {
  return estado.selecionado ?? focoExterno
}

/** De quem é o cartão de informação: o elemento sob o cursor ou, sem ele, o selecionado. */
export function alvoDoCartao(estado: EstadoInteracao): IdAlvo | null {
  return estado.sobre ?? estado.selecionado
}

export type Realce = 'normal' | 'foco' | 'apagado'

export interface Contexto {
  interacao: EstadoInteracao
  focoExterno: IdAlvo | null
  /** null: sem narrativa (a cena inteira, tudo aceso) */
  progresso: number | null
}

/**
 * Realce de um elemento:
 *  - foco: sob o cursor, selecionado, em foco ou o elemento atual da narrativa;
 *  - apagado: há outro elemento enquadrado, ou a narrativa ainda não chegou a ele;
 *  - normal: o resto.
 */
export function realceDe(alvo: IdAlvo, { interacao, focoExterno, progresso }: Contexto): Realce {
  const enquadrado = alvoEnquadrado(interacao, focoExterno)
  if (alvo === interacao.sobre || alvo === enquadrado) return 'foco'
  if (enquadrado !== null) return 'apagado'
  if (progresso !== null) {
    const indice = ORDEM_ALVOS.indexOf(alvo)
    const atual = indiceAlcancado(progresso)
    if (indice === atual) return 'foco'
    if (indice > atual) return 'apagado'
  }
  return 'normal'
}

/** Intensidade de luz (0 a 1) que cada realce busca; a cena chega lá aos poucos. */
export const LUZ: Record<Realce, number> = { apagado: 0, normal: 0.4, foco: 1 }

/**
 * Converte a luz (0 a 1) num valor do material: `apagado` em 0, `normal` em LUZ.normal e
 * `foco` em 1, com interpolação linear entre eles.
 */
export function faixa(luz: number, apagado: number, normal: number, foco: number): number {
  if (luz <= LUZ.normal) return apagado + (normal - apagado) * (Math.max(luz, 0) / LUZ.normal)
  return normal + (foco - normal) * (Math.min(luz, 1) - LUZ.normal) / (LUZ.foco - LUZ.normal)
}

/** Quanto um elemento cresce com a luz: nada até o normal, 8% no foco. */
export function escalaDaLuz(luz: number): number {
  return 1 + Math.max(0, luz - LUZ.normal) / (LUZ.foco - LUZ.normal) * 0.08
}

/** Aproxima um número do alvo, de forma suave e independente da taxa de quadros. */
export function aproximar(atual: number, alvo: number, deltaS: number, rapidez: number): number {
  return atual + (alvo - atual) * (1 - Math.exp(-rapidez * Math.min(deltaS, 0.1)))
}

/** Posição do ponteiro na área, de -1 a 1 em cada eixo (y para cima), limitada às bordas. */
export function ponteiroNormalizado(
  clienteX: number,
  clienteY: number,
  caixa: { left: number; top: number; width: number; height: number },
): { x: number; y: number } {
  const limitar = (v: number) => Math.min(Math.max(v, -1), 1)
  if (caixa.width <= 0 || caixa.height <= 0) return { x: 0, y: 0 }
  return {
    x: limitar(((clienteX - caixa.left) / caixa.width) * 2 - 1),
    y: limitar(1 - ((clienteY - caixa.top) / caixa.height) * 2),
  }
}

/**
 * Deslocamento da câmera que acompanha o cursor. Proporcional à distância: o efeito fica do
 * mesmo tamanho na tela com a cena inteira ou aproximada (no máximo cerca de 2°).
 */
export function deslocamentoParalaxe(ponteiro: { x: number; y: number }, distancia: number, saida: Vector3): Vector3 {
  return saida.set(ponteiro.x * distancia * 0.035, ponteiro.y * distancia * 0.025, 0)
}

/** O cartão fica do lado oposto ao elemento, para não cobri-lo. */
export function ladoDoCartao(alvo: IdAlvo): 'topo' | 'base' {
  return ORDEM_ALVOS.indexOf(alvo) <= ORDEM_ALVOS.indexOf('carga') ? 'base' : 'topo'
}
