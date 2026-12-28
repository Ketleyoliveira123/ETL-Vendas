import { describe, expect, it } from 'vitest'

import { arquivo } from '../../testes/cargaDeExemplo'
import {
  conferirSelecao,
  LIMITE_ARQUIVO_BYTES,
  LIMITE_TOTAL_BYTES,
  problemaDoArquivo,
  SELECAO_VAZIA,
  TAMANHO_MAXIMO_NOME,
} from './arquivos'

const MIB = 1024 * 1024

describe('limites', () => {
  it('são os da API: 50 MiB por arquivo, 160 MiB no total, nome até 255', () => {
    expect(LIMITE_ARQUIVO_BYTES).toBe(50 * MIB)
    expect(LIMITE_TOTAL_BYTES).toBe(160 * MIB)
    expect(TAMANHO_MAXIMO_NOME).toBe(255)
  })
})

describe('problemaDoArquivo', () => {
  it.each(['vendas.csv', 'VENDAS.CSV', 'a.Csv', ' b.csv '])('%s é aceito', (nome) => {
    expect(problemaDoArquivo(arquivo(nome))).toBeNull()
  })

  it.each(['vendas.txt', 'vendas.csv.zip', 'vendas', '.csv', '  .csv  ', 'csv'])('%s não tem extensão válida', (nome) => {
    expect(problemaDoArquivo(arquivo(nome))).toBe('O arquivo precisa ter a extensão .csv.')
  })

  it('nome com 255 caracteres passa; com 256, não', () => {
    expect(problemaDoArquivo(arquivo('a'.repeat(251) + '.csv'))).toBeNull()
    expect(problemaDoArquivo(arquivo('a'.repeat(252) + '.csv'))).toBe('O nome do arquivo passa de 255 caracteres.')
  })

  it('arquivo vazio é recusado', () => {
    expect(problemaDoArquivo(arquivo('a.csv', 0))).toBe('O arquivo está vazio.')
  })

  it('exatamente 50 MiB passa; um byte a mais, não', () => {
    expect(problemaDoArquivo(arquivo('a.csv', LIMITE_ARQUIVO_BYTES))).toBeNull()
    expect(problemaDoArquivo(arquivo('a.csv', LIMITE_ARQUIVO_BYTES + 1))).toBe('O arquivo passa do limite de 50 MiB.')
  })
})

describe('conferirSelecao', () => {
  const completa = { vendas: arquivo('v.csv', 100), clientes: arquivo('c.csv', 20), produtos: arquivo('p.csv', 3) }

  it('sem arquivos: faltam os três, nada a enviar', () => {
    expect(conferirSelecao(SELECAO_VAZIA)).toEqual({
      porArquivo: {},
      faltando: ['vendas', 'clientes', 'produtos'],
      totalBytes: 0,
      doConjunto: null,
      podeEnviar: false,
    })
  })

  it('envio incompleto é bloqueado e diz o que falta', () => {
    const r = conferirSelecao({ ...completa, clientes: null })
    expect(r.faltando).toEqual(['clientes'])
    expect(r.totalBytes).toBe(103)
    expect(r.podeEnviar).toBe(false)
  })

  it('três arquivos válidos podem ser enviados', () => {
    const r = conferirSelecao(completa)
    expect(r).toMatchObject({ faltando: [], porArquivo: {}, totalBytes: 123, doConjunto: null, podeEnviar: true })
  })

  it('um arquivo com problema bloqueia e o problema fica no tipo certo', () => {
    const r = conferirSelecao({ ...completa, produtos: arquivo('p.txt') })
    expect(r.porArquivo).toEqual({ produtos: 'O arquivo precisa ter a extensão .csv.' })
    expect(r.podeEnviar).toBe(false)
  })

  it('soma acima de 160 MiB bloqueia (defesa; não acontece com arquivos válidos)', () => {
    const grande = 55 * MIB
    const r = conferirSelecao({
      vendas: arquivo('v.csv', grande),
      clientes: arquivo('c.csv', grande),
      produtos: arquivo('p.csv', grande),
    })
    expect(r.totalBytes).toBe(3 * grande)
    expect(r.doConjunto).toBe('Os três arquivos juntos passam do limite de 160 MiB.')
    expect(r.podeEnviar).toBe(false)
  })

  it('soma de exatamente 160 MiB não é problema do conjunto', () => {
    const r = conferirSelecao({
      vendas: arquivo('v.csv', 50 * MIB),
      clientes: arquivo('c.csv', 50 * MIB),
      produtos: arquivo('p.csv', 60 * MIB),
    })
    expect(r.totalBytes).toBe(LIMITE_TOTAL_BYTES)
    expect(r.doConjunto).toBeNull()
  })
})
