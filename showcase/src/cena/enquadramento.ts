/**
 * Onde a câmera fica e para onde olha: a cena inteira, aproximada de um elemento (etapa, CSVs
 * ou painel) ou num ponto do percurso narrativo (progresso de 0 a 1). Funções puras,
 * testáveis sem WebGL.
 */
import { MathUtils, Vector3 } from 'three'

import { ORDEM_ALVOS, type IdAlvo } from './alvos.ts'
import { BARRAS, FAIXAS_X, PORTAIS, POSICAO_COFRE, Y_BASE_BARRAS, Y_CSV } from './simulacao.ts'

export const CAMPO_DE_VISAO = 32
/** altura e largura (em unidades da cena) que precisam caber na visão completa */
export const ALTURA_CENA = 8.9
export const LARGURA_CENA = 5.2
export const CENTRO_Y = -0.4
/** a cena fica um pouco à esquerda para os rótulos caberem à direita */
export const DESLOCAMENTO_X = -0.5

/** Na aproximação: altura mínima visível. */
const ALTURA_FOCO = 2.6
/**
 * Folga lateral para o rótulo na aproximação. Na versão imersiva o canvas continua à direita
 * do palco, então o rótulo pode sair dele e a folga é menor (a aproximação fica mais forte).
 */
export const FOLGA_ROTULO = 1.6
export const FOLGA_ROTULO_IMERSIVA = 0.5

export interface Enquadramento {
  posicao: Vector3
  alvo: Vector3
}

export function novoEnquadramento(): Enquadramento {
  return { posicao: new Vector3(), alvo: new Vector3() }
}

/** Retângulo (no plano da cena, antes do deslocamento) que precisa caber na aproximação, sem a folga do rótulo. */
interface Regiao {
  centro: Vector3
  largura: number
  altura: number
}

function regiaoDoPortal(etapa: IdAlvo): Regiao {
  const portal = PORTAIS.find((p) => p.etapa === etapa)!
  if (etapa === 'backup') {
    // o backup inclui o cofre, à esquerda do portal
    const centro = portal.posicao.clone().add(POSICAO_COFRE).multiplyScalar(0.5)
    return { centro, largura: Math.abs(portal.posicao.x - POSICAO_COFRE.x) + 1.1, altura: ALTURA_FOCO }
  }
  return { centro: portal.posicao.clone(), largura: portal.raio[0] * 2.8, altura: ALTURA_FOCO }
}

const LARGURA_BARRAS = BARRAS[BARRAS.length - 1]!.x - BARRAS[0]!.x + 0.4

export const REGIOES: Record<IdAlvo, Regiao> = Object.fromEntries(
  ORDEM_ALVOS.map((alvo): [IdAlvo, Regiao] => {
    if (alvo === 'entrada') {
      const largura = FAIXAS_X[2] - FAIXAS_X[0] + 0.7
      return [alvo, { centro: new Vector3(0, Y_CSV + 0.38, 0), largura, altura: ALTURA_FOCO }]
    }
    if (alvo === 'painel') {
      return [alvo, { centro: new Vector3(0, Y_BASE_BARRAS + 0.4, 0), largura: LARGURA_BARRAS, altura: ALTURA_FOCO }]
    }
    return [alvo, regiaoDoPortal(alvo)]
  }),
) as Record<IdAlvo, Regiao>

function distanciaPara(altura: number, largura: number, aspecto: number): number {
  const meiaAltura = Math.tan(MathUtils.degToRad(CAMPO_DE_VISAO / 2))
  return Math.max(altura / (2 * meiaAltura), largura / (2 * meiaAltura * Math.max(aspecto, 0.1)))
}

export function distanciaCompleta(aspecto: number): number {
  return distanciaPara(ALTURA_CENA, LARGURA_CENA, aspecto)
}

/** Escreve em `saida` o enquadramento do alvo dado (ou da cena inteira, sem alvo). */
export function enquadrar(
  foco: IdAlvo | null,
  aspecto: number,
  saida: Enquadramento,
  folga = FOLGA_ROTULO,
): Enquadramento {
  const completa = distanciaCompleta(aspecto)
  const regiao = foco ? REGIOES[foco] : undefined
  if (!regiao) {
    saida.alvo.set(0, CENTRO_Y, 0)
    saida.posicao.set(0, CENTRO_Y + 1.4, completa)
    return saida
  }
  const distancia = Math.min(completa, distanciaPara(regiao.altura, regiao.largura + folga, aspecto))
  // o elemento fica um pouco à esquerda do centro, com espaço para o rótulo à direita
  saida.alvo.set(regiao.centro.x + DESLOCAMENTO_X + 0.35, regiao.centro.y, regiao.centro.z)
  saida.posicao.set(saida.alvo.x, saida.alvo.y + distancia * 0.12, saida.alvo.z + distancia)
  return saida
}

