/**
 * O que cada falha das ações de carga significa para quem usa a tela: envio
 * (`POST /api/uploads`), pré-validação e início da execução. Os códigos são os do
 * contrato real (`api/routers/uploads.py`, `api/routers/execucoes.py`,
 * `docs/execucao-etl.md`).
 *
 * A `mensagem` da API é segura por contrato (sem caminhos, exceções ou traceback) e é
 * mostrada como detalhe; o título e a orientação vêm daqui.
 */
import { ErroApi, ErroConexao } from '../../api/client'
import type { TomAviso } from '../../componentes/estrutura/Aviso'

export interface SituacaoOperacao {
  tom: TomAviso
  titulo: string
  texto: string
  /** Orientação adicional, quando há o que fazer. */
  orientacao?: string
}

const TEXTO_RETRY = (s: number | null) => (s !== null ? ` Tente de novo em ${s} s.` : '')

export function situacaoDaOperacao(erro: unknown): SituacaoOperacao {
  if (erro instanceof ErroConexao) {
    return erro.motivo === 'prazo_esgotado'
      ? {
          tom: 'erro',
          titulo: 'O servidor demorou demais para responder',
          texto: 'A operação pode ter terminado no servidor mesmo assim.',
          orientacao: 'Consulte a situação atual antes de tentar de novo.',
        }
      : {
          tom: 'erro',
          titulo: 'Sem conexão com o servidor',
          texto: 'Não foi possível falar com a API. Nada foi confirmado.',
          orientacao: 'Confira se a API está no ar e tente de novo.',
        }
  }
  if (!(erro instanceof ErroApi)) {
    return { tom: 'erro', titulo: 'Erro inesperado', texto: 'A operação não pôde ser concluída.' }
  }

  const texto = erro.message
  switch (erro.codigo) {
    case 'operacao_em_andamento':
      return {
        tom: 'alerta',
        titulo: 'Outra operação em andamento',
        texto,
        orientacao: `Só uma pré-validação ou execução acontece por vez.${TEXTO_RETRY(erro.retryAfterS)}`,
      }
    case 'arquivos_alterados':
      return {
        tom: 'erro',
        titulo: 'Arquivos alterados',
        texto,
        orientacao: 'Os arquivos guardados deste upload não conferem mais. Envie um novo upload.',
      }
    case 'estado_invalido':
      return { tom: 'erro', titulo: 'Etapa fora de ordem', texto, orientacao: 'Consulte a situação atual do upload.' }
    case 'upload_nao_encontrado':
      return { tom: 'erro', titulo: 'Upload não encontrado', texto, orientacao: 'Envie os arquivos novamente.' }
    case 'execucao_existente':
      return { tom: 'info', titulo: 'Este upload já tem uma execução', texto }
    case 'recuperacao_pendente':
      return {
        tom: 'erro',
        titulo: 'Recuperação pendente',
        texto,
        orientacao:
          'Uma execução anterior foi interrompida e aguarda recuperação. Tente de novo; se persistir, avise a operação.',
      }
    case 'espaco_insuficiente':
      return {
        tom: 'erro',
        titulo: 'Espaço em disco insuficiente',
        texto,
        orientacao: 'Avise a operação para liberar espaço.',
      }
    case 'servico_encerrando':
      return {
        tom: 'alerta',
        titulo: 'Servidor desligando',
        texto,
        orientacao: `Tente de novo depois que ele voltar.${TEXTO_RETRY(erro.retryAfterS)}`,
      }
    case 'servico_indisponivel':
    case 'banco_ocupado':
      return { tom: 'alerta', titulo: 'Serviço ocupado', texto, orientacao: TEXTO_RETRY(erro.retryAfterS).trim() || undefined }
    case 'execucao_nao_iniciada':
      return {
        tom: 'erro',
        titulo: 'A execução não começou',
        texto,
        orientacao: 'A execução foi registrada como falha. Para executar de novo, envie um novo upload.',
      }
    case 'execucao_nao_iniciada_pendente':
      return {
        tom: 'erro',
        titulo: 'A execução não começou',
        texto,
        orientacao: 'O registro da falha não foi confirmado; a recuperação resolve. Consulte a execução deste upload.',
      }
    case 'desfecho_confirmado_sem_leitura':
      return {
        tom: 'alerta',
        titulo: 'Resultado gravado, mas não lido',
        texto,
        orientacao: 'Consulte o upload para ver o resultado.',
      }
    case 'corpo_grande_demais':
    case 'arquivo_grande_demais':
      return { tom: 'erro', titulo: 'Arquivo grande demais', texto }
    case 'campos_invalidos':
    case 'campo_de_texto':
    case 'multipart_invalido':
    case 'conjunto_invalido':
    case 'nome_invalido':
    case 'extensao_invalida':
    case 'arquivo_vazio':
    case 'upload_recusado':
      return { tom: 'erro', titulo: 'Arquivos recusados', texto }
  }
  if (erro.status >= 500) return { tom: 'erro', titulo: 'Erro no servidor', texto }
  return { tom: 'erro', titulo: 'Operação recusada', texto }
}
