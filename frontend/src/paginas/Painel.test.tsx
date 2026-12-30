import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { rotas } from '../rotas'
import { painelDeExemplo } from '../testes/painelDeExemplo'
import { MAX_TENTATIVAS_AUTO } from './Painel'

// --- respostas no formato da API -------------------------------------------------------------

type Resposta = Response | Error | 'pendente'

/** Objeto com o que o cliente lê de uma Response (sem streams: funciona com relógio falso). */
function resposta(corpo: unknown, status = 200, cabecalhos: Record<string, string> = {}): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ 'content-type': 'application/json', ...cabecalhos }),
    json: async () => corpo,
  } as Response
}

const erroApi = (codigo: string, status = 503, cabecalhos: Record<string, string> = {}) =>
  resposta({ detail: { codigo, mensagem: `mensagem segura de ${codigo}` } }, status, cabecalhos)

const promocao = (retryAfter = '5') => erroApi('promocao_em_andamento', 503, { 'retry-after': retryAfter })

let fila: Resposta[] = []
const fetchFalso = vi.fn(async (_url: string, init?: RequestInit): Promise<Response> => {
  const proxima = fila.length > 1 ? fila.shift()! : fila[0]
  if (proxima === undefined) throw new Error('nenhuma resposta configurada')
  // como o fetch real: a requisição pendente termina em AbortError quando é cancelada
  if (proxima === 'pendente')
    return new Promise((_resolver, rejeitar) =>
      init?.signal?.addEventListener('abort', () => rejeitar(new DOMException('abortada', 'AbortError'))),
    )
  if (proxima instanceof Error) throw proxima
  return proxima
})

/** As respostas, em ordem; a última se repete. */
function responder(...respostas: Resposta[]) {
  fila = respostas
}

function abrir(caminho = '/painel') {
  const roteador = createMemoryRouter(rotas, { initialEntries: [caminho] })
  render(<RouterProvider router={roteador} />)
  return roteador
}

/** Deixa as promessas pendentes (fetch, json) chegarem ao React. */
const assentar = () => act(() => vi.advanceTimersByTimeAsync(0))

const normal = (texto: string | null | undefined) => (texto ?? '').replace(/\s/g, ' ')

function indicador(titulo: string) {
  const termo = screen.getByText(titulo, { selector: 'dt' })
  return normal(termo.nextElementSibling?.textContent)
}

function linhas(rotulo: string) {
  return within(screen.getByRole('list', { name: rotulo }))
    .getAllByRole('listitem')
    .map((li) => normal(li.textContent))
}

