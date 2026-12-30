/**
 * Narrativa por rolagem da seção "Fluxo": regras puras, testadas sem navegador.
 *
 * Cada passo do texto tem uma posição no percurso da cena (0 nos CSVs, 7 no painel, na escala
 * de ORDEM_ALVOS). Uma linha horizontal da tela (a âncora) define o passo ativo: o último cujo
 * topo já passou dela. Enquanto a pessoa lê o começo do passo, a câmera fica parada nele; na
 * parte final, faz a transição para o próximo.
 */
import { ORDEM_ALVOS, type IdAlvo } from '../cena/alvos.ts'
import { ETAPAS, type IdEtapa, type IdFase } from '../conteudo/tipos.ts'

export type IdPasso = Exclude<IdFase, 'painel'> | IdEtapa | 'painel'

export interface Passo {
  id: IdPasso
  /** elemento da cena que o passo apresenta (cliques na cena levam a ele) */
  alvo: IdAlvo
  /** posição no percurso da cena, na escala de ORDEM_ALVOS */
  posicao: number
}

/**
 * Os dez passos, na ordem da página. A pré-validação e a abertura da execução ficam entre os
 * CSVs e a Limpeza: a câmera desce aos poucos, e o elemento atual muda para a Limpeza quando a
 * execução começa.
 */
export const PASSOS: readonly Passo[] = [
  { id: 'upload', alvo: 'entrada', posicao: 0 },
  { id: 'pre_validacao', alvo: 'entrada', posicao: 0.35 },
  { id: 'execucao', alvo: 'limpeza', posicao: 0.7 },
  ...ETAPAS.map((etapa, i): Passo => ({ id: etapa, alvo: etapa, posicao: i + 1 })),
  { id: 'painel', alvo: 'painel', posicao: ORDEM_ALVOS.length - 1 },
]

/** Fração do passo em que a câmera começa a ir para o próximo. */
export const INICIO_TRANSICAO = 0.55

/** 0 até o início da transição, 1 no fim do passo, com entrada e saída suaves. */
export function transicaoNoPasso(fracao: number, inicio = INICIO_TRANSICAO): number {
  const t = Math.min(Math.max((fracao - inicio) / (1 - inicio), 0), 1)
  return t * t * (3 - 2 * t)
}

export interface EstadoNarrativa {
  /** índice do passo ativo (em PASSOS) */
  ativo: number
  /** progresso da cena, de 0 a 1 */
  progresso: number
}

/**
 * Estado da narrativa a partir das posições na tela (px, relativas ao topo da janela):
 *  - `topos`: topo de cada passo;
 *  - `fimDoUltimo`: base do último passo;
 *  - `ancora`: a linha que ativa os passos.
 * Antes do primeiro passo chegar à âncora, null (a cena mostra o fluxo inteiro).
 */
export function estadoDaNarrativa(
  topos: readonly number[],
  fimDoUltimo: number,
  ancora: number,
  posicoes: readonly number[] = PASSOS.map((p) => p.posicao),
): EstadoNarrativa | null {
  const primeiro = topos[0]
  if (primeiro === undefined || primeiro > ancora) return null
  let ativo = 0
  for (let i = 1; i < topos.length; i += 1) if (topos[i]! <= ancora) ativo = i
  const topo = topos[ativo]!
  const proximoTopo = topos[ativo + 1] ?? fimDoUltimo
  const fracao = proximoTopo > topo ? (ancora - topo) / (proximoTopo - topo) : 1
  const daqui = posicoes[ativo] ?? 0
  const dali = posicoes[ativo + 1] ?? daqui
  const posicao = daqui + (dali - daqui) * transicaoNoPasso(fracao)
  return { ativo, progresso: posicao / (ORDEM_ALVOS.length - 1) }
}

/** Passo para onde levar quem clica num elemento da cena: o que leva o id dele, ou o primeiro que o apresenta. */
export function passoDoAlvo(alvo: IdAlvo): number {
  const exato = PASSOS.findIndex((p) => p.id === alvo)
  return exato >= 0 ? exato : PASSOS.findIndex((p) => p.alvo === alvo)
}
