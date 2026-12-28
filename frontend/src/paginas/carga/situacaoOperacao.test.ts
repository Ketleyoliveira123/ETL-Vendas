import { describe, expect, it } from 'vitest'

import { ErroApi, ErroConexao } from '../../api/client'
import { situacaoDaOperacao } from './situacaoOperacao'

const erro = (codigo: string, status = 409, retry: number | null = null) =>
  new ErroApi(status, { codigo, mensagem: `mensagem segura de ${codigo}` }, retry)

describe('situacaoDaOperacao', () => {
  it('sem conexão: erro, sem afirmar nada', () => {
    expect(situacaoDaOperacao(new ErroConexao('rede'))).toMatchObject({
      tom: 'erro',
      titulo: 'Sem conexão com o servidor',
      texto: 'Não foi possível falar com a API. Nada foi confirmado.',
    })
  })

  it('prazo esgotado: avisa que pode ter terminado e pede para consultar', () => {
    expect(situacaoDaOperacao(new ErroConexao('prazo_esgotado'))).toMatchObject({
      tom: 'erro',
      titulo: 'O servidor demorou demais para responder',
      orientacao: 'Consulte a situação atual antes de tentar de novo.',
    })
  })

  it('erro que não é da API nem de conexão não vaza a mensagem', () => {
    const s = situacaoDaOperacao(new Error('Traceback C:\\dev\\x.py'))
    expect(s).toEqual({ tom: 'erro', titulo: 'Erro inesperado', texto: 'A operação não pôde ser concluída.' })
  })

  it.each([
    ['operacao_em_andamento', 'alerta', 'Outra operação em andamento'],
    ['arquivos_alterados', 'erro', 'Arquivos alterados'],
    ['estado_invalido', 'erro', 'Etapa fora de ordem'],
    ['upload_nao_encontrado', 'erro', 'Upload não encontrado'],
    ['execucao_existente', 'info', 'Este upload já tem uma execução'],
    ['recuperacao_pendente', 'erro', 'Recuperação pendente'],
    ['espaco_insuficiente', 'erro', 'Espaço em disco insuficiente'],
    ['servico_encerrando', 'alerta', 'Servidor desligando'],
    ['servico_indisponivel', 'alerta', 'Serviço ocupado'],
    ['banco_ocupado', 'alerta', 'Serviço ocupado'],
    ['execucao_nao_iniciada', 'erro', 'A execução não começou'],
    ['execucao_nao_iniciada_pendente', 'erro', 'A execução não começou'],
    ['desfecho_confirmado_sem_leitura', 'alerta', 'Resultado gravado, mas não lido'],
    ['corpo_grande_demais', 'erro', 'Arquivo grande demais'],
    ['arquivo_grande_demais', 'erro', 'Arquivo grande demais'],
    ['campos_invalidos', 'erro', 'Arquivos recusados'],
    ['campo_de_texto', 'erro', 'Arquivos recusados'],
    ['multipart_invalido', 'erro', 'Arquivos recusados'],
    ['conjunto_invalido', 'erro', 'Arquivos recusados'],
    ['nome_invalido', 'erro', 'Arquivos recusados'],
    ['extensao_invalida', 'erro', 'Arquivos recusados'],
    ['arquivo_vazio', 'erro', 'Arquivos recusados'],
    ['upload_recusado', 'erro', 'Arquivos recusados'],
  ])('%s → %s "%s", com a mensagem segura da API', (codigo, tom, titulo) => {
    expect(situacaoDaOperacao(erro(codigo))).toMatchObject({ tom, titulo, texto: `mensagem segura de ${codigo}` })
  })

  it('arquivos alterados orienta um novo upload', () => {
    expect(situacaoDaOperacao(erro('arquivos_alterados')).orientacao).toBe(
      'Os arquivos guardados deste upload não conferem mais. Envie um novo upload.',
    )
  })

  it('Retry-After aparece na orientação; sem ele, não', () => {
    expect(situacaoDaOperacao(erro('operacao_em_andamento', 409, 7)).orientacao).toBe(
      'Só uma pré-validação ou execução acontece por vez. Tente de novo em 7 s.',
    )
    expect(situacaoDaOperacao(erro('operacao_em_andamento')).orientacao).toBe(
      'Só uma pré-validação ou execução acontece por vez.',
    )
    expect(situacaoDaOperacao(erro('banco_ocupado', 503, 3)).orientacao).toBe('Tente de novo em 3 s.')
    expect(situacaoDaOperacao(erro('banco_ocupado', 503)).orientacao).toBeUndefined()
  })

  it('código desconhecido: 5xx é erro no servidor; 4xx, operação recusada', () => {
    expect(situacaoDaOperacao(erro('novo_codigo', 500)).titulo).toBe('Erro no servidor')
    expect(situacaoDaOperacao(erro('novo_codigo', 499)).titulo).toBe('Operação recusada')
  })
})
