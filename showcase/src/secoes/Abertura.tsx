import { FluxoEstatico } from '../componentes/FluxoEstatico.tsx'
import { API, QUALIDADE } from '../conteudo/dados.ts'
import { formatarNumero } from '../conteudo/formatacao.ts'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './secoes.module.css'

export function Abertura() {
  const { textos } = useIdioma()
  const { abertura } = textos
  const locale = textos.idioma.locale

  const destaques = [
    { valor: formatarNumero(API.etapas, locale), rotulo: abertura.destaques.etapas },
    { valor: formatarNumero(API.verificacoesSaude, locale), rotulo: abertura.destaques.verificacoes },
    { valor: formatarNumero(QUALIDADE.testesEtlApi, locale), rotulo: abertura.destaques.testes },
  ]

  return (
    <section id="topo" className={estilos.abertura} aria-labelledby="topo-titulo">
      <div className={estilos.aberturaTexto}>
        <p className={estilos.selo}>{abertura.selo}</p>
        <h1 id="topo-titulo" className={estilos.tituloPrincipal}>
          {abertura.titulo} <span className={estilos.destaque}>{abertura.tituloDestaque}</span>
        </h1>
        <p className={estilos.subtitulo}>{abertura.subtitulo}</p>
        <div className={estilos.acoes}>
          <a className={estilos.acaoPrincipal} href="#fluxo">
            {abertura.acaoPrincipal}
          </a>
          <a className={estilos.acaoSecundaria} href="#garantias">
            {abertura.acaoSecundaria}
          </a>
        </div>
        <dl className={estilos.destaques}>
          {destaques.map(({ valor, rotulo }) => (
            <div key={rotulo}>
              <dt>{rotulo}</dt>
              <dd>{valor}</dd>
            </div>
          ))}
        </dl>
      </div>
      <div className={estilos.aberturaVisual}>
        <FluxoEstatico />
      </div>
    </section>
  )
}
