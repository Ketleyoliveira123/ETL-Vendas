import { ETAPAS } from '../conteudo/tipos.ts'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './FluxoEstatico.module.css'

/**
 * Diagrama do fluxo em HTML e CSS, sem WebGL. É decorativo (aria-hidden): o mesmo conteúdo
 * está, completo e acessível, na seção "Fluxo". Na SC.2 a cena 3D ocupa este lugar quando o
 * aparelho aguenta, e este diagrama continua como fallback obrigatório (movimento reduzido,
 * sem WebGL, GPU fraca).
 */
export function FluxoEstatico() {
  const { textos } = useIdioma()
  const { diagrama, fluxo } = textos

  return (
    <div className={estilos.diagrama} aria-hidden="true" data-testid="fluxo-estatico">
      <span className={estilos.no}>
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
          <span key={etapa} className={`${estilos.no} ${estilos.etapa}`}>
            <span className={estilos.marcador} />
            {diagrama.etapas[etapa]}
          </span>
        ))}
      </span>
      <span className={`${estilos.no} ${estilos.destino}`}>
        <span className={estilos.marcador} />
        {diagrama.painel}
      </span>
    </div>
  )
}
