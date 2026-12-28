import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { rotas } from '../rotas'
import { formatarHora } from '../util/formatacao'
import { adiar, criarApiFalsa, resposta } from '../testes/apiFalsa'
import { PING, pingOk, SAUDE, saude503, saudeOk } from '../testes/saudeDeExemplo'

let api: ReturnType<typeof criarApiFalsa>
const HORA = `Consultado às ${formatarHora(Date.parse('2026-12-28T15:00:00Z'))}`

beforeEach(() => {
  vi.useFakeTimers({ now: new Date('2026-12-28T15:00:00Z') })
  api = criarApiFalsa()
  vi.stubGlobal('fetch', api.fetch)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const assentar = () => act(() => vi.advanceTimersByTimeAsync(0))
const avancar = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))

async function abrir(caminho = '/saude') {
  const roteador = createMemoryRouter(rotas, { initialEntries: [caminho] })
  render(<RouterProvider router={roteador} />)
  await assentar()
  return roteador
}

function verificacoes() {
  const lista = screen.getByRole('list', { name: 'Verificações de prontidão' })
  return within(lista)
    .getAllByRole('listitem')
    .map((li) => li.textContent)
}

const item = (termo: string) => screen.getByText(termo, { selector: 'dt' }).nextElementSibling?.textContent

describe('Saúde: saudável', () => {
  it('as seis verificações aprovadas, na ordem, com nome técnico e texto (não só cor)', async () => {
    api.responder(PING, pingOk('1.4.0'))
    api.responder(SAUDE, saudeOk())
    await abrir()
    expect(verificacoes()).toEqual([
      '1Aplicaçãoaplicacao✓Aprovada',
      '2Metadadosmetadados✓Aprovada',
      '3Situação operacionalsituacao_operacional✓Aprovada',
      '4Conexão operacionalconexao_operacional✓Aprovada',
      '5Tabela de vendastabela_vendas✓Aprovada',
      '6Colunas de vendascolunas_vendas✓Aprovada',
    ])
    expect(screen.getByText('Pronta para atender consultas')).toBeInTheDocument()
    expect(item('Processo da API')).toBe('✓Respondendo')
    expect(item('Versão')).toBe('1.4.0')
    expect(item('Prontidão para consultas')).toBe('✓Pronta')
    expect(screen.queryByText(/reiniciar a aplicação:/)).not.toBeInTheDocument()
  })

  it('consulta ping e saúde sem cache, uma vez ao entrar', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, saudeOk())
    await abrir()
    expect(api.chamadas.map((c) => [c.url, c.cache])).toEqual([
      ['/api/ping', 'no-store'],
      ['/api/saude', 'no-store'],
    ])
  })

  it('carregando: anúncio único, sem verificações inventadas', async () => {
    api.responder(PING, 'pendente')
    api.responder(SAUDE, 'pendente')
    await abrir()
    expect(screen.getByRole('status')).toHaveTextContent('Consultando a saúde…')
    expect(screen.queryByRole('list', { name: 'Verificações de prontidão' })).not.toBeInTheDocument()
  })
})

describe('Saúde: 503', () => {
  it('não verificadas nunca aparecem como aprovadas; orienta a não reiniciar', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, saude503(2, 'promocao_em_andamento', '5'))
    await abrir()
    expect(verificacoes()).toEqual([
      '1Aplicaçãoaplicacao✓Aprovada',
      '2Metadadosmetadados✓Aprovada',
      '3Situação operacionalsituacao_operacional×Falhoucódigo promocao_em_andamento',
      '4Conexão operacionalconexao_operacional•Não verificada',
      '5Tabela de vendastabela_vendas•Não verificada',
      '6Colunas de vendascolunas_vendas•Não verificada',
    ])
    const aviso = screen.getByText('Banco em troca agora').closest('[role]')!
    expect(aviso).toHaveAttribute('role', 'status')
    expect(aviso).toHaveTextContent('Atenção: Banco em troca agora')
    expect(aviso).toHaveTextContent('mensagem segura de promocao_em_andamento')
    expect(aviso).toHaveTextContent('não é motivo para reiniciar a aplicação')
    expect(item('Processo da API')).toBe('✓Respondendo')
    expect(item('Prontidão para consultas')).toBe('!Indisponível')
    expect(screen.queryByText('Pronta para atender consultas')).not.toBeInTheDocument()
  })

  it('falha grave (esquema inválido) é alerta de erro', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, saude503(4, 'esquema_invalido'))
    await abrir()
    expect(screen.getByRole('alert')).toHaveTextContent('Erro: Estrutura do banco inesperada')
    expect(item('Prontidão para consultas')).toBe('×Indisponível')
  })
})

