/**
 * Auditoria automatizada com axe-core em cada tela e estado relevante. No jsdom não há
 * renderização real, então a regra de contraste fica desligada aqui; o contraste é medido
 * no navegador (auditoria da FE.4 no Edge com o mesmo axe-core).
 */
import { fireEvent, render, screen } from '@testing-library/react'
import axe from 'axe-core'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { rotas } from './rotas'
import { adiar, criarApiFalsa, erroApi, resposta } from './testes/apiFalsa'
import { arquivo, execucaoDeExemplo, ID_EXECUCAO, ID_UPLOAD, uploadDeExemplo, uploadPreValidado } from './testes/cargaDeExemplo'
import { painelDeExemplo } from './testes/painelDeExemplo'
import { PING, pingOk, SAUDE, saude503, saudeOk } from './testes/saudeDeExemplo'

let api: ReturnType<typeof criarApiFalsa>

beforeEach(() => {
  api = criarApiFalsa()
  vi.stubGlobal('fetch', api.fetch)
})
afterEach(() => vi.unstubAllGlobals())

function abrir(caminho: string) {
  render(<RouterProvider router={createMemoryRouter(rotas, { initialEntries: [caminho] })} />)
}

async function violacoes() {
  const r = await axe.run(document.body, {
    runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'] },
    rules: { 'color-contrast': { enabled: false } },
  })
  return r.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)
}

const PAINEL = 'GET /api/consultas/painel'
const GET_UPLOAD = `GET /api/uploads/${ID_UPLOAD}`
const GET_EXEC_UPLOAD = `GET /api/uploads/${ID_UPLOAD}/execucao`
const GET_EXEC = `GET /api/execucoes/${ID_EXECUCAO}`

describe('axe: Painel', () => {
  it('com dados', async () => {
    api.responder(PAINEL, resposta(painelDeExemplo()))
    abrir('/painel')
    await screen.findByText('Faturamento por cidade', { selector: 'h2' })
    expect(await violacoes()).toEqual([])
  })

  it('sem banco operacional', async () => {
    api.responder(PAINEL, erroApi('operacional_ausente', 503))
    abrir('/painel')
    await screen.findByText('Ainda não há dados')
    expect(await violacoes()).toEqual([])
  })

  it('carregando', async () => {
    api.responder(PAINEL, 'pendente')
    abrir('/painel')
    expect(await violacoes()).toEqual([])
  })

  it('muitos itens, lista expandida, e um gráfico vazio', async () => {
    api.responder(
      PAINEL,
      resposta(
        painelDeExemplo({
          'faturamento-por-cidade': Array.from({ length: 10 }, (_, i) => ({ cidade: `Cidade ${i + 1}`, faturamento_total: 100 - i })),
          'produtos-mais-vendidos': [],
        }),
      ),
    )
    abrir('/painel')
    fireEvent.click(await screen.findByRole('button', { name: 'Mostrar as 10 cidades' }))
    expect(await violacoes()).toEqual([])
  })
})

describe('axe: Carga', () => {
  it('formulário vazio', async () => {
    abrir('/carga')
    expect(await violacoes()).toEqual([])
  })

  it('arquivo com problema', async () => {
    abrir('/carga')
    fireEvent.change(screen.getByLabelText(/^Vendas/), { target: { files: [arquivo('vendas.txt')] } })
    expect(await violacoes()).toEqual([])
  })

  it('pré-validação aprovada, com rejeições e avisos', async () => {
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()), resposta(uploadPreValidado()))
    api.responder(GET_EXEC_UPLOAD, erroApi('execucao_nao_encontrada', 404))
    api.responder(
      `POST /api/uploads/${ID_UPLOAD}/pre-validacao`,
      resposta({
        upload: uploadPreValidado(),
        rejeicoes_por_motivo: { cliente_inexistente: 2 },
        avisos: [{ codigo: 'x', mensagem: 'Linha repetida.', arquivo: 'vendas', linha: 4 }],
      }),
    )
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    await screen.findByRole('button', { name: 'Executar ETL' })
    expect(await violacoes()).toEqual([])
  })

  it('pré-validação reprovada, com erros de conteúdo', async () => {
    api.responder(
      GET_UPLOAD,
      resposta(uploadDeExemplo()),
      resposta(uploadDeExemplo({ estado: 'descartada', motivo_descarte: 'pre_validacao_falhou', mensagem: 'm' })),
    )
    api.responder(
      `POST /api/uploads/${ID_UPLOAD}/pre-validacao`,
      erroApi('pre_validacao_falhou', 422, { erros: [{ codigo: 'c', mensagem: 'Data inválida.', arquivo: 'vendas', linha: 2 }], avisos: [] }),
    )
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    await screen.findByText('Erros de conteúdo (1)')
    expect(await violacoes()).toEqual([])
  })

  it('pré-validação em andamento', async () => {
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()))
    api.responder(`POST /api/uploads/${ID_UPLOAD}/pre-validacao`, adiar())
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    await screen.findByText('Pré-validação em andamento')
    expect(await violacoes()).toEqual([])
  })
})

