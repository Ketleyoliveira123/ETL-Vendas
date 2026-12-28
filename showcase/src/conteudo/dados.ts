/**
 * Números reais do projeto, mantidos num só lugar e formatados por idioma na exibição.
 *
 * Fontes:
 *  - EXEMPLO: README.md, seção "Resultados esperados com os dados de exemplo". É uma execução
 *    do pipeline com os dados de exemplo do repositório (vendas fictícias), não produção.
 *  - QUALIDADE: encerramento da fase P6 (suíte pytest), FE.4 (suíte do frontend e auditoria
 *    axe-core no navegador) e docs/consultas-api.md (evidência com Uvicorn).
 *  - API: README.md (rotas) e docs/execucao-etl.md (etapas, verificações e limites).
 */

export const EXEMPLO = {
  lidas: 12,
  rejeitadas: 2,
  corrigidas: 1,
  processadas: 10,
  faturamento: 18_884.7,
  produtoLider: 'Teclado Mecânico',
  produtoLiderUnidades: 7,
  /** faturamento por cidade, em ordem decrescente */
  cidades: [
    { cidade: 'Fortaleza', valor: 7_425 },
    { cidade: 'Rio de Janeiro', valor: 3_500 },
    { cidade: 'Belo Horizonte', valor: 3_299.9 },
    { cidade: 'São Paulo', valor: 2_299.8 },
    { cidade: 'Curitiba', valor: 1_400 },
    { cidade: 'Porto Alegre', valor: 960 },
  ],
} as const

export const QUALIDADE = {
  testesEtlApi: 2_023,
  testesFrontend: 357,
  execucoesUvicorn: 20,
  respostasUvicorn: 3_950,
  cruzamentosLeituraEscrita: 0,
  violacoesAxe: 0,
} as const

export const API = {
  rotas: 11,
  etapas: 6,
  verificacoesSaude: 6,
  limiteArquivoMiB: 50,
  limiteTotalMiB: 160,
  expiracaoTravaS: 60,
} as const
