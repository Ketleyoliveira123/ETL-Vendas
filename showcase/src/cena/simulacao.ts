/**
 * Geometria e comportamento da cena, sem React e sem WebGL: só matemática do three, que roda
 * também no jsdom dos testes.
 *
 * O fluxo é vertical, de cima para baixo:
 *  - três CSVs (vendas, clientes, produtos) soltam blocos em três faixas;
 *  - as faixas atravessam juntas o portal da Limpeza, onde parte dos blocos é rejeitada;
 *  - na Integração as três faixas viram uma só;
 *  - o fluxo único passa por Carga, Validação do staging, Backup e Promoção;
 *  - os blocos chegam ao resultado organizado: barras alinhadas (as proporções são as do
 *    faturamento por cidade nos dados de exemplo).
 *
 * Progresso global `s` de cada bloco: [0, S_JUNCAO) nas faixas, [S_JUNCAO, 1) no fluxo
 * único e [1, S_FIM) na chegada às barras.
 */
import { CatmullRomCurve3, Color, Euler, MathUtils, Vector3 } from 'three'

import { EXEMPLO } from '../conteudo/dados.ts'
import { ETAPAS, type IdEtapa } from '../conteudo/tipos.ts'

export const S_JUNCAO = 0.3
export const S_FIM = 1.06
/** Progresso (s) por segundo: uma volta completa leva ~13 s. */
export const VELOCIDADE = 0.08
export const FRACAO_REJEITADA = 0.18

/** x de cada CSV (e da faixa que sai dele). */
export const FAIXAS_X = [-1.05, 0, 1.05] as const
export const Y_CSV = 2.7

// curvas com parametrização uniforme: o y depende só dos pontos de controle, então as três
// faixas cruzam a Limpeza (t = 1/3) na mesma altura
function faixa(x: number) {
  return new CatmullRomCurve3(
    [new Vector3(x, Y_CSV, 0), new Vector3(x * 0.92, 1.95, 0.05), new Vector3(x * 0.45, 1.35, 0.05), new Vector3(0, 0.9, 0)],
    false,
    'catmullrom',
    0.5,
  )
}

export const CURVAS_FAIXAS = FAIXAS_X.map(faixa)

/** Fluxo único: os pontos 1 a 4 são exatamente Carga, Validação, Backup e Promoção. */
export const CURVA_PRINCIPAL = new CatmullRomCurve3(
  [
    new Vector3(0, 0.9, 0),
    new Vector3(0.28, -0.05, 0.18),
    new Vector3(-0.22, -1.0, -0.12),
    new Vector3(0.18, -1.95, 0.14),
    new Vector3(-0.05, -2.85, 0),
    new Vector3(0, -3.3, 0),
  ],
  false,
  'catmullrom',
  0.5,
)

const T_LIMPEZA_NA_FAIXA = 1 / 3

/** Onde (em s) fica cada portal. */
export const S_PORTAL: Record<IdEtapa, number> = {
  limpeza: S_JUNCAO * T_LIMPEZA_NA_FAIXA,
  integracao: S_JUNCAO,
  carga: S_JUNCAO + (1 - S_JUNCAO) * 0.2,
  validacao_staging: S_JUNCAO + (1 - S_JUNCAO) * 0.4,
  backup: S_JUNCAO + (1 - S_JUNCAO) * 0.6,
  promocao: S_JUNCAO + (1 - S_JUNCAO) * 0.8,
}

/** Posição de um ponto do trajeto (faixa ou fluxo único) para um s em [0, 1]. */
export function pontoNoTrajeto(faixaIndice: number, s: number, saida: Vector3): Vector3 {
  if (s < S_JUNCAO) {
    const curva = CURVAS_FAIXAS[faixaIndice] ?? CURVAS_FAIXAS[1]!
    return curva.getPoint(MathUtils.clamp(s / S_JUNCAO, 0, 1), saida)
  }
  return CURVA_PRINCIPAL.getPoint(MathUtils.clamp((s - S_JUNCAO) / (1 - S_JUNCAO), 0, 1), saida)
}

export interface Portal {
  etapa: IdEtapa
  posicao: Vector3
  /** direção do fluxo no portal: o anel fica perpendicular a ela */
  tangente: Vector3
  /** raios do anel (x, z) antes da rotação; a Limpeza é larga, para cobrir as três faixas */
  raio: [number, number]
}

export const PORTAIS: Portal[] = ETAPAS.map((etapa) => {
  if (etapa === 'limpeza') {
    return {
      etapa,
      posicao: CURVAS_FAIXAS[1]!.getPoint(T_LIMPEZA_NA_FAIXA),
      tangente: new Vector3(0, -1, 0),
      raio: [1.5, 0.48],
    }
  }
  const t = (S_PORTAL[etapa] - S_JUNCAO) / (1 - S_JUNCAO)
  return {
    etapa,
    posicao: CURVA_PRINCIPAL.getPoint(t),
    tangente: CURVA_PRINCIPAL.getTangent(t).normalize(),
    raio: [0.36, 0.36],
  }
})

