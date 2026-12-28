import { Secao } from '../componentes/Secao.tsx'
import { ETAPAS, FASES } from '../conteudo/tipos.ts'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './secoes.module.css'

/** O fluxo completo em HTML: é a fonte acessível do que o diagrama (e, na SC.2, a cena 3D) mostra. */
export function Fluxo() {
  const { fluxo } = useIdioma().textos

  return (
    <Secao id="fluxo" titulo={fluxo.titulo} introducao={fluxo.introducao}>
      <ol className={estilos.fases}>
        {FASES.map((fase) => (
          <li key={fase} className={estilos.fase}>
            <h3 className={estilos.tituloFase}>{fluxo.fases[fase].titulo}</h3>
            <p className={estilos.textoSuave}>{fluxo.fases[fase].descricao}</p>
            {fase === 'execucao' && (
              <ol className={estilos.etapas} aria-label={fluxo.rotuloEtapas}>
                {ETAPAS.map((etapa) => (
                  <li key={etapa} className={estilos.etapa}>
                    <h4 className={estilos.tituloEtapa}>
                      {fluxo.etapas[etapa].titulo} <code lang="pt-BR">{etapa}</code>
                    </h4>
                    <p className={estilos.textoSuave}>{fluxo.etapas[etapa].descricao}</p>
                  </li>
                ))}
              </ol>
            )}
          </li>
        ))}
      </ol>
    </Secao>
  )
}
