# SalesFlow — frontend

React 19, TypeScript 6.0, Vite 8 e React Router 8. Node 22.22 ou mais novo.

## Desenvolvimento

Dois terminais, dentro de `frontend/`:

```bash
npm install          # uma vez
npm run api:dev      # API FastAPI em http://127.0.0.1:8000, com dados FORA do repositório
npm run dev          # interface em http://127.0.0.1:5173
```

O Vite repassa `/api` para a API (proxy), então a API não precisa de CORS.

**Dados.** `npm run api:dev` sempre define `SALESFLOW_DATA_DIR` para uma pasta fora do
projeto: `<temp do sistema>/salesflow-dev-data`, ou a pasta em `SALESFLOW_DEV_DATA_DIR`.
Qualquer pasta dentro do repositório, inclusive o `data/` real, é recusada. A pasta
começa vazia: até a primeira execução feita pela própria API, as consultas respondem
503 `operacional_ausente`.

Variáveis opcionais:

| Variável | Para quê | Padrão |
|---|---|---|
| `SALESFLOW_DEV_DATA_DIR` | Pasta de dados da API de desenvolvimento | `<temp>/salesflow-dev-data` |
| `SALESFLOW_DEV_PORTA` | Porta da API | `8000` |
| `SALESFLOW_PYTHON` | Interpretador Python | o `.venv` do repositório |
| `SALESFLOW_API_URL` | Alvo do proxy do Vite | `http://127.0.0.1:8000` |

## Verificações

```bash
npm run typecheck    # tsc -b
npm run lint         # eslint
npm test             # vitest (jsdom), inclusive a auditoria de acessibilidade com axe-core
npm run build        # typecheck + build de produção em dist/
```

Os testes usam um `fetch` falso com respostas no formato da API (`src/testes/`): não
executam o ETL nem enviam arquivos a um servidor. No jsdom o contraste não é medido; ele foi
conferido com o mesmo axe-core num navegador real.

## Telas

| Rota | Tela | API |
|---|---|---|
| `/painel` | Cartões de indicadores e gráficos de barras das quatro consultas | `GET /api/consultas/painel` |
| `/carga` | Envio, pré-validação e início da execução (com confirmação); o upload fica na URL (`?upload=`) | `/api/uploads` e sub-rotas |
| `/execucoes/:id` | As seis etapas, contagens e falhas; atualiza a cada 2 s enquanto processa | `GET /api/execucoes/{id}` |
| `/saude` | Seis verificações, versão e prontidão; atualiza a cada 10 s | `GET /api/saude` e `GET /api/ping` |

### Comportamentos comuns

- **Painel:** dois cartões com os números em destaque e dois gráficos de barras horizontais
  (uma série, uma cor, todas as barras a partir da mesma base, o valor na ponta da barra).
  - Os gráficos mostram os 8 primeiros itens e um botão para ver todos: a API devolve a lista
    inteira, sem limite.
  - Gráfico sem itens: estado vazio com ícone.
  - Sem dados para mostrar (banco ausente, promoção, erro): o aviso ocupa o lugar do painel.
    Com dados já na tela, ele fica compacto, acima dos dados.
  - Carregando: um esboço do painel, sem números.
  - Nenhum indicador novo: só os valores das quatro consultas.
- **Executar o ETL** pede confirmação num `<dialog>` nativo:
  - diz que o banco operacional pode ser substituído;
  - diz que o backup é preparado e verificado antes da promoção;
  - diz que falhas seguem os mecanismos de recuperação existentes;
  - o foco começa em "Cancelar".
- **Sair da Carga durante uma ação** (envio, pré-validação, início da execução):
  - pela navegação interna, um diálogo pergunta se deve sair;
  - ao fechar ou recarregar a aba, aparece o aviso do navegador;
  - sem ação em andamento, nada é perguntado.
- **Troca de página:** o foco vai para o título (`h1`) da nova página, para o leitor de tela
  anunciar onde a pessoa chegou.
- **Aba em segundo plano:** as consultas agendadas (Execução, Saúde, novas tentativas do
  Retry-After) esperam a aba voltar e acontecem assim que ela fica visível.

## Organização

```
src/
  api/          client.ts (cliente HTTP único, erros {detail}, Retry-After e prazos), tipos.ts (contratos)
  hooks/        useRequisicao (estados, cancelamento, nova tentativa e acompanhamento)
                useOperacao (uma ação de escrita por vez, contra clique duplo)
  componentes/  layout/ (Layout com a gaveta do celular, BarraLateral, ícones)
                estrutura/ (CabecalhoPagina, Secao, Aviso, Selo, Botao, Contagens, ContagemRegressiva,
                DialogoConfirmacao)
                painel/, carga/, execucao/ e saude/ (componentes de cada tela)
  paginas/      Painel, Carga, Execucao, Saude, NaoEncontrada, ErroRota
                painel/, carga/, execucao/ e saude/ (leitura das respostas e regras de cada tela)
  estilo/       tokens.css (cores, espaços, brilho) e global.css
  testes/       respostas e dados sintéticos para os testes
  navegacao.ts  módulos da barra lateral
  rotas.tsx     rotas da aplicação
scripts/        api-dev.mjs e pasta-dev.mjs (escolha e conferência da pasta de dados)
```

Os contratos da API estão em `docs/consultas-api.md` e `docs/execucao-etl.md`.
