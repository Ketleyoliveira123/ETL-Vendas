# SalesFlow · Showcase

Experiência interativa de apresentação do SalesFlow. O fluxo de dados aparece numa cena 3D que ocupa a abertura e responde ao cursor e ao toque; em seguida, a página mostra o problema, o fluxo do upload ao painel, as garantias, os resultados com os dados de exemplo, a qualidade e as tecnologias. Em português e inglês.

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
- A cena e o diagrama da abertura são decorativos (`aria-hidden`), e o canvas fica fora da ordem de Tab. O mesmo conteúdo está completo, em HTML, na seção "Fluxo". Por isso a interação com a cena é só de mouse e toque: quem usa teclado ou leitor de tela lê as mesmas informações na seção "Fluxo".
- Com `prefers-reduced-motion`, a cena 3D nem é baixada: aparece o diagrama, com sua animação desligada, e a rolagem suave também é desligada.

## Cena 3D interativa (SC.2)

A abertura mostra o fluxo em 3D, com Three.js e React Three Fiber. A sequência é esta:

1. três CSVs soltam blocos de dados;
2. na Limpeza, parte dos blocos é rejeitada (escurece e cai), e os demais se alinham;
3. as três faixas viram uma só na Integração;
4. na Carga, os blocos viram linhas de tabela;
5. a Validação os clareia;
6. o Backup desvia cópias para um cofre;
7. a Promoção leva tudo às barras do resultado, com as proporções do faturamento por cidade dos dados de exemplo.

**Composição imersiva.** Em telas a partir de 60 rem (cerca de 960 px):

- o canvas cobre a abertura inteira, de borda a borda, atrás do texto, sem moldura;
- o fluxo é composto na coluna da direita (o "palco"): o centro de projeção da câmera vai para lá (`setViewOffset`), e a distância se ajusta para a cena caber na altura dele;
- uma poeira de dados em profundidade ocupa o resto do espaço, e a borda de baixo se dissolve na seção seguinte.

Em telas menores, a cena fica abaixo do texto, de ponta a ponta da tela, também sem moldura. Uma camada cobrindo a abertura inteira custaria GPU demais num celular.

**Interação:**

| Ação | Resultado |
| --- | --- |
| Cursor sobre os CSVs, uma etapa, o cofre do backup ou as barras | o elemento acende e cresce um pouco, o rótulo se destaca, o cursor vira mãozinha e um cartão mostra o que ele faz |
| Clique ou toque num elemento | a câmera se aproxima dele e os outros recuam |
| Clique ou toque de novo, clique no vazio ou Esc | volta para a cena inteira |
| Mover o mouse em qualquer ponto da janela | a câmera acompanha de leve (paralaxe) |

- No toque não existe "passar por cima": o toque seleciona e mostra o cartão. A paralaxe é só de mouse, para não brigar com a rolagem.
- Os textos dos cartões são os mesmos da seção "Fluxo" (etapas, upload e painel). Só a dica do cartão é nova.
- Cada elemento tem uma área de toque invisível, maior que ele: o raio do cursor a testa, mas ela não é desenhada.
- As regras ficam em funções puras, testadas sem WebGL: `src/cena/interacao.ts` (cursor, seleção, realce, paralaxe) e `src/cena/enquadramento.ts` (câmera, palco, progresso).

**Controles preparados para a narrativa da página** (props de `AreaFluxo`, ainda não usados pela página):

- `foco`: aproxima a câmera de um elemento e o destaca, também no diagrama estático;
- `progresso` (0 a 1): a câmera percorre o fluxo dos CSVs ao painel, e o que ainda não foi alcançado fica apagado;
- `aoSelecionar`: avisa quando a pessoa seleciona um elemento na cena.

**A cena é decorativa** (`aria-hidden`): todo o conteúdo está em HTML na seção "Fluxo".

**Diagrama estático no lugar da cena.** O diagrama HTML/CSS da SC.1 aparece quando:

- `prefers-reduced-motion` está ativo, inclusive se a preferência mudar com a página aberta;
- não há WebGL 2, ou o WebGL só roda em software, sem aceleração;
- o aparelho indica poucos recursos: economia de dados, até 2 núcleos ou até 2 GB;
- os quadros ficam abaixo de 24 fps depois do aquecimento. A medição é lembrada durante a sessão;
- a cena falha ao baixar ou montar, ou o contexto WebGL é perdido;
- a cena ainda está sendo baixada. Nesse caso o diagrama ocupa o mesmo lugar, sem salto de layout.

