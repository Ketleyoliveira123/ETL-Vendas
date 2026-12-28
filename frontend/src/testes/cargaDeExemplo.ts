/** Uploads e execuções sintéticos no formato da API, para os testes. */
import type { Execucao, Upload } from '../api/tipos'

export const ID_UPLOAD = 'u-123'
export const ID_EXECUCAO = 'e-456'

export function uploadDeExemplo(sobrescrever: Partial<Upload> = {}): Upload {
  return {
    id: ID_UPLOAD,
    estado: 'recebida',
    criado_em: '2026-12-28T12:00:00Z',
    arquivos: [
      { tipo: 'vendas', nome_original: 'vendas.csv', tamanho_bytes: 2048, sha256: 'a'.repeat(64) },
      { tipo: 'clientes', nome_original: 'clientes.csv', tamanho_bytes: 1024, sha256: 'b'.repeat(64) },
      { tipo: 'produtos', nome_original: 'produtos.csv', tamanho_bytes: 512, sha256: 'c'.repeat(64) },
    ],
    ...sobrescrever,
  }
}

export function uploadPreValidado(sobrescrever: Partial<Upload> = {}): Upload {
  return uploadDeExemplo({
    estado: 'pre_validada',
    pre_validado_em: '2026-12-28T12:01:00Z',
    pre_lidas: 30,
    pre_aprovadas: 27,
    pre_rejeitadas: 3,
    ...sobrescrever,
  })
}

export function execucaoDeExemplo(sobrescrever: Partial<Execucao> = {}): Execucao {
  return {
    id: ID_EXECUCAO,
    upload_id: ID_UPLOAD,
    estado: 'processando',
    etapa: 'limpeza',
    iniciado_em: '2026-12-28T12:02:00Z',
    atualizado_em: '2026-12-28T12:02:05Z',
    interrompida: false,
    ...sobrescrever,
  }
}

/** Arquivo sintético com o tamanho informado (sem alocar o conteúdo). */
export function arquivo(nome: string, tamanho = 10): File {
  const f = new File(['x'], nome, { type: 'text/csv' })
  Object.defineProperty(f, 'size', { value: tamanho })
  return f
}
