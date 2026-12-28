/**
 * Escolha e conferência da pasta de dados da API de desenvolvimento.
 *
 * Regra: a API de desenvolvimento NUNCA usa o `data/` real. A pasta vem de
 * SALESFLOW_DEV_DATA_DIR ou, sem ela, de `<temp do sistema>/salesflow-dev-data`, e é
 * recusada se estiver em qualquer lugar dentro do repositório (o que inclui `data/`).
 * Links simbólicos e junções são resolvidos antes da comparação.
 */
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

export const NOME_PADRAO = 'salesflow-dev-data'

/**
 * Caminho real: resolve links no ancestral mais próximo que já existe.
 * @param {string} caminho
 */
function caminhoReal(caminho) {
  const absoluto = path.resolve(caminho)
  const resto = []
  let atual = absoluto
  while (!fs.existsSync(atual)) {
    const pai = path.dirname(atual)
    if (pai === atual) return absoluto
    resto.unshift(path.basename(atual))
    atual = pai
  }
  return path.join(fs.realpathSync.native(atual), ...resto)
}

/** @param {string} caminho */
function normalizar(caminho) {
  const real = caminhoReal(caminho)
  return process.platform === 'win32' ? real.toLowerCase() : real
}

/**
 * true se `caminho` é `pasta` ou fica dentro dela.
 * @param {string} caminho
 * @param {string} pasta
 */
export function estaDentro(caminho, pasta) {
  const relativo = path.relative(normalizar(pasta), normalizar(caminho))
  return relativo === '' || (!relativo.startsWith('..') && !path.isAbsolute(relativo))
}

/**
 * A pasta de dados a usar. Lança erro se ela ficar dentro do repositório.
 * @param {{raizRepositorio: string, ambiente?: Record<string, string | undefined>, temp?: string}} opcoes
 */
export function escolherPastaDados({ raizRepositorio, ambiente = process.env, temp = os.tmpdir() }) {
  const informada = ambiente.SALESFLOW_DEV_DATA_DIR?.trim()
  const pasta = path.resolve(informada || path.join(temp, NOME_PADRAO))
  if (estaDentro(pasta, raizRepositorio)) {
    throw new Error(
      `pasta de dados recusada: ${pasta} fica dentro do repositório. ` +
        'A API de desenvolvimento só usa uma pasta fora do projeto (nunca o data/ real).',
    )
  }
  return pasta
}
