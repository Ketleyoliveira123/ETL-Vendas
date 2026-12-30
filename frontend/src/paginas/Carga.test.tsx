import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { rotas } from '../rotas'
import { adiar, criarApiFalsa, erroApi, resposta } from '../testes/apiFalsa'
import {
  arquivo,
  execucaoDeExemplo,
  ID_EXECUCAO,
  ID_UPLOAD,
  uploadDeExemplo,
  uploadPreValidado,
} from '../testes/cargaDeExemplo'

const MIB = 1024 * 1024
const GET_UPLOAD = `GET /api/uploads/${ID_UPLOAD}`
const GET_EXECUCAO_DO_UPLOAD = `GET /api/uploads/${ID_UPLOAD}/execucao`
const POST_UPLOAD = 'POST /api/uploads'
const POST_PRE = `POST /api/uploads/${ID_UPLOAD}/pre-validacao`
const POST_EXECUCAO = `POST /api/uploads/${ID_UPLOAD}/execucao`

let api: ReturnType<typeof criarApiFalsa>

beforeEach(() => {
  api = criarApiFalsa()
  vi.stubGlobal('fetch', api.fetch)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function abrir(caminho = '/carga') {
  const roteador = createMemoryRouter(rotas, { initialEntries: [caminho] })
  render(<RouterProvider router={roteador} />)
  return roteador
}

const secao = (titulo: string) => screen.getByRole('heading', { level: 2, name: titulo }).closest('section')!
const botao = (nome: string | RegExp) => screen.getByRole('button', { name: nome })
const campo = (rotulo: RegExp) => screen.getByLabelText(rotulo) as HTMLInputElement

/** "Executar ETL" e a confirmação no diálogo (a execução só começa depois dela). */
function executarConfirmando() {
  fireEvent.click(botao('Executar ETL'))
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Confirmar e executar' }))
}

function escolher(rotulo: RegExp, f: File) {
  fireEvent.change(campo(rotulo), { target: { files: [f] } })
}

function escolherOsTres() {
  escolher(/^Vendas/, arquivo('vendas.csv', 2048))
  escolher(/^Clientes/, arquivo('clientes.csv', 1024))
  escolher(/^Produtos/, arquivo('produtos.csv', 512))
}

/** Upload já pré-validado e sem execução, aberto pela URL. */
async function abrirPreValidado() {
  api.responder(GET_UPLOAD, resposta(uploadPreValidado()))
  api.responder(GET_EXECUCAO_DO_UPLOAD, erroApi('execucao_nao_encontrada', 404))
  const roteador = abrir(`/carga?upload=${ID_UPLOAD}`)
  await screen.findByRole('button', { name: 'Executar ETL' })
  return roteador
}

describe('Carga: seleção dos arquivos', () => {
  it('sem upload na URL: nenhuma requisição, envio bloqueado até os três arquivos', () => {
    abrir()
    expect(api.chamadas).toEqual([])
    expect(screen.getByText(/faltam 3 de 3 arquivos/)).toBeInTheDocument()
    expect(botao('Enviar arquivos')).toBeDisabled()
    expect(within(secao('2. Pré-validação')).getByText('Disponível depois do envio dos arquivos.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Executar ETL' })).not.toBeInTheDocument()
  })

  it('os campos são nativos, aceitam .csv e mostram nome e tamanho do escolhido', () => {
    abrir()
    expect(campo(/^Vendas/)).toHaveAttribute('accept', '.csv,text/csv')
    expect(screen.getAllByText('Nenhum arquivo escolhido.')).toHaveLength(3)
    escolher(/^Vendas/, arquivo('vendas.csv', 2048))
    expect(screen.getByText('vendas.csv')).toBeInTheDocument()
    expect(screen.getByText(/faltam 2 de 3 arquivos/)).toBeInTheDocument()
    expect(botao('Enviar arquivos')).toBeDisabled()
  })

  it('com os três válidos, o envio é liberado e o total aparece', () => {
    abrir()
    escolherOsTres()
    expect(screen.queryByText(/faltam/)).not.toBeInTheDocument()
    expect(screen.getByText(/^Total: 3,5 KiB$/)).toBeInTheDocument()
    expect(botao('Enviar arquivos')).toBeEnabled()
  })

  it('extensão errada: problema no campo, sem depender só da cor, e envio bloqueado', () => {
    abrir()
    escolherOsTres()
    escolher(/^Clientes/, arquivo('clientes.xlsx', 10))
    expect(campo(/^Clientes/)).toHaveAttribute('aria-invalid', 'true')
    expect(campo(/^Clientes/)).toHaveAccessibleDescription(/O arquivo precisa ter a extensão \.csv\./)
    expect(botao('Enviar arquivos')).toBeDisabled()
  })

  it('arquivo acima de 50 MiB é recusado antes do envio', () => {
    abrir()
    escolherOsTres()
    escolher(/^Vendas/, arquivo('vendas.csv', 50 * MIB + 1))
    expect(screen.getByText('O arquivo passa do limite de 50 MiB.')).toBeInTheDocument()
    expect(botao('Enviar arquivos')).toBeDisabled()
  })

  it('arquivo vazio é recusado antes do envio', () => {
    abrir()
    escolherOsTres()
    escolher(/^Produtos/, arquivo('produtos.csv', 0))
    expect(screen.getByText('O arquivo está vazio.')).toBeInTheDocument()
    expect(botao('Enviar arquivos')).toBeDisabled()
  })

  it('tirar a escolha de um campo volta a bloquear', () => {
    abrir()
    escolherOsTres()
    fireEvent.change(campo(/^Vendas/), { target: { files: [] } })
    expect(screen.getByText(/faltam 1 de 3 arquivos/)).toBeInTheDocument()
    expect(botao('Enviar arquivos')).toBeDisabled()
  })
})

describe('Carga: envio', () => {
  it('envia os três arquivos num multipart e passa a acompanhar o upload pela URL', async () => {
    const envio = adiar()
    api.responder(POST_UPLOAD, envio)
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()))
    const roteador = abrir()
    escolherOsTres()
    fireEvent.click(botao('Enviar arquivos'))

    expect(botao('Enviando…')).toBeDisabled()
    expect(campo(/^Vendas/)).toBeDisabled()
    const corpo = api.chamadas[0]!.corpo as FormData
    expect([...corpo.keys()]).toEqual(['vendas', 'clientes', 'produtos'])
    expect((corpo.get('clientes') as File).name).toBe('clientes.csv')

    await act(async () => envio.entregar(resposta(uploadDeExemplo(), 201)))
    await screen.findByRole('table', { name: 'Arquivos do upload' })
    expect(roteador.state.location.search).toBe(`?upload=${ID_UPLOAD}`)
    expect(within(secao('1. Arquivos')).getByText('Recebido')).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: 'produtos.csv' })).toBeInTheDocument()
    expect(botao('Pré-validar')).toBeEnabled()
  })

  it('cliques repetidos e envios simultâneos geram uma só requisição', async () => {
    api.responder(POST_UPLOAD, 'pendente')
    abrir()
    escolherOsTres()
    const formulario = botao('Enviar arquivos').closest('form')!
    act(() => {
      fireEvent.submit(formulario)
      fireEvent.submit(formulario)
    })
    fireEvent.click(botao('Enviando…'))
    expect(api.quantas(POST_UPLOAD)).toBe(1)
  })

  it('envio incompleto não sai nem pelo submit do formulário', () => {
    api.responder(POST_UPLOAD, 'pendente')
    abrir()
    escolher(/^Vendas/, arquivo('vendas.csv'))
    escolher(/^Clientes/, arquivo('clientes.csv'))
    fireEvent.submit(botao('Enviar arquivos').closest('form')!)
    expect(api.quantas(POST_UPLOAD)).toBe(0)
  })

  it('recusa da API: mostra o motivo e preserva a escolha', async () => {
    api.responder(POST_UPLOAD, erroApi('arquivo_grande_demais', 413))
    abrir()
    escolherOsTres()
    fireEvent.click(botao('Enviar arquivos'))
    const alerta = await screen.findByRole('alert')
    expect(alerta).toHaveTextContent('Arquivo grande demais')
    expect(alerta).toHaveTextContent('mensagem segura de arquivo_grande_demais')
    expect(screen.getByText('vendas.csv')).toBeInTheDocument()
    expect(botao('Enviar arquivos')).toBeEnabled()
  })

  it('resposta 500 sem JSON: não mostra o corpo (nada de traceback ou caminho)', async () => {
    api.responder(POST_UPLOAD, {
      ok: false,
      status: 500,
      headers: new Headers({ 'content-type': 'text/html' }),
      json: async () => ({}),
      text: async () => 'Traceback (most recent call last): C:\\dev\\SalesFlow-ETL\\api\\x.py',
    } as unknown as Response)
    abrir()
    escolherOsTres()
    fireEvent.click(botao('Enviar arquivos'))
    const alerta = await screen.findByRole('alert')
    expect(alerta).toHaveTextContent('Erro no servidor')
    expect(alerta).toHaveTextContent('O servidor respondeu de forma inesperada (HTTP 500).')
    expect(document.body.textContent).not.toMatch(/Traceback|C:\\/)
  })

  it('sem conexão: diz que nada foi confirmado', async () => {
    api.responder(POST_UPLOAD, new TypeError('Failed to fetch'))
    abrir()
    escolherOsTres()
    fireEvent.click(botao('Enviar arquivos'))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Sem conexão com o servidorNão foi possível falar com a API. Nada foi confirmado.',
    )
  })
})

