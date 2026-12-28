import { describe, expect, it } from 'vitest'

import { ErroApi, ErroConexao } from '../../api/client'
import { situacaoDoErro } from './situacaoPainel'

const erroApi = (codigo: string, retryAfterS: number | null = null, status = 503) =>
  new ErroApi(status, { codigo, mensagem: `mensagem de ${codigo}` }, retryAfterS)

describe('situacaoDoErro', () => {
  it.each([
    ['operacional_ausente', null, 'sem_dados'],
    ['promocao_em_andamento', 5, 'temporaria'],
    ['banco_ocupado', 5, 'temporaria'],
    ['servico_indisponivel', 5, 'temporaria'],
    ['recuperacao_pendente', null, 'erro'],
    ['esquema_invalido', null, 'erro'],
    ['erro_interno', null, 'erro'],
  ] as const)('%s (Retry-After %s) → %s', (codigo, retry, tipo) => {
    expect(situacaoDoErro(erroApi(codigo, retry)).tipo).toBe(tipo)
  })

  it('erro da API desconhecido mostra a mensagem segura da própria API', () => {
    expect(situacaoDoErro(erroApi('erro_interno', null, 500)).texto).toBe('mensagem de erro_interno')
  })

  it('conexão: rede e prazo têm textos próprios', () => {
    expect(situacaoDoErro(new ErroConexao('rede')).titulo).toBe('Sem conexão com o servidor')
    expect(situacaoDoErro(new ErroConexao('prazo_esgotado')).titulo).toBe('O servidor demorou demais')
  })

  it('erro de outro tipo vira mensagem genérica, sem detalhes', () => {
    const situacao = situacaoDoErro(new Error('C:\\caminho\\interno'))
    expect(situacao.tipo).toBe('erro')
    expect(situacao.texto).not.toMatch(/caminho/)
  })
})
