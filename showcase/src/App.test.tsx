import { fireEvent, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { en } from './conteudo/en.ts'
import { pt } from './conteudo/pt.ts'
import { SECOES } from './conteudo/tipos.ts'
import { CHAVE_ARMAZENAMENTO } from './idioma/preferencia.ts'
import { renderizarPagina } from './testes/renderizar.tsx'

/** Clique como o do usuário: o botão recebe o foco e depois o clique. */
function clicar(elemento: HTMLElement) {
  elemento.focus()
  fireEvent.click(elemento)
}

describe('estrutura da página', () => {
  it('tem um único h1, as regiões principais e uma seção nomeada para cada item da navegação', () => {
    renderizarPagina()

    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1)
    expect(screen.getByRole('banner')).toBeInTheDocument()
    expect(screen.getByRole('main')).toHaveAttribute('id', 'conteudo')
    expect(screen.getByRole('contentinfo')).toBeInTheDocument()

    const navegacao = screen.getByRole('navigation', { name: pt.navegacao.rotulo })
    const links = within(navegacao).getAllByRole('link')
    expect(links.map((link) => link.getAttribute('href'))).toEqual(SECOES.map((id) => `#${id}`))
    for (const id of SECOES) {
      const secao = document.getElementById(id)
      expect(secao?.tagName).toBe('SECTION')
    }
  })

  it('cada seção é uma região nomeada pelo próprio h2', () => {
    renderizarPagina()
    const titulos = screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent)
    const regioes = screen.getAllByRole('region').map((r) => r.getAttribute('aria-labelledby'))

    expect(titulos).toEqual([
      pt.problema.titulo,
      pt.fluxo.titulo,
      pt.garantias.titulo,
      pt.resultados.titulo,
      pt.qualidade.titulo,
      pt.tecnologias.titulo,
      pt.autora.titulo,
    ])
    expect(regioes).toEqual(['topo-titulo', ...SECOES.map((id) => `${id}-titulo`)])
  })

  it('o link "pular para o conteúdo" é o primeiro elemento focável e aponta para o <main>', () => {
    renderizarPagina()
    const focaveis = document.querySelectorAll('a[href], button, [tabindex]:not([tabindex="-1"])')
    const pular = screen.getByRole('link', { name: pt.navegacao.pularParaConteudo })
    expect(focaveis[0]).toBe(pular)
    expect(pular).toHaveAttribute('href', '#conteudo')
    expect(screen.getByRole('main')).toHaveAttribute('tabindex', '-1')
  })

  it('o fluxo percorre, em ordem, as fases e as seis etapas reais da execução', () => {
    renderizarPagina()
    const secao = screen.getByRole('region', { name: pt.fluxo.titulo })
    const passos = within(secao).getAllByRole('heading', { level: 3 })
    // o título é o primeiro nó do h3 (nas etapas, vem seguido do código)
    expect(passos.map((h) => h.firstChild?.textContent)).toEqual([
      'Upload',
      'Pré-validação',
      'Execução',
      'Limpeza',
      'Integração',
      'Carga',
      'Validação do staging',
      'Backup',
      'Promoção',
      'Painel',
    ])
    const codigos = passos.map((h) => h.querySelector('code')?.textContent).filter(Boolean)
    expect(codigos).toEqual(['limpeza', 'integracao', 'carga', 'validacao_staging', 'backup', 'promocao'])
  })

  it('as áreas visuais (abertura e narrativa) são decorativas: ocultas do leitor de tela e sem nada focável', () => {
    renderizarPagina()
    const areas = screen.getAllByTestId('area-fluxo')
    expect(areas).toHaveLength(2)
    for (const area of areas) {
      expect(area).toHaveAttribute('aria-hidden', 'true')
      expect(area.querySelectorAll('a, button, input, [tabindex]')).toHaveLength(0)
    }
    // sem WebGL (jsdom), as duas mostram o diagrama
    expect(screen.getAllByTestId('fluxo-estatico')).toHaveLength(2)
  })
})

describe('resultados com os dados de exemplo', () => {
  it('em português, identifica os números como dados de exemplo e formata em reais', () => {
    renderizarPagina()
    const secao = screen.getByRole('region', { name: pt.resultados.titulo })
    expect(within(secao).getByText(pt.resultados.aviso)).toBeInTheDocument()
    expect(within(secao).getByText(/não são resultados de produção/i)).toBeInTheDocument()
    expect(within(secao).getByText('R$ 18.884,70')).toBeInTheDocument()
    expect(within(secao).getByText('7 unidades')).toBeInTheDocument()
  })

  it('em inglês, mantém o aviso e formata a mesma moeda no padrão americano', () => {
    renderizarPagina({ navegador: 'en-US' })
    const secao = screen.getByRole('region', { name: en.resultados.titulo })
    expect(within(secao).getByText(/not production results/i)).toBeInTheDocument()
    expect(within(secao).getByText('R$18,884.70')).toBeInTheDocument()
    expect(within(secao).getByText('7 units')).toBeInTheDocument()
  })

  it('o rodapé avisa que os dados de vendas são fictícios', () => {
    renderizarPagina()
    expect(within(screen.getByRole('contentinfo')).getByText(pt.rodape.aviso)).toBeInTheDocument()
  })
})

describe('troca de idioma', () => {
  it('troca o conteúdo, o lang do <html>, o título e a descrição, e guarda a escolha', () => {
    renderizarPagina()
    expect(document.documentElement.lang).toBe('pt-BR')
    expect(document.title).toBe(pt.meta.titulo)

    const ingles = screen.getByRole('button', { name: 'English' })
    expect(ingles).toHaveAttribute('aria-pressed', 'false')
    expect(ingles).toHaveAttribute('lang', 'en')
    clicar(ingles)

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(en.abertura.titulo)
    expect(document.documentElement.lang).toBe('en')
    expect(document.title).toBe(en.meta.titulo)
    expect(ingles).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Português' })).toHaveAttribute('aria-pressed', 'false')
    expect(window.localStorage.getItem(CHAVE_ARMAZENAMENTO)).toBe('en')
  })

  it('mantém o foco no botão e anuncia o novo idioma numa região de status', () => {
    renderizarPagina()
    const status = screen.getByRole('status')
    expect(status).toBeEmptyDOMElement()

    const ingles = screen.getByRole('button', { name: 'English' })
    clicar(ingles)
    expect(ingles).toHaveFocus()
    expect(status).toHaveTextContent(en.idioma.anuncioTroca)

    clicar(screen.getByRole('button', { name: 'Português' }))
    expect(status).toHaveTextContent(pt.idioma.anuncioTroca)
  })

  it('clicar no idioma atual não anuncia nada', () => {
    renderizarPagina()
    clicar(screen.getByRole('button', { name: 'Português' }))
    expect(screen.getByRole('status')).toBeEmptyDOMElement()
  })

  it('atualiza ?lang= quando a página foi aberta com ele, sem criar histórico', () => {
    renderizarPagina({ busca: '?lang=pt' })
    const tamanho = window.history.length
    clicar(screen.getByRole('button', { name: 'English' }))
    expect(window.location.search).toBe('?lang=en')
    expect(window.history.length).toBe(tamanho)
  })

  it('não acrescenta ?lang= quando a URL não o tinha', () => {
    renderizarPagina()
    clicar(screen.getByRole('button', { name: 'English' }))
    expect(window.location.search).toBe('')
  })
})
