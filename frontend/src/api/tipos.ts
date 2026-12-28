/**
 * Contratos da API do SalesFlow, transcritos dos modelos reais em `api/routers/*.py`
 * e da documentação em `docs/consultas-api.md` e `docs/execucao-etl.md`.
 *
 * Campos opcionais (`?`) só aparecem na resposta quando estão preenchidos.
 * Datas: texto `AAAA-MM-DDTHH:MM:SS.mmmZ`, sempre em UTC.
 */

/** Data em UTC no formato `AAAA-MM-DDTHH:MM:SS.mmmZ`. */
export type DataIso = string

// --- sistema --------------------------------------------------------------------------------

/** `GET /api/ping`: só indica que o processo responde (vitalidade). */
export interface Ping {
  status: string
  versao: string
}

/** As seis verificações de `GET /api/saude`, nesta ordem. */
export const VERIFICACOES = [
  'aplicacao',
  'metadados',
  'situacao_operacional',
  'conexao_operacional',
  'tabela_vendas',
  'colunas_vendas',
] as const
export type NomeVerificacao = (typeof VERIFICACOES)[number]

export interface Verificacao {
  nome: NomeVerificacao
  status: 'ok' | 'falhou' | 'nao_verificado'
  /** Só na verificação que falhou. */
  codigo?: CodigoErro
}

/** `GET /api/saude` com 200. O 503 chega como `ErroApi` com `detalhe.verificacoes`. */
export interface SaudeOk {
  status: 'ok'
  verificacoes: Verificacao[]
}

// --- uploads --------------------------------------------------------------------------------

export const TIPOS_ARQUIVO = ['vendas', 'clientes', 'produtos'] as const
export type TipoArquivo = (typeof TIPOS_ARQUIVO)[number]

export type EstadoUpload = 'recebida' | 'pre_validada' | 'descartada'

export interface ArquivoUpload {
  tipo: TipoArquivo
  nome_original: string
  tamanho_bytes: number
  sha256: string
}

/** `POST /api/uploads` (201) e `GET /api/uploads/{id}`. */
export interface Upload {
  id: string
  estado: EstadoUpload
  criado_em: DataIso
  arquivos: ArquivoUpload[]
  pre_validado_em?: DataIso
  pre_lidas?: number
  pre_aprovadas?: number
  pre_rejeitadas?: number
  descartado_em?: DataIso
  motivo_descarte?: string
  mensagem?: string
}

/** Erro ou aviso da pré-validação. */
export interface Ocorrencia {
  codigo: string
  mensagem: string
  arquivo?: string | null
  linha?: number | null
}

/** `POST /api/uploads/{id}/pre-validacao` com 200 (conteúdo aprovado). */
export interface PreValidacao {
  upload: Upload
  /** Motivo de rejeição → quantidade de linhas. */
  rejeicoes_por_motivo: Record<string, number>
  avisos: Ocorrencia[]
}

// --- execuções ------------------------------------------------------------------------------

/** Etapas de uma execução, na ordem em que acontecem (`api/meta/esquema.py`). */
export const ETAPAS = ['limpeza', 'integracao', 'carga', 'validacao_staging', 'backup', 'promocao'] as const
export type Etapa = (typeof ETAPAS)[number]

export type EstadoExecucao = 'processando' | 'concluida' | 'falhou'

/** Tipo da falha de uma execução `falhou`, sempre de uma tabela fixa (nunca texto livre). */
export type CodigoErroExecucao =
  | 'falha_dados'
  | 'falha_tecnica'
  | 'falha_tecnica_banco_restaurado'
  | 'falha_tecnica_intervencao_manual'

/** `GET /api/execucoes/{id}` e `GET /api/uploads/{id}/execucao`. */
export interface Execucao {
  id: string
  upload_id: string
  estado: EstadoExecucao
  etapa: Etapa
  iniciado_em: DataIso
  atualizado_em: DataIso
  /** true: o processo que executava morreu e a execução aguarda a recuperação. */
  interrompida: boolean
  finalizado_em?: DataIso
  lidas?: number
  aprovadas?: number
  rejeitadas?: number
  integradas?: number
  carregadas?: number
  tipo_erro?: 'dados' | 'tecnico'
  banco_restaurado?: boolean
  codigo_erro?: CodigoErroExecucao
  mensagem?: string
}