beforeEach(() => {
  vi.useFakeTimers({ now: new Date('2026-12-28T15:04:05') })
  fetchFalso.mockClear()
  vi.stubGlobal('fetch', fetchFalso)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

// --- carregamento e sucesso ---------------------------------------------------------------------

describe('Painel: carregamento', () => {
  it('ao entrar, consulta GET /api/consultas/painel uma única vez e mostra o carregamento', async () => {
    responder('pendente')
    abrir()
    await assentar()
    expect(fetchFalso).toHaveBeenCalledTimes(1)
    expect((fetchFalso.mock.calls[0] as unknown as [string])[0]).toBe('/api/consultas/painel')
    expect(screen.getByText('Carregando painel…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Atualizar' })).toBeDisabled()
    expect(screen.queryByText('Total de vendas', { selector: 'dt' })).not.toBeInTheDocument()
  })

  it('sem nenhuma resposta nova, não consulta de novo (sem polling)', async () => {
    responder(resposta(painelDeExemplo()))
    abrir()
    await assentar()
    await act(() => vi.advanceTimersByTimeAsync(10 * 60_000))
    expect(fetchFalso).toHaveBeenCalledTimes(1)
  })
})

describe('Painel: dados carregados', () => {
  const painel = painelDeExemplo({
    'total-vendas': 1234,
    'faturamento-total': 18884.7,
    'faturamento-por-cidade': [
      { cidade: 'Fortaleza', faturamento_total: 7425 },
      { cidade: 'Rio de Janeiro', faturamento_total: 3500 },
      { cidade: 'Curitiba', faturamento_total: 1400 },
    ],
    'produtos-mais-vendidos': [
      { nome_produto: 'produto 9', total_vendido: 40 },
      // empate vindo da API fora da ordem de nome: a tela desempata pelo nome
      { nome_produto: 'produto 10', total_vendido: 25 },
      { nome_produto: 'produto 3', total_vendido: 25 },
      { nome_produto: 'produto 1', total_vendido: 5 },
    ],
  })

  beforeEach(async () => {
    responder(resposta(painel))
    abrir()
    await assentar()
  })

  it('indicadores com os valores e títulos da API, formatados em pt-BR', () => {
    expect(indicador('Total de vendas')).toBe('1.234')
    expect(indicador('Faturamento total')).toBe('R$ 18.884,70')
  })

  it('faturamento por cidade: uma barra por cidade, na ordem da API, proporcional ao maior', () => {
    expect(screen.getByRole('heading', { name: 'Faturamento por cidade' })).toBeInTheDocument()
    expect(linhas('Faturamento por cidade')).toEqual([
      'FortalezaR$ 7.425,00',
      'Rio de JaneiroR$ 3.500,00',
      'CuritibaR$ 1.400,00',
    ])
    const lista = screen.getByRole('list', { name: 'Faturamento por cidade' })
    const larguras = within(lista)
      .getAllByTestId('barra')
      .map((b) => parseFloat(b.style.width))
    expect(larguras[0]).toBe(100)
    expect(larguras[1]).toBeCloseTo((3500 / 7425) * 100, 2)
    expect(larguras[2]).toBeCloseTo((1400 / 7425) * 100, 2)
  })

  it('produtos: ranking ordenado, empate desempatado pelo nome e com a mesma posição', () => {
    const lista = screen.getByRole('list', { name: 'Produtos mais vendidos' })
    expect(lista.tagName).toBe('OL')
    expect(linhas('Produtos mais vendidos')).toEqual([
      'Posição 1ºproduto 940 un.',
      'Posição 2ºproduto 325 un.',
      'Posição 2ºproduto 1025 un.',
      'Posição 4ºproduto 15 un.',
    ])
  })

  it('mostra a hora da consulta', () => {
    expect(screen.getByText('Consultado às 15:04:05')).toBeInTheDocument()
  })

  it('as barras são só reforço visual (aria-hidden)', () => {
    for (const barra of screen.getAllByTestId('barra')) {
      expect(barra.parentElement).toHaveAttribute('aria-hidden', 'true')
    }
  })
})

describe('Painel: banco sem vendas (200 com zeros e listas vazias)', () => {
  it('mostra os zeros da API e as listas vazias, sem inventar resultados', async () => {
    responder(
      resposta(
        painelDeExemplo({
          'total-vendas': 0,
          'faturamento-total': 0,
          'faturamento-por-cidade': [],
          'produtos-mais-vendidos': [],
        }),
      ),
    )
    abrir()
    await assentar()
    expect(indicador('Total de vendas')).toBe('0')
    expect(indicador('Faturamento total')).toBe('R$ 0,00')
    expect(screen.getAllByText('Nenhuma venda registrada no banco operacional.')).toHaveLength(2)
    expect(screen.queryByTestId('barra')).not.toBeInTheDocument()
  })
})

// --- indisponibilidade ---------------------------------------------------------------------------

function semValores() {
  expect(screen.queryByText('Total de vendas', { selector: 'dt' })).not.toBeInTheDocument()
  expect(document.body.textContent).not.toMatch(/R\$\s?0,00/)
}

describe('Painel: operacional_ausente', () => {
  beforeEach(async () => {
    responder(erroApi('operacional_ausente'))
    abrir()
    await assentar()
  })

  it('estado vazio com caminho para a Carga de dados, sem zerar os indicadores', () => {
    expect(screen.getByText('Ainda não há dados')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Ir para Carga de dados' })).toHaveAttribute('href', '/carga')
    semValores()
  })

  it('não tenta de novo sozinho (a API não pede Retry-After)', async () => {
    await act(() => vi.advanceTimersByTimeAsync(10 * 60_000))
    expect(fetchFalso).toHaveBeenCalledTimes(1)
  })

  it('"Verificar novamente" consulta de novo', async () => {
    responder(resposta(painelDeExemplo()))
    fireEvent.click(screen.getByRole('button', { name: 'Verificar novamente' }))
    await assentar()
    expect(fetchFalso).toHaveBeenCalledTimes(2)
    expect(indicador('Total de vendas')).toBe('30')
  })
})

describe('Painel: promocao_em_andamento e Retry-After', () => {
  it('avisa, respeita o Retry-After e tenta de novo sozinho no tempo pedido', async () => {
    responder(promocao('5'), resposta(painelDeExemplo()))
    abrir()
    await assentar()
    expect(screen.getByText('Dados em atualização')).toBeInTheDocument()
    expect(screen.getByText('Nova tentativa automática em 5 s.')).toBeInTheDocument()
    semValores()

    await act(() => vi.advanceTimersByTimeAsync(4_999))
    expect(fetchFalso).toHaveBeenCalledTimes(1)
    await act(() => vi.advanceTimersByTimeAsync(1))
    await assentar()
    expect(fetchFalso).toHaveBeenCalledTimes(2)
    expect(indicador('Total de vendas')).toBe('30')
    expect(screen.queryByText('Dados em atualização')).not.toBeInTheDocument()
  })

  it('a contagem regressiva diminui a cada segundo', async () => {
    responder(promocao('5'), 'pendente')
    abrir()
    await assentar()
    await act(() => vi.advanceTimersByTimeAsync(2_000))
    expect(screen.getByText('Nova tentativa automática em 3 s.')).toBeInTheDocument()
    await act(() => vi.advanceTimersByTimeAsync(1_000))
    expect(screen.getByText('Nova tentativa automática em 2 s.')).toBeInTheDocument()
  })

  it('durante a nova tentativa, o aviso fica (o mesmo elemento), sem piscar nem duplicar', async () => {
    responder(promocao('5'), 'pendente')
    abrir()
    await assentar()
    const aviso = screen.getByText('Dados em atualização').closest('[role]')
    await act(() => vi.advanceTimersByTimeAsync(5_000))
    expect(fetchFalso).toHaveBeenCalledTimes(2)
    expect(screen.getByText('Dados em atualização').closest('[role]')).toBe(aviso)
    expect(aviso).toHaveTextContent('Consultando novamente…')
    expect(screen.getByRole('button', { name: 'Tentar novamente' })).toBeDisabled()
    expect(screen.queryByText('Carregando painel…')).not.toBeInTheDocument()
    expect(screen.getAllByText('Dados em atualização')).toHaveLength(1)
  })

  it('usa o tempo que a API pedir (Retry-After: 8)', async () => {
    responder(promocao('8'), resposta(painelDeExemplo()))
    abrir()
    await assentar()
    expect(screen.getByText('Nova tentativa automática em 8 s.')).toBeInTheDocument()
    await act(() => vi.advanceTimersByTimeAsync(7_999))
    expect(fetchFalso).toHaveBeenCalledTimes(1)
  })

  it(`para depois de ${MAX_TENTATIVAS_AUTO} tentativas automáticas; o botão retoma`, async () => {
    responder(promocao('5'))
    abrir()
    await assentar()
    // um act por espera: o React só renderiza (e dispara a próxima consulta) ao fim de cada act
    for (let i = 0; i < MAX_TENTATIVAS_AUTO + 5; i++) await act(() => vi.advanceTimersByTimeAsync(5_000))
    expect(fetchFalso).toHaveBeenCalledTimes(1 + MAX_TENTATIVAS_AUTO)
    expect(screen.getByText('As tentativas automáticas se esgotaram.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }))
    await assentar()
    expect(fetchFalso).toHaveBeenCalledTimes(2 + MAX_TENTATIVAS_AUTO)
  })

  it('"Tentar agora" não espera o Retry-After', async () => {
    responder(promocao('5'), resposta(painelDeExemplo()))
    abrir()
    await assentar()
    fireEvent.click(screen.getByRole('button', { name: 'Tentar agora' }))
    await assentar()
    expect(fetchFalso).toHaveBeenCalledTimes(2)
    expect(indicador('Total de vendas')).toBe('30')
  })
})

describe('Painel: atualização com dados já exibidos', () => {
  it('"Atualizar" mantém os dados visíveis enquanto consulta', async () => {
    responder(resposta(painelDeExemplo()), 'pendente')
    abrir()
    await assentar()
    fireEvent.click(screen.getByRole('button', { name: 'Atualizar' }))
    await assentar()
    expect(screen.getByText('Atualizando…')).toBeInTheDocument()
    expect(indicador('Total de vendas')).toBe('30')
    expect(screen.getByRole('button', { name: 'Atualizar' })).toBeDisabled()
  })

  it('promoção durante a atualização: mantém a consulta anterior, identificada pela hora', async () => {
    responder(resposta(painelDeExemplo()), promocao('5'))
    abrir()
    await assentar()
    fireEvent.click(screen.getByRole('button', { name: 'Atualizar' }))
    await assentar()
    expect(screen.getByText('Dados em atualização')).toBeInTheDocument()
    expect(screen.getByText('Exibindo a consulta das 15:04:05, anterior a esta falha.')).toBeInTheDocument()
    expect(indicador('Total de vendas')).toBe('30')
  })

  it('operacional ausente depois de dados exibidos: não mostra dados antigos', async () => {
    responder(resposta(painelDeExemplo()), erroApi('operacional_ausente'))
    abrir()
    await assentar()
    fireEvent.click(screen.getByRole('button', { name: 'Atualizar' }))
    await assentar()
    expect(screen.getByText('Ainda não há dados')).toBeInTheDocument()
    semValores()
  })

  it('reentrar no Painel consulta de novo (ex.: depois de uma execução concluída)', async () => {
    responder(resposta(painelDeExemplo()))
    const roteador = abrir()
    await assentar()
    await act(() => roteador.navigate('/carga'))
    await act(() => roteador.navigate('/painel'))
    await assentar()
    expect(fetchFalso).toHaveBeenCalledTimes(2)
  })
})

// --- erros ---------------------------------------------------------------------------------------

describe('Painel: erros da API e de conexão', () => {
  it.each([
    ['erro_interno', 500, 'Não foi possível carregar o painel', 'mensagem segura de erro_interno'],
    ['recuperacao_pendente', 503, 'Recuperação pendente', 'aguarda recuperação'],
    ['esquema_invalido', 503, 'Estrutura do banco inesperada', 'Avise o responsável'],
  ])('%s: alerta próprio, sem valores e sem repetir sozinho', async (codigo, status, titulo, trecho) => {
    responder(erroApi(codigo, status))
    abrir()
    await assentar()
    const alerta = screen.getByRole('alert')
    expect(alerta).toHaveTextContent(titulo)
    expect(alerta).toHaveTextContent(trecho)
    semValores()
    await act(() => vi.advanceTimersByTimeAsync(10 * 60_000))
    expect(fetchFalso).toHaveBeenCalledTimes(1)
  })

  it('sem conexão: alerta e "Tentar novamente" consulta de novo', async () => {
    responder(new TypeError('Failed to fetch'), resposta(painelDeExemplo()))
    abrir()
    await assentar()
    expect(screen.getByRole('alert')).toHaveTextContent('Sem conexão com o servidor')
    semValores()
    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }))
    await assentar()
    expect(indicador('Total de vendas')).toBe('30')
  })

  it('prazo esgotado: alerta próprio', async () => {
    responder('pendente')
    abrir()
    await act(() => vi.advanceTimersByTimeAsync(30_000))
    expect(screen.getByRole('alert')).toHaveTextContent('O servidor demorou demais')
  })

  it('resposta 200 fora do formato: alerta, sem valores', async () => {
    const painel = painelDeExemplo()
    painel.consultas = painel.consultas.slice(1)
    responder(resposta(painel))
    abrir()
    await assentar()
    expect(screen.getByRole('alert')).toHaveTextContent('O painel chegou num formato inesperado.')
    semValores()
  })

  it('outro 503 com Retry-After (banco_ocupado) também espera e tenta de novo', async () => {
    responder(erroApi('banco_ocupado', 503, { 'retry-after': '5' }), resposta(painelDeExemplo()))
    abrir()
    await assentar()
    expect(screen.getByText('Serviço ocupado')).toBeInTheDocument()
    await act(() => vi.advanceTimersByTimeAsync(5_000))
    await assentar()
    expect(indicador('Total de vendas')).toBe('30')
  })
})

describe('Painel: gráficos', () => {
  const cidades = (n: number) =>
    Array.from({ length: n }, (_, i) => ({ cidade: `Cidade ${String(i + 1).padStart(2, '0')}`, faturamento_total: 1000 - i * 10 }))

  async function abrirCom(sobrescrever: Partial<Record<string, unknown>>) {
    responder(resposta(painelDeExemplo(sobrescrever)))
    abrir()
    await assentar()
  }

  it('o título de cada gráfico diz quantos itens a API devolveu', async () => {
    await abrirCom({
      'faturamento-por-cidade': cidades(3),
      'produtos-mais-vendidos': [{ nome_produto: 'produto 1', total_vendido: 7 }],
    })
    const secaoCidades = screen.getByRole('region', { name: 'Faturamento por cidade' })
    expect(within(secaoCidades).getByText('3 cidades')).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: 'Produtos mais vendidos' })).getByText('1 produto')).toBeInTheDocument()
  })

  it('singular e plural no título: "1 cidade", "2 produtos"', async () => {
    await abrirCom({
      'faturamento-por-cidade': cidades(1),
      'produtos-mais-vendidos': [
        { nome_produto: 'produto 1', total_vendido: 7 },
        { nome_produto: 'produto 2', total_vendido: 3 },
      ],
    })
    expect(within(screen.getByRole('region', { name: 'Faturamento por cidade' })).getByText('1 cidade')).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: 'Produtos mais vendidos' })).getByText('2 produtos')).toBeInTheDocument()
  })

  it('com mais de 8 itens, mostra os 8 primeiros e um botão para ver todos', async () => {
    await abrirCom({ 'faturamento-por-cidade': cidades(12) })
    expect(linhas('Faturamento por cidade')).toHaveLength(8)
    const botao = screen.getByRole('button', { name: 'Mostrar as 12 cidades' })
    expect(botao).toHaveAttribute('aria-expanded', 'false')
    expect(botao).toHaveAttribute('aria-controls', screen.getByRole('list', { name: 'Faturamento por cidade' }).id)

    fireEvent.click(botao)
    expect(linhas('Faturamento por cidade')).toHaveLength(12)
    expect(linhas('Faturamento por cidade')[11]).toBe('Cidade 12R$ 890,00')
    const menos = screen.getByRole('button', { name: 'Mostrar só as 8 primeiras' })
    expect(menos).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(menos)
    expect(linhas('Faturamento por cidade')).toHaveLength(8)
  })

  it('com até 8 itens, nenhum botão', async () => {
    await abrirCom({ 'faturamento-por-cidade': cidades(8) })
    expect(linhas('Faturamento por cidade')).toHaveLength(8)
    expect(screen.queryByRole('button', { name: /Mostrar/ })).not.toBeInTheDocument()
  })

  it('o ranking de produtos também começa pelos 8 primeiros (concordância no masculino)', async () => {
    await abrirCom({
      'produtos-mais-vendidos': Array.from({ length: 9 }, (_, i) => ({ nome_produto: `p${i + 1}`, total_vendido: 90 - i })),
    })
    expect(linhas('Produtos mais vendidos')).toHaveLength(8)
    fireEvent.click(screen.getByRole('button', { name: 'Mostrar os 9 produtos' }))
    expect(screen.getByRole('button', { name: 'Mostrar só os 8 primeiros' })).toBeInTheDocument()
    expect(linhas('Produtos mais vendidos')[8]).toBe('Posição 9ºp982 un.')
  })

  it('o valor fica na ponta da barra: a posição acompanha a proporção', async () => {
    await abrirCom({ 'faturamento-por-cidade': [
      { cidade: 'A', faturamento_total: 400 },
      { cidade: 'B', faturamento_total: 100 },
    ] })
    const lista = screen.getByRole('list', { name: 'Faturamento por cidade' })
    const areas = within(lista).getAllByTestId('barra').map((b) => b.parentElement!.parentElement as HTMLElement)
    expect(areas.map((a) => a.style.getPropertyValue('--proporcao'))).toEqual(['1', '0.25'])
    // o espaço reservado ao valor cabe o maior texto ("R$ 400,00")
    expect(lista.style.getPropertyValue('--reserva-valor')).toBe('calc(9ch + var(--espaco-2))')
  })

  it('lista vazia: estado vazio visual, com o texto', async () => {
    await abrirCom({ 'faturamento-por-cidade': [] })
    const secao = screen.getByRole('region', { name: 'Faturamento por cidade' })
    expect(within(secao).getByText('Nenhuma venda registrada no banco operacional.')).toBeInTheDocument()
    expect(within(secao).queryByText(/^\d+ cidades?$/)).not.toBeInTheDocument()
    expect(secao.querySelector('svg')).toHaveAttribute('aria-hidden', 'true')
  })
})

describe('Painel: apresentação dos estados', () => {
  it('carregando: esboço do painel sem números, com o aviso para leitor de tela', async () => {
    responder('pendente')
    abrir()
    await assentar()
    expect(screen.getByText('Carregando painel…')).toHaveAttribute('role', 'status')
    expect(document.body.textContent).not.toMatch(/\d/)
  })

  it('sem dados na tela, o aviso ocupa o lugar do painel (em destaque)', async () => {
    responder(erroApi('operacional_ausente'))
    abrir()
    await assentar()
    expect(screen.getByText('Ainda não há dados').closest('[role]')).toHaveAttribute('data-destaque')
  })

  it('com dados na tela, o aviso de falha fica compacto, acima deles', async () => {
    responder(resposta(painelDeExemplo()), promocao('5'))
    abrir()
    await assentar()
    fireEvent.click(screen.getByRole('button', { name: 'Atualizar' }))
    await assentar()
    expect(screen.getByText('Dados em atualização').closest('[role]')).not.toHaveAttribute('data-destaque')
    expect(indicador('Total de vendas')).toBe('30')
  })
})
