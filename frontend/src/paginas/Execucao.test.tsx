import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Execucao } from '../api/tipos'
import { rotas } from '../rotas'
import { criarApiFalsa, erroApi, resposta } from '../testes/apiFalsa'
import { execucaoDeExemplo, ID_EXECUCAO, ID_UPLOAD } from '../testes/cargaDeExemplo'
import { painelDeExemplo } from '../testes/painelDeExemplo'

const GET = `GET /api/execucoes/${ID_EXECUCAO}`
const PAINEL = 'GET /api/consultas/painel'

let api: ReturnType<typeof criarApiFalsa>

beforeEach(() => {
  vi.useFakeTimers({ now: new Date('2026-12-28T12:03:00Z') })
  api = criarApiFalsa()
  api.responder(PAINEL, resposta(painelDeExemplo()))
  vi.stubGlobal('fetch', api.fetch)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

/** Deixa as promessas pendentes (fetch, json) chegarem ao React. */
const assentar = () => act(() => vi.advanceTimersByTimeAsync(0))
const avancar = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))

async function abrir(caminho = `/execucoes/${ID_EXECUCAO}`) {
  const roteador = createMemoryRouter(rotas, { initialEntries: [caminho] })
  render(<RouterProvider router={roteador} />)
  await assentar()
  return roteador
}

const ex = (s: Partial<Execucao> = {}) => resposta(execucaoDeExemplo(s))

function etapas() {
  const lista = screen.getByRole('list', { name: 'Etapas da execução' })
  return within(lista)
    .getAllByRole('listitem')
    .map((li) => [li.textContent, li.getAttribute('aria-current')])
}

describe('Execução: abrir pela URL (recarregar a página)', () => {
  it('consulta a execução da URL e mostra o carregamento', async () => {
    api.responder(GET, 'pendente')
    await abrir()
    expect(api.chamadas.map((c) => `${c.metodo} ${c.url}`)).toEqual([GET])
    expect(screen.getByRole('heading', { level: 1, name: 'Execução' })).toBeInTheDocument()
    expect(screen.getByText(ID_EXECUCAO)).toBeInTheDocument()
    expect(screen.getByText('Carregando execução…')).toBeInTheDocument()
  })

  it('não encontrada (404): aviso, link para a Carga e nenhuma nova consulta', async () => {
    api.responder(GET, erroApi('execucao_nao_encontrada', 404))
    await abrir()
    const alerta = screen.getByRole('alert')
    expect(alerta).toHaveTextContent('Execução não encontrada')
    expect(within(alerta).getByRole('link', { name: 'Ir para Carga de dados' })).toHaveAttribute('href', '/carga')
    expect(screen.queryByRole('list', { name: 'Etapas da execução' })).not.toBeInTheDocument()
    await avancar(60_000)
    expect(api.quantas(GET)).toBe(1)
  })
})

describe('Execução: as 6 etapas', () => {
  it('processando na carga: concluídas, em andamento e pendentes, com texto (não só cor)', async () => {
    api.responder(GET, ex({ etapa: 'carga' }))
    await abrir()
    expect(etapas()).toEqual([
      ['✓LimpezaConcluída', null],
      ['✓IntegraçãoConcluída', null],
      ['◌CargaEm andamento', 'step'],
      ['4Validação de stagingPendente', null],
      ['5BackupPendente', null],
      ['6PromoçãoPendente', null],
    ])
    expect(screen.getByText('Processando')).toBeInTheDocument()
    expect(screen.getByText('Execução em andamento')).toBeInTheDocument()
  })

  it('interrompida: identifica a etapa onde parou e explica a recuperação', async () => {
    api.responder(GET, ex({ etapa: 'backup', interrompida: true }))
    await abrir()
    expect(etapas()[4]).toEqual(['!BackupInterrompida aqui', 'step'])
    expect(screen.getByText('Interrompida')).toBeInTheDocument()
    expect(screen.getByText('Execução interrompida')).toBeInTheDocument()
    expect(screen.getByText(/aguarda a recuperação/)).toBeInTheDocument()
  })

  it('falhou: marca onde parou e as etapas seguintes como não executadas', async () => {
    api.responder(GET, ex({ estado: 'falhou', etapa: 'validacao_staging', codigo_erro: 'falha_dados', mensagem: 'm' }))
    await abrir()
    expect(etapas().map(([t]) => t)).toEqual([
      '✓LimpezaConcluída',
      '✓IntegraçãoConcluída',
      '✓CargaConcluída',
      '×Validação de stagingParou aqui',
      '–BackupNão executada',
      '–PromoçãoNão executada',
    ])
  })

  it('concluída: todas concluídas, contagens e registro', async () => {
    api.responder(
      GET,
      ex({
        estado: 'concluida',
        etapa: 'promocao',
        finalizado_em: '2026-12-28T12:04:00Z',
        lidas: 1200,
        aprovadas: 1190,
        rejeitadas: 10,
        integradas: 1190,
        carregadas: 1190,
      }),
    )
    await abrir()
    expect(etapas().every(([t]) => (t ?? '').endsWith('Concluída'))).toBe(true)
    const contagens = screen.getByLabelText('Contagens da execução')
    expect(contagens.textContent?.replace(/\s/g, ' ')).toBe(
      'Lidas1.200Aprovadas1.190Rejeitadas10Integradas1.190Carregadas1.190',
    )
    expect(screen.getByText('Finalizada em')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: ID_UPLOAD })).toHaveAttribute('href', `/carga?upload=${ID_UPLOAD}`)
  })

  it('sem contagens ainda: avisa que aparecem depois', async () => {
    api.responder(GET, ex())
    await abrir()
    expect(screen.getByText('As contagens aparecem quando a execução as registra.')).toBeInTheDocument()
  })
})

