import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  avaliarCapacidade,
  CHAVE_LENTIDAO,
  modoDaUrl,
  MonitorQuadros,
  poucosRecursos,
  registrarLentidao,
  testarWebGL,
} from './capacidade.ts'

/** Simula um navegador com WebGL 2 com aceleração, só em software ou sem WebGL. */
function simularWebGL(tipo: 'acelerado' | 'software' | 'nenhum') {
  const perder = vi.fn()
  const contexto = { getExtension: () => ({ loseContext: perder }) }
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(((
    tipoContexto: string,
    opcoes?: { failIfMajorPerformanceCaveat?: boolean },
  ) => {
    if (tipoContexto !== 'webgl2' || tipo === 'nenhum') return null
    if (tipo === 'software' && opcoes?.failIfMajorPerformanceCaveat) return null
    return contexto
  }) as unknown as typeof HTMLCanvasElement.prototype.getContext)
  return perder
}

function simularAparelho(dicas: { hardwareConcurrency?: number; deviceMemory?: number; saveData?: boolean }) {
  vi.spyOn(window.navigator, 'hardwareConcurrency', 'get').mockReturnValue(dicas.hardwareConcurrency ?? 8)
  Object.defineProperty(window.navigator, 'deviceMemory', { value: dicas.deviceMemory, configurable: true })
  Object.defineProperty(window.navigator, 'connection', {
    value: dicas.saveData === undefined ? undefined : { saveData: dicas.saveData },
    configurable: true,
  })
}

afterEach(() => {
  window.sessionStorage.clear()
  simularAparelho({})
})

describe('modoDaUrl', () => {
  it('lê ?cena=estatica e ?cena=3d; qualquer outro valor é automático', () => {
    expect(modoDaUrl('?cena=estatica')).toBe('forcar_estatica')
    expect(modoDaUrl('?lang=en&cena=3d')).toBe('forcar_3d')
    expect(modoDaUrl('?cena=xyz')).toBe('automatico')
    expect(modoDaUrl('')).toBe('automatico')
  })
})

describe('testarWebGL', () => {
  it('aceita WebGL 2 acelerado e libera o contexto de teste', () => {
    const perder = simularWebGL('acelerado')
    expect(testarWebGL(true)).toBe('ok')
    expect(perder).toHaveBeenCalled()
  })

  it('distingue WebGL só em software: recusa quando exige aceleração, aceita quando não', () => {
    simularWebGL('software')
    expect(testarWebGL(true)).toBe('sem_aceleracao')
    expect(testarWebGL(false)).toBe('ok')
  })

  it('sem WebGL 2, ou se getContext lançar erro, não há WebGL', () => {
    simularWebGL('nenhum')
    expect(testarWebGL(false)).toBe('sem_webgl')
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => {
      throw new Error('bloqueado')
    })
    expect(testarWebGL(false)).toBe('sem_webgl')
  })
})

describe('poucosRecursos', () => {
  it('economia de dados, até 2 núcleos ou até 2 GB indicam poucos recursos', () => {
    expect(poucosRecursos({ connection: { saveData: true } })).toBe(true)
    expect(poucosRecursos({ hardwareConcurrency: 2 })).toBe(true)
    expect(poucosRecursos({ deviceMemory: 2 })).toBe(true)
  })

  it('aparelho comum, ou sem as dicas, não é limitado', () => {
    expect(poucosRecursos({ hardwareConcurrency: 8, deviceMemory: 8 })).toBe(false)
    expect(poucosRecursos({})).toBe(false)
  })
})

describe('avaliarCapacidade', () => {
  it('libera o 3D com WebGL acelerado num aparelho comum', () => {
    simularWebGL('acelerado')
    expect(avaliarCapacidade('automatico')).toBeNull()
  })

  it('?cena=estatica vence tudo', () => {
    simularWebGL('acelerado')
    expect(avaliarCapacidade('forcar_estatica')).toBe('pedido_na_url')
  })

  it('cai para o diagrama sem WebGL, mesmo com ?cena=3d', () => {
    simularWebGL('nenhum')
    expect(avaliarCapacidade('automatico')).toBe('sem_webgl')
    expect(avaliarCapacidade('forcar_3d')).toBe('sem_webgl')
  })

  it('cai para o diagrama com WebGL em software ou poucos recursos; ?cena=3d ignora essas heurísticas', () => {
    simularWebGL('software')
    expect(avaliarCapacidade('automatico')).toBe('webgl_sem_aceleracao')
    expect(avaliarCapacidade('forcar_3d')).toBeNull()

    simularWebGL('acelerado')
    simularAparelho({ hardwareConcurrency: 2 })
    expect(avaliarCapacidade('automatico')).toBe('poucos_recursos')
    expect(avaliarCapacidade('forcar_3d')).toBeNull()
  })

  it('lentidão medida antes nesta sessão mantém o diagrama ao recarregar', () => {
    simularWebGL('acelerado')
    registrarLentidao()
    expect(window.sessionStorage.getItem(CHAVE_LENTIDAO)).toBe('1')
    expect(avaliarCapacidade('automatico')).toBe('desempenho_baixo')
    expect(avaliarCapacidade('forcar_3d')).toBeNull()
  })

  it('sessionStorage indisponível não impede a avaliação', () => {
    simularWebGL('acelerado')
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('bloqueado', 'SecurityError')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('bloqueado', 'SecurityError')
    })
    expect(() => registrarLentidao()).not.toThrow()
    expect(avaliarCapacidade('automatico')).toBeNull()
  })
})

describe('MonitorQuadros', () => {
  function rodar(monitor: MonitorQuadros, fps: number, segundos: number) {
    const resultados = []
    for (let i = 0; i < fps * segundos; i += 1) resultados.push(monitor.registrar(1 / fps))
    return resultados.filter(Boolean)
  }

  it('não acusa nada a 60 fps', () => {
    expect(rodar(new MonitorQuadros(), 60, 10)).toEqual([])
  })

  it('acusa lentidão uma única vez quando a média fica abaixo de 24 fps', () => {
    expect(rodar(new MonitorQuadros(), 15, 20)).toEqual(['lento'])
  })

  it('ignora o aquecimento: quadros lentos só no começo não contam', () => {
    const monitor = new MonitorQuadros()
    expect(rodar(monitor, 5, 1.4)).toEqual([])
    expect(rodar(monitor, 60, 10)).toEqual([])
  })

  it('ignora intervalos enormes (aba que voltou do segundo plano) e deltas inválidos', () => {
    const monitor = new MonitorQuadros()
    rodar(monitor, 60, 2)
    expect(monitor.registrar(3)).toBeNull()
    expect(monitor.registrar(0)).toBeNull()
    expect(monitor.registrar(-1)).toBeNull()
    expect(rodar(monitor, 60, 5)).toEqual([])
  })

  it('percebe uma queda que acontece depois de um período bom', () => {
    const monitor = new MonitorQuadros()
    expect(rodar(monitor, 60, 6)).toEqual([])
    expect(rodar(monitor, 12, 8)).toEqual(['lento'])
  })
})
