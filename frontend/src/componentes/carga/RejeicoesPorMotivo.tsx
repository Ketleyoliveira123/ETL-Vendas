import { formatarInteiro } from '../../util/formatacao'
import estilos from './carga.module.css'

/** Linhas rejeitadas por motivo, na ordem que a API devolve. */
export function RejeicoesPorMotivo({ rejeicoes }: { rejeicoes: Record<string, number> }) {
  const linhas = Object.entries(rejeicoes)
  if (linhas.length === 0) return <p className={estilos.nota}>Nenhuma linha foi rejeitada.</p>
  return (
    <table className={estilos.tabela}>
      <caption className={estilos.subtitulo}>Rejeições por motivo</caption>
      <thead>
        <tr>
          <th scope="col">Motivo</th>
          <th scope="col" className={estilos.numero}>
            Linhas
          </th>
        </tr>
      </thead>
      <tbody>
        {linhas.map(([motivo, quantidade]) => (
          <tr key={motivo}>
            <td>{motivo}</td>
            <td className={estilos.numero}>{formatarInteiro(quantidade)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