/** Limita o progresso a [0, 1]; valores inválidos valem 0. */
export function normalizarProgresso(progresso: number): number {
  return Number.isFinite(progresso) ? MathUtils.clamp(progresso, 0, 1) : 0
}

const auxiliarA = novoEnquadramento()
const auxiliarB = novoEnquadramento()

/**
 * Enquadramento num ponto do percurso: 0 nos CSVs, 1 no painel, passando por cada etapa.
 * Entre dois elementos, a câmera fica entre os dois enquadramentos.
 */
export function enquadrarProgresso(
  progresso: number,
  aspecto: number,
  saida: Enquadramento,
  folga = FOLGA_ROTULO,
): Enquadramento {
  const posicao = normalizarProgresso(progresso) * (ORDEM_ALVOS.length - 1)
  const i = Math.min(Math.floor(posicao), ORDEM_ALVOS.length - 2)
  const k = posicao - i
  enquadrar(ORDEM_ALVOS[i]!, aspecto, auxiliarA, folga)
  enquadrar(ORDEM_ALVOS[i + 1]!, aspecto, auxiliarB, folga)
  saida.posicao.lerpVectors(auxiliarA.posicao, auxiliarB.posicao, k)
  saida.alvo.lerpVectors(auxiliarA.alvo, auxiliarB.alvo, k)
  return saida
}

/** Retângulo em px, relativo ao canvas. */
export interface Retangulo {
  x: number
  y: number
  largura: number
  altura: number
}

export interface Palco {
  /** imagem virtual (px) cujo centro de projeção é o centro do palco: vai para setViewOffset */
  larguraTotal: number
  alturaTotal: number
  /** onde o canvas fica dentro da imagem virtual */
  x: number
  y: number
  /** proporção do palco: é nela que a cena precisa caber */
  aspecto: number
  /** quanto afastar a câmera para a cena caber no palco, e não no canvas inteiro */
  escala: number
}

/**
 * Na versão imersiva o canvas cobre a abertura inteira, mas o fluxo é composto num "palco"
 * (a coluna à direita do texto). O centro de projeção da câmera vai para o centro do palco
 * (setViewOffset) e a distância cresce para a cena caber na altura e na largura dele.
 * Sem palco (ou com palco vazio), o palco é o próprio canvas.
 */
export function calcularPalco(larguraCanvas: number, alturaCanvas: number, palco: Retangulo | null): Palco {
  const cw = Math.max(larguraCanvas, 1)
  const ch = Math.max(alturaCanvas, 1)
  const p = palco && palco.largura >= 1 && palco.altura >= 1 ? palco : { x: 0, y: 0, largura: cw, altura: ch }
  const cx = p.x + p.largura / 2
  const cy = p.y + p.altura / 2
  const larguraTotal = 2 * Math.max(cx, cw - cx)
  const alturaTotal = 2 * Math.max(cy, ch - cy)
  return {
    larguraTotal,
    alturaTotal,
    x: larguraTotal / 2 - cx,
    y: alturaTotal / 2 - cy,
    aspecto: p.largura / p.altura,
    escala: alturaTotal / p.altura,
  }
}

/** Afasta (escala > 1) a câmera do alvo, mantendo a direção. */
export function afastar(enquadramento: Enquadramento, escala: number): Enquadramento {
  enquadramento.posicao.sub(enquadramento.alvo).multiplyScalar(escala).add(enquadramento.alvo)
  return enquadramento
}

/** Aproxima `atual` de `desejado` de forma suave e independente da taxa de quadros. */
export function suavizar(atual: Enquadramento, desejado: Enquadramento, deltaS: number, rapidez = 3): void {
  const k = 1 - Math.exp(-rapidez * Math.min(deltaS, 0.1))
  atual.posicao.lerp(desejado.posicao, k)
  atual.alvo.lerp(desejado.alvo, k)
}
