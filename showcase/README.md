# SalesFlow · Showcase

Landing page de portfólio que apresenta o SalesFlow: o problema, o fluxo do upload ao painel, as garantias, os resultados com os dados de exemplo, a qualidade e as tecnologias. Em português e inglês.

É uma aplicação **independente** do frontend operacional (`frontend/`):

- tem `package.json` próprio;
- é uma página estática: não chama a API, não lê bancos e não executa o ETL;
- usa as portas 5174 (desenvolvimento) e 4175 (preview), que não disputam com as 5173 e 4173 do frontend.

> **Sobre os números de vendas e faturamento.** Eles vêm de **uma execução do pipeline com os dados de exemplo do repositório** (12 vendas fictícias), documentada no README principal em "Resultados esperados com os dados de exemplo". **Não são resultados de produção.** A página diz isso na própria seção de resultados e no rodapé, nos dois idiomas.

## Como rodar

Requer Node 22.22 ou mais recente.

```bash
cd showcase
npm install
npm run dev        # http://127.0.0.1:5174
```

## Verificações

```bash
npm run typecheck  # TypeScript
npm run lint       # ESLint
npm test           # Vitest: estrutura, idioma, conteúdo, contraste e axe-core
npm run build      # build de produção em dist/
```

> No Windows, rode o Vitest com a letra do drive maiúscula no diretório atual (`C:\...`). Com `c:\...`, todos os arquivos falham com "Vitest failed to find the current suite".

## Idiomas

O idioma inicial é escolhido nesta ordem:

1. o parâmetro `?lang=pt` ou `?lang=en` na URL, útil para compartilhar o link já em inglês;
2. a última escolha feita na página, guardada no `localStorage`;
3. o idioma do navegador: português se ele começar por "pt", inglês caso contrário.

A troca atualiza `<html lang>`, o título e a descrição da página e é anunciada ao leitor de tela. Os textos ficam em `src/conteudo/pt.ts` e `src/conteudo/en.ts`, com o mesmo tipo (`Conteudo`). Um teste garante que as duas versões têm a mesma estrutura.

Os números ficam uma única vez em `src/conteudo/dados.ts`, cada um com sua fonte, e são formatados por idioma na exibição.

## Acessibilidade

- HTML semântico:
  - link "pular para o conteúdo";
  - regiões nomeadas por seus títulos;
  - um único `h1`;
  - listas e listas de definição para os números.
- Foco visível em tudo que é interativo, com alternativa para o modo de alto contraste (`forced-colors`).
- Contraste AA dos tokens conferido por teste (`src/estilo/contraste.test.ts`).
- O diagrama da abertura é decorativo (`aria-hidden`). O mesmo conteúdo está completo, em HTML, na seção "Fluxo".
- Com `prefers-reduced-motion`, a única animação (o ponto que percorre o diagrama) e a rolagem suave são desligadas.

## Organização

```text
src/
  conteudo/     tipos, textos pt/en, números reais e formatação
  idioma/       escolha, persistência e contexto do idioma
  componentes/  cabeçalho, seletor de idioma, seção, diagrama estático e rodapé
  secoes/       uma seção da página por arquivo, com o CSS das seções
  estilo/       tokens (copiados do frontend e ampliados) e estilos globais
  testes/       preparação do Vitest e renderização com idioma controlado
```

A fonte Inter é servida pelo próprio Showcase (`@fontsource-variable/inter`, licença OFL-1.1), sem CDN.

## Próximas etapas

- **SC.2:** cena 3D do fluxo com Three.js / React Three Fiber, carregada sob demanda. O diagrama estático continua como fallback obrigatório para movimento reduzido, para aparelhos sem WebGL e para GPUs fracas.
- **SC.3:** narrativa por rolagem e exploração interativa das etapas.
- **SC.4:** desempenho, testes em aparelhos e acabamento.