/** Barras do resultado: alinhadas, com as proporções do faturamento por cidade. */
export const Y_BASE_BARRAS = -4.05
export const BARRAS = EXEMPLO.cidades.map(({ valor }, i, todas) => {
  const altura = 0.18 + (valor / todas[0]!.valor) * 0.62
  const x = (i - (todas.length - 1) / 2) * 0.3
  return { x, altura, topo: new Vector3(x, Y_BASE_BARRAS + altura, 0) }
})

/** Cofre do backup e o ramal que leva até ele. */
export const POSICAO_COFRE = new Vector3(-1.25, -2.15, 0.1)
export const CURVA_BACKUP = new CatmullRomCurve3(
  [PORTAIS[4]!.posicao.clone(), new Vector3(-0.8, -1.85, 0.15), POSICAO_COFRE.clone()],
  false,
  'catmullrom',
  0.5,
)

// ---------------------------------------------------------------------------------------
// blocos de dados

export interface Bloco {
  s: number
  faixa: number
  rejeitado: boolean
  barra: number
  /** valores aleatórios fixos de cada bloco, entre 0 e 1 */
  tamanho: number
  matiz: number
  jx: number
  jz: number
  giroX: number
  giroY: number
  fase: number
}

export type Aleatorio = () => number

export function novoBloco(aleatorio: Aleatorio, s = 0): Bloco {
  return {
    s,
    faixa: Math.floor(aleatorio() * FAIXAS_X.length),
    rejeitado: aleatorio() < FRACAO_REJEITADA,
    barra: Math.floor(aleatorio() * BARRAS.length),
    tamanho: aleatorio(),
    matiz: aleatorio(),
    jx: aleatorio() * 2 - 1,
    jz: aleatorio() * 2 - 1,
    giroX: 0.6 + aleatorio(),
    giroY: 0.6 + aleatorio(),
    fase: aleatorio() * Math.PI * 2,
  }
}

/** Blocos espalhados por todo o trajeto, para o fluxo começar cheio e contínuo. */
export function criarBlocos(quantidade: number, aleatorio: Aleatorio): Bloco[] {
  return Array.from({ length: quantidade }, (_, i) => novoBloco(aleatorio, (i / quantidade) * S_FIM))
}

/** Gerador determinístico (mulberry32): a mesma cena a cada visita e nos testes. */
export function aleatorioComSemente(semente: number): Aleatorio {
  let estado = semente >>> 0
  return () => {
    estado = (estado + 0x6d2b79f5) >>> 0
    let x = estado
    x = Math.imul(x ^ (x >>> 15), x | 1)
    x ^= x + Math.imul(x ^ (x >>> 7), x | 61)
    return ((x ^ (x >>> 14)) >>> 0) / 4294967296
  }
}

/** O bloco rejeitado na Limpeza some depois deste trecho de s. */
export const S_SUMICO_REJEITADO = 0.08

/** Avança o bloco; quando a volta termina (ou o rejeitado some), ele recomeça no CSV. */
export function avancar(bloco: Bloco, deltaS: number, aleatorio: Aleatorio): void {
  bloco.s += deltaS
  const fimRejeitado = S_PORTAL.limpeza + S_SUMICO_REJEITADO
  if ((bloco.rejeitado && bloco.s >= fimRejeitado) || bloco.s >= S_FIM) {
    Object.assign(bloco, novoBloco(aleatorio, 0))
  }
}

export type Fase = 'bruto' | 'rejeitado' | 'limpo' | 'carregado' | 'validado' | 'promovido' | 'chegada'

export function faseDoBloco(bloco: Pick<Bloco, 's' | 'rejeitado'>): Fase {
  const { s } = bloco
  if (s < S_PORTAL.limpeza) return 'bruto'
  if (bloco.rejeitado) return 'rejeitado'
  if (s < S_PORTAL.carga) return 'limpo'
  if (s < S_PORTAL.validacao_staging) return 'carregado'
  if (s < S_PORTAL.promocao) return 'validado'
  if (s < 1) return 'promovido'
  return 'chegada'
}

const COR_BRUTA = ['#8a8aa0', '#a78bfa', '#6d28d9', '#c4b5fd', '#5b5470'].map((c) => new Color(c))
const COR_LIMPA = new Color('#c4b5fd')
const COR_CARREGADA = new Color('#a78bfa')
const COR_VALIDADA = new Color('#ede9fe')
const COR_PROMOVIDA = new Color('#ddd6fe')
const COR_REJEITADA = new Color('#4b4458')

export interface EstadoVisual {
  posicao: Vector3
  escala: Vector3
  rotacao: Euler
  cor: Color
}

export function novoEstadoVisual(): EstadoVisual {
  return { posicao: new Vector3(), escala: new Vector3(), rotacao: new Euler(), cor: new Color() }
}

const auxiliar = new Vector3()

