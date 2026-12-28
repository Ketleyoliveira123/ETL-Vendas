import { describe, expect, it } from 'vitest'

import { ErroApi, ErroConexao } from '../../api/client'
import { execucaoDeExemplo } from '../../testes/cargaDeExemplo'
import {
  etapasDaExecucao,
  INTERVALO_INTERROMPIDA_MS,
  INTERVALO_PROCESSANDO_MS,
  INTERVALO_SEM_CONEXAO_MS,
  intervaloDeAcompanhamento,
  naoEncontrada,
  resumoDaExecucao,
} from './situacaoExecucao'

const sucesso = (e: Parameters<typeof execucaoDeExemplo>[0]) => ({ fase: 'sucesso' as const, dados: execucaoDeExemplo(e) })
const erroApi = (codigo: string, status = 404) => new ErroApi(status, { codigo, mensagem: 'm' }, null)

describe('intervaloDeAcompanhamento', () => {
  it('valores: 2 s processando, 10 s interrompida, 5 s sem conexão', () => {
    expect([INTERVALO_PROCESSANDO_MS, INTERVALO_INTERROMPIDA_MS, INTERVALO_SEM_CONEXAO_MS]).toEqual([2000, 10000, 5000])
  })

  it('processando: 2 s; interrompida: 10 s', () => {
    expect(intervaloDeAcompanhamento(sucesso({}))).toBe(2000)
    expect(intervaloDeAcompanhamento(sucesso({ interrompida: true }))).toBe(10000)
  })

  it.each(['concluida', 'falhou'] as const)('%s: para de consultar', (estado) => {
    expect(intervaloDeAcompanhamento(sucesso({ estado }))).toBeNull()
    expect(intervaloDeAcompanhamento(sucesso({ estado, interrompida: true }))).toBeNull()
  })

  it('sem conexão ou prazo esgotado: 5 s; erro da API ou desconhecido: para', () => {
    expect(intervaloDeAcompanhamento({ fase: 'erro', erro: new ErroConexao('rede') })).toBe(5000)
    expect(intervaloDeAcompanhamento({ fase: 'erro', erro: new ErroConexao('prazo_esgotado') })).toBe(5000)
    expect(intervaloDeAcompanhamento({ fase: 'erro', erro: erroApi('execucao_nao_encontrada') })).toBeNull()
    expect(intervaloDeAcompanhamento({ fase: 'erro', erro: new Error('x') })).toBeNull()
  })
})

describe('etapasDaExecucao', () => {
  const status = (e: Parameters<typeof execucaoDeExemplo>[0]) => etapasDaExecucao(execucaoDeExemplo(e)).map((x) => x.status)

  it('as 6 etapas, na ordem, com rótulos', () => {
    expect(etapasDaExecucao(execucaoDeExemplo()).map((x) => [x.etapa, x.rotulo])).toEqual([
      ['limpeza', 'Limpeza'],
      ['integracao', 'Integração'],
      ['carga', 'Carga'],
      ['validacao_staging', 'Validação de staging'],
      ['backup', 'Backup'],
      ['promocao', 'Promoção'],
    ])
  })

  it('processando na carga: anteriores concluídas, atual em andamento, seguintes pendentes', () => {
    expect(status({ etapa: 'carga' })).toEqual([
      'concluida', 'concluida', 'em_andamento', 'pendente', 'pendente', 'pendente',
    ])
  })

  it('interrompida no backup: marca onde parou', () => {
    expect(status({ etapa: 'backup', interrompida: true })).toEqual([
      'concluida', 'concluida', 'concluida', 'concluida', 'interrompida', 'pendente',
    ])
  })

  it('falhou na validação: parou ali e as seguintes não foram executadas', () => {
    expect(status({ estado: 'falhou', etapa: 'validacao_staging' })).toEqual([
      'concluida', 'concluida', 'concluida', 'falhou', 'nao_executada', 'nao_executada',
    ])
  })

  it('falhou mesmo com interrompida: a falha prevalece', () => {
    expect(status({ estado: 'falhou', etapa: 'limpeza', interrompida: true })[0]).toBe('falhou')
  })

  it('concluída: todas concluídas', () => {
    expect(status({ estado: 'concluida', etapa: 'promocao' })).toEqual(Array(6).fill('concluida'))
  })
})

describe('resumoDaExecucao', () => {
  it('processando', () => {
    expect(resumoDaExecucao(execucaoDeExemplo())).toMatchObject({
      selo: { tom: 'andamento', texto: 'Processando' },
      aviso: { tom: 'info', titulo: 'Execução em andamento' },
    })
  })

  it('interrompida é alerta, não sucesso', () => {
    expect(resumoDaExecucao(execucaoDeExemplo({ interrompida: true }))).toMatchObject({
      selo: { tom: 'alerta', texto: 'Interrompida' },
      aviso: { tom: 'alerta', titulo: 'Execução interrompida' },
    })
  })

  it('concluída', () => {
    expect(resumoDaExecucao(execucaoDeExemplo({ estado: 'concluida' }))).toMatchObject({
      selo: { tom: 'sucesso', texto: 'Concluída' },
      aviso: { tom: 'sucesso', titulo: 'Execução concluída' },
    })
  })

  it.each([
    ['falha_dados', 'Dados recusados'],
    ['falha_tecnica', 'Falha técnica'],
    ['falha_tecnica_banco_restaurado', 'Falha técnica, banco restaurado'],
    ['falha_tecnica_intervencao_manual', 'Falha técnica, verificação manual necessária'],
  ] as const)('falhou com %s → "%s", com a mensagem da API', (codigo_erro, titulo) => {
    const r = resumoDaExecucao(execucaoDeExemplo({ estado: 'falhou', codigo_erro, mensagem: 'texto seguro' }))
    expect(r).toEqual({ selo: { tom: 'erro', texto: 'Falhou' }, aviso: { tom: 'erro', titulo, texto: 'texto seguro' } })
  })

  it('falhou sem código nem mensagem: ainda é falha', () => {
    expect(resumoDaExecucao(execucaoDeExemplo({ estado: 'falhou' }))).toEqual({
      selo: { tom: 'erro', texto: 'Falhou' },
      aviso: { tom: 'erro', titulo: 'A execução falhou', texto: 'A execução não foi concluída.' },
    })
  })
})

describe('naoEncontrada', () => {
  it('só para o 404 da execução', () => {
    expect(naoEncontrada(erroApi('execucao_nao_encontrada'))).toBe(true)
    expect(naoEncontrada(erroApi('upload_nao_encontrado'))).toBe(false)
    expect(naoEncontrada(new ErroConexao('rede'))).toBe(false)
  })
})
