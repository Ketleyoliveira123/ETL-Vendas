import { afterEach, describe, expect, it, vi } from 'vitest'

import { CHAVE_ARMAZENAMENTO, guardarIdioma, idiomaInicial } from './preferencia.ts'

function ambiente({ navegador = 'pt-BR', armazenado, busca = '' }: { navegador?: string; armazenado?: string; busca?: string }) {
  vi.spyOn(window.navigator, 'languages', 'get').mockReturnValue([navegador])
  window.localStorage.clear()
  if (armazenado !== undefined) window.localStorage.setItem(CHAVE_ARMAZENAMENTO, armazenado)
  window.history.replaceState(null, '', `/${busca}`)
}

afterEach(() => {
  window.localStorage.clear()
  window.history.replaceState(null, '', '/')
})

describe('idiomaInicial', () => {
  it('usa o idioma do navegador: português para qualquer variante de pt', () => {
    ambiente({ navegador: 'pt-BR' })
    expect(idiomaInicial()).toBe('pt')
    ambiente({ navegador: 'PT-pt' })
    expect(idiomaInicial()).toBe('pt')
  })

  it('usa inglês para qualquer outro idioma do navegador', () => {
    ambiente({ navegador: 'es-ES' })
    expect(idiomaInicial()).toBe('en')
    ambiente({ navegador: 'en-GB' })
    expect(idiomaInicial()).toBe('en')
  })

  it('cai para navigator.language quando navigator.languages está vazio', () => {
    ambiente({})
    vi.spyOn(window.navigator, 'languages', 'get').mockReturnValue([])
    vi.spyOn(window.navigator, 'language', 'get').mockReturnValue('pt-PT')
    expect(idiomaInicial()).toBe('pt')
  })

  it('a escolha guardada vence o idioma do navegador', () => {
    ambiente({ navegador: 'pt-BR', armazenado: 'en' })
    expect(idiomaInicial()).toBe('en')
  })

  it('?lang= na URL vence a escolha guardada', () => {
    ambiente({ navegador: 'en-US', armazenado: 'en', busca: '?lang=pt' })
    expect(idiomaInicial()).toBe('pt')
  })

  it('ignora valores desconhecidos na URL e no armazenamento', () => {
    ambiente({ navegador: 'pt-BR', armazenado: 'fr', busca: '?lang=xx' })
    expect(idiomaInicial()).toBe('pt')
  })

  it('funciona quando o localStorage recusa acesso', () => {
    ambiente({ navegador: 'en-US' })
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('bloqueado', 'SecurityError')
    })
    expect(idiomaInicial()).toBe('en')
  })
})

describe('guardarIdioma', () => {
  it('guarda a escolha', () => {
    ambiente({})
    guardarIdioma('en')
    expect(window.localStorage.getItem(CHAVE_ARMAZENAMENTO)).toBe('en')
  })

  it('não falha quando o localStorage recusa gravação', () => {
    ambiente({})
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('cheio', 'QuotaExceededError')
    })
    expect(() => guardarIdioma('en')).not.toThrow()
  })

  it('preserva a âncora e os outros parâmetros ao atualizar ?lang=', () => {
    ambiente({ busca: '?origem=portfolio&lang=pt' })
    window.history.replaceState(null, '', '/?origem=portfolio&lang=pt#fluxo')
    guardarIdioma('en')
    expect(window.location.search).toBe('?origem=portfolio&lang=en')
    expect(window.location.hash).toBe('#fluxo')
  })
})
