# Consultas analíticas e saúde da API

Para quem integra o frontend e para quem opera o serviço. Este guia descreve o que a API
garante nas consultas e no health check. A implementação está em `api/consultas.py`,
`api/routers/consultas.py`, `api/routers/sistema.py` e `api/disponibilidade.py`. A execução
do ETL, que é o que muda os dados consultados, está em [execucao-etl.md](execucao-etl.md).

## 1. Rotas

| Rota | O que devolve | Lê o banco? |
|------|---------------|-------------|
| `GET /api/consultas` | O catálogo: `{consultas: [{slug, titulo}]}` | Não |
| `GET /api/consultas/painel` | As quatro consultas de uma vez: `{consultas: [{slug, titulo, dados}]}`, na ordem do catálogo | Sim |
| `GET /api/consultas/{slug}` | Uma consulta: `{slug, titulo, dados}` | Sim |
| `GET /api/saude` | O health check de prontidão (seção 4) | Sim |
| `GET /api/ping` | Só "o processo responde" (seção 5) | Não |

## 2. Catálogo e formato de `dados`

O catálogo é fixo. Ele é lido de `src/queries.sql` na subida da aplicação. Se o arquivo não
tiver exatamente as quatro consultas, a aplicação não sobe.

| `slug` | `titulo` | `dados` |
|--------|----------|---------|
| `total-vendas` | Total de vendas | inteiro |
| `faturamento-total` | Faturamento total | número (arredondado em 2 casas) |
| `faturamento-por-cidade` | Faturamento por cidade | lista, do maior faturamento para o menor |
| `produtos-mais-vendidos` | Produtos mais vendidos | lista, do mais vendido para o menos vendido |

Em TypeScript:

```ts
type FaturamentoCidade = { cidade: string; faturamento_total: number };
type ProdutoVendido = { nome_produto: string; total_vendido: number }; // inteiro

type Consulta =
  | { slug: "total-vendas"; titulo: string; dados: number }        // inteiro
  | { slug: "faturamento-total"; titulo: string; dados: number }
  | { slug: "faturamento-por-cidade"; titulo: string; dados: FaturamentoCidade[] }
  | { slug: "produtos-mais-vendidos"; titulo: string; dados: ProdutoVendido[] };

type Painel = { consultas: Consulta[] };
```

- **Sem vendas.** Os totais vêm como `0` e as listas como `[]`. Nunca vem `null`.
- **Empates.** Quando dois itens empatam no valor, a ordem entre eles não é garantida. O SQL
  não tem critério de desempate. Se a tela precisar de uma ordem estável, ordene também pelo
  nome no cliente.
- **Slug desconhecido.** Responde 404 `consulta_nao_encontrada`. O slug pedido não é ecoado na
  resposta. O 404 vem antes de qualquer verificação de disponibilidade.

## 3. Consistência com a execução do ETL

Uma execução troca o banco operacional na etapa `promocao`, sob lock exclusivo. As leituras
seguem estas regras:

- **Nenhuma leitura acontece durante uma promoção.** Cada consulta, o painel e a saúde
  seguram um lock de leitura do início ao fim. Enquanto a promoção pode estar escrevendo, a
  API recusa com 503 `promocao_em_andamento` e `Retry-After: 5`.
- **O painel nunca mistura versões.** As quatro consultas do painel rodam numa única leitura
  e numa única transação. Por isso todas veem o mesmo banco, de antes ou de depois de uma
  promoção, nunca uma parte de cada.
- **Pedidos separados podem ver versões diferentes.** Se a tela buscar os quatro slugs em
  pedidos separados, uma promoção pode acontecer entre eles. Para uma tela coerente, use
  `GET /api/consultas/painel`.

Evidência, com Uvicorn real (`tests/test_uvicorn_consultas.py`, U1):

- O cenário teve 2 servidores e 8 leitoras, que alternaram o painel, os quatro slugs e a
  saúde durante 20 execuções reais.
- Foram ~3.950 respostas e ~3.200 posses do lock de leitura.
- Houve 0 sobreposições entre leitura e escrita.
- Todo painel 200 era exatamente o de um único upload.

## 4. Erros

Todas as recusas seguem o envelope `{"detail": {"codigo", "mensagem"}}`. A resposta nunca
traz caminhos, exceções ou traceback; o detalhe técnico vai só para o log do servidor.