/** `POST /api/uploads/{id}/execucao` com 202 (o andamento se acompanha pelo GET). */
export interface ExecucaoAceita {
  id: string
  upload_id: string
  estado: 'processando'
}

// --- consultas ------------------------------------------------------------------------------

export const SLUGS = [
  'total-vendas',
  'faturamento-total',
  'faturamento-por-cidade',
  'produtos-mais-vendidos',
] as const
export type SlugConsulta = (typeof SLUGS)[number]

export interface ItemCatalogo {
  slug: SlugConsulta
  titulo: string
}

/** `GET /api/consultas`. */
export interface Catalogo {
  consultas: ItemCatalogo[]
}

export interface FaturamentoCidade {
  cidade: string
  faturamento_total: number
}

export interface ProdutoVendido {
  nome_produto: string
  /** Inteiro. */
  total_vendido: number
}

/**
 * `GET /api/consultas/{slug}`. O tipo de `dados` depende do slug.
 * Sem vendas: totais `0` e listas `[]` (nunca `null`).
 */
export type Consulta =
  | { slug: 'total-vendas'; titulo: string; /** inteiro */ dados: number }
  | { slug: 'faturamento-total'; titulo: string; /** 2 casas */ dados: number }
  | { slug: 'faturamento-por-cidade'; titulo: string; dados: FaturamentoCidade[] }
  | { slug: 'produtos-mais-vendidos'; titulo: string; dados: ProdutoVendido[] }

/** `GET /api/consultas/painel`: as quatro numa única leitura, na ordem do catálogo. */
export interface Painel {
  consultas: Consulta[]
}

// --- erros ----------------------------------------------------------------------------------

/** Os códigos documentados pela API (o campo aceita outros, por segurança). */
export type CodigoErroConhecido =
  // disponibilidade e metadados
  | 'servico_indisponivel'
  | 'servico_encerrando'
  | 'banco_ocupado'
  | 'recuperacao_pendente'
  | 'promocao_em_andamento'
  | 'operacional_ausente'
  | 'esquema_invalido'
  | 'erro_interno'
  // envio (`POST /api/uploads`)
  | 'tipo_de_midia_nao_suportado'
  | 'content_length_invalido'
  | 'multipart_invalido'
  | 'campo_de_texto'
  | 'campos_invalidos'
  | 'corpo_grande_demais'
  | 'arquivo_grande_demais'
  | 'upload_recusado'
  | 'conjunto_invalido'
  | 'nome_invalido'
  | 'extensao_invalida'
  | 'arquivo_vazio'
  | 'espaco_insuficiente'
  | 'falha_armazenamento'
  | 'registro_indeterminado'
  // uploads, pré-validação e execuções
  | 'upload_nao_encontrado'
  | 'pre_validacao_falhou'
  | 'estado_invalido'
  | 'operacao_em_andamento'
  | 'arquivos_alterados'
  | 'desfecho_confirmado_sem_leitura'
  | 'execucao_nao_encontrada'
  | 'execucao_existente'
  | 'execucao_nao_iniciada'
  | 'execucao_nao_iniciada_pendente'
  | 'consulta_nao_encontrada'

/** Um código conhecido ou outro texto (`string & {}` mantém o autocompletar dos conhecidos). */
export type CodigoErro = CodigoErroConhecido | (string & {})

/**
 * O `detail` de toda resposta de erro. Além de `codigo` e `mensagem`, algumas rotas
 * acrescentam chaves próprias.
 */
export interface DetalheErro {
  codigo: CodigoErro
  mensagem: string
  /** `/api/saude` com 503. */
  verificacoes?: Verificacao[]
  /** Pré-validação recusada (422). */
  erros?: Ocorrencia[]
  avisos?: Ocorrencia[]
  /** `desfecho_confirmado_sem_leitura`: o estado já gravado do upload. */
  estado?: EstadoUpload
  /** `execucao_existente`: a execução que o upload já tem. */
  execucao_id?: string
}
