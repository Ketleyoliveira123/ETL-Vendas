import type { Etapa } from '../../api/tipos'
import { TEXTO_STATUS_ETAPA, type StatusEtapa } from '../../paginas/execucao/situacaoExecucao'
import estilos from './Etapas.module.css'

const ICONE: Record<StatusEtapa, string> = {
  concluida: '✓',
  em_andamento: '◌',
  interrompida: '!',
  falhou: '×',
  pendente: '',
  nao_executada: '–',
}

interface Props {
  etapas: { etapa: Etapa; rotulo: string; status: StatusEtapa }[]
}

/** As seis etapas reais, cada uma com número, ícone e estado em texto. */
export function Etapas({ etapas }: Props) {
  return (
    <ol className={estilos.etapas} aria-label="Etapas da execução">
      {etapas.map(({ etapa, rotulo, status }, i) => (
        <li
          key={etapa}
          className={estilos.etapa}
          data-status={status}
          aria-current={status === 'em_andamento' || status === 'interrompida' ? 'step' : undefined}
        >
          <span className={estilos.marcador} aria-hidden="true">
            {ICONE[status] || i + 1}
          </span>
          <span className={estilos.textos}>
            <span className={estilos.rotulo}>{rotulo}</span>
            <span className={estilos.status}>{TEXTO_STATUS_ETAPA[status]}</span>
          </span>
        </li>
      ))}
    </ol>
  )
}