/** Suaviza a passagem entre dois valores numa janela curta de s (sem degraus visuais). */
function transicao(s: number, inicio: number, largura = 0.04): number {
  return MathUtils.smoothstep(s, inicio, inicio + largura)
}

/**
 * Aparência de um bloco no instante `tempo` (segundos). Escreve em `saida` (reaproveitado a
 * cada quadro, sem alocar). A história visual:
 *  - bruto: tamanhos, cores e rotações variadas, tremendo fora da linha;
 *  - Limpeza: o rejeitado escurece, cai para fora e some; os demais se alinham e uniformizam;
 *  - Carga: o bloco vira uma linha de tabela (achatado);
 *  - Validação: clareia, conferido;
 *  - Promoção: brilha e segue para a barra do resultado, onde encolhe ao chegar.
 */
export function calcularVisual(bloco: Bloco, tempo: number, saida: EstadoVisual): EstadoVisual {
  const { s } = bloco
  const fase = faseDoBloco(bloco)
  const alinhamento = transicao(s, S_PORTAL.limpeza - 0.02, 0.1)
  const bruto = 1 - alinhamento

  // posição
  if (fase === 'rejeitado') {
    const k = (s - S_PORTAL.limpeza) / S_SUMICO_REJEITADO
    pontoNoTrajeto(bloco.faixa, S_PORTAL.limpeza, saida.posicao)
    const lado = Math.sign(FAIXAS_X[bloco.faixa] ?? 0) || (bloco.jx >= 0 ? 1 : -1)
    saida.posicao.x += lado * (0.25 + k * 0.9)
    saida.posicao.y -= k * k * 1.1
    saida.posicao.z += bloco.jz * k * 0.6
  } else if (fase === 'chegada') {
    const k = MathUtils.clamp((s - 1) / (S_FIM - 1), 0, 1)
    pontoNoTrajeto(bloco.faixa, 1, auxiliar)
    const destino = BARRAS[bloco.barra]?.topo ?? BARRAS[0]!.topo
    saida.posicao.lerpVectors(auxiliar, destino, MathUtils.smootherstep(k, 0, 1))
  } else {
    pontoNoTrajeto(bloco.faixa, s, saida.posicao)
    const tremor = Math.sin(tempo * 2.2 + bloco.fase) * 0.03
    saida.posicao.x += (bloco.jx * 0.12 + tremor) * bruto
    saida.posicao.z += bloco.jz * 0.12 * bruto
  }

  // rotação: gira solto enquanto bruto, alinha depois da Limpeza
  saida.rotacao.set(tempo * 0.9 * bloco.giroX * bruto, tempo * 0.7 * bloco.giroY * bruto, 0)

  // escala
  const base = 0.085 * (0.75 + 0.5 * bloco.tamanho)
  const lado = MathUtils.lerp(base, 0.075, alinhamento)
  const achatado = transicao(s, S_PORTAL.carga - 0.02)
  saida.escala.set(
    MathUtils.lerp(lado, 0.1, achatado),
    MathUtils.lerp(lado, 0.038, achatado),
    MathUtils.lerp(lado, 0.1, achatado),
  )
  if (fase === 'rejeitado') {
    saida.escala.multiplyScalar(1 - (s - S_PORTAL.limpeza) / S_SUMICO_REJEITADO)
  } else if (fase === 'chegada') {
    saida.escala.multiplyScalar(1 - MathUtils.smoothstep(s, 1 + (S_FIM - 1) * 0.6, S_FIM))
  }

  // cor
  const corBruta = COR_BRUTA[Math.floor(bloco.matiz * COR_BRUTA.length)] ?? COR_BRUTA[0]!
  if (fase === 'rejeitado') {
    saida.cor.copy(corBruta).lerp(COR_REJEITADA, MathUtils.clamp((s - S_PORTAL.limpeza) / 0.03, 0, 1))
  } else {
    saida.cor.copy(corBruta).lerp(COR_LIMPA, alinhamento)
    saida.cor.lerp(COR_CARREGADA, transicao(s, S_PORTAL.carga - 0.02))
    saida.cor.lerp(COR_VALIDADA, transicao(s, S_PORTAL.validacao_staging - 0.01, 0.03))
    saida.cor.lerp(COR_PROMOVIDA, transicao(s, S_PORTAL.promocao - 0.01, 0.03))
  }
  return saida
}

/** Quantos blocos estão atravessando um portal agora (faz o portal acender). */
export function blocosNoPortal(blocos: readonly Bloco[], etapa: IdEtapa, janela = 0.018): number {
  const alvo = S_PORTAL[etapa]
  let total = 0
  for (const bloco of blocos) {
    if (Math.abs(bloco.s - alvo) < janela && (!bloco.rejeitado || etapa === 'limpeza')) total += 1
  }
  return total
}

/** Quantidade de blocos conforme a largura da cena: menos em telas pequenas. */
export function quantidadeDeBlocos(larguraPx: number): number {
  return larguraPx < 480 ? 44 : 72
}
