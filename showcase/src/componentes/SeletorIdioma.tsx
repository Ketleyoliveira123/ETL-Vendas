import { useState } from 'react'

import { IDIOMAS, type Idioma } from '../conteudo/tipos.ts'
import { CONTEUDOS } from '../idioma/contexto.ts'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './Cabecalho.module.css'

/**
 * Dois botões com aria-pressed, cada um com o nome do idioma escrito nele mesmo e com o
 * `lang` correspondente (o leitor de tela pronuncia "English" em inglês). Depois de uma
 * troca, uma região de status anuncia o novo idioma; o foco continua no botão.
 */
export function SeletorIdioma() {
  const { idioma, textos, trocarIdioma } = useIdioma()
  const [trocou, setTrocou] = useState(false)

  function escolher(novo: Idioma) {
    if (novo === idioma) return
    trocarIdioma(novo)
    setTrocou(true)
  }

  return (
    <div className={estilos.idiomas} role="group" aria-label={textos.idioma.rotuloTroca}>
      {IDIOMAS.map((opcao) => (
        <button
          key={opcao}
          type="button"
          lang={CONTEUDOS[opcao].idioma.html}
          className={estilos.botaoIdioma}
          aria-pressed={opcao === idioma}
          onClick={() => escolher(opcao)}
        >
          {CONTEUDOS[opcao].idioma.nome}
        </button>
      ))}
      <p role="status" className="somente-leitor-de-tela">
        {trocou ? textos.idioma.anuncioTroca : ''}
      </p>
    </div>
  )
}
