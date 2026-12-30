import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { moduloAtivo } from './navegacao'
import { rotas } from './rotas'

function abrir(caminho: string) {
  const roteador = createMemoryRouter(rotas, { initialEntries: [caminho] })
  render(<RouterProvider router={roteador} />)
  return roteador
}

function linksDosModulos() {
  return within(screen.getByRole('navigation', { name: 'Módulos' })).getAllByRole('link')
}

function moduloAtual() {
  return linksDosModulos()
    .filter((link) => link.getAttribute('aria-current') === 'page')
    .map((link) => link.textContent)
}

// a resposta nunca chega: estes testes tratam só da navegação
const fetchFalso = vi.fn(() => new Promise<Response>(() => {}))

beforeEach(() => {
  fetchFalso.mockClear()
  vi.stubGlobal('fetch', fetchFalso)
})

afterEach(() => {
  // Painel: o painel; Execução: a própria execução; Carga: o upload da URL; Saúde: ping e saúde
  const urls = (fetchFalso.mock.calls as unknown as [string][]).map(([url]) => url)
  expect(urls.every((url) => url === '/api/consultas/painel' || url.startsWith('/api/execucoes/') || url.startsWith('/api/uploads/') || url === '/api/ping' || url === '/api/saude')).toBe(true)
  vi.unstubAllGlobals()
})

describe('requisições por página', () => {
  it.each([
    ['/painel', 1],
    ['/carga', 0],
    ['/saude', 2],
    ['/execucoes/x', 1],
  ])('%s faz %d requisição(ões)', (caminho, quantidade) => {
    abrir(caminho)
    expect(fetchFalso).toHaveBeenCalledTimes(quantidade)
  })

  it('/execucoes/:id consulta a execução da URL (recarregar a rota funciona)', () => {
    abrir('/execucoes/3f2a%20exemplo')
    expect((fetchFalso.mock.calls as unknown as [string][]).map(([url]) => url)).toEqual([
      '/api/execucoes/3f2a%20exemplo',
    ])
  })

  it('/carga?upload=… consulta o upload da URL', () => {
    abrir('/carga?upload=u-1')
    expect((fetchFalso.mock.calls as unknown as [string][]).map(([url]) => url)).toEqual(['/api/uploads/u-1'])
  })
})

describe('barra lateral', () => {
  it('tem só os três módulos reais, nesta ordem', () => {
    abrir('/painel')
    expect(linksDosModulos().map((l) => [l.textContent, l.getAttribute('href')])).toEqual([
      ['Painel', '/painel'],
      ['Carga de dados', '/carga'],
      ['Saúde', '/saude'],
    ])
  })
})

describe('rotas', () => {
  it('a raiz redireciona para o Painel', () => {
    const roteador = abrir('/')
    expect(roteador.state.location.pathname).toBe('/painel')
    expect(screen.getByRole('heading', { level: 1, name: 'Painel' })).toBeInTheDocument()
    expect(moduloAtual()).toEqual(['Painel'])
  })

  it.each([
    ['/carga', 'Carga de dados', 'Carga de dados'],
    ['/saude', 'Saúde', 'Saúde'],
    ['/execucoes/3f2a-exemplo', 'Execução', 'Carga de dados'],
  ])('%s mostra "%s" e marca o módulo "%s"', (caminho, titulo, modulo) => {
    abrir(caminho)
    expect(screen.getByRole('heading', { level: 1, name: titulo })).toBeInTheDocument()
    expect(moduloAtual()).toEqual([modulo])
  })

  it('a página da execução mostra o identificador da URL', () => {
    abrir('/execucoes/3f2a-exemplo')
    expect(screen.getByText('3f2a-exemplo')).toBeInTheDocument()
  })

  it('caminho desconhecido: página não encontrada, nenhum módulo ativo', () => {
    abrir('/nao-existe')
    expect(screen.getByRole('heading', { level: 1, name: 'Página não encontrada' })).toBeInTheDocument()
    expect(moduloAtual()).toEqual([])
  })

  it('clicar num módulo navega e move o destaque', () => {
    const roteador = abrir('/painel')
    fireEvent.click(screen.getByRole('link', { name: 'Saúde' }))
    expect(roteador.state.location.pathname).toBe('/saude')
    expect(screen.getByRole('heading', { level: 1, name: 'Saúde' })).toBeInTheDocument()
    expect(moduloAtual()).toEqual(['Saúde'])
  })

  it('cada página define o título da aba', () => {
    abrir('/carga')
    expect(document.title).toBe('Carga de dados · SalesFlow')
  })
})

