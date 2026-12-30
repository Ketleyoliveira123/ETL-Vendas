import { useState } from 'react'

import { Secao } from '../componentes/Secao.tsx'
import { AreaFluxo } from '../cena/AreaFluxo.tsx'
import { useConsultaMidia, useMovimentoReduzido } from '../cena/ganchos.ts'
import { ETAPAS, type IdEtapa, type IdFase, type Topico } from '../conteudo/tipos.ts'
import { useIdioma } from '../idioma/useIdioma.ts'
import { PASSOS, passoDoAlvo, type IdPasso } from '../rolagem/narrativa.ts'
import { idDoPasso, useNarrativa } from '../rolagem/useNarrativa.ts'
import estilos from './narrativa.module.css'

/** Telas largas: palco imersivo à direita do texto. Abaixo disso, a cena fica fixa no alto. */
const CONSULTA_IMERSIVA = '(min-width: 60.0625rem)'
/** Linha que ativa os passos: perto do meio da tela; no celular, abaixo da cena fixa no alto. */
const ANCORA_LARGA = 0.55
const ANCORA_ESTREITA = 0.8

const ehEtapa = (id: IdPasso): id is IdEtapa => (ETAPAS as readonly string[]).includes(id)

/**
 * O fluxo completo, do upload ao painel, como narrativa por rolagem. É também a fonte
 * acessível do que a cena e o diagrama mostram: todo o texto está aqui, em HTML.
 *
 * - Conforme a pessoa rola, o passo que cruza a linha de ativação fica ativo, e a câmera
 *   percorre a cena até o elemento dele (o que ainda não foi alcançado fica apagado).
 * - O explorador (anterior / próximo) leva a qualquer passo por teclado, mouse ou toque.
 * - Um clique ou toque num elemento da cena leva ao passo dele.
 * - Sem a cena (movimento reduzido, sem WebGL, aparelho lento), o diagrama estático fica fixo
 *   no lugar dela e destaca o passo atual.
 */
export function Fluxo() {
  const { fluxo } = useIdioma().textos
  const larga = useConsultaMidia(CONSULTA_IMERSIVA)
  const reduzido = useMovimentoReduzido()
  const fracaoAncora = larga ? ANCORA_LARGA : ANCORA_ESTREITA
  const narrativa = useNarrativa(fracaoAncora)
  const [camada, setCamada] = useState<HTMLDivElement | null>(null)
  const [aviso, setAviso] = useState('')
  const ativo = narrativa?.ativo ?? null
  const total = PASSOS.length

  const topicoDo = (id: IdPasso): Topico => (ehEtapa(id) ? fluxo.etapas[id] : fluxo.fases[id as IdFase])
  const posicaoDe = (indice: number) =>
    fluxo.narrativa.posicao.replace('{atual}', String(indice + 1)).replace('{total}', String(total))

  /** Rola até o passo, deixando o topo dele logo acima da linha de ativação. */
  function irPara(indice: number) {
    const passo = PASSOS[indice]
    const elemento = passo && document.getElementById(idDoPasso(passo.id))
    if (!passo || !elemento) return
    const topo = elemento.getBoundingClientRect().top + window.scrollY - window.innerHeight * fracaoAncora + 2
    window.scrollTo({ top: topo, behavior: reduzido ? 'auto' : 'smooth' })
    // quem usa leitor de tela ouve para onde foi; o foco continua no botão
    setAviso(`${posicaoDe(indice)}: ${topicoDo(passo.id).titulo}`)
  }

  const noInicio = ativo === null || ativo === 0
  const noFim = ativo === total - 1

  return (
    <Secao id="fluxo" titulo={fluxo.titulo} introducao={fluxo.introducao}>
      <div className={estilos.narrativa}>
        <div className={estilos.palco}>
          {larga && <div ref={setCamada} className={estilos.camada} />}
          <div className={estilos.gradePalco}>
            <div className={estilos.colunaCena}>
              <AreaFluxo
                camada={larga ? camada : null}
                progresso={narrativa?.progresso ?? null}
                modoSelecao="avisar"
                aoSelecionar={(alvo) => {
                  if (alvo) irPara(passoDoAlvo(alvo))
                }}
              />
            </div>
            <nav className={estilos.explorador} aria-label={fluxo.narrativa.rotulo}>
              <p className={estilos.posicao}>
                {ativo === null ? (
                  fluxo.narrativa.inicio.replace('{total}', String(total))
                ) : (
                  <>
                    <span className={estilos.contador}>{posicaoDe(ativo)}</span>
                    <span className={estilos.tituloAtual}>{topicoDo(PASSOS[ativo]!.id).titulo}</span>
                  </>
                )}
              </p>
              <div className={estilos.botoes}>
                <button
                  type="button"
                  className={estilos.botao}
                  aria-disabled={noInicio || undefined}
                  onClick={() => {
                    if (!noInicio) irPara(ativo - 1)
                  }}
                >
                  <span aria-hidden="true">←</span>
                  <span className={estilos.rotuloBotao}>{fluxo.narrativa.anterior}</span>
                </button>
                <button
                  type="button"
                  className={estilos.botao}
                  aria-disabled={noFim || undefined}
                  onClick={() => {
                    if (!noFim) irPara(ativo === null ? 0 : ativo + 1)
                  }}
                >
                  <span className={estilos.rotuloBotao}>{fluxo.narrativa.proximo}</span>
                  <span aria-hidden="true">→</span>
                </button>
              </div>
              <p className="somente-leitor-de-tela" aria-live="polite">
                {aviso}
              </p>
            </nav>
          </div>
        </div>

        <ol className={estilos.passos}>
          {PASSOS.map((passo, i) => {
            const topico = topicoDo(passo.id)
            const etapa = ehEtapa(passo.id)
            return (
              <li
                key={passo.id}
                id={idDoPasso(passo.id)}
                className={estilos.passo}
                data-ativo={i === ativo || undefined}
                aria-current={i === ativo ? 'step' : undefined}
              >
                <p className={estilos.sobretitulo} aria-hidden="true">
                  <span className={estilos.numeroPasso}>{String(i + 1).padStart(2, '0')}</span>
                  {etapa && <span>{fluxo.rotuloEtapas}</span>}
                </p>
                <h3 className={estilos.tituloPasso}>
                  {topico.titulo}
                  {etapa && (
                    <>
                      {' '}
                      <code lang="pt-BR">{passo.id}</code>
                    </>
                  )}
                </h3>
                <p className={estilos.textoPasso}>{topico.descricao}</p>
              </li>
            )
          })}
        </ol>
      </div>
    </Secao>
  )
}
