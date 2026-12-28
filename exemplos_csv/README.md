# CSVs de teste do upload

Cada pasta é um cenário completo com os três arquivos (`vendas.csv`, `clientes.csv`, `produtos.csv`). Envie os três na tela **Carga de dados** e compare o resultado com o esperado abaixo.

Os dados são **fictícios**, criados só para testar o sistema. Os valores esperados foram calculados à mão a partir das regras do ETL (`src/clean_data.py` e `src/merge_data.py`).

> Os cenários 01 e 02, se executados até o fim, **substituem o banco operacional**. O backup verificado fica em `backups/`, na pasta de dados da API. Use uma API de desenvolvimento (`npm run api:dev`), não dados reais.

## Aprovados na pré-validação

### 01-aprovado-limpo

Dados corretos, sem rejeições.

- 20 vendas lidas, 20 aprovadas, 0 rejeitadas.
- Faturamento total: **R$ 44.845,80**.
- Cidade com maior faturamento: **Recife**, R$ 20.854,80 (dois clientes de Recife).
- Produto mais vendido: **Teclado Mecânico**, 12 unidades.

### 02-aprovado-com-rejeicoes

Dados "sujos" que o ETL corrige ou rejeita, cobrindo todos os motivos de rejeição.

- 20 vendas lidas, 10 aprovadas, 10 rejeitadas:

  | Motivo | Vendas |
  |---|---|
  | venda duplicada | 3011 (mesmo conteúdo da 3001) |
  | cliente não identificado | 3012 |
  | quantidade inválida | 3013 (`0`), 3014 (`abc`), 3015 (`2.5`) |
  | preço unitário inválido | 3016 (`0`), 3017 (`-10`), 3018 (`abc`) |
  | data inválida | 3019 (`2026-02-30`), 3020 (`15/03/2026`) |

- Correções feitas pelo ETL:
  - quantidade por extenso: `três` vira 3 (venda 3002) e `dois` vira 2 (venda 3003);
  - nomes, cidades e estados padronizados: `  ana   souza ` vira "Ana Souza", `rio de janeiro` vira "Rio de Janeiro" e ` pe` vira "PE".
- Faturamento total: **R$ 21.588,00**.
- Cidade com maior faturamento: **Recife**, R$ 7.898,60.
- Produto mais vendido: **Teclado Mecânico**, 7 unidades.

## Reprovados na pré-validação

Em todos estes cenários a resposta é `422 pre_validacao_falhou`, o upload é descartado e o banco operacional não muda.

| Pasta | Erro esperado | Motivo |
|---|---|---|
| 03-reprovado-produto-inexistente | `produto_inexistente` | A venda 2021 usa o produto 999, que não existe em `produtos.csv` |
| 04-reprovado-separador-ponto-e-virgula | `separador_invalido` | `vendas.csv` usa `;`; o ETL aceita somente vírgula |
| 05-reprovado-coluna-ausente | `coluna_ausente` | `clientes.csv` não tem a coluna `estado` |
| 06-reprovado-todas-rejeitadas | `sem_vendas_aprovadas` | As 4 vendas são rejeitadas: sem cliente, quantidade 0, preço 0 e data `2026/01/20` |
