import { Secao } from '../componentes/Secao.tsx'
import { QUALIDADE } from '../conteudo/dados.ts'
import { formatarNumero } from '../conteudo/formatacao.ts'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './secoes.module.css'

export function Qualidade() {
  const { textos } = useIdioma()
  const { qualidade } = textos
  const locale = textos.idioma.locale

  const numeros = [
    { valor: QUALIDADE.testesEtlApi, rotulo: qualidade.testesEtlApi },
    { valor: QUALIDADE.testesFrontend, rotulo: qualidade.testesFrontend },
    {
      valor: QUALIDADE.execucoesUvicorn,
      rotulo: qualidade.execucoesUvicorn,
      detalhe: qualidade.detalheUvicorn(formatarNumero(QUALIDADE.respostasUvicorn, locale)),
    },
    { valor: QUALIDADE.violacoesAxe, rotulo: qualidade.violacoesAxe },
  ]

  return (
    <Secao id="qualidade" titulo={qualidade.titulo} introducao={qualidade.introducao}>
      <dl className={estilos.numeros}>
        {numeros.map(({ valor, rotulo, detalhe }) => (
          <div key={rotulo} className={estilos.numero4}>
            <dt>
              {rotulo}
              {detalhe && <span className={estilos.detalhe}>{detalhe}</span>}
            </dt>
            <dd>{formatarNumero(valor, locale)}</dd>
          </div>
        ))}
      </dl>
      <p className={estilos.nota}>{qualidade.mutacao}</p>
    </Secao>
  )
}
