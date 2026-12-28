import { Secao } from '../componentes/Secao.tsx'
import { EXEMPLO } from '../conteudo/dados.ts'
import { formatarMoeda, formatarNumero } from '../conteudo/formatacao.ts'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './secoes.module.css'

/** Resultados da execução com os dados de exemplo, sempre identificados como tal. */
export function Resultados() {
  const { textos } = useIdioma()
  const { resultados } = textos
  const locale = textos.idioma.locale
  const maior = EXEMPLO.cidades[0].valor

  const entrada = [
    { valor: EXEMPLO.lidas, rotulo: resultados.entrada.lidas },
    { valor: EXEMPLO.rejeitadas, rotulo: resultados.entrada.rejeitadas },
    { valor: EXEMPLO.corrigidas, rotulo: resultados.entrada.corrigidas },
    { valor: EXEMPLO.processadas, rotulo: resultados.entrada.processadas },
  ]

  return (
    <Secao id="resultados" titulo={resultados.titulo}>
      <p className={estilos.aviso}>
        <strong>{resultados.avisoRotulo}:</strong> {resultados.aviso}
      </p>

      <dl className={estilos.numeros}>
        {entrada.map(({ valor, rotulo }) => (
          <div key={rotulo} className={estilos.numero4}>
            <dt>{rotulo}</dt>
            <dd>{formatarNumero(valor, locale)}</dd>
          </div>
        ))}
      </dl>
      <p className={estilos.nota}>{resultados.detalheRejeicoes}</p>

      <div className={estilos.resultadosGrade}>
        <dl className={estilos.indicadores}>
          <div>
            <dt>{resultados.faturamento}</dt>
            <dd>{formatarMoeda(EXEMPLO.faturamento, locale)}</dd>
          </div>
          <div>
            <dt>{resultados.cidadeLider}</dt>
            <dd>
              {EXEMPLO.cidades[0].cidade} <span>{formatarMoeda(maior, locale)}</span>
            </dd>
          </div>
          <div>
            <dt>{resultados.produtoLider}</dt>
            <dd>
              {resultados.produtoLiderNome}{' '}
              <span>{resultados.unidades(formatarNumero(EXEMPLO.produtoLiderUnidades, locale))}</span>
            </dd>
          </div>
        </dl>

        <figure className={estilos.cidades} aria-labelledby="resultados-cidades">
          <figcaption id="resultados-cidades" className={estilos.tituloItem}>
            {resultados.tituloCidades}
          </figcaption>
          <ol>
            {EXEMPLO.cidades.map(({ cidade, valor }) => (
              <li key={cidade}>
                <span className={estilos.cidadeNome}>{cidade}</span>
                <span className={estilos.cidadeValor}>{formatarMoeda(valor, locale)}</span>
                <span
                  className={estilos.barra}
                  style={{ inlineSize: `${(valor / maior) * 100}%` }}
                  aria-hidden="true"
                />
              </li>
            ))}
          </ol>
        </figure>
      </div>
    </Secao>
  )
}
