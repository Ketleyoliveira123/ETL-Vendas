import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'

import type { Idioma } from '../conteudo/tipos.ts'
import { CONTEUDOS, ContextoIdioma } from './contexto.ts'
import { guardarIdioma, idiomaInicial } from './preferencia.ts'

/**
 * Guarda o idioma da página e sincroniza o documento com ele: `<html lang>`, título e
 * descrição. O `lang` correto faz o leitor de tela trocar a voz e a pronúncia.
 */
export function ProvedorIdioma({ children }: { children: ReactNode }) {
  const [idioma, setIdioma] = useState<Idioma>(idiomaInicial)
  const textos = CONTEUDOS[idioma]

  useEffect(() => {
    document.documentElement.lang = textos.idioma.html
    document.title = textos.meta.titulo
    document.querySelector('meta[name="description"]')?.setAttribute('content', textos.meta.descricao)
  }, [textos])

  const trocarIdioma = useCallback((novo: Idioma) => {
    setIdioma(novo)
    guardarIdioma(novo)
  }, [])

  const valor = useMemo(() => ({ idioma, textos, trocarIdioma }), [idioma, textos, trocarIdioma])

  return <ContextoIdioma.Provider value={valor}>{children}</ContextoIdioma.Provider>
}
