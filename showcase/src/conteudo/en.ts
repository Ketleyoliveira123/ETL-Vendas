import type { Conteudo } from './tipos.ts'

export const en: Conteudo = {
  idioma: {
    html: 'en',
    locale: 'en-US',
    nome: 'English',
    anuncioTroca: 'Page in English.',
    rotuloTroca: 'Language',
  },
  meta: {
    titulo: 'SalesFlow · From CSV to dashboard, safely',
    descricao:
      'SalesFlow: a Python ETL pipeline with a FastAPI API and a React frontend that loads new sales data without ever breaking the database in use.',
  },
  navegacao: {
    pularParaConteudo: 'Skip to content',
    rotulo: 'Page sections',
    marca: 'SalesFlow, top of page',
    secoes: {
      problema: 'Problem',
      fluxo: 'Flow',
      garantias: 'Guarantees',
      resultados: 'Results',
      qualidade: 'Quality',
      tecnologias: 'Stack',
      autora: 'Author',
    },
  },
  abertura: {
    selo: 'Individual portfolio project · ETL, API and Web',
    titulo: 'Reliable sales data,',
    tituloDestaque: 'from CSV to dashboard.',
    subtitulo:
      'SalesFlow is a Python ETL pipeline that cleans, validates and joins sales, customers and products. It comes with a web application that loads new data safely, without ever breaking the database in use.',
    acaoPrincipal: 'See the flow',
    acaoSecundaria: 'Explore the guarantees',
    destaques: {
      etapas: 'stages per run',
      verificacoes: 'readiness checks',
      testes: 'ETL and API tests',
    },
  },
  diagrama: {
    entrada: 'CSVs',
    preValidacao: 'Pre-validation',
    painel: 'Dashboard',
    etapas: {
      limpeza: 'Cleaning',
      integracao: 'Integration',
      carga: 'Load',
      validacao_staging: 'Validation',
      backup: 'Backup',
      promocao: 'Promotion',
    },
    dica: {
      aproximar: 'Click or tap to zoom in',
      voltar: 'Click or tap again to zoom out',
      irPara: 'Click or tap to go to this step',
    },
  },
  problema: {
    titulo: 'The problem',
    introducao:
      'An ETL script handles one scenario well: one person running the pipeline on their own computer. Once data starts arriving through an application, there are questions the script alone cannot answer:',
    perguntas: [
      'What if the uploaded files are wrong?',
      'What if someone reads the dashboard while the database is being rewritten?',
      'What if the server goes down in the middle of a load?',
      'What if two loads start at the same time?',
    ],
    resposta:
      'SalesFlow turns the ETL into a service that answers each of them. The database being read is never left broken and never shows data mixed from two loads.',
  },
  fluxo: {
    titulo: 'From upload to dashboard',
    introducao:
      'No stage writes to the database in use. All the work happens on a copy, and the operational database changes only at the end, all at once.',
    rotuloEtapas: 'Run stages',
    narrativa: {
      rotulo: 'Walk through the flow',
      anterior: 'Previous step',
      proximo: 'Next step',
      posicao: 'Step {atual} of {total}',
      inicio: '{total} steps, from upload to dashboard',
    },
    fases: {
      upload: {
        titulo: 'Upload',
        descricao:
          'The three CSVs (sales, customers and products) are stored with their size and SHA-256 hash recorded and checked before every use. Limits: 50 MiB per file, 160 MiB in total.',
      },
      pre_validacao: {
        titulo: 'Pre-validation',
        descricao:
          'A rehearsal of the ETL in a temporary area. It checks encoding, separator and columns and applies the same cleaning and integration rules. If the upload fails, it is discarded and the database does not change.',
      },
      execucao: {
        titulo: 'Run',
        descricao: 'Six stages, recorded one by one. If something fails, the record shows exactly where it stopped.',
      },
      painel: {
        titulo: 'Dashboard',
        descricao:
          'Read-only queries on the operational database. The four dashboard queries run in a single transaction.',
      },
    },
    etapas: {
      limpeza: {
        titulo: 'Cleaning',
        descricao:
          'Rejects duplicates, sales without a customer and invalid quantities, prices or dates, always recording the reason. Converts quantities written out in words and standardizes names, cities and states.',
      },
      integracao: {
        titulo: 'Integration',
        descricao: 'Checks unique IDs and relationships, then joins sales, customers and products.',
      },
      carga: {
        titulo: 'Load',
        descricao: 'Writes the result to a SQLite staging database, with constraints and indexes.',
      },
      validacao_staging: {
        titulo: 'Staging validation',
        descricao:
          'Checks the integrity of the staging database and that the counts agree with each other and with the pre-validation.',
      },
      backup: {
        titulo: 'Backup',
        descricao: 'Copies the operational database and verifies the copy before any swap.',
      },
      promocao: {
        titulo: 'Promotion',
        descricao: 'Swaps the operational database for the validated staging, all at once, under an exclusive lock.',
      },
    },
  },
  garantias: {
    titulo: 'Guarantees',
    introducao: 'Each piece of the flow answers a concrete risk.',
    itens: [
      {
        titulo: 'Isolation',
        descricao: 'The ETL runs on a copy. Meanwhile, the dashboard keeps showing the previous data, untouched.',
      },
      {
        titulo: 'Verified backup and restore',
        descricao:
          'If the swap fails halfway, the database is restored from the backup. If the restore cannot be confirmed, the run is flagged for manual intervention: the service warns you instead of pretending all is well.',
      },
      {
        titulo: 'Consistent reads',
        descricao:
          'Reads and promotion never overlap. During a swap, the API answers 503 with Retry-After, and the dashboard retries on its own. It shows the data from before or after, never half of each.',
      },
      {
        titulo: 'One operation at a time',
        descricao:
          'A global lock allows a single pre-validation or run at a time. Whoever arrives next gets 409, and the interface prevents double clicks.',
      },
      {
        titulo: 'Recovery after a crash',
        descricao:
          'The lock expires after 60 seconds without renewal. On the next operation or restart, the interrupted run is handled safely: failure recorded or database restored.',
      },
      {
        titulo: 'Honest health',
        descricao:
          '/api/ping says whether the process is alive. /api/saude says whether the service can serve now, with six ordered checks. A check that did not run is never shown as passed.',
      },
    ],
  },
  resultados: {
    titulo: 'Results with the sample data',
    avisoRotulo: 'Sample data',
    aviso:
      'Figures from one pipeline run with the repository’s sample data (fictitious sales). They are not production results.',
    entrada: {
      lidas: 'sales read',
      rejeitadas: 'rejected, with a reason',
      corrigidas: 'corrected ("dois", Portuguese for two, became 2)',
      processadas: 'sales processed',
    },
    detalheRejeicoes:
      'Sale 1012 duplicated sale 1011 under another id_venda; sale 1009 had no customer.',
    faturamento: 'Total revenue',
    cidadeLider: 'Top city by revenue',
    produtoLider: 'Best-selling product',
    produtoLiderNome: 'Teclado Mecânico (mechanical keyboard)',
    unidades: (quantidade) => `${quantidade} units`,
    tituloCidades: 'Revenue by city',
  },
  qualidade: {
    titulo: 'Verifiable quality',
    introducao: 'Tests use synthetic data, copies and temporary databases. They never touch the real database.',
    testesEtlApi: 'automated ETL and API tests (pytest)',
    testesFrontend: 'frontend tests (Vitest and Testing Library)',
    execucoesUvicorn: 'real runs on Uvicorn servers with concurrent readers',
    detalheUvicorn: (respostas) => `about ${respostas} responses, with no read/write overlap at all`,
    violacoesAxe: 'accessibility violations (axe-core) on the frontend screens',
    mutacao: 'Mutation testing confirms the suite catches defects introduced on purpose.',
  },
  tecnologias: {
    titulo: 'Stack',
    grupos: [
      { nome: 'Data and ETL', itens: ['Python', 'Pandas', 'SQLite'] },
      { nome: 'API', itens: ['FastAPI', 'Uvicorn'] },
      { nome: 'Interface', itens: ['React', 'TypeScript', 'Vite', 'React Router', 'CSS Modules'] },
      { nome: 'Quality', itens: ['pytest', 'Vitest', 'Testing Library', 'axe-core'] },
    ],
  },
  autora: {
    titulo: 'Author',
    nome: 'Ketley Oliveira Gomes',
    descricao:
      'Software Engineering student, interested in software development, data analysis, automation and cybersecurity.',
  },
  rodape: {
    texto: 'SalesFlow: an individual portfolio project by Ketley Oliveira Gomes.',
    aviso: 'The sales data shown is fictitious.',
  },
}
