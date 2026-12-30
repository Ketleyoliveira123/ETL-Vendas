import type { Conteudo } from './tipos.ts'

export const pt: Conteudo = {
  idioma: {
    html: 'pt-BR',
    locale: 'pt-BR',
    nome: 'Português',
    anuncioTroca: 'Página em português.',
    rotuloTroca: 'Idioma',
  },
  meta: {
    titulo: 'SalesFlow · Do CSV ao painel, com segurança',
    descricao:
      'SalesFlow: pipeline ETL em Python com API FastAPI e frontend React que carrega novos dados de vendas sem nunca quebrar o banco em uso.',
  },
  navegacao: {
    pularParaConteudo: 'Pular para o conteúdo',
    rotulo: 'Seções da página',
    marca: 'SalesFlow, início da página',
    secoes: {
      problema: 'Problema',
      fluxo: 'Fluxo',
      garantias: 'Garantias',
      resultados: 'Resultados',
      qualidade: 'Qualidade',
      tecnologias: 'Tecnologias',
      autora: 'Autora',
    },
  },
  abertura: {
    selo: 'Projeto individual de portfólio · ETL, API e Web',
    titulo: 'Dados de vendas confiáveis,',
    tituloDestaque: 'do CSV ao painel.',
    subtitulo:
      'O SalesFlow é um pipeline ETL em Python que limpa, valida e integra vendas, clientes e produtos. Junto vem uma aplicação web que carrega novos dados com segurança, sem nunca quebrar o banco que está em uso.',
    acaoPrincipal: 'Ver o fluxo',
    acaoSecundaria: 'Conhecer as garantias',
    destaques: {
      etapas: 'etapas por execução',
      verificacoes: 'verificações de prontidão',
      testes: 'testes de ETL e API',
    },
  },
  diagrama: {
    entrada: 'CSVs',
    preValidacao: 'Pré-validação',
    painel: 'Painel',
    etapas: {
      limpeza: 'Limpeza',
      integracao: 'Integração',
      carga: 'Carga',
      validacao_staging: 'Validação',
      backup: 'Backup',
      promocao: 'Promoção',
    },
    dica: {
      aproximar: 'Clique ou toque para aproximar',
      voltar: 'Clique ou toque de novo para voltar',
      irPara: 'Clique ou toque para ir a este passo',
    },
  },
  problema: {
    titulo: 'O problema',
    introducao:
      'Um script de ETL resolve bem um cenário: uma pessoa rodando o pipeline no próprio computador. Quando os dados passam a chegar por uma aplicação, surgem perguntas que o script sozinho não responde:',
    perguntas: [
      'E se os arquivos enviados estiverem errados?',
      'E se alguém consultar o painel enquanto o banco é reescrito?',
      'E se o servidor cair no meio da carga?',
      'E se duas cargas começarem ao mesmo tempo?',
    ],
    resposta:
      'O SalesFlow transforma o ETL em um serviço que responde a cada uma delas. O banco consultado nunca fica quebrado e nunca mostra dados misturados de duas cargas.',
  },
  fluxo: {
    titulo: 'Do upload ao painel',
    introducao:
      'Nenhuma etapa escreve no banco que está em uso. Todo o trabalho acontece numa cópia, e o banco operacional muda só no fim, de uma vez.',
    rotuloEtapas: 'Etapas da execução',
    narrativa: {
      rotulo: 'Percorrer o fluxo',
      anterior: 'Passo anterior',
      proximo: 'Próximo passo',
      posicao: 'Passo {atual} de {total}',
      inicio: '{total} passos, do upload ao painel',
    },
    fases: {
      upload: {
        titulo: 'Upload',
        descricao:
          'Os três CSVs (vendas, clientes e produtos) ficam guardados com tamanho e hash SHA-256 registrados e conferidos antes de cada uso. Limite de 50 MiB por arquivo e 160 MiB no total.',
      },
      pre_validacao: {
        titulo: 'Pré-validação',
        descricao:
          'É um ensaio do ETL numa área temporária. Confere codificação, separador e colunas e aplica as mesmas regras de limpeza e integração. Se o upload for reprovado, ele é descartado, e o banco não muda.',
      },
      execucao: {
        titulo: 'Execução',
        descricao:
          'São seis etapas, registradas uma a uma. Se algo falhar, fica registrado exatamente onde parou.',
      },
      painel: {
        titulo: 'Painel',
        descricao:
          'São consultas somente leitura sobre o banco operacional. As quatro consultas do painel rodam numa única transação.',
      },
    },
    etapas: {
      limpeza: {
        titulo: 'Limpeza',
        descricao:
          'Rejeita duplicatas, vendas sem cliente e quantidades, preços ou datas inválidos, sempre registrando o motivo. Converte quantidades escritas por extenso e padroniza nomes, cidades e estados.',
      },
      integracao: {
        titulo: 'Integração',
        descricao: 'Confere IDs únicos e relacionamentos e junta vendas, clientes e produtos.',
      },
      carga: {
        titulo: 'Carga',
        descricao: 'Grava o resultado num banco SQLite de staging, com restrições e índices.',
      },
      validacao_staging: {
        titulo: 'Validação do staging',
        descricao:
          'Confere a integridade do banco de staging e se as contagens batem entre si e com as da pré-validação.',
      },
      backup: {
        titulo: 'Backup',
        descricao: 'Copia o banco operacional e verifica a cópia antes de qualquer troca.',
      },
      promocao: {
        titulo: 'Promoção',
        descricao: 'Troca o banco operacional pelo staging validado, de uma vez, sob trava exclusiva.',
      },
    },
  },
  garantias: {
    titulo: 'Garantias',
    introducao: 'Cada peça do fluxo responde a um risco concreto.',
    itens: [
      {
        titulo: 'Isolamento',
        descricao:
          'O ETL roda numa cópia. Enquanto isso, o painel continua mostrando os dados anteriores, intactos.',
      },
      {
        titulo: 'Backup verificado e restauração',
        descricao:
          'Se a troca falhar no meio, o banco é restaurado do backup. Se a restauração não puder ser confirmada, a execução é marcada para intervenção manual: o serviço avisa em vez de fingir que está tudo bem.',
      },
      {
        titulo: 'Leituras consistentes',
        descricao:
          'Leitura e promoção nunca se cruzam. Durante uma troca, a API responde 503 com Retry-After, e o painel tenta de novo sozinho. Ele mostra os dados de antes ou de depois, nunca metade de cada.',
      },
      {
        titulo: 'Uma operação por vez',
        descricao:
          'Uma trava global permite uma única pré-validação ou execução de cada vez. Quem chega depois recebe 409, e a interface impede o clique duplo.',
      },
      {
        titulo: 'Recuperação após queda',
        descricao:
          'A trava expira após 60 segundos sem renovação. Na próxima operação ou reinício, a execução interrompida é tratada com segurança: falha registrada ou banco restaurado.',
      },
      {
        titulo: 'Saúde honesta',
        descricao:
          '/api/ping diz se o processo está vivo. /api/saude diz se o serviço pode atender agora, com seis verificações em ordem. Uma verificação não realizada nunca aparece como aprovada.',
      },
    ],
  },
  resultados: {
    titulo: 'Resultados com os dados de exemplo',
    avisoRotulo: 'Dados de exemplo',
    aviso:
      'Números de uma execução do pipeline com os dados de exemplo do repositório (vendas fictícias). Não são resultados de produção.',
    entrada: {
      lidas: 'vendas lidas',
      rejeitadas: 'rejeitadas, com motivo',
      corrigidas: 'corrigida ("dois" virou 2)',
      processadas: 'vendas processadas',
    },
    detalheRejeicoes:
      'A venda 1012 era duplicata da 1011 com outro id_venda; a venda 1009 não tinha cliente.',
    faturamento: 'Faturamento total',
    cidadeLider: 'Cidade com maior faturamento',
    produtoLider: 'Produto mais vendido',
    produtoLiderNome: 'Teclado Mecânico',
    unidades: (quantidade) => `${quantidade} unidades`,
    tituloCidades: 'Faturamento por cidade',
  },
  qualidade: {
    titulo: 'Qualidade verificável',
    introducao:
      'Os testes usam dados sintéticos, cópias e bancos temporários. Nunca tocam no banco real.',
    testesEtlApi: 'testes automatizados de ETL e API (pytest)',
    testesFrontend: 'testes do frontend (Vitest e Testing Library)',
    execucoesUvicorn: 'execuções reais com servidores Uvicorn e leitores concorrentes',
    detalheUvicorn: (respostas) => `cerca de ${respostas} respostas, sem nenhum cruzamento entre leitura e escrita`,
    violacoesAxe: 'violações de acessibilidade (axe-core) nas telas do frontend',
    mutacao:
      'Testes de mutação confirmam que a suíte detecta defeitos introduzidos de propósito.',
  },
  tecnologias: {
    titulo: 'Tecnologias',
    grupos: [
      { nome: 'Dados e ETL', itens: ['Python', 'Pandas', 'SQLite'] },
      { nome: 'API', itens: ['FastAPI', 'Uvicorn'] },
      { nome: 'Interface', itens: ['React', 'TypeScript', 'Vite', 'React Router', 'CSS Modules'] },
      { nome: 'Qualidade', itens: ['pytest', 'Vitest', 'Testing Library', 'axe-core'] },
    ],
  },
  autora: {
    titulo: 'Autora',
    nome: 'Ketley Oliveira Gomes',
    descricao:
      'Estudante de Engenharia de Software, interessada em desenvolvimento de software, análise de dados, automação e cibersegurança.',
  },
  rodape: {
    texto: 'SalesFlow: projeto individual de portfólio de Ketley Oliveira Gomes.',
    aviso: 'Os dados de vendas apresentados são fictícios.',
  },
}