describe('Execução: falhas', () => {
  it.each([
    ['falha_dados', 'Dados recusados'],
    ['falha_tecnica', 'Falha técnica'],
    ['falha_tecnica_banco_restaurado', 'Falha técnica, banco restaurado'],
    ['falha_tecnica_intervencao_manual', 'Falha técnica, verificação manual necessária'],
  ] as const)('%s: erro com título próprio e a mensagem segura, nunca como sucesso', async (codigo_erro, titulo) => {
    api.responder(GET, ex({ estado: 'falhou', etapa: 'carga', codigo_erro, mensagem: `mensagem de ${codigo_erro}` }))
    await abrir()
    const alerta = screen.getByRole('alert')
    expect(alerta).toHaveTextContent(`Erro: ${titulo}`)
    expect(alerta).toHaveTextContent(`mensagem de ${codigo_erro}`)
    expect(screen.getByText('Falhou')).toBeInTheDocument()
    expect(screen.queryByText(/concluída|Ver o painel/i, { selector: 'p, a' })).not.toBeInTheDocument()
  })
})

describe('Execução: acompanhamento', () => {
  it('processando: consulta a cada 2 s, sem sobrepor, e para quando conclui', async () => {
    api.responder(GET, ex({ etapa: 'limpeza' }), ex({ etapa: 'carga' }), ex({ estado: 'concluida', etapa: 'promocao' }))
    await abrir()
    expect(api.quantas(GET)).toBe(1)

    await avancar(1_999)
    expect(api.quantas(GET)).toBe(1)
    await avancar(1)
    expect(api.quantas(GET)).toBe(2)
    expect(etapas()[2]).toEqual(['◌CargaEm andamento', 'step'])

    await avancar(2_000)
    expect(api.quantas(GET)).toBe(3)
    expect(screen.getByText('Execução concluída')).toBeInTheDocument()

    await avancar(60_000)
    expect(api.quantas(GET)).toBe(3)
  })

  it('enquanto atualiza, o último estado continua na tela', async () => {
    api.responder(GET, ex({ etapa: 'carga' }), 'pendente')
    await abrir()
    await avancar(2_000)
    expect(api.quantas(GET)).toBe(2)
    expect(etapas()[2]).toEqual(['◌CargaEm andamento', 'step'])
    expect(screen.queryByText('Carregando execução…')).not.toBeInTheDocument()
  })

  it('interrompida: consulta a cada 10 s', async () => {
    api.responder(GET, ex({ interrompida: true }))
    await abrir()
    await avancar(9_999)
    expect(api.quantas(GET)).toBe(1)
    await avancar(1)
    expect(api.quantas(GET)).toBe(2)
  })

  it.each(['falhou', 'concluida'] as const)('%s ao abrir: nenhuma nova consulta', async (estado) => {
    api.responder(GET, ex({ estado }))
    await abrir()
    await avancar(60_000)
    expect(api.quantas(GET)).toBe(1)
  })

  it('sem conexão: mantém o último estado, avisa e tenta de novo em 5 s', async () => {
    api.responder(GET, ex({ etapa: 'carga' }), new TypeError('Failed to fetch'), ex({ etapa: 'backup' }))
    await abrir()
    await avancar(2_000)
    const aviso = screen.getByText('Não foi possível atualizar a execução').closest('[role]')!
    expect(aviso).toHaveTextContent('Atenção: Não foi possível atualizar a execução')
    expect(aviso).toHaveTextContent('Não foi possível falar com a API. Nada foi confirmado.')
    expect(aviso).toHaveTextContent('Exibindo o estado consultado às')
    expect(aviso).toHaveTextContent('Nova tentativa automática em 5 s.')
    expect(etapas()[2]).toEqual(['◌CargaEm andamento', 'step'])

    await avancar(5_000)
    expect(api.quantas(GET)).toBe(3)
    expect(screen.queryByText('Não foi possível atualizar a execução')).not.toBeInTheDocument()
    expect(etapas()[4]).toEqual(['◌BackupEm andamento', 'step'])
  })

  it('sem conexão: a contagem diminui e o aviso fica durante a nova tentativa', async () => {
    api.responder(GET, ex({ etapa: 'carga' }), new TypeError('Failed to fetch'), 'pendente')
    await abrir()
    await avancar(2_000)
    const aviso = screen.getByText('Não foi possível atualizar a execução').closest('[role]')
    await avancar(2_000)
    expect(screen.getByText('Nova tentativa automática em 3 s.')).toBeInTheDocument()
    await avancar(3_000)
    expect(api.quantas(GET)).toBe(3)
    expect(screen.getByText('Não foi possível atualizar a execução').closest('[role]')).toBe(aviso)
    expect(aviso).toHaveTextContent('Consultando novamente…')
    expect(etapas()[2]).toEqual(['◌CargaEm andamento', 'step'])
  })

  it('processando → falhou: a falha entra como alerta novo (anunciado)', async () => {
    api.responder(GET, ex({ etapa: 'carga' }), ex({ estado: 'falhou', etapa: 'carga', codigo_erro: 'falha_tecnica', mensagem: 'm' }))
    await abrir()
    const andamento = screen.getByText('Execução em andamento').closest('[role]')
    expect(andamento).toHaveAttribute('role', 'status')
    await avancar(2_000)
    const alerta = screen.getByRole('alert')
    expect(alerta).toHaveTextContent('Erro: Falha técnica')
    expect(alerta).not.toBe(andamento)
    expect(andamento).not.toBeInTheDocument()
  })

  it('serviço ocupado com Retry-After: espera o tempo pedido', async () => {
    api.responder(GET, erroApi('banco_ocupado', 503, {}, { 'retry-after': '3' }), ex())
    await abrir()
    expect(screen.getByText('Nova tentativa automática em 3 s.')).toBeInTheDocument()
    await avancar(2_999)
    expect(api.quantas(GET)).toBe(1)
    await avancar(1)
    expect(api.quantas(GET)).toBe(2)
    expect(screen.getByText('Execução em andamento')).toBeInTheDocument()
  })

  it('sair da página para o acompanhamento', async () => {
    api.responder(GET, ex())
    const roteador = await abrir()
    await act(() => roteador.navigate('/saude'))
    await avancar(30_000)
    expect(api.quantas(GET)).toBe(1)
  })
})