**Custo controlado:**

- a cena fica num arquivo à parte, baixado só quando a área aparece e o aparelho pode exibi-la;
- DPR limitado a 1,5;
- blocos, cópias do backup e poeira usam instancing (uma chamada de desenho cada), e as áreas de toque não são desenhadas;
- não há pós-processamento;
- o desenho para fora da tela e com a aba oculta;
- a névoa acompanha a distância da câmera, para o fluxo não sumir quando ela se afasta.

**Parâmetro de URL:**

- `?cena=estatica` força o diagrama;
- `?cena=3d` ignora só as heurísticas de desempenho, para demonstração. Sem WebGL ou com movimento reduzido, o diagrama continua.

**Dependências da cena:**

- `three` 0.182.0 e `@react-three/fiber` 9.8.2, com versões exatas.
- O three fica na r182 porque a Fiber 9.8 ainda cria um `THREE.Clock`, que a r183 passou a marcar como obsoleto com um aviso no console.
- Não há drei nem postprocessing: o que a cena usa é pouco, e o brilho vem de materiais emissivos.

## Narrativa por rolagem (SC.3)

A seção "Fluxo" conta o processo em dez passos (upload, pré-validação, execução, as sete etapas e o painel). Enquanto a pessoa rola o texto, a cena fica presa ao lado e acompanha a leitura.

**Como a rolagem move a cena:**

- Uma linha imaginária da tela, a **âncora** (55% da altura em telas largas, 80% em telas estreitas), define o passo ativo: o último cujo topo já passou dela.
- Cada passo tem uma posição no percurso da cena. No começo do passo a câmera fica parada; a partir de 55% dele, ela desliza (com entrada e saída suaves) até o próximo.
- As regras são funções puras em `src/rolagem/narrativa.ts`, testadas sem navegador. O gancho `useNarrativa` lê as posições dos passos a cada quadro de rolagem (no máximo uma vez por quadro) e só atualiza a tela quando algo muda.

**Explorador de passos:**

- "Passo anterior" e "Próximo passo" levam a rolagem até o passo, com rolagem suave (instantânea com movimento reduzido).
- Nas pontas, os botões ficam com `aria-disabled` em vez de `disabled`, para o foco não se perder.
- Uma região `aria-live` anuncia o passo de destino ("Passo 7 de 10: Validação do staging").
- O passo ativo leva `aria-current="step"` e um traço lilás com brilho (não só uma cor de texto).
- Clicar ou tocar num elemento da cena leva ao passo dele, em vez de aproximar a câmera.

**Telas e alternativas:**

- Em telas largas, cena à direita, com o explorador embaixo dela, e texto à esquerda. Em telas estreitas, a cena fica presa no alto, com fundo opaco, e o texto passa por baixo dela.
- Sem WebGL ou com movimento reduzido, o diagrama estático fica no lugar da cena e realça o elemento do passo ativo.
- Cada cena (a da abertura e a da narrativa) só desenha enquanto está na tela; a da narrativa só é criada quando a seção se aproxima.

**Também nesta etapa:**

- o menu marca a seção visível (`aria-current="location"`);
- os blocos das seções aparecem suavemente ao entrar na tela (só sem movimento reduzido; na impressão, tudo aparece).

## Organização

```text
src/
  conteudo/     tipos, textos pt/en, números reais e formatação
  cena/         decisão 3D × diagrama, simulação do fluxo (testável) e cena (sob demanda)
  rolagem/      narrativa por rolagem, seção visível e revelação ao rolar
  idioma/       escolha, persistência e contexto do idioma
  componentes/  cabeçalho, seletor de idioma, seção, diagrama estático e rodapé
  secoes/       uma seção da página por arquivo, com o CSS das seções
  estilo/       tokens (copiados do frontend e ampliados) e estilos globais
  testes/       preparação do Vitest e renderização com idioma controlado
```

A fonte Inter é servida pelo próprio Showcase (`@fontsource-variable/inter`, licença OFL-1.1), sem CDN.

## Próximas etapas

- **SC.4:** desempenho, testes em aparelhos e acabamento.
