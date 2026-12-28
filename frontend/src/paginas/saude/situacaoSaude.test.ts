import { describe, expect, it } from 'vitest'

import { ErroApi, ErroConexao } from '../../api/client'
import { NAO_REINICIAR, resumoDaProntidao, seloDoPing } from './situacaoSaude'

const indisponivel = (codigo: string | undefined, mensagem = 'mensagem segura') =>
  resumoDaProntidao({ ok: true, dados: { pronta: false, verificacoes: [], codigo, mensagem, retryAfterS: null } })

describe('resumoDaProntidao', () => {
  it('pronta: sucesso', () => {
    expect(resumoDaProntidao({ ok: true, dados: { pronta: true, verificacoes: [], retryAfterS: null } })).toEqual({
      selo: { tom: 'sucesso', texto: 'Pronta' },
      aviso: { tom: 'sucesso', titulo: 'Pronta para atender consultas', texto: 'As seis verificações passaram.' },
    })
  })

  it.each([
    ['promocao_em_andamento', 'alerta', 'Banco em troca agora'],
    ['banco_ocupado', 'alerta', 'Banco ocupado no momento'],
    ['servico_indisponivel', 'alerta', 'Serviço indisponível no momento'],
    ['operacional_ausente', 'alerta', 'Ainda não há banco operacional'],
    ['recuperacao_pendente', 'erro', 'Recuperação pendente'],
    ['esquema_invalido', 'erro', 'Estrutura do banco inesperada'],
    ['codigo_novo', 'erro', 'Indisponível'],
  ])('503 %s: %s "%s", selo Indisponível e orientação de não reiniciar', (codigo, tom, titulo) => {
    const r = indisponivel(codigo)
    expect(r.selo).toEqual({ tom, texto: 'Indisponível' })
    expect(r.aviso).toMatchObject({ tom, titulo, orientacao: NAO_REINICIAR })
    expect(r.aviso.tom).not.toBe('sucesso')
  })

  it('503: a mensagem da API é o texto, salvo quando há texto próprio', () => {
    expect(indisponivel('banco_ocupado').aviso.texto).toBe('mensagem segura')
    expect(indisponivel('operacional_ausente').aviso.texto).toBe(
      'As consultas ficam disponíveis depois da primeira execução do ETL concluída.',
    )
  })

  it('a orientação diz para não reiniciar', () => {
    expect(NAO_REINICIAR).toMatch(/não é motivo para reiniciar/)
  })

  it('prontidão não consultada (sem conexão, prazo, erro): erro, nunca pronta', () => {
    expect(resumoDaProntidao({ ok: false, erro: new ErroConexao('rede') })).toEqual({
      selo: { tom: 'erro', texto: 'Não consultada' },
      aviso: {
        tom: 'erro',
        titulo: 'Prontidão não consultada: sem conexão com o servidor',
        texto: 'Não foi possível falar com a API. Nada foi confirmado.',
      },
    })
    expect(resumoDaProntidao({ ok: false, erro: new ErroConexao('prazo_esgotado') }).aviso.titulo).toBe(
      'Prontidão não consultada: o servidor demorou demais para responder',
    )
    const erro = new ErroApi(500, { codigo: 'x', mensagem: 'm' }, null)
    expect(resumoDaProntidao({ ok: false, erro }).selo.texto).toBe('Não consultada')
  })
})

describe('seloDoPing', () => {
  it('respondendo ou sem resposta', () => {
    expect(seloDoPing({ ok: true, dados: { versao: '1' } })).toEqual({ tom: 'sucesso', texto: 'Respondendo' })
    expect(seloDoPing({ ok: false, erro: new ErroConexao('rede') })).toEqual({ tom: 'erro', texto: 'Sem resposta' })
  })
})
