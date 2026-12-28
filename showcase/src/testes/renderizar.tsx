import { render } from '@testing-library/react'
import { vi } from 'vitest'

import { App } from '../App.tsx'
import { CHAVE_ARMAZENAMENTO } from '../idioma/preferencia.ts'
import { ProvedorIdioma } from '../idioma/ProvedorIdioma.tsx'

interface Opcoes {
  /** idioma do navegador (navigator.languages[0]) */
  navegador?: string
  /** valor já guardado no localStorage */
  armazenado?: string
  /** query string da URL, ex.: '?lang=en' */
  busca?: string
}

/** Renderiza a página inteira num ambiente de idioma controlado. */
export function renderizarPagina({ navegador = 'pt-BR', armazenado, busca = '' }: Opcoes = {}) {
  vi.spyOn(window.navigator, 'languages', 'get').mockReturnValue([navegador])
  window.localStorage.clear()
  if (armazenado !== undefined) window.localStorage.setItem(CHAVE_ARMAZENAMENTO, armazenado)
  window.history.replaceState(null, '', `/${busca}`)
  return render(
    <ProvedorIdioma>
      <App />
    </ProvedorIdioma>,
  )
}