describe('Carga: pré-validação', () => {
  it('aprovada: em andamento → contagens, rejeições por motivo e avisos; execução liberada', async () => {
    const pre = adiar()
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()), resposta(uploadPreValidado()))
    api.responder(POST_PRE, pre)
    api.responder(GET_EXECUCAO_DO_UPLOAD, erroApi('execucao_nao_encontrada', 404))
    abrir(`/carga?upload=${ID_UPLOAD}`)
    expect(within(secao('3. Execução')).getByText('Disponível depois da pré-validação aprovada.')).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))

    expect(botao('Pré-validando…')).toBeDisabled()
    expect(screen.getByText('Pré-validação em andamento')).toBeInTheDocument()
    expect(botao('Começar outra carga')).toBeDisabled()

    await act(async () =>
      pre.entregar(
        resposta({
          upload: uploadPreValidado(),
          rejeicoes_por_motivo: { cliente_inexistente: 2, quantidade_invalida: 1 },
          avisos: [{ codigo: 'duplicada', mensagem: 'Linha repetida.', arquivo: 'vendas', linha: 4 }],
        }),
      ),
    )
    await screen.findByRole('button', { name: 'Executar ETL' })
    const sec = secao('2. Pré-validação')
    expect(within(sec).getByText('Pré-validação aprovada')).toBeInTheDocument()
    const contagens = within(sec).getByLabelText('Contagens da pré-validação')
    expect(contagens).toHaveTextContent('Lidas30')
    expect(contagens).toHaveTextContent('Aprovadas27')
    expect(contagens).toHaveTextContent('Rejeitadas3')
    const rejeicoes = within(sec).getByRole('table', { name: 'Rejeições por motivo' })
    expect(within(rejeicoes).getAllByRole('row').map((r) => r.textContent)).toEqual([
      'MotivoLinhas',
      'cliente_inexistente2',
      'quantidade_invalida1',
    ])
    expect(within(sec).getByRole('heading', { name: 'Avisos (1)' })).toBeInTheDocument()
    expect(within(sec).getByRole('listitem')).toHaveTextContent('vendas, linha 4: Linha repetida.')
    expect(api.quantas(POST_PRE)).toBe(1)
  })

  it('aprovada sem rejeições nem avisos', async () => {
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()), resposta(uploadPreValidado()))
    api.responder(POST_PRE, resposta({ upload: uploadPreValidado(), rejeicoes_por_motivo: {}, avisos: [] }))
    api.responder(GET_EXECUCAO_DO_UPLOAD, erroApi('execucao_nao_encontrada', 404))
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    expect(await screen.findByText('Nenhuma linha foi rejeitada.')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /Avisos/ })).not.toBeInTheDocument()
  })

  it('reprovada (422): erros e avisos de conteúdo, upload descartado e execução impossível', async () => {
    const descartado = uploadDeExemplo({
      estado: 'descartada',
      motivo_descarte: 'pre_validacao_falhou',
      mensagem: 'O arquivo de vendas tem 2 erros.',
      descartado_em: '2026-12-28T12:01:00Z',
    })
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()), resposta(descartado))
    api.responder(
      POST_PRE,
      erroApi('pre_validacao_falhou', 422, {
        erros: [
          { codigo: 'coluna_ausente', mensagem: 'Falta a coluna preco.', arquivo: 'produtos', linha: null },
          { codigo: 'valor_invalido', mensagem: 'Data inválida.', arquivo: 'vendas', linha: 12 },
        ],
        avisos: [{ codigo: 'x', mensagem: 'Linha em branco.', linha: 3 }],
      }),
    )
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))

    const alerta = await screen.findByRole('alert')
    expect(alerta).toHaveTextContent('Erro: Pré-validação reprovada')
    expect(alerta).toHaveTextContent('O arquivo de vendas tem 2 erros.')
    expect(within(alerta).getByRole('heading', { name: 'Erros de conteúdo (2)' })).toBeInTheDocument()
    expect(within(alerta).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'produtos: Falta a coluna preco.',
      'vendas, linha 12: Data inválida.',
      'linha 3: Linha em branco.',
    ])
    expect(within(secao('1. Arquivos')).getByText('Descartado')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Executar ETL' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Pré-validar' })).not.toBeInTheDocument()
    expect(screen.getByText('Não é possível executar: este upload foi descartado.')).toBeInTheDocument()
    expect(screen.queryByText(/aprovada/i)).not.toBeInTheDocument()
  })

  it('outra operação em andamento (409): alerta com a espera, e dá para tentar de novo', async () => {
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()))
    api.responder(POST_PRE, erroApi('operacao_em_andamento', 409, {}, { 'retry-after': '6' }))
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    const aviso = await screen.findByText('Outra operação em andamento')
    expect(aviso.closest('[role]')).toHaveTextContent(
      'Só uma pré-validação ou execução acontece por vez. Tente de novo em 6 s.',
    )
    await waitFor(() => expect(botao('Pré-validar')).toBeEnabled())
    expect(api.quantas(GET_UPLOAD)).toBe(2)
  })

  it('enquanto o upload é consultado de novo, as ações ficam bloqueadas', async () => {
    const releitura = adiar()
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()), releitura)
    api.responder(POST_PRE, erroApi('operacao_em_andamento', 409))
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    await screen.findByText('Outra operação em andamento')
    expect(botao('Pré-validar')).toBeDisabled()
    expect(botao('Começar outra carga')).toBeDisabled()
    await act(async () => releitura.entregar(resposta(uploadDeExemplo())))
    expect(botao('Pré-validar')).toBeEnabled()
  })

  it('resultado gravado mas não lido (503): consulta o upload e mostra o estado real', async () => {
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()), resposta(uploadPreValidado()))
    api.responder(POST_PRE, erroApi('desfecho_confirmado_sem_leitura', 503, { estado: 'pre_validada' }))
    api.responder(GET_EXECUCAO_DO_UPLOAD, erroApi('execucao_nao_encontrada', 404))
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    expect(await screen.findByText('Resultado gravado, mas não lido')).toBeInTheDocument()
    expect(await screen.findByText('Pré-validação aprovada')).toBeInTheDocument()
    expect(
      screen.getByText(/As rejeições por motivo e os avisos aparecem só logo depois da pré-validação/),
    ).toBeInTheDocument()
  })

  it('arquivos alterados (409): orienta um novo upload', async () => {
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()))
    api.responder(POST_PRE, erroApi('arquivos_alterados', 409))
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    const alerta = await screen.findByRole('alert')
    expect(alerta).toHaveTextContent('Arquivos alterados')
    expect(alerta).toHaveTextContent('Envie um novo upload.')
  })

  it('prazo esgotado: avisa que pode ter terminado no servidor', async () => {
    vi.useFakeTimers()
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()))
    api.responder(POST_PRE, 'pendente')
    abrir(`/carga?upload=${ID_UPLOAD}`)
    await act(() => vi.advanceTimersByTimeAsync(0))
    fireEvent.click(botao('Pré-validar'))
    await act(() => vi.advanceTimersByTimeAsync(180_000))
    const alerta = screen.getByRole('alert')
    expect(alerta).toHaveTextContent('O servidor demorou demais para responder')
    expect(alerta).toHaveTextContent('Consulte a situação atual antes de tentar de novo.')
  })
})

