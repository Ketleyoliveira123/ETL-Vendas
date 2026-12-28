import { createContext } from 'react'

import { en } from '../conteudo/en.ts'
import { pt } from '../conteudo/pt.ts'
import type { Conteudo, Idioma } from '../conteudo/tipos.ts'

export const CONTEUDOS: Record<Idioma, Conteudo> = { pt, en }

export interface ValorIdioma {
  idioma: Idioma
  textos: Conteudo
  trocarIdioma: (idioma: Idioma) => void
}

export const ContextoIdioma = createContext<ValorIdioma | null>(null)
