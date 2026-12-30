import { useEffect, useRef } from 'react'

import { SECOES } from '../conteudo/tipos.ts'
import { useIdioma } from '../idioma/useIdioma.ts'
import { useItemAtivo } from '../rolagem/useItemAtivo.ts'
import estilos from './Cabecalho.module.css'
import { SeletorIdioma } from './SeletorIdioma.tsx'

export function Cabecalho() {
  const { textos } = useIdioma()
  const secaoAtiva = useItemAtivo(SECOES)
  const cabecalho = useRef<HTMLElement>(null)

  // publica a altura real (uma ou duas linhas, conforme a largura) para quem fica fixo logo
  // abaixo do cabeçalho, como o palco da narrativa na seção "Fluxo"
  useEffect(() => {
    const elemento = cabecalho.current
    if (!elemento || typeof ResizeObserver === 'undefined') return
    const raiz = document.documentElement
    const observador = new ResizeObserver(() => {
      raiz.style.setProperty('--altura-cabecalho-real', `${elemento.getBoundingClientRect().height}px`)
    })
    observador.observe(elemento)
    return () => {
      observador.disconnect()
      raiz.style.removeProperty('--altura-cabecalho-real')
    }
  }, [])

  return (
    <header ref={cabecalho} className={estilos.cabecalho}>
      <a className={estilos.pular} href="#conteudo">
        {textos.navegacao.pularParaConteudo}
      </a>
      <div className={estilos.barra}>
        <a className={estilos.marca} href="#topo" aria-label={textos.navegacao.marca}>
          <span className={estilos.simbolo} aria-hidden="true" />
          SalesFlow
        </a>
        <nav className={estilos.navegacao} aria-label={textos.navegacao.rotulo}>
          <ul>
            {SECOES.map((id) => (
              <li key={id}>
                <a href={`#${id}`} aria-current={id === secaoAtiva ? 'location' : undefined}>
                  {textos.navegacao.secoes[id]}
                </a>
              </li>
            ))}
          </ul>
        </nav>
        <SeletorIdioma />
      </div>
    </header>
  )
}