describe('Execução → Painel', () => {
  it('concluída: o link leva ao Painel, que faz uma consulta nova', async () => {
    api.responder(GET, ex({ estado: 'concluida', etapa: 'promocao' }))
    const roteador = await abrir()
    expect(api.quantas(PAINEL)).toBe(0)
    fireEvent.click(screen.getByRole('link', { name: 'Ver o painel atualizado' }))
    await assentar()
    expect(roteador.state.location.pathname).toBe('/painel')
    expect(api.quantas(PAINEL)).toBe(1)
  })

  it('cada entrada no Painel consulta de novo (sem reaproveitar o resultado anterior)', async () => {
    api.responder(GET, ex({ estado: 'concluida', etapa: 'promocao' }))
    const roteador = await abrir('/painel')
    expect(api.quantas(PAINEL)).toBe(1)
    await act(() => roteador.navigate(`/execucoes/${ID_EXECUCAO}`))
    await assentar()
    await act(() => roteador.navigate('/painel'))
    await assentar()
    expect(api.quantas(PAINEL)).toBe(2)
  })

  it('processando: sem link para o Painel', async () => {
    api.responder(GET, ex())
    await abrir()
    expect(screen.queryByRole('link', { name: 'Ver o painel atualizado' })).not.toBeInTheDocument()
  })
})

describe('Execução que falhou: próximo passo', () => {
  const enviarDeNovo = () => screen.queryByRole('link', { name: 'Enviar novos arquivos' })

  it.each([
    ['falha_dados', 'dados', undefined],
    ['falha_tecnica', 'tecnico', undefined],
    ['falha_tecnica_banco_restaurado', 'tecnico', true],
  ] as const)('%s: o aviso oferece enviar novos arquivos', async (codigo_erro, tipo_erro, banco_restaurado) => {
    api.responder(GET, ex({ estado: 'falhou', etapa: 'integracao', codigo_erro, tipo_erro, banco_restaurado }))
    const roteador = await abrir()
    const link = enviarDeNovo()
    expect(link).toHaveAttribute('href', '/carga')
    expect(screen.getByRole('alert')).toContainElement(link)
    fireEvent.click(link!)
    expect(roteador.state.location.pathname).toBe('/carga')
  })

  it('verificação manual necessária: não sugere uma nova carga', async () => {
    api.responder(
      GET,
      ex({ estado: 'falhou', etapa: 'promocao', tipo_erro: 'tecnico', banco_restaurado: false, codigo_erro: 'falha_tecnica_intervencao_manual' }),
    )
    await abrir()
    expect(screen.getByRole('alert')).toHaveTextContent('verificação manual necessária')
    expect(enviarDeNovo()).not.toBeInTheDocument()
  })

  it('em andamento: sem o convite para enviar de novo', async () => {
    api.responder(GET, ex())
    await abrir()
    expect(enviarDeNovo()).not.toBeInTheDocument()
  })
})
