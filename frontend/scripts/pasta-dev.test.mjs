// @vitest-environment node
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { describe, expect, it } from 'vitest'

import { NOME_PADRAO, escolherPastaDados, estaDentro } from './pasta-dev.mjs'

const raiz = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')

describe('escolherPastaDados', () => {
  it('sem variável, usa a pasta temporária do sistema', () => {
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'sf-teste-'))
    const pasta = escolherPastaDados({ raizRepositorio: raiz, ambiente: {}, temp })
    expect(pasta).toBe(path.join(temp, NOME_PADRAO))
    fs.rmSync(temp, { recursive: true, force: true })
  })

  it('recusa o data/ real', () => {
    const ambiente = { SALESFLOW_DEV_DATA_DIR: path.join(raiz, 'data') }
    expect(() => escolherPastaDados({ raizRepositorio: raiz, ambiente })).toThrow(/recusada/)
  })

  it('recusa subpastas do data/ e caminhos relativos que caem no repositório', () => {
    for (const informada of [path.join(raiz, 'data', 'runs'), path.join(raiz, 'frontend', '..', 'data'), raiz]) {
      expect(() =>
        escolherPastaDados({ raizRepositorio: raiz, ambiente: { SALESFLOW_DEV_DATA_DIR: informada } }),
      ).toThrow(/recusada/)
    }
  })

  it('aceita uma pasta informada fora do repositório', () => {
    const fora = path.join(os.tmpdir(), 'sf-fora-do-repo')
    const pasta = escolherPastaDados({ raizRepositorio: raiz, ambiente: { SALESFLOW_DEV_DATA_DIR: fora } })
    expect(pasta).toBe(path.resolve(fora))
  })
})

describe('estaDentro', () => {
  it('não confunde prefixo de nome com pasta (data-copia não está em data)', () => {
    expect(estaDentro(path.join(os.tmpdir(), 'data-copia'), path.join(os.tmpdir(), 'data'))).toBe(false)
  })

  it.runIf(process.platform === 'win32')('no Windows, ignora maiúsculas e minúsculas', () => {
    expect(estaDentro(path.join(raiz.toUpperCase(), 'DATA'), raiz)).toBe(true)
  })

  it('resolve junções e links antes de comparar', () => {
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'sf-link-'))
    const alvo = fs.mkdtempSync(path.join(os.tmpdir(), 'sf-alvo-'))
    const link = path.join(temp, 'atalho')
    fs.symlinkSync(alvo, link, 'junction')
    expect(estaDentro(path.join(link, 'x'), alvo)).toBe(true)
    fs.rmSync(temp, { recursive: true, force: true })
    fs.rmSync(alvo, { recursive: true, force: true })
  })
})
