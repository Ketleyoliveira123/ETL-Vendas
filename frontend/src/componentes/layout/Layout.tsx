import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, Outlet, useLocation } from 'react-router'

import { BarraLateral } from './BarraLateral'
import { IconeFechar, IconeMarca, IconeMenu } from './Icones'
import estilos from './Layout.module.css'

const ID_BARRA = 'barra-lateral'
const ID_CONTEUDO = 'conteudo'

/**
 * Estrutura de todas as páginas: barra lateral fixa no desktop; no celular, barra
 * superior com o botão que abre a barra lateral como gaveta (Esc ou o fundo fecham).
 *
 * Foco na gaveta: aberta, o conteúdo atrás fica `inert` (o Tab não chega ao que o fundo
 * cobre). Ao fechar, o foco não se perde dentro da gaveta escondida: volta ao botão do menu
 * (Esc, fundo, botão) ou vai para o título da nova página (escolha de um módulo).
 *
 * Troca de página: o foco vai para o título (`h1`) da nova página, para o leitor de tela
 * anunciar onde a pessoa chegou (numa SPA, só o título da aba mudaria). O redirecionamento
 * da raiz para o Painel, na abertura, não conta como troca.
 */
function focarTitulo(conteudo: HTMLElement | null) {
  const titulo = conteudo?.querySelector<HTMLElement>('h1')
  ;(titulo ?? conteudo)?.focus()
}

export function Layout() {
  const [aberta, setAberta] = useState(false)
  const botaoMenu = useRef<HTMLButtonElement>(null)
  const conteudo = useRef<HTMLElement>(null)
  // para onde o foco vai depois que a gaveta fechar (aplicado num efeito, já sem `inert`)
  const focoAoFechar = useRef<'menu' | 'conteudo' | null>(null)
  const { pathname } = useLocation()
  const caminhoAnterior = useRef(pathname)

  const fecharPara = useCallback((destino: 'menu' | 'conteudo') => {
    focoAoFechar.current = destino
    setAberta(false)
  }, [])
  // no desktop a gaveta está sempre fechada: o foco fica no link escolhido
  const aoNavegar = useCallback(() => {
    if (aberta) fecharPara('conteudo')
  }, [aberta, fecharPara])

  useEffect(() => {
    if (aberta) return
    const destino = focoAoFechar.current
    focoAoFechar.current = null
    if (destino === 'menu') botaoMenu.current?.focus()
    else if (destino === 'conteudo') focarTitulo(conteudo.current)
  }, [aberta])

  useEffect(() => {
    const anterior = caminhoAnterior.current
    if (anterior === pathname) return
    caminhoAnterior.current = pathname
    if (anterior !== '/') focarTitulo(conteudo.current)
  }, [pathname])

  useEffect(() => {
    if (!aberta) return
    const aoTeclar = (evento: KeyboardEvent) => {
      if (evento.key === 'Escape') fecharPara('menu')
    }
    window.addEventListener('keydown', aoTeclar)
    return () => window.removeEventListener('keydown', aoTeclar)
  }, [aberta, fecharPara])

  return (
    <div className={estilos.aplicacao}>
      {/* com a gaveta aberta o conteúdo está inerte: o atalho não levaria a lugar nenhum */}
      {!aberta && (
        <a href={`#${ID_CONTEUDO}`} className={estilos.pular}>
          Pular para o conteúdo
        </a>
      )}

      <header className={estilos.barraSuperior}>
        <button
          ref={botaoMenu}
          type="button"
          className={estilos.botaoMenu}
          aria-expanded={aberta}
          aria-controls={ID_BARRA}
          onClick={() => (aberta ? fecharPara('menu') : setAberta(true))}
        >
          {aberta ? <IconeFechar /> : <IconeMenu />}
          <span className="somente-leitor-de-tela">{aberta ? 'Fechar menu' : 'Abrir menu'}</span>
        </button>
        <Link to="/painel" className={estilos.marca}>
          <IconeMarca className={estilos.iconeMarca} />
          SalesFlow
        </Link>
      </header>

      <BarraLateral id={ID_BARRA} aberta={aberta} aoNavegar={aoNavegar} />
      {aberta && <div className={estilos.fundo} onClick={() => fecharPara('menu')} aria-hidden="true" />}

      <main ref={conteudo} id={ID_CONTEUDO} className={estilos.conteudo} tabIndex={-1} inert={aberta}>
        <Outlet />
      </main>
    </div>
  )
}
