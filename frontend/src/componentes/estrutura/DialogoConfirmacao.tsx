import { useEffect, useId, useRef, type ReactNode } from 'react'

import { Botao } from './Botao'
import estilos from './DialogoConfirmacao.module.css'

interface Props {
  titulo: string
  children: ReactNode
  rotuloConfirmar: string
  rotuloCancelar: string
  aoConfirmar: () => void
  /** Cancelar, Esc ou clique fora da caixa. */
  aoCancelar: () => void
}

/**
 * Pedido de confirmação num `<dialog>` nativo, aberto como modal: o navegador deixa o
 * resto da página inerte, prende o Tab na caixa e trata o Esc.
 *
 * Só existe enquanto está aberto (quem usa monta e desmonta). O foco começa em "cancelar"
 * (a opção segura) e, ao fechar, volta para onde estava antes de abrir.
 */
export function DialogoConfirmacao({ titulo, children, rotuloConfirmar, rotuloCancelar, aoConfirmar, aoCancelar }: Props) {
  const dialogo = useRef<HTMLDialogElement>(null)
  const cancelar = useRef<HTMLButtonElement>(null)
  const idTitulo = useId()
  const idTexto = useId()

  useEffect(() => {
    const elemento = dialogo.current
    const anterior = document.activeElement instanceof HTMLElement ? document.activeElement : null
    if (elemento && !elemento.open) elemento.showModal()
    cancelar.current?.focus()
    return () => {
      if (elemento?.open) elemento.close()
      if (anterior?.isConnected) anterior.focus()
    }
  }, [])

  return (
    <dialog
      ref={dialogo}
      className={estilos.dialogo}
      aria-labelledby={idTitulo}
      aria-describedby={idTexto}
      onCancel={(evento) => {
        // Esc: quem decide é o componente pai (que desmonta o diálogo)
        evento.preventDefault()
        aoCancelar()
      }}
      onClick={(evento) => {
        // clique no fundo (fora da caixa): o alvo é o próprio <dialog>
        if (evento.target === evento.currentTarget) aoCancelar()
      }}
    >
      <div className={estilos.caixa}>
        <h2 id={idTitulo} className={estilos.titulo}>
          {titulo}
        </h2>
        <div id={idTexto} className={estilos.texto}>
          {children}
        </div>
        <div className={estilos.acoes}>
          <Botao ref={cancelar} onClick={aoCancelar}>
            {rotuloCancelar}
          </Botao>
          <Botao variante="principal" onClick={aoConfirmar}>
            {rotuloConfirmar}
          </Botao>
        </div>
      </div>
    </dialog>
  )
}
