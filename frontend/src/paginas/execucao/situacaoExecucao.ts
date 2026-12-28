/**
 * Leitura de uma execução (`GET /api/execucoes/{id}`) para a tela, a partir dos campos
 * estruturados da API (`docs/execucao-etl.md`, seções 1 e 3).
 *
 * A `etapa` só avança quando a anterior termina, e uma falha não a altera: numa execução
 * `falhou`, ela marca onde a execução parou.
 */
import { ErroApi, ErroConexao } from '../../api/client'
import { ETAPAS, type CodigoErroExecucao, type Etapa, type Execucao } from '../../api/tipos'
import type { DesfechoBusca } from '../../hooks/useRequisicao'
import type { TomAviso } from '../../componentes/estrutura/Aviso'
import type { TomSelo } from '../../componentes/estrutura/Selo'

/** Intervalo de acompanhamento enquanto processa. */
export const INTERVALO_PROCESSANDO_MS = 2_000
/** Interrompida: só muda com a recuperação (subida, pré-validação ou execução); consulta mais devagar. */
export const INTERVALO_INTERROMPIDA_MS = 10_000
/** Sem conexão: tenta de novo sem pressa, mantendo o último estado conhecido na tela. */
export const INTERVALO_SEM_CONEXAO_MS = 5_000

/** Quando consultar de novo; `null` = parar (execução terminada ou erro que não se resolve sozinho). */
export function intervaloDeAcompanhamento(desfecho: DesfechoBusca<Execucao>): number | null {
  if (desfecho.fase === 'sucesso') {
    if (desfecho.dados.estado !== 'processando') return null
    return desfecho.dados.interrompida ? INTERVALO_INTERROMPIDA_MS : INTERVALO_PROCESSANDO_MS
  }
  return desfecho.erro instanceof ErroConexao ? INTERVALO_SEM_CONEXAO_MS : null
}

export const ROTULO_ETAPA: Record<Etapa, string> = {
  limpeza: 'Limpeza',
  integracao: 'Integração',
  carga: 'Carga',
  validacao_staging: 'Validação de staging',
  backup: 'Backup',
  promocao: 'Promoção',
}

export type StatusEtapa = 'concluida' | 'em_andamento' | 'interrompida' | 'falhou' | 'pendente' | 'nao_executada'

export const TEXTO_STATUS_ETAPA: Record<StatusEtapa, string> = {
  concluida: 'Concluída',
  em_andamento: 'Em andamento',
  interrompida: 'Interrompida aqui',
  falhou: 'Parou aqui',
  pendente: 'Pendente',
  nao_executada: 'Não executada',
}

export function etapasDaExecucao(execucao: Execucao): { etapa: Etapa; rotulo: string; status: StatusEtapa }[] {
  const atual = ETAPAS.indexOf(execucao.etapa)
  return ETAPAS.map((etapa, i) => {
    let status: StatusEtapa
    if (execucao.estado === 'concluida' || i < atual) status = 'concluida'
    else if (i > atual) status = execucao.estado === 'falhou' ? 'nao_executada' : 'pendente'
    else if (execucao.estado === 'falhou') status = 'falhou'
    else status = execucao.interrompida ? 'interrompida' : 'em_andamento'
    return { etapa, rotulo: ROTULO_ETAPA[etapa], status }
  })
}

export interface ResumoExecucao {
  selo: { tom: TomSelo; texto: string }
  aviso: { tom: TomAviso; titulo: string; texto: string }
}

const FALHAS: Record<CodigoErroExecucao, string> = {
  falha_dados: 'Dados recusados',
  falha_tecnica: 'Falha técnica',
  falha_tecnica_banco_restaurado: 'Falha técnica, banco restaurado',
  falha_tecnica_intervencao_manual: 'Falha técnica, verificação manual necessária',
}

/** Selo e aviso principal. Falha nunca aparece como sucesso. */
export function resumoDaExecucao(execucao: Execucao): ResumoExecucao {
  if (execucao.estado === 'concluida') {
    return {
      selo: { tom: 'sucesso', texto: 'Concluída' },
      aviso: {
        tom: 'sucesso',
        titulo: 'Execução concluída',
        texto: 'O banco operacional foi atualizado com os dados deste upload.',
      },
    }
  }
  if (execucao.estado === 'falhou') {
    const titulo = execucao.codigo_erro ? FALHAS[execucao.codigo_erro] : 'A execução falhou'
    return {
      selo: { tom: 'erro', texto: 'Falhou' },
      aviso: { tom: 'erro', titulo, texto: execucao.mensagem ?? 'A execução não foi concluída.' },
    }
  }
  if (execucao.interrompida) {
    return {
      selo: { tom: 'alerta', texto: 'Interrompida' },
      aviso: {
        tom: 'alerta',
        titulo: 'Execução interrompida',
        texto:
          'O processo que executava parou. A execução aguarda a recuperação, que acontece na próxima subida do servidor ou na próxima pré-validação ou execução. O resultado aparece aqui.',
      },
    }
  }
  return {
    selo: { tom: 'andamento', texto: 'Processando' },
    aviso: {
      tom: 'info',
      titulo: 'Execução em andamento',
      texto: 'Esta página se atualiza sozinha a cada 2 segundos enquanto a execução processa.',
    },
  }
}

/** true para 404 da execução (id inexistente ou fora do formato). */
export function naoEncontrada(erro: unknown): boolean {
  return erro instanceof ErroApi && erro.codigo === 'execucao_nao_encontrada'
}