describe('Carga: início da execução', () => {
  it('202: vai para a página da execução; cliques repetidos fazem um só POST', async () => {
    const inicio = adiar()
    api.responder(POST_EXECUCAO, inicio)
    api.responder(`GET /api/execucoes/${ID_EXECUCAO}`, 'pendente')
    const roteador = await abrirPreValidado()
    executarConfirmando()
    fireEvent.click(botao('Iniciando…'))
    expect(botao('Iniciando…')).toBeDisabled()
    expect(api.quantas(POST_EXECUCAO)).toBe(1)

    await act(async () =>
      inicio.entregar(resposta({ id: ID_EXECUCAO, upload_id: ID_UPLOAD, estado: 'processando' }, 202)),
    )
    expect(roteador.state.location.pathname).toBe(`/execucoes/${ID_EXECUCAO}`)
  })

  it('execução já existente (409): mostra a execução do upload, sem novo botão de executar', async () => {
    api.responder(POST_EXECUCAO, erroApi('execucao_existente', 409, { execucao_id: ID_EXECUCAO }))
    await abrirPreValidado()
    api.responder(GET_EXECUCAO_DO_UPLOAD, resposta(execucaoDeExemplo()))
    executarConfirmando()

    const link = await screen.findByRole('link', { name: 'Acompanhar a execução' })
    expect(link).toHaveAttribute('href', `/execucoes/${ID_EXECUCAO}`)
    expect(screen.queryByRole('button', { name: 'Executar ETL' })).not.toBeInTheDocument()
    expect(within(secao('3. Execução')).getByText('Processando')).toBeInTheDocument()
  })

  it('outra operação em andamento (409): alerta, sem navegar', async () => {
    api.responder(POST_EXECUCAO, erroApi('operacao_em_andamento', 409))
    const roteador = await abrirPreValidado()
    executarConfirmando()
    expect(await screen.findByText('Outra operação em andamento')).toBeInTheDocument()
    expect(roteador.state.location.pathname).toBe('/carga')
  })

  it('arquivos alterados (409): erro e orientação, sem navegar', async () => {
    api.responder(POST_EXECUCAO, erroApi('arquivos_alterados', 409))
    const roteador = await abrirPreValidado()
    executarConfirmando()
    const alerta = await screen.findByRole('alert')
    expect(alerta).toHaveTextContent('Arquivos alterados')
    expect(roteador.state.location.pathname).toBe('/carga')
  })

  it('sem conexão ao iniciar: erro, sem afirmar que começou', async () => {
    api.responder(POST_EXECUCAO, new TypeError('Failed to fetch'))
    const roteador = await abrirPreValidado()
    executarConfirmando()
    expect(await screen.findByRole('alert')).toHaveTextContent('Sem conexão com o servidor')
    expect(roteador.state.location.pathname).toBe('/carga')
  })
})

