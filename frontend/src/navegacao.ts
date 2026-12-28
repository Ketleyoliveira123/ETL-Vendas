/**
 * Os módulos da barra lateral: somente os que têm rotas reais na API.
 * `prefixos`: caminhos que também marcam o módulo como ativo (a página de uma execução
 * pertence à Carga de dados).
 */
export type IdModulo = 'painel' | 'carga' | 'saude'

export interface Modulo {
  id: IdModulo
  rotulo: string
  caminho: string
  prefixos: string[]
}

export const MODULOS: Modulo[] = [
  { id: 'painel', rotulo: 'Painel', caminho: '/painel', prefixos: ['/painel'] },
  { id: 'carga', rotulo: 'Carga de dados', caminho: '/carga', prefixos: ['/carga', '/execucoes'] },
  { id: 'saude', rotulo: 'Saúde', caminho: '/saude', prefixos: ['/saude'] },
]

/** O módulo ativo para um caminho (ou `undefined`, ex.: página não encontrada). */
export function moduloAtivo(caminho: string): Modulo | undefined {
  return MODULOS.find((m) => m.prefixos.some((p) => caminho === p || caminho.startsWith(`${p}/`)))
}