describe('Saúde: conexão', () => {
  it('sem conexão: ping e prontidão sem resposta, verificações não dadas como aprovadas', async () => {
    api.responder(PING, new TypeError('Failed to fetch'))
    api.responder(SAUDE, new TypeError('Failed to fetch'))
    await abrir()
    expect(screen.getByRole('alert')).toHaveTextContent('Prontidão não consultada: sem conexão com o servidor')
    expect(item('Processo da API')).toBe('×Sem respostaSem conexão com o servidor')
    expect(item('Versão')).toBe('Não informada')
    expect(item('Prontidão para consultas')).toBe('×Não consultada')
    expect(screen.getByText(/nenhuma é dada como aprovada/)).toBeInTheDocument()
    expect(screen.queryByText('Aprovada')).not.toBeInTheDocument()
  })

  it('prazo esgotado: diz que a API demorou', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, 'pendente')
    await abrir()
    await avancar(30_000)
    expect(screen.getByRole('alert')).toHaveTextContent('o servidor demorou demais para responder')
  })

  it('processo vivo, mas resposta da saúde inesperada: erro, sem aprovar nada', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, resposta({ status: 'ok', verificacoes: [] }))
    await abrir()
    expect(item('Processo da API')).toBe('✓Respondendo')
    expect(screen.getByRole('alert')).toHaveTextContent('Prontidão não consultada')
    expect(screen.queryByText('Aprovada')).not.toBeInTheDocument()
  })
})

describe('Saúde: atualização', () => {
  it('automática a cada 10 s, sem sobrepor; mudança de estado aparece', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, saudeOk(), saude503(2, 'banco_ocupado'))
    await abrir()
    await avancar(9_999)
    expect(api.quantas(SAUDE)).toBe(1)
    await avancar(1)
    expect(api.quantas(SAUDE)).toBe(2)
    expect(api.quantas(PING)).toBe(2)
    expect(screen.getByText('Banco ocupado no momento')).toBeInTheDocument()
    await avancar(10_000)
    expect(api.quantas(SAUDE)).toBe(3)
  })

  it('Retry-After maior que 10 s: espera o pedido', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, saude503(0, 'servico_indisponivel', '30'))
    await abrir()
    await avancar(29_999)
    expect(api.quantas(SAUDE)).toBe(1)
    await avancar(1)
    expect(api.quantas(SAUDE)).toBe(2)
  })

  it('sem conexão também continua consultando a cada 10 s', async () => {
    api.responder(PING, new TypeError('x'))
    api.responder(SAUDE, new TypeError('x'), saudeOk())
    await abrir()
    await avancar(10_000)
    expect(api.quantas(SAUDE)).toBe(2)
  })

  it('manual: "Atualizar" consulta na hora e fica desabilitado enquanto consulta', async () => {
    const segunda = adiar()
    api.responder(PING, pingOk())
    api.responder(SAUDE, saudeOk(), segunda)
    await abrir()
    expect(screen.getByText(HORA)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Atualizar' }))
    await assentar()
    expect(api.quantas(SAUDE)).toBe(2)
    expect(screen.getByRole('button', { name: 'Atualizar' })).toBeDisabled()
    // o último resultado continua na tela enquanto atualiza
    expect(screen.getByText('Atualizando…')).toBeInTheDocument()
    expect(verificacoes()).toHaveLength(6)
    await act(async () => segunda.entregar(saudeOk()))
    expect(screen.getByRole('button', { name: 'Atualizar' })).toBeEnabled()
  })

  it('a hora da consulta não é região viva (não anuncia a cada 10 s)', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, saudeOk())
    await abrir()
    const hora = screen.getByText(HORA)
    expect(hora.closest('[role="status"],[aria-live]')).toBeNull()
  })

  it('sair da página para a atualização', async () => {
    api.responder(PING, pingOk())
    api.responder(SAUDE, saudeOk())
    api.responder('GET /api/consultas/painel', 'pendente')
    const roteador = await abrir()
    await act(() => roteador.navigate('/carga'))
    await avancar(60_000)
    expect(api.quantas(SAUDE)).toBe(1)
  })
})
