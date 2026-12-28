import axe from 'axe-core'
import { describe, expect, it } from 'vitest'

import { renderizarPagina } from './testes/renderizar.tsx'

/**
 * Auditoria automática com axe-core. O jsdom não calcula layout nem cores, então a regra de
 * contraste fica desligada aqui; o contraste dos tokens é conferido em
 * src/estilo/contraste.test.ts e a página inteira no navegador real.
 */
async function auditar() {
  const resultado = await axe.run(document.body, {
    rules: { 'color-contrast': { enabled: false } },
    resultTypes: ['violations'],
  })
  return resultado.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)
}

describe('acessibilidade (axe-core)', () => {
  it('não tem violações em português', async () => {
    renderizarPagina({ navegador: 'pt-BR' })
    expect(await auditar()).toEqual([])
  })

  it('não tem violações em inglês', async () => {
    renderizarPagina({ navegador: 'en-US' })
    expect(await auditar()).toEqual([])
  })

  it('todo aria-labelledby aponta para um elemento existente', () => {
    renderizarPagina()
    const referencias = [...document.querySelectorAll('[aria-labelledby]')].flatMap((el) =>
      (el.getAttribute('aria-labelledby') ?? '').split(/\s+/),
    )
    expect(referencias.length).toBeGreaterThan(0)
    for (const id of referencias) expect(document.getElementById(id), id).not.toBeNull()
  })

  it('não há ids repetidos', () => {
    renderizarPagina()
    const ids = [...document.querySelectorAll('[id]')].map((el) => el.id)
    expect(new Set(ids).size).toBe(ids.length)
  })
})
