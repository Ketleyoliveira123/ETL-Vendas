/**
 * Decide se a cena 3D pode ser exibida. Este módulo NÃO importa o three: fica no pacote
 * principal e roda antes de qualquer download da cena.
 *
 * O fallback (diagrama HTML/CSS) é usado quando:
 *  - a URL pede `?cena=estatica`;
 *  - o navegador não tem WebGL 2 (exigido pelo three desde a r163);
 *  - o WebGL só existe em software, sem aceleração (`failIfMajorPerformanceCaveat`);
 *  - o aparelho indica poucos recursos (economia de dados, até 2 núcleos ou até 2 GB);
 *  - e, já com a cena rodando, se os quadros ficarem lentos (ver MonitorQuadros).
 * `?cena=3d` ignora só as heurísticas de desempenho, para demonstração e verificação.
 * Movimento reduzido é tratado à parte (useMovimentoReduzido) e sempre vence.
 */

export const PARAMETRO_CENA = 'cena'

export type MotivoFallback =
  | 'pedido_na_url'
  | 'sem_webgl'
  | 'webgl_sem_aceleracao'
  | 'poucos_recursos'
  | 'desempenho_baixo'
  | 'erro_na_cena'

export type Modo = 'automatico' | 'forcar_3d' | 'forcar_estatica'

export function modoDaUrl(busca: string = window.location.search): Modo {
  const valor = new URLSearchParams(busca).get(PARAMETRO_CENA)
  if (valor === 'estatica') return 'forcar_estatica'
  if (valor === '3d') return 'forcar_3d'
  return 'automatico'
}

/** Cria um contexto WebGL 2 descartável e o libera em seguida. */
export function testarWebGL(exigirAceleracao: boolean): 'ok' | 'sem_webgl' | 'sem_aceleracao' {
  try {
    const canvas = document.createElement('canvas')
    const comAceleracao = canvas.getContext('webgl2', { failIfMajorPerformanceCaveat: true })
    if (comAceleracao) {
      comAceleracao.getExtension('WEBGL_lose_context')?.loseContext()
      return 'ok'
    }
    const qualquer = document.createElement('canvas').getContext('webgl2')
    if (!qualquer) return 'sem_webgl'
    qualquer.getExtension('WEBGL_lose_context')?.loseContext()
    return exigirAceleracao ? 'sem_aceleracao' : 'ok'
  } catch {
    return 'sem_webgl'
  }
}

interface NavegadorComDicas {
  hardwareConcurrency?: number
  deviceMemory?: number
  connection?: { saveData?: boolean }
}

export function poucosRecursos(navegador: NavegadorComDicas = window.navigator as NavegadorComDicas): boolean {
  if (navegador.connection?.saveData) return true
  if (navegador.hardwareConcurrency !== undefined && navegador.hardwareConcurrency <= 2) return true
  if (navegador.deviceMemory !== undefined && navegador.deviceMemory <= 2) return true
  return false
}

/** Lentidão já medida nesta sessão: a cena não é tentada de novo ao recarregar a página. */
export const CHAVE_LENTIDAO = 'salesflow-showcase-cena-lenta'

export function registrarLentidao(): void {
  try {
    window.sessionStorage.setItem(CHAVE_LENTIDAO, '1')
  } catch {
    // sem armazenamento, a medição vale só para esta visita
  }
}

function lentidaoRegistrada(): boolean {
  try {
    return window.sessionStorage.getItem(CHAVE_LENTIDAO) === '1'
  } catch {
    return false
  }
}

/** Resultado: `null` quando o 3D pode ser exibido; senão, o motivo do fallback. */
export function avaliarCapacidade(modo: Modo = modoDaUrl()): MotivoFallback | null {
  if (modo === 'forcar_estatica') return 'pedido_na_url'
  const forcar = modo === 'forcar_3d'
  if (!forcar && lentidaoRegistrada()) return 'desempenho_baixo'
  const webgl = testarWebGL(!forcar)
  if (webgl === 'sem_webgl') return 'sem_webgl'
  if (webgl === 'sem_aceleracao') return 'webgl_sem_aceleracao'
  if (!forcar && poucosRecursos()) return 'poucos_recursos'
  return null
}

/**
 * Mede os quadros reais da cena. Ignora o aquecimento (compilação de shaders, primeiro
 * upload) e intervalos enormes (aba que voltou do segundo plano). Se a média de uma janela
 * ficar abaixo do mínimo, a cena dá lugar ao diagrama estático, uma única vez.
 */
export class MonitorQuadros {
  private decorrido = 0
  private janela = 0
  private quadros = 0
  private decidido = false

  constructor(
    private readonly aquecimentoS = 1.5,
    private readonly janelaS = 3,
    private readonly minimoFps = 24,
  ) {}

  /** Devolve 'lento' uma única vez, quando a média da janela fica abaixo do mínimo. */
  registrar(deltaS: number): 'lento' | null {
    if (this.decidido || deltaS <= 0 || deltaS > 0.5) return null
    this.decorrido += deltaS
    if (this.decorrido < this.aquecimentoS) return null
    this.janela += deltaS
    this.quadros += 1
    if (this.janela < this.janelaS) return null
    const fps = this.quadros / this.janela
    this.janela = 0
    this.quadros = 0
    if (fps < this.minimoFps) {
      this.decidido = true
      return 'lento'
    }
    return null
  }
}
