import type { Ocorrencia } from '../../api/tipos'
import { formatarInteiro } from '../../util/formatacao'
import estilos from './carga.module.css'

function local(o: Ocorrencia): string | null {
  if (o.arquivo && typeof o.linha === 'number') return `${o.arquivo}, linha ${formatarInteiro(o.linha)}`
  if (o.arquivo) return o.arquivo
  if (typeof o.linha === 'number') return `linha ${formatarInteiro(o.linha)}`
  return null
}

/** Erros ou avisos da pré-validação, com o arquivo e a linha quando a API informa. */
export function ListaOcorrencias({ titulo, itens }: { titulo: string; itens: Ocorrencia[] }) {
  if (itens.length === 0) return null
  return (
    <div className={estilos.ocorrencias}>
      <h3 className={estilos.subtitulo}>
        {titulo} ({formatarInteiro(itens.length)})
      </h3>
      <ul className={estilos.listaOcorrencias}>
        {itens.map((o, i) => {
          const onde = local(o)
          return (
            <li key={`${o.codigo}-${i}`}>
              {onde && <span className={estilos.local}>{onde}: </span>}
              {o.mensagem}
            </li>
          )
        })}
      </ul>
    </div>
  )
}
