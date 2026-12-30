export type Idioma = 'pt' | 'en'

export const IDIOMAS: readonly Idioma[] = ['pt', 'en']

/** Seções da página, na ordem em que aparecem. O id é também a âncora na URL. */
export const SECOES = ['problema', 'fluxo', 'garantias', 'resultados', 'qualidade', 'tecnologias', 'autora'] as const
export type IdSecao = (typeof SECOES)[number]

/** Etapas reais da execução, na ordem da API (docs/execucao-etl.md). */
export const ETAPAS = ['limpeza', 'integracao', 'carga', 'validacao_staging', 'backup', 'promocao'] as const
export type IdEtapa = (typeof ETAPAS)[number]

export const FASES = ['upload', 'pre_validacao', 'execucao', 'painel'] as const
export type IdFase = (typeof FASES)[number]

export interface Topico {
  titulo: string
  descricao: string
}

export interface Conteudo {
  idioma: {
    /** valor do atributo lang do <html> */
    html: string
    /** locale do Intl para números e moeda */
    locale: string
    /** nome do idioma, escrito nele mesmo (rótulo do botão que leva a ele) */
    nome: string
    /** mensagem anunciada ao leitor de tela depois da troca */
    anuncioTroca: string
    /** rótulo do grupo de troca de idioma */
    rotuloTroca: string
  }
  meta: { titulo: string; descricao: string }
  navegacao: {
    pularParaConteudo: string
    rotulo: string
    marca: string
    secoes: Record<IdSecao, string>
  }
  abertura: {
    selo: string
    titulo: string
    tituloDestaque: string
    subtitulo: string
    acaoPrincipal: string
    acaoSecundaria: string
    destaques: { etapas: string; verificacoes: string; testes: string }
  }
  diagrama: {
    entrada: string
    preValidacao: string
    painel: string
    etapas: Record<IdEtapa, string>
    /** instruções do cartão que aparece ao passar o cursor ou tocar num elemento da cena */
    dica: { aproximar: string; voltar: string; irPara: string }
  }
  problema: {
    titulo: string
    introducao: string
    perguntas: string[]
    resposta: string
  }
  fluxo: {
    titulo: string
    introducao: string
    fases: Record<IdFase, Topico>
    etapas: Record<IdEtapa, Topico>
    rotuloEtapas: string
    /** explorador da narrativa por rolagem; {atual} e {total} são trocados pelos números */
    narrativa: {
      rotulo: string
      anterior: string
      proximo: string
      posicao: string
      inicio: string
    }
  }
  garantias: {
    titulo: string
    introducao: string
    itens: Topico[]
  }
  resultados: {
    titulo: string
    avisoRotulo: string
    aviso: string
    entrada: { lidas: string; rejeitadas: string; corrigidas: string; processadas: string }
    detalheRejeicoes: string
    faturamento: string
    cidadeLider: string
    produtoLider: string
    produtoLiderNome: string
    unidades: (quantidade: string) => string
    tituloCidades: string
  }
  qualidade: {
    titulo: string
    introducao: string
    testesEtlApi: string
    testesFrontend: string
    execucoesUvicorn: string
    detalheUvicorn: (respostas: string) => string
    violacoesAxe: string
    mutacao: string
  }
  tecnologias: {
    titulo: string
    grupos: { nome: string; itens: string[] }[]
  }
  autora: {
    titulo: string
    nome: string
    descricao: string
  }
  rodape: {
    texto: string
    aviso: string
  }
}
