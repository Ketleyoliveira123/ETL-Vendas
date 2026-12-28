# Execução do ETL pela API

Para quem opera o serviço e para quem integra o frontend. Este guia descreve o que a API
garante. A implementação está em `api/execucao.py`, `api/trabalhador_execucao.py`,
`api/limpeza.py` e `api/routers/execucoes.py`.

## 1. Fluxo

1. `POST /api/uploads` envia os três CSVs. O upload fica `recebida`.
2. `POST /api/uploads/{id}/pre-validacao` deixa o upload `pre_validada` (ou `descartada`).
3. `POST /api/uploads/{id}/execucao` cria a execução e responde **202** na hora, com o
   corpo mínimo `{id, upload_id, estado: "processando"}` e o cabeçalho
   `Location: /api/execucoes/{id}`.
4. O cliente acompanha a execução com `GET /api/execucoes/{id}` (ou
   `GET /api/uploads/{id}/execucao`) até o estado sair de `processando`.

A execução roda num trabalhador do servidor e passa por estas etapas: `limpeza`,
`integracao`, `carga`, `validacao_staging`, `backup` e `promocao`. O ETL trabalha numa
cópia em `runs/<upload>/.exec-<execucao>/`. O banco operacional só é trocado na
`promocao`, sob lock exclusivo, com um backup verificado antes.

Como os dados aparecem para o frontend (consultas, painel e health check) está em
[consultas-api.md](consultas-api.md).

Ao concluir, o banco operacional fica igual ao staging validado. As cinco contagens
(`lidas`, `aprovadas`, `rejeitadas`, `integradas` e `carregadas`) ficam na execução e
batem com as da pré-validação.

### Respostas do POST

| HTTP | `codigo` | Quando | O que fazer |
|------|----------|--------|-------------|
| 202 | — | Execução criada e trabalhador iniciado | Acompanhar pelo `Location` |
| 404 | `upload_nao_encontrado` | O upload não existe | — |
| 409 | `execucao_existente` | O upload já tem execução (`execucao_id` no detalhe e `Location`) | Consultar essa execução |
| 409 | `estado_invalido` | O upload não está `pre_validada` | Pré-validar primeiro |
| 409 | `operacao_em_andamento` | Outra operação está em curso (`Retry-After: 5`) | Tentar de novo depois |
| 409 | `arquivos_alterados` | Os arquivos guardados não conferem | Enviar um novo upload |
| 503 | `servico_indisponivel` | A aplicação ainda está subindo (`Retry-After`) | Tentar de novo |
| 503 | `servico_encerrando` | O servidor está desligando (`Retry-After`) | Tentar de novo depois da subida |
| 503 | `recuperacao_pendente` | Uma execução anterior aguarda recuperação | Tentar de novo; avisar a operação se persistir |
| 503 | `banco_ocupado` | O banco de metadados está ocupado (`Retry-After`) | Tentar de novo |
| 507 | `espaco_insuficiente` | Falta disco para a cópia, o staging ou o backup | Liberar espaço |
| 500 | `execucao_nao_iniciada` | A execução foi criada, mas o trabalhador não subiu; ficou `falhou` | Enviar um novo upload |
| 500 | `execucao_nao_iniciada_pendente` | Igual ao anterior, mas sem confirmação do registro; a recuperação resolve | Consultar pelo `Location` |
| 500 | `erro_interno` | Erro inesperado, sem detalhes (o detalhe vai para o log) | Avisar a operação |

Todos os erros vêm como `{"detail": {"codigo": ..., "mensagem": ...}}`. Nenhuma resposta
traz caminho de arquivo, texto de exceção ou traceback.

### Estados de uma execução (GET)

| `estado` | Significado |
|----------|-------------|
| `processando` | Em andamento. Com `interrompida: true`, o processo que executava morreu e a execução aguarda a recuperação. |
| `concluida` | O banco operacional foi trocado; as contagens estão preenchidas. |
| `falhou` | Não concluiu. `codigo_erro` diz o tipo da falha (tabela abaixo). |

| `codigo_erro` | O que aconteceu com o banco operacional |
|---------------|------------------------------------------|
| `falha_dados` | Os dados foram recusados; o operacional não foi tocado. |
| `falha_tecnica` | Falha técnica antes da troca; o operacional não foi tocado. |
| `falha_tecnica_banco_restaurado` | A falha aconteceu durante a troca; o operacional voltou ao estado anterior. |
| `falha_tecnica_intervencao_manual` | O operacional não foi restaurado; é preciso verificar manualmente. |

## 2. Uma execução por upload

Cada upload tem no máximo uma execução, e o banco garante isso. Depois de criada a
execução, o upload está "consumido", mesmo que ela falhe. Para executar de novo os mesmos
dados, **envie um novo upload** e repita a pré-validação e o POST. Um segundo POST no
mesmo upload devolve `409 execucao_existente`, apontando para a execução que já existe.

