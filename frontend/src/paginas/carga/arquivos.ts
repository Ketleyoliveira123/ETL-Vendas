/**
 * Conferência dos arquivos no navegador, antes do envio. Espelha as regras da API
 * (`api/upload.py` e `api/routers/uploads.py`) só para avisar cedo; a API continua sendo
 * a autoridade e recusa por conta própria o que passar daqui.
 */
import { TIPOS_ARQUIVO, type TipoArquivo } from '../../api/tipos'

const MIB = 1024 * 1024
/** `LIMITE_ARQUIVO` da API: 50 MiB por arquivo. */
export const LIMITE_ARQUIVO_BYTES = 50 * MIB
/** `LimitesUpload.corpo_total` da API: 160 MiB no corpo inteiro do envio. */
export const LIMITE_TOTAL_BYTES = 160 * MIB
/** `TAMANHO_MAXIMO_NOME` da API. */
export const TAMANHO_MAXIMO_NOME = 255

/** Nome de cada arquivo na tela (o mesmo no seletor e na tabela do upload). */
export const ROTULO_ARQUIVO: Record<TipoArquivo, string> = { vendas: 'Vendas', clientes: 'Clientes', produtos: 'Produtos' }

export type Selecao = Record<TipoArquivo, File | null>

export const SELECAO_VAZIA: Selecao = { vendas: null, clientes: null, produtos: null }

/** O problema de um arquivo, ou `null` se ele pode ser enviado. */
export function problemaDoArquivo(arquivo: File): string | null {
  const nome = arquivo.name.trim()
  if (!nome.toLowerCase().endsWith('.csv') || nome.length <= 4) return 'O arquivo precisa ter a extensão .csv.'
  if (nome.length > TAMANHO_MAXIMO_NOME) return `O nome do arquivo passa de ${TAMANHO_MAXIMO_NOME} caracteres.`
  if (arquivo.size === 0) return 'O arquivo está vazio.'
  if (arquivo.size > LIMITE_ARQUIVO_BYTES) return 'O arquivo passa do limite de 50 MiB.'
  return null
}

export interface ConferenciaSelecao {
  /** Problema de cada arquivo escolhido. */
  porArquivo: Partial<Record<TipoArquivo, string>>
  faltando: TipoArquivo[]
  totalBytes: number
  /** Problema do conjunto (soma acima do limite total). */
  doConjunto: string | null
  podeEnviar: boolean
}

export function conferirSelecao(selecao: Selecao): ConferenciaSelecao {
  const porArquivo: Partial<Record<TipoArquivo, string>> = {}
  const faltando: TipoArquivo[] = []
  let totalBytes = 0
  for (const tipo of TIPOS_ARQUIVO) {
    const arquivo = selecao[tipo]
    if (!arquivo) {
      faltando.push(tipo)
      continue
    }
    totalBytes += arquivo.size
    const problema = problemaDoArquivo(arquivo)
    if (problema) porArquivo[tipo] = problema
  }
  // Com 3 arquivos de até 50 MiB a soma não chega a 160 MiB; a conferência fica como defesa.
  const doConjunto = totalBytes > LIMITE_TOTAL_BYTES ? 'Os três arquivos juntos passam do limite de 160 MiB.' : null
  const podeEnviar = faltando.length === 0 && Object.keys(porArquivo).length === 0 && doConjunto === null
  return { porArquivo, faltando, totalBytes, doConjunto, podeEnviar }
}