| HTTP | `codigo` | Quando | O que o cliente faz |
|------|----------|--------|---------------------|
| 404 | `consulta_nao_encontrada` | Slug fora do catálogo | Corrigir o slug |
| 503 | `promocao_em_andamento` | Uma execução está trocando o banco | Repetir após o `Retry-After` (5 s) |
| 503 | `banco_ocupado` | Os metadados estão ocupados | Repetir após o `Retry-After` (5 s) |
| 503 | `servico_indisponivel` | A aplicação ainda está subindo, ou a leitura passou do prazo de 10 s, ou não foi possível conferir a situação | Repetir após o `Retry-After` (5 s) |
| 503 | `operacional_ausente` | Nenhuma execução foi concluída ainda (instalação nova) | Mostrar "sem dados ainda"; não insistir em laço |
| 503 | `recuperacao_pendente` | Uma promoção foi interrompida e aguarda recuperação | Mostrar indisponível. Não tem `Retry-After`: a recuperação não vem com o tempo, e sim na próxima subida do servidor ou na próxima pré-validação ou execução ([execucao-etl.md](execucao-etl.md), seção 3) |
| 503 | `esquema_invalido` | O banco não tem a tabela `vendas` ou uma das colunas usadas | Erro de operação; avisar o responsável |
| 500 | `erro_interno` | Qualquer outro erro | Mostrar erro genérico |

**Como usar o `Retry-After`.**

- Quando o cabeçalho vier, espere pelo menos esse tempo antes de repetir.
- Quando não vier, não repita em laço: a situação não se resolve sozinha.

## 5. Saúde: prontidão, não vitalidade

São duas rotas, com papéis diferentes:

- **`GET /api/ping` mede vitalidade (liveness).** Ele só diz que o processo responde. Não
  olha banco, arquivos nem ETL. É o único que serve para "o processo travou? reiniciar?".
- **`GET /api/saude` mede só prontidão (readiness).** Ele diz se o serviço pode atender
  consultas **agora**. Responde 503 por alguns instantes em toda promoção, por desenho.

**Nunca use `/api/saude` para reiniciar o processo.** Um reinício no meio de uma promoção
interrompe a execução, que depois termina como `falhou` com o banco restaurado. A saúde serve
para tirar a instância do balanceamento ou para avisar a tela, nunca para matar o processo.

### Verificações, em ordem

Na primeira falha, a saúde para e as verificações seguintes ficam `nao_verificado`.

| # | `nome` | Confere | Códigos se falhar |
|---|--------|---------|-------------------|
| 1 | `aplicacao` | A subida terminou | `servico_indisponivel` |
| 2 | `metadados` | A situação do banco pode ser lida | `banco_ocupado`, `servico_indisponivel` |
| 3 | `situacao_operacional` | Nenhuma promoção em curso ou pendente | `promocao_em_andamento`, `recuperacao_pendente`, `banco_ocupado`, `servico_indisponivel` |
| 4 | `conexao_operacional` | O banco existe, abre só para leitura e responde | `operacional_ausente`, `servico_indisponivel` |
| 5 | `tabela_vendas` | A tabela `vendas` existe | `esquema_invalido` |
| 6 | `colunas_vendas` | As quatro colunas usadas pelas consultas existem | `esquema_invalido` |

As verificações 4 a 6 acontecem numa única leitura, como o painel. A saúde só lê: não cria
bancos, não recupera e não restaura.

### Respostas

Toda resposta da saúde vem com `Cache-Control: no-store`.

**200:**

```json
{"status": "ok", "verificacoes": [{"nome": "aplicacao", "status": "ok"}, "..."]}
```

**503:** o mesmo envelope dos outros erros. `codigo` e `mensagem` são os da primeira falha, e
`Retry-After` vem quando o código o usa:

```json
{"detail": {"codigo": "promocao_em_andamento", "mensagem": "...",
            "verificacoes": [{"nome": "aplicacao", "status": "ok"},
                             {"nome": "metadados", "status": "ok"},
                             {"nome": "situacao_operacional", "status": "falhou",
                              "codigo": "promocao_em_andamento"},
                             {"nome": "conexao_operacional", "status": "nao_verificado"},
                             "..."]}}
```

### Frequência

- **Recomendação:** consulte a saúde a cada 10 s ou mais por consumidor. Ela é barata, mas
  disputa o mesmo lock de leitura das consultas. Esse valor é uma recomendação, não um limite
  medido.
- **Durante a promoção:** um 503 `promocao_em_andamento` é esperado e não indica falha.
  Considere o serviço fora só depois de algumas respostas 503 seguidas.

## 6. Limitações conhecidas

- O conjunto de consultas é fixo, com as quatro do catálogo. Não há filtros, paginação nem
  consultas novas pela API.
- Em `recuperacao_pendente`, a saúde e as consultas nunca recuperam: dependem de uma nova subida, pré-validação ou execução (seção 4).
