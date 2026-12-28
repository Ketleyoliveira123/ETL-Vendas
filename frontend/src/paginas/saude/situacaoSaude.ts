/**
 * O que a rodada de saúde significa para quem usa a tela. Indisponibilidade nunca aparece
 * como sucesso, e o 503 vem sempre com a orientação de NÃO reiniciar a aplicação.
 */
import type { TomAviso } from '../../componentes/estrutura/Aviso'
import type { TomSelo } from '../../componentes/estrutura/Selo'
import { situacaoDaOperacao } from '../carga/situacaoOperacao'
import type { Parte, Prontidao, SituacaoSaude } from './dadosSaude'

export const NAO_REINICIAR =
  'Indisponibilidade não é motivo para reiniciar a aplicação: durante a troca do banco por uma execução do ETL ela é esperada e passa sozinha. Para saber se o processo está vivo, veja "Processo da API".'

export interface ResumoSaude {
  selo: { tom: TomSelo; texto: string }
  aviso: { tom: TomAviso; titulo: string; texto: string; orientacao?: string }
}

const INDISPONIVEL: Record<string, { tom: 'alerta' | 'erro'; titulo: string; texto?: string }> = {
  promocao_em_andamento: { tom: 'alerta', titulo: 'Banco em troca agora' },
  banco_ocupado: { tom: 'alerta', titulo: 'Banco ocupado no momento' },
  servico_indisponivel: { tom: 'alerta', titulo: 'Serviço indisponível no momento' },
  operacional_ausente: {
    tom: 'alerta',
    titulo: 'Ainda não há banco operacional',
    texto: 'As consultas ficam disponíveis depois da primeira execução do ETL concluída.',
  },
  recuperacao_pendente: { tom: 'erro', titulo: 'Recuperação pendente' },
  esquema_invalido: { tom: 'erro', titulo: 'Estrutura do banco inesperada' },
}

export function resumoDaProntidao(prontidao: Parte<Prontidao>): ResumoSaude {
  if (!prontidao.ok) {
    const s = situacaoDaOperacao(prontidao.erro)
    return {
      selo: { tom: 'erro', texto: 'Não consultada' },
      aviso: { tom: 'erro', titulo: `Prontidão não consultada: ${s.titulo.toLowerCase()}`, texto: s.texto },
    }
  }
  const p = prontidao.dados
  if (p.pronta) {
    return {
      selo: { tom: 'sucesso', texto: 'Pronta' },
      aviso: { tom: 'sucesso', titulo: 'Pronta para atender consultas', texto: 'As seis verificações passaram.' },
    }
  }
  const conhecido = INDISPONIVEL[p.codigo ?? '']
  const tom = conhecido?.tom ?? 'erro'
  return {
    selo: { tom, texto: 'Indisponível' },
    aviso: {
      tom,
      titulo: conhecido?.titulo ?? 'Indisponível',
      texto: conhecido?.texto ?? p.mensagem ?? 'A aplicação não pode atender consultas agora.',
      orientacao: NAO_REINICIAR,
    },
  }
}

export function seloDoPing(ping: SituacaoSaude['ping']): { tom: TomSelo; texto: string } {
  return ping.ok ? { tom: 'sucesso', texto: 'Respondendo' } : { tom: 'erro', texto: 'Sem resposta' }
}
