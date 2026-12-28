import type { Verificacao } from '../../api/tipos'
import { ROTULO_VERIFICACAO } from '../../paginas/saude/dadosSaude'
import { Selo, type TomSelo } from '../estrutura/Selo'
import estilos from './saude.module.css'

/** Estado de cada verificação, com ícone e texto (nunca só a cor). */
const SELO: Record<Verificacao['status'], { tom: TomSelo; texto: string }> = {
  ok: { tom: 'sucesso', texto: 'Aprovada' },
  falhou: { tom: 'erro', texto: 'Falhou' },
  // não realizada: neutra, nunca parecida com aprovada
  nao_verificado: { tom: 'neutro', texto: 'Não verificada' },
}

/** As seis verificações de prontidão, na ordem em que a API as faz. */
export function ListaVerificacoes({ verificacoes }: { verificacoes: Verificacao[] }) {
  return (
    <ol className={estilos.verificacoes} aria-label="Verificações de prontidão">
      {verificacoes.map((v, i) => (
        <li key={v.nome} className={estilos.verificacao} data-status={v.status}>
          <span className={estilos.ordem} aria-hidden="true">
            {i + 1}
          </span>
          <span className={estilos.nome}>
            {ROTULO_VERIFICACAO[v.nome]}
            <span className={estilos.tecnico}>{v.nome}</span>
          </span>
          <span className={estilos.resultado}>
            <Selo {...SELO[v.status]} />
            {v.codigo && <span className={estilos.codigo}>código {v.codigo}</span>}
          </span>
        </li>
      ))}
    </ol>
  )
}
