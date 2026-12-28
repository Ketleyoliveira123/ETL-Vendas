import { SECOES } from '../conteudo/tipos.ts'
import { useIdioma } from '../idioma/useIdioma.ts'
import estilos from './Cabecalho.module.css'
import { SeletorIdioma } from './SeletorIdioma.tsx'

export function Cabecalho() {
  const { textos } = useIdioma()

  return (
    <header className={estilos.cabecalho}>
      <a className={estilos.pular} href="#conteudo">
        {textos.navegacao.pularParaConteudo}
      </a>
      <div className={estilos.barra}>
        <a className={estilos.marca} href="#topo" aria-label={textos.navegacao.marca}>
          <span className={estilos.simbolo} aria-hidden="true" />
          SalesFlow
        </a>
        <nav className={estilos.navegacao} aria-label={textos.navegacao.rotulo}>
          <ul>
            {SECOES.map((id) => (
              <li key={id}>
                <a href={`#${id}`}>{textos.navegacao.secoes[id]}</a>
              </li>
            ))}
          </ul>
        </nav>
        <SeletorIdioma />
      </div>
    </header>
  )
}
