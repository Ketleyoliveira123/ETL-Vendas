import { IDIOMAS, type Idioma } from '../conteudo/tipos.ts'

export const CHAVE_ARMAZENAMENTO = 'salesflow-showcase-idioma'
export const PARAMETRO_URL = 'lang'

function comoIdioma(valor: string | null | undefined): Idioma | null {
  return IDIOMAS.find((idioma) => idioma === valor) ?? null
}

/** localStorage pode não existir ou recusar acesso (modo privado, política do navegador). */
function lerArmazenado(): Idioma | null {
  try {
    return comoIdioma(window.localStorage.getItem(CHAVE_ARMAZENAMENTO))
  } catch {
    return null
  }
}

/**
 * Idioma inicial, nesta ordem:
 * 1. `?lang=pt|en` na URL (permite compartilhar o link já num idioma);
 * 2. a última escolha feita na página;
 * 3. o idioma do navegador: português se ele começar por "pt", inglês caso contrário.
 */
export function idiomaInicial(): Idioma {
  const daUrl = comoIdioma(new URLSearchParams(window.location.search).get(PARAMETRO_URL))
  if (daUrl) return daUrl
  const armazenado = lerArmazenado()
  if (armazenado) return armazenado
  const doNavegador = window.navigator.languages?.[0] ?? window.navigator.language ?? ''
  return doNavegador.toLowerCase().startsWith('pt') ? 'pt' : 'en'
}

/** Guarda a escolha e mantém `?lang=` da URL coerente, sem recarregar nem criar histórico. */
export function guardarIdioma(idioma: Idioma): void {
  try {
    window.localStorage.setItem(CHAVE_ARMAZENAMENTO, idioma)
  } catch {
    // sem armazenamento a escolha vale só nesta visita
  }
  const url = new URL(window.location.href)
  if (url.searchParams.has(PARAMETRO_URL)) {
    url.searchParams.set(PARAMETRO_URL, idioma)
    window.history.replaceState(window.history.state, '', url)
  }
}
