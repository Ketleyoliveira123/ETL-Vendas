import { useId } from 'react'

import type { TipoArquivo } from '../../api/tipos'
import { formatarTamanho } from '../../util/formatacao'
import estilos from './carga.module.css'

const ROTULO: Record<TipoArquivo, string> = { vendas: 'Vendas', clientes: 'Clientes', produtos: 'Produtos' }

interface Props {
  tipo: TipoArquivo
  arquivo: File | null
  problema?: string
  desabilitado: boolean
  aoEscolher: (tipo: TipoArquivo, arquivo: File | null) => void
}

/** Um campo de arquivo nativo (teclado e leitor de tela funcionam), com nome, tamanho e problema. */
export function SeletorArquivo({ tipo, arquivo, problema, desabilitado, aoEscolher }: Props) {
  const id = useId()
  const idDescricao = `${id}-descricao`
  return (
    <div className={estilos.seletor} data-problema={problema ? 'true' : undefined}>
      <label htmlFor={id} className={estilos.rotuloSeletor}>
        {ROTULO[tipo]} <span className={estilos.nomeTecnico}>({tipo}.csv)</span>
      </label>
      <input
        id={id}
        type="file"
        accept=".csv,text/csv"
        disabled={desabilitado}
        aria-describedby={idDescricao}
        aria-invalid={problema ? true : undefined}
        className={estilos.campoArquivo}
        onChange={(evento) => aoEscolher(tipo, evento.currentTarget.files?.[0] ?? null)}
      />
      <p id={idDescricao} className={estilos.descricaoSeletor}>
        {arquivo ? (
          <>
            <span className={estilos.nomeArquivo}>{arquivo.name}</span> · {formatarTamanho(arquivo.size)}
          </>
        ) : (
          'Nenhum arquivo escolhido.'
        )}
        {problema && (
          <span className={estilos.problema}>
            <span aria-hidden="true">× </span>
            {problema}
          </span>
        )}
      </p>
    </div>
  )
}