## 3. Processo morto e recuperação

Se o processo morrer durante uma execução (queda, `kill`, falta de energia), a execução
fica `processando` com a trava ainda gravada. Quando a trava expira (60 s sem renovação),
a recuperação acontece em um destes dois momentos:

- na próxima subida do servidor; ou
- na próxima operação que pedir a trava (pré-validação ou execução) numa instância viva.

O resultado da recuperação depende de onde a execução parou:

- Antes da troca do operacional, ela vira `falhou` (`falha_tecnica`) e o operacional fica
  intacto.
- Durante a troca, o operacional é restaurado a partir do backup verificado e a execução
  vira `falhou` (`falha_tecnica_banco_restaurado`). Se não houver como restaurar com
  segurança, a execução **fica pendente**: o serviço responde `503 recuperacao_pendente` e
  a operação precisa intervir.
- Depois do commit da troca, ela já está `concluida` e não há nada a recuperar.

Uma subida enquanto a trava da execução morta ainda está válida, com a execução na
promoção, é recusada (o servidor não sobe). Basta subir de novo depois da expiração.

## 4. Desligamento

Ao receber o pedido de desligamento, o servidor para de aceitar requisições e espera o
trabalhador terminar por até **30 s**. O banco de metadados só é fechado quando não há
trabalhador ativo. O que acontece depois disso depende do sinal:

- **SIGINT (Ctrl+C) ou encerramento sem sinal**: o processo continua vivo até a execução
  terminar, com a trava renovada, e então sai.
- **SIGBREAK (Windows, Ctrl+Break)**: o uvicorn 0.58 relança o sinal depois do prazo, e o
  processo sai com código 3 no meio da execução. A trava fica gravada até expirar, e a
  recuperação (seção 3) trata a execução: o operacional fica intacto ou é restaurado, e o
  upload precisa ser reenviado.
- **SIGTERM (Linux)**: não verificado.

Recomendação para o supervisor do processo (serviço, contêiner): dar uma janela de
desligamento **maior que 30 s + a duração esperada de uma execução**. Evite desligar o
serviço com uma execução em andamento; consulte o GET antes.

## 5. Limpeza das áreas temporárias

A execução remove a própria área `runs/<upload>/.exec-<execucao>/` ao terminar. Se o
processo morrer, ou se a remoção falhar (arquivo em uso, por exemplo), a área fica para
trás. Quando a remoção falha, um marcador `.exec-<execucao>.limpeza.json` registra as
tentativas.

A limpeza automática roda no início de cada execução e de cada pré-validação, com a trava
global em mãos. **Não roda na subida.** Ela só remove:

- áreas `.exec-<uuid>` cuja execução seja deste upload e esteja `concluida` ou `falhou`
  segundo o banco de metadados (uma execução `processando` nunca é tocada), sem nenhuma
  modificação há **24 h** ou mais, contendo só o que a execução cria (`raw`, `processed`,
  `staging.db` e `staging.db-journal`) e sem links ou junctions;
- o marcador, depois que a área sumiu, quando a execução está finalizada;
- restos `.exec-<id>.limpeza.json.tmp-<uuid>` com mais de 24 h.

Em toda chamada, a limpeza:

- remove no máximo 20 itens; o resto sai nas próximas;
- confere a posse da trava antes de cada remoção e para na hora se a perdeu;
- mantém o item em qualquer dúvida: nome fora do padrão, link, troca do diretório entre a
  conferência e a remoção, banco de metadados indisponível;
- nunca transforma uma execução válida em falha.

Ela nunca toca nos arquivos originais do upload (`runs/<upload>/raw/`), nas áreas
`.parcial-*`, nos backups, nas sobras de promoção (`.promocao-*`, `.descartado-*`) nem no
banco operacional. As áreas `.pre-*` da pré-validação têm a limpeza própria delas, com as
mesmas garantias.

Retenção dos backups: não há remoção automática. Cada execução que troca o operacional
grava um backup em `backups/`; a operação decide quando apagá-los.

## 6. Limitações conhecidas

- O SIGTERM no Linux não foi verificado (seção 4).
- Os cenários `503 recuperacao_pendente` e `507 espaco_insuficiente` foram verificados com
  o cliente de testes, não com um servidor uvicorn real. O disco cheio foi **simulado**
  (erro injetado ou limite de páginas do SQLite), não reproduzido num volume cheio de verdade.
- Um processo que tenha perdido a trava e fique parado por mais de 24 h pode ter a área
  removida. Ao voltar, ele falha ao ler a própria cópia, e o fencing da trava impede que
  grave qualquer desfecho. O operacional não é afetado.
- A conferência de espaço em disco é preventiva. A proteção contra falha durante a escrita
  no operacional é a restauração verificada (seção 3).
