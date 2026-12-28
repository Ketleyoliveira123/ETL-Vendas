import { useContext } from 'react'

import { ContextoIdioma, type ValorIdioma } from './contexto.ts'

export function useIdioma(): ValorIdioma {
  const valor = useContext(ContextoIdioma)
  if (!valor) throw new Error('useIdioma precisa estar dentro de <ProvedorIdioma>')
  return valor
}
