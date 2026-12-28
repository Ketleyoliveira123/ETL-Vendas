/**
 * O que cada falha de `GET /api/consultas/painel` significa para quem usa a tela.
 * Os códigos e o comportamento esperado vêm de `docs/consultas-api.md`, seção 4.
 *
 * Indisponibilidade nunca vira valor zerado: zeros só aparecem quando a API responde 200
 * com zeros (banco operacional existente e sem vendas).
 */
import { ErroApi, ErroConexao } from '../../api/client'

export type TipoSituacao =
  /** Ainda não há banco operacional: estado vazio, convite para a Carga de dados. */
  | 'sem_dados'
  /** Indisponibilidade passageira, com `Retry-After`: a tela tenta de novo sozinha. */
  | 'temporaria'
  /** Falha que não se resolve sozinha (repetir só por ação de quem usa). */
  | 'erro'

export interface Situacao {
  tipo: TipoSituacao
  titulo: string
  texto: string
}

export function situacaoDoErro(erro: unknown): Situacao {
  if (erro instanceof ErroConexao) {
    return {
      tipo: 'erro',
      titulo: erro.motivo === 'prazo_esgotado' ? 'O servidor demorou demais' : 'Sem conexão com o servidor',
      texto:
        erro.motivo === 'prazo_esgotado'
          ? 'A consulta passou do tempo limite. Tente novamente.'
          : 'Não foi possível falar com a API. Confira se ela está no ar e tente novamente.',
    }
  }
  if (!(erro instanceof ErroApi)) {
    return { tipo: 'erro', titulo: 'Não foi possível carregar o painel', texto: 'Ocorreu um erro inesperado.' }
  }

  switch (erro.codigo) {
    case 'operacional_ausente':
      return {
        tipo: 'sem_dados',
        titulo: 'Ainda não há dados',
        texto:
          'O banco operacional ainda não existe. Os indicadores aparecem depois da primeira execução do ETL concluída.',
      }
    case 'promocao_em_andamento':
      return {
        tipo: 'temporaria',
        titulo: 'Dados em atualização',
        texto: 'Uma execução do ETL está trocando o banco operacional neste momento.',
      }
    case 'recuperacao_pendente':
      return {
        tipo: 'erro',
        titulo: 'Recuperação pendente',
        texto:
          'Uma execução foi interrompida durante a troca do banco e aguarda recuperação. Os dados voltam depois da próxima subida do servidor ou da próxima pré-validação ou execução.',
      }
    case 'esquema_invalido':
      return {
        tipo: 'erro',
        titulo: 'Estrutura do banco inesperada',
        texto: 'O banco operacional não tem a estrutura esperada pelas consultas. Avise o responsável pela operação.',
      }
  }

  if (erro.retryAfterS !== null) {
    return { tipo: 'temporaria', titulo: 'Serviço ocupado', texto: erro.message }
  }
  return { tipo: 'erro', titulo: 'Não foi possível carregar o painel', texto: erro.message }
}