describe('axe: diálogos', () => {
  it('confirmação da execução do ETL', async () => {
    api.responder(GET_UPLOAD, resposta(uploadPreValidado()))
    api.responder(GET_EXEC_UPLOAD, erroApi('execucao_nao_encontrada', 404))
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Executar ETL' }))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(await violacoes()).toEqual([])
  })

  it('pedido para sair durante uma operação', async () => {
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()))
    api.responder(`POST /api/uploads/${ID_UPLOAD}/pre-validacao`, 'pendente')
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    fireEvent.click(screen.getByRole('link', { name: 'Painel' }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(await violacoes()).toEqual([])
  })
})

describe('axe: Execução', () => {
  it.each([
    ['processando', execucaoDeExemplo({ etapa: 'carga', lidas: 10 })],
    ['interrompida', execucaoDeExemplo({ etapa: 'backup', interrompida: true })],
    ['falhou', execucaoDeExemplo({ estado: 'falhou', etapa: 'promocao', codigo_erro: 'falha_tecnica_intervencao_manual', mensagem: 'm' })],
    ['concluída', execucaoDeExemplo({ estado: 'concluida', etapa: 'promocao', finalizado_em: '2026-12-28T12:05:00Z' })],
  ])('%s', async (_nome, execucao) => {
    api.responder(GET_EXEC, resposta(execucao))
    abrir(`/execucoes/${ID_EXECUCAO}`)
    await screen.findByRole('list', { name: 'Etapas da execução' })
    expect(await violacoes()).toEqual([])
  })

  it('não encontrada', async () => {
    api.responder(GET_EXEC, erroApi('execucao_nao_encontrada', 404))
    abrir(`/execucoes/${ID_EXECUCAO}`)
    await screen.findByText('Execução não encontrada')
    expect(await violacoes()).toEqual([])
  })
})

describe('axe: Saúde', () => {
  it('pronta', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, saudeOk())
    abrir('/saude')
    await screen.findByText('Pronta para atender consultas')
    expect(await violacoes()).toEqual([])
  })

  it('503 com verificações não realizadas', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, saude503(2, 'promocao_em_andamento'))
    abrir('/saude')
    await screen.findByText('Banco em troca agora')
    expect(await violacoes()).toEqual([])
  })

  it('sem conexão', async () => {
    api.responder(PING, new TypeError('x'))
    api.responder(SAUDE, new TypeError('x'))
    abrir('/saude')
    await screen.findByText(/nenhuma é dada como aprovada/)
    expect(await violacoes()).toEqual([])
  })
})

describe('axe: estrutura', () => {
  it('menu do celular aberto', async () => {
    abrir('/carga')
    fireEvent.click(screen.getByRole('button', { name: 'Abrir menu' }))
    expect(await violacoes()).toEqual([])
  })

  it('página não encontrada', async () => {
    abrir('/nao-existe')
    expect(await violacoes()).toEqual([])
  })
})

describe('estrutura das páginas', () => {
  it.each([
    ['/painel', 'Painel'],
    ['/carga', 'Carga de dados'],
    [`/execucoes/${ID_EXECUCAO}`, 'Execução'],
    ['/saude', 'Saúde'],
  ])('%s: um h1, regiões main/nav e títulos sem saltar nível', (caminho, titulo) => {
    api.responder(PAINEL, 'pendente')
    api.responder(GET_EXEC, 'pendente')
    api.responder(PING, 'pendente')
    api.responder(SAUDE, 'pendente')
    abrir(caminho)
    expect(screen.getAllByRole('heading', { level: 1 }).map((h) => h.textContent)).toEqual([titulo])
    expect(screen.getByRole('main')).toBeInTheDocument()
    expect(screen.getByRole('navigation', { name: 'Módulos' })).toBeInTheDocument()
    const niveis = [...document.querySelectorAll('h1,h2,h3,h4')].map((h) => Number(h.tagName[1]))
    niveis.forEach((n, i) => i > 0 && expect(n - niveis[i - 1]!).toBeLessThanOrEqual(1))
  })

  // o axe só marca referência quebrada como "precisa de revisão": conferido aqui
  it.each(['/painel', '/carga', `/execucoes/${ID_EXECUCAO}`, '/saude'])(
    '%s: aria-labelledby/describedby/controls apontam para ids existentes; seções com título são regiões nomeadas',
    async (caminho) => {
      api.responder(PAINEL, resposta(painelDeExemplo()))
      api.responder(GET_EXEC, resposta(execucaoDeExemplo()))
      api.responder(PING, pingOk())
      api.responder(SAUDE, saudeOk())
      abrir(caminho)
      await screen.findAllByRole('heading', { level: 2 })
      const quebradas = [...document.querySelectorAll('[aria-labelledby],[aria-describedby],[aria-controls]')].flatMap((el) =>
        ['aria-labelledby', 'aria-describedby', 'aria-controls'].flatMap((attr) =>
          (el.getAttribute(attr) ?? '').split(/\s+/).filter((id) => id && !document.getElementById(id)).map((id) => `${attr}=${id}`),
        ),
      )
      expect(quebradas).toEqual([])
      const secoesComTitulo = [...document.querySelectorAll('section')].filter((s) => s.querySelector('h2'))
      expect(screen.getAllByRole('region')).toHaveLength(secoesComTitulo.length)
    },
  )
})
