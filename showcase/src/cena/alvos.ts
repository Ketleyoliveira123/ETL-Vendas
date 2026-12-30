/**
 * Elementos da cena que reagem ao cursor e ao toque. Este módulo não importa three: pode ser
 * usado pelo diagrama estático e pela área do fluxo sem levar a cena para o pacote principal.
 */
import { ETAPAS, type IdEtapa } from '../conteudo/tipos.ts'

/** Os CSVs de entrada, as seis etapas e o painel. */
export type IdAlvo = IdEtapa | 'entrada' | 'painel'

/** Ordem em que a narrativa percorre o fluxo (de cima para baixo na cena). */
export const ORDEM_ALVOS: readonly IdAlvo[] = ['entrada', ...ETAPAS, 'painel']

export function ehAlvo(valor: unknown): valor is IdAlvo {
  return typeof valor === 'string' && (ORDEM_ALVOS as readonly string[]).includes(valor)
}

/** Índice (em ORDEM_ALVOS) do elemento atual da narrativa, para um progresso de 0 a 1. */
export function indiceAlcancado(progresso: number): number {
  const p = Number.isFinite(progresso) ? Math.min(Math.max(progresso, 0), 1) : 0
  // um elemento conta como alcançado quando a câmera já fez metade do caminho até ele
  return Math.floor(p * (ORDEM_ALVOS.length - 1) + 0.5)
}

/** O elemento atual da narrativa (null sem narrativa). */
export function alvoNoProgresso(progresso: number | null): IdAlvo | null {
  return progresso === null ? null : ORDEM_ALVOS[indiceAlcancado(progresso)]!
}