describe('Carga: abrir pela URL (recarregar a página)', () => {
  it('upload pré-validado com execução concluída: link para a execução', async () => {
    api.responder(GET_UPLOAD, resposta(uploadPreValidado()))
    api.responder(GET_EXECUCAO_DO_UPLOAD, resposta(execucaoDeExemplo({ estado: 'concluida', etapa: 'promocao' })))
    abrir(`/carga?upload=${ID_UPLOAD}`)
    expect(await screen.findByRole('link', { name: 'Acompanhar a execução' })).toBeInTheDocument()
    expect(within(secao('3. Execução')).getByText('Concluída')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Executar ETL' })).not.toBeInTheDocument()
  })

  it('upload expirado: descartado, sem ações de pré-validar ou executar', async () => {
    api.responder(
      GET_UPLOAD,
      resposta(uploadDeExemplo({ estado: 'descartada', motivo_descarte: 'expirada', mensagem: 'Expirou.' })),
    )
    abrir(`/carga?upload=${ID_UPLOAD}`)
    expect(await screen.findByRole('alert')).toHaveTextContent('Upload expirado')
    expect(screen.queryByRole('button', { name: 'Pré-validar' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Executar ETL' })).not.toBeInTheDocument()
  })

  it('upload não encontrado: aviso e volta ao formulário', async () => {
    api.responder(GET_UPLOAD, erroApi('upload_nao_encontrado', 404))
    const roteador = abrir(`/carga?upload=${ID_UPLOAD}`)
    const alerta = await screen.findByRole('alert')
    expect(alerta).toHaveTextContent('Upload não encontrado')
    expect(alerta).toHaveTextContent('Não existe upload com este identificador.')
    fireEvent.click(within(alerta).getByRole('button', { name: 'Começar nova carga' }))
    expect(roteador.state.location.search).toBe('')
    expect(botao('Enviar arquivos')).toBeDisabled()
  })

  it('sem conexão ao consultar: erro e "Tentar novamente" consulta de novo', async () => {
    api.responder(GET_UPLOAD, new TypeError('Failed to fetch'), resposta(uploadDeExemplo()))
    abrir(`/carga?upload=${ID_UPLOAD}`)
    const alerta = await screen.findByRole('alert')
    expect(alerta).toHaveTextContent('Sem conexão com o servidor')
    fireEvent.click(within(alerta).getByRole('button', { name: 'Tentar novamente' }))
    expect(await screen.findByRole('button', { name: 'Pré-validar' })).toBeEnabled()
  })

  it('"Começar outra carga" limpa a URL e volta ao formulário', async () => {
    const roteador = await abrirPreValidado()
    fireEvent.click(botao('Começar outra carga'))
    expect(roteador.state.location.search).toBe('')
    expect(screen.getAllByText('Nenhum arquivo escolhido.')).toHaveLength(3)
  })
})

describe('Carga: confirmação antes de executar o ETL', () => {
  it('"Executar ETL" só abre a confirmação: nada é enviado antes dela', async () => {
    await abrirPreValidado()
    fireEvent.click(botao('Executar ETL'))
    const dialogo = screen.getByRole('dialog', { name: 'Executar o ETL com este upload?' })
    expect(dialogo).toHaveTextContent('substituir os dados do banco operacional')
    // o backup é descrito como passo futuro, nunca como já feito
    expect(dialogo).toHaveTextContent('Antes da promoção (a troca do banco), o sistema prepara um backup do banco atual e o verifica.')
    expect(dialogo).toHaveTextContent('mecanismos de segurança e recuperação já existentes')
    expect(dialogo).toHaveTextContent('(27 linhas aprovadas na pré-validação)')
    expect(api.quantas(POST_EXECUCAO)).toBe(0)
    // o foco começa na opção segura
    expect(document.activeElement).toBe(within(dialogo).getByRole('button', { name: 'Cancelar' }))
  })

  it('"Cancelar" fecha sem executar e devolve o foco ao botão', async () => {
    await abrirPreValidado()
    const executar = botao('Executar ETL')
    executar.focus()
    fireEvent.click(executar)
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancelar' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(api.quantas(POST_EXECUCAO)).toBe(0)
    expect(document.activeElement).toBe(botao('Executar ETL'))
  })

  it('Esc e clique fora da caixa também cancelam', async () => {
    await abrirPreValidado()
    fireEvent.click(botao('Executar ETL'))
    fireEvent(screen.getByRole('dialog'), new Event('cancel', { cancelable: true }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    fireEvent.click(botao('Executar ETL'))
    fireEvent.click(screen.getByRole('dialog'))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(api.quantas(POST_EXECUCAO)).toBe(0)
  })

  it('clicar dentro da caixa (no texto) não fecha', async () => {
    await abrirPreValidado()
    fireEvent.click(botao('Executar ETL'))
    fireEvent.click(screen.getByText(/substituir os dados do banco operacional/))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })
})

describe('Carga: sair da página durante uma operação', () => {
  const linkPainel = () => screen.getByRole('link', { name: 'Painel' })

  it('sem operação em andamento, navega sem perguntar', () => {
    const roteador = abrir()
    fireEvent.click(linkPainel())
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(roteador.state.location.pathname).toBe('/painel')
  })

  it('durante o envio, pede confirmação; "Continuar nesta página" fica', async () => {
    api.responder(POST_UPLOAD, 'pendente')
    const roteador = abrir()
    escolherOsTres()
    fireEvent.click(botao('Enviar arquivos'))
    fireEvent.click(linkPainel())
    const dialogo = await screen.findByRole('dialog', { name: 'Sair durante uma operação?' })
    expect(dialogo).toHaveTextContent('O envio dos arquivos ainda está em andamento.')
    expect(roteador.state.location.pathname).toBe('/carga')

    fireEvent.click(within(dialogo).getByRole('button', { name: 'Continuar nesta página' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(roteador.state.location.pathname).toBe('/carga')
    expect(botao('Enviando…')).toBeDisabled()
  })

  it('"Sair mesmo assim" sai e cancela a requisição', async () => {
    api.responder(POST_UPLOAD, 'pendente')
    const roteador = abrir()
    escolherOsTres()
    fireEvent.click(botao('Enviar arquivos'))
    fireEvent.click(linkPainel())
    const dialogo = await screen.findByRole('dialog')
    fireEvent.click(within(dialogo).getByRole('button', { name: 'Sair mesmo assim' }))
    await waitFor(() => expect(roteador.state.location.pathname).toBe('/painel'))
    expect(api.chamadas[0]!.sinal?.aborted).toBe(true)
  })

  it('durante a pré-validação, o pedido nomeia a pré-validação', async () => {
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()))
    api.responder(POST_PRE, 'pendente')
    abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    fireEvent.click(linkPainel())
    expect(await screen.findByRole('dialog')).toHaveTextContent('A pré-validação ainda está em andamento.')
  })

  it('se a operação termina com o pedido aberto, o pedido some e a tela mostra o resultado', async () => {
    const envio = adiar()
    api.responder(POST_UPLOAD, envio)
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()))
    const roteador = abrir()
    escolherOsTres()
    fireEvent.click(botao('Enviar arquivos'))
    fireEvent.click(linkPainel())
    await screen.findByRole('dialog')
    await act(async () => envio.entregar(resposta(uploadDeExemplo(), 201)))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(roteador.state.location.pathname).toBe('/carga')
    expect(roteador.state.location.search).toBe(`?upload=${ID_UPLOAD}`)

    // o pedido antigo não volta sozinho quando a próxima operação começa
    api.responder(POST_PRE, 'pendente')
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    expect(botao('Pré-validando…')).toBeDisabled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('pedido aberto quando a pré-validação termina: some, e não volta na operação seguinte', async () => {
    const pre = adiar()
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()), resposta(uploadPreValidado()))
    api.responder(GET_EXECUCAO_DO_UPLOAD, erroApi('execucao_nao_encontrada', 404))
    api.responder(POST_PRE, pre)
    api.responder(POST_EXECUCAO, 'pendente')
    const roteador = abrir(`/carga?upload=${ID_UPLOAD}`)
    fireEvent.click(await screen.findByRole('button', { name: 'Pré-validar' }))
    fireEvent.click(linkPainel())
    await screen.findByRole('dialog', { name: 'Sair durante uma operação?' })

    await act(async () => pre.entregar(resposta({ rejeicoes_por_motivo: {}, avisos: [] })))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    executarConfirmando()
    expect(await screen.findByRole('button', { name: 'Iniciando…' })).toBeDisabled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(roteador.state.location.pathname).toBe('/carga')
  })

  it('fechar ou recarregar a aba: aviso do navegador só durante a operação', () => {
    api.responder(POST_UPLOAD, 'pendente')
    abrir()
    const sair = () => {
      const evento = new Event('beforeunload', { cancelable: true })
      window.dispatchEvent(evento)
      return evento.defaultPrevented
    }
    expect(sair()).toBe(false)
    escolherOsTres()
    fireEvent.click(botao('Enviar arquivos'))
    expect(sair()).toBe(true)
  })

  it('a tabela do upload usa os mesmos nomes dos campos de arquivo', async () => {
    api.responder(GET_UPLOAD, resposta(uploadDeExemplo()))
    abrir(`/carga?upload=${ID_UPLOAD}`)
    const tabela = await screen.findByRole('table', { name: 'Arquivos do upload' })
    expect(within(tabela).getAllByRole('row').slice(1).map((linha) => linha.firstChild?.textContent)).toEqual([
      'Vendas',
      'Clientes',
      'Produtos',
    ])
  })
})