describe('menu do celular', () => {
  it('o botão abre e fecha a gaveta, com aria-expanded', () => {
    abrir('/painel')
    const botao = screen.getByRole('button', { name: 'Abrir menu' })
    expect(botao).toHaveAttribute('aria-expanded', 'false')
    expect(botao).toHaveAttribute('aria-controls', 'barra-lateral')
    fireEvent.click(botao)
    expect(screen.getByRole('button', { name: 'Fechar menu' })).toHaveAttribute('aria-expanded', 'true')
    expect(document.getElementById('barra-lateral')).toHaveAttribute('data-aberta', 'true')
  })

  it('Esc fecha a gaveta', () => {
    abrir('/painel')
    fireEvent.click(screen.getByRole('button', { name: 'Abrir menu' }))
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    })
    expect(screen.getByRole('button', { name: 'Abrir menu' })).toHaveAttribute('aria-expanded', 'false')
  })

  it('escolher um módulo fecha a gaveta', () => {
    abrir('/painel')
    fireEvent.click(screen.getByRole('button', { name: 'Abrir menu' }))
    fireEvent.click(screen.getByRole('link', { name: 'Carga de dados' }))
    expect(document.getElementById('barra-lateral')).toHaveAttribute('data-aberta', 'false')
  })

  it('aberta, o conteúdo atrás fica inert (o Tab não chega ao que o fundo cobre)', () => {
    abrir('/carga')
    const conteudo = document.getElementById('conteudo')!
    expect(conteudo).not.toHaveAttribute('inert')
    fireEvent.click(screen.getByRole('button', { name: 'Abrir menu' }))
    expect(conteudo).toHaveAttribute('inert')
    fireEvent.click(screen.getByRole('button', { name: 'Fechar menu' }))
    expect(conteudo).not.toHaveAttribute('inert')
  })

  it('Esc com o foco dentro da gaveta devolve o foco ao botão do menu', () => {
    abrir('/carga')
    fireEvent.click(screen.getByRole('button', { name: 'Abrir menu' }))
    const link = screen.getByRole('link', { name: 'Saúde' })
    link.focus()
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    })
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Abrir menu' }))
  })

  it('clicar no fundo fecha e devolve o foco ao botão do menu', () => {
    abrir('/carga')
    fireEvent.click(screen.getByRole('button', { name: 'Abrir menu' }))
    screen.getByRole('link', { name: 'Painel' }).focus()
    fireEvent.click(document.getElementById('barra-lateral')!.nextElementSibling!)
    expect(document.getElementById('barra-lateral')).toHaveAttribute('data-aberta', 'false')
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Abrir menu' }))
  })

  it('o botão "Fechar menu" fecha e mantém o foco nele', () => {
    abrir('/carga')
    fireEvent.click(screen.getByRole('button', { name: 'Abrir menu' }))
    fireEvent.click(screen.getByRole('button', { name: 'Fechar menu' }))
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Abrir menu' }))
  })

  it('escolher um módulo na gaveta leva o foco ao título da nova página', () => {
    abrir('/carga')
    fireEvent.click(screen.getByRole('button', { name: 'Abrir menu' }))
    const link = screen.getByRole('link', { name: 'Saúde' })
    link.focus()
    fireEvent.click(link)
    expect(document.activeElement).toBe(screen.getByRole('heading', { level: 1, name: 'Saúde' }))
  })

  it('com a gaveta fechada (desktop), escolher um módulo leva o foco ao título da nova página', () => {
    abrir('/carga')
    const link = screen.getByRole('link', { name: 'Saúde' })
    link.focus()
    fireEvent.click(link)
    const titulo = screen.getByRole('heading', { level: 1, name: 'Saúde' })
    expect(document.activeElement).toBe(titulo)
    // focável só por programa: não entra na ordem do Tab
    expect(titulo).toHaveAttribute('tabindex', '-1')
  })

  it('abrir a aplicação pela raiz (redireciona para o Painel) não rouba o foco', () => {
    abrir('/')
    expect(screen.getByRole('heading', { level: 1, name: 'Painel' })).toBeInTheDocument()
    expect(document.activeElement).toBe(document.body)
  })

  it('com a gaveta aberta, o atalho "Pular para o conteúdo" some (o conteúdo está inerte)', () => {
    abrir('/painel')
    fireEvent.click(screen.getByRole('button', { name: 'Abrir menu' }))
    expect(screen.queryByRole('link', { name: 'Pular para o conteúdo' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Fechar menu' }))
    expect(screen.getByRole('link', { name: 'Pular para o conteúdo' })).toBeInTheDocument()
  })

  it('existe o atalho "Pular para o conteúdo"', () => {
    abrir('/painel')
    expect(screen.getByRole('link', { name: 'Pular para o conteúdo' })).toHaveAttribute('href', '#conteudo')
  })
})

describe('moduloAtivo', () => {
  it.each([
    ['/painel', 'painel'],
    ['/carga', 'carga'],
    ['/execucoes/x', 'carga'],
    ['/saude', 'saude'],
    ['/saudeX', undefined],
    ['/', undefined],
  ])('%s → %s', (caminho, esperado) => {
    expect(moduloAtivo(caminho)?.id).toBe(esperado)
  })
})
