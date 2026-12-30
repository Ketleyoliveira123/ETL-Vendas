import type { IdAlvo } from '../cena/alvos.ts'
import { ETAPAS } from '../conteudo/tipos.ts'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './FluxoEstatico.module.css'

/**
 * Diagrama do fluxo em HTML e CSS, sem WebGL. É decorativo (aria-hidden): o mesmo conteúdo
 * está, completo e acessível, na seção "Fluxo". É o fallback obrigatório da cena 3D
 * (ver cena/AreaFluxo.tsx): movimento reduzido, sem WebGL, GPU fraca ou erro.
 */
export function FluxoEstatico({ foco = null }: { foco?: IdAlvo | null }) {
  const { textos } = useIdioma()
  const { diagrama, fluxo } = textos
  const classeNo = (alvo: IdAlvo, extra = '') =>
    `${estilos.no}${extra ? ` ${extra}` : ''}${alvo === foco ? ` ${estilos.emFoco}` : ''}`

  return (
    <div
      className={foco ? `${estilos.diagrama} ${estilos.comFoco}` : estilos.diagrama}
      aria-hidden="true"
      data-testid="fluxo-estatico"
    >
      <span className={classeNo('entrada')} data-alvo="entrada" data-em-foco={foco === 'entrada' || undefined}>
        <span className={estilos.marcador} />
        {diagrama.entrada}
      </span>
      <span className={estilos.no}>
        <span className={estilos.marcador} />
        {diagrama.preValidacao}
      </span>
      <span className={estilos.grupo}>
        <span className={estilos.rotuloGrupo}>{fluxo.fases.execucao.titulo} · staging</span>
        {ETAPAS.map((etapa) => (
          <span
            key={etapa}
            className={classeNo(etapa, estilos.etapa)}
            data-etapa={etapa}
            data-em-foco={etapa === foco || undefined}
          >
            <span className={estilos.marcador} />
            {diagrama.etapas[etapa]}
          </span>
        ))}
      </span>
      <span className={classeNo('painel', estilos.destino)} data-alvo="painel" data-em-foco={foco === 'painel' || undefined}>
        <span className={estilos.marcador} />
        {diagrama.painel}
      </span>
    </div>
  )
}
