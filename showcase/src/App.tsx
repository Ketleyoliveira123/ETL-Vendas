import { Cabecalho } from './componentes/Cabecalho.tsx'
import { Rodape } from './componentes/Rodape.tsx'
import { useRevelarAoRolar } from './rolagem/useRevelarAoRolar.ts'
import { Abertura } from './secoes/Abertura.tsx'
import { Autora } from './secoes/Autora.tsx'
import { Fluxo } from './secoes/Fluxo.tsx'
import { Garantias } from './secoes/Garantias.tsx'
import { Problema } from './secoes/Problema.tsx'
import { Qualidade } from './secoes/Qualidade.tsx'
import { Resultados } from './secoes/Resultados.tsx'
import { Tecnologias } from './secoes/Tecnologias.tsx'

export function App() {
  useRevelarAoRolar()

  return (
    <>
      <Cabecalho />
      <main id="conteudo" tabIndex={-1}>
        <Abertura />
        <Problema />
        <Fluxo />
        <Garantias />
        <Resultados />
        <Qualidade />
        <Tecnologias />
        <Autora />
      </main>
      <Rodape />
    </>
  )
}
