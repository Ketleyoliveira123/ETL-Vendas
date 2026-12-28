"""Esquema do banco de metadados (app_meta.db) e sua inicialização.

As regras de integridade ficam no próprio SQLite (CHECK, FK, índices e triggers),
para valerem também contra SQL direto e contra bugs da aplicação. O Python continua
sendo a validação autoritativa de UUIDs e datas recebidos de fora.

Versões (`PRAGMA user_version`), sempre aplicadas em ordem e na mesma transação:
- v1: esquema base (P4.2);
- v2 (P4.5.3): migração ADITIVA. `execucoes.backup_sha256` guarda o SHA-256 do arquivo
  de backup do operacional, a referência que a restauração confere antes de usá-lo (I6).
  O T11 exige o hash na transição `backup → promocao` e o torna imutável.
- v3 (P4.5.7): migração ADITIVA para a primeira execução, sem operacional. A coluna
  `execucoes.ausencia_reserva` registra que o operacional NÃO existia antes da execução
  (o "backup de ausência") e guarda a identidade (`volume:índice`) do arquivo que a
  tentativa reservou para a promoção: é a prova de que um operacional encontrado depois
  foi criado pela tentativa. O T11 é recriado (mesmo nome): a promoção exige EXATAMENTE um
  dos dois registros, hash do backup ou ausência, e ambos são imutáveis. Banco ausente
  nunca se confunde com backup ausente: sem nenhum dos dois, a transição é recusada.

Um banco novo passa pelo mesmo caminho de um migrado (v1, v2 e depois v3): todos
terminam com esquemas idênticos.

Este módulo não conhece o banco operacional (salesflow.db).
"""
import sqlite3
import time

from api.meta.conexao import ConfiguracaoBancoInvalida, conectar, transacao

VERSAO_ESQUEMA = 3

_HEX = "[0-9a-f]"
# UUID v4 canônico (minúsculo, com hífens, versão 4, variante 8/9/a/b)
PADRAO_UUID = f"{_HEX * 8}-{_HEX * 4}-4{_HEX * 3}-[89ab]{_HEX * 3}-{_HEX * 12}"

ETAPAS = ("limpeza", "integracao", "carga", "validacao_staging", "backup", "promocao")


class EsquemaIncompativel(Exception):
    """O banco tem uma versão de esquema que esta aplicação não conhece."""


def _data(coluna):
    """Data real no formato AAAA-MM-DDTHH:MM:SS.mmmZ, ou NULL.

    Adotado após o experimento F2 (tests/test_esquema_meta.py): o strftime do SQLite
    normaliza ou anula datas impossíveis, então o valor só volta idêntico se for válido.
    """
    return f"strftime('%Y-%m-%dT%H:%M:%fZ', {coluna}) IS {coluna}"


def _uuid(coluna):
    return f"{coluna} GLOB '{PADRAO_UUID}'"


def _ordinal_etapa(referencia):
    casos = " ".join(f"WHEN '{etapa}' THEN {i}" for i, etapa in enumerate(ETAPAS, start=1))
    return f"(CASE {referencia} {casos} END)"


def _abortar(mensagem):
    return f"SELECT RAISE(ABORT, '{mensagem}');"


_TRAVA_DA_EXECUCAO = (
    "EXISTS (SELECT 1 FROM trava WHERE id = 1 AND operacao = 'execucao' AND referencia = {ref})"
)

DDL_V1 = [
    # --- uploads ---------------------------------------------------------------------
    f"""
    CREATE TABLE uploads (
        id                    TEXT PRIMARY KEY CHECK ({_uuid('id')}),
        estado                TEXT NOT NULL CHECK (estado IN ('recebida', 'pre_validada', 'descartada')),
        criado_em             TEXT NOT NULL CHECK ({_data('criado_em')}),
        atualizado_em         TEXT NOT NULL CHECK ({_data('atualizado_em')}),
        pre_validado_em       TEXT CHECK ({_data('pre_validado_em')}),
        pre_lidas             INTEGER CHECK (pre_lidas >= 0),
        pre_aprovadas         INTEGER CHECK (pre_aprovadas >= 0),
        pre_rejeitadas        INTEGER CHECK (pre_rejeitadas >= 0),
        descartado_em         TEXT CHECK ({_data('descartado_em')}),
        motivo_descarte       TEXT CHECK (motivo_descarte IN ('usuario', 'pre_validacao_falhou', 'expirada')),
        mensagem              TEXT,
        arquivos_removidos_em TEXT CHECK ({_data('arquivos_removidos_em')}),
        CHECK (atualizado_em >= criado_em),
        CHECK (CASE estado
            WHEN 'recebida' THEN
                    pre_validado_em IS NULL AND pre_lidas IS NULL AND pre_aprovadas IS NULL
                AND pre_rejeitadas IS NULL AND descartado_em IS NULL AND motivo_descarte IS NULL
            WHEN 'pre_validada' THEN
                    pre_validado_em IS NOT NULL AND pre_lidas IS NOT NULL
                AND pre_aprovadas IS NOT NULL AND pre_rejeitadas IS NOT NULL
                AND pre_lidas = pre_aprovadas + pre_rejeitadas
                AND descartado_em IS NULL AND motivo_descarte IS NULL
            WHEN 'descartada' THEN
                    descartado_em IS NOT NULL AND motivo_descarte IS NOT NULL
            ELSE 0 END),
        CHECK (CASE WHEN motivo_descarte = 'pre_validacao_falhou'
                    THEN mensagem IS NOT NULL AND pre_validado_em IS NULL
                    ELSE 1 END),
        CHECK (arquivos_removidos_em IS NULL OR estado <> 'recebida')
    ) STRICT
    """,
    # --- arquivos_upload ---------------------------------------------------------------
    """
    CREATE TABLE arquivos_upload (
        upload_id     TEXT NOT NULL REFERENCES uploads(id) ON DELETE RESTRICT,
        tipo          TEXT NOT NULL CHECK (tipo IN ('vendas', 'clientes', 'produtos')),
        nome_original TEXT NOT NULL CHECK (length(nome_original) BETWEEN 1 AND 255),
        tamanho_bytes INTEGER NOT NULL CHECK (tamanho_bytes > 0),
        sha256        TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
        PRIMARY KEY (upload_id, tipo)
    ) STRICT
    """,
    # --- execucoes -----------------------------------------------------------------------
    f"""
    CREATE TABLE execucoes (
        id                   TEXT PRIMARY KEY CHECK ({_uuid('id')}),
        upload_id            TEXT NOT NULL UNIQUE REFERENCES uploads(id) ON DELETE RESTRICT,
        estado               TEXT NOT NULL CHECK (estado IN ('processando', 'concluida', 'falhou')),
        etapa                TEXT NOT NULL CHECK (etapa IN ({", ".join(f"'{e}'" for e in ETAPAS)})),
        iniciado_em          TEXT NOT NULL CHECK ({_data('iniciado_em')}),
        atualizado_em        TEXT NOT NULL CHECK ({_data('atualizado_em')}),
        finalizado_em        TEXT CHECK ({_data('finalizado_em')}),
        lidas                INTEGER CHECK (lidas >= 0),
        aprovadas            INTEGER CHECK (aprovadas >= 0),
        rejeitadas           INTEGER CHECK (rejeitadas >= 0),
        integradas           INTEGER CHECK (integradas >= 0),
        carregadas           INTEGER CHECK (carregadas >= 0),
        tipo_erro            TEXT CHECK (tipo_erro IN ('dados', 'tecnico')),
        mensagem_erro        TEXT,
        backup_verificado_em TEXT CHECK ({_data('backup_verificado_em')}),
        banco_restaurado     INTEGER CHECK (banco_restaurado IN (0, 1)),
        backup_removido_em   TEXT CHECK ({_data('backup_removido_em')}),
        CHECK (atualizado_em >= iniciado_em),
        CHECK (finalizado_em IS NULL OR finalizado_em >= iniciado_em),
        CHECK (backup_verificado_em IS NULL OR backup_verificado_em >= iniciado_em),
        CHECK (CASE estado
            WHEN 'processando' THEN
                    finalizado_em IS NULL AND tipo_erro IS NULL AND mensagem_erro IS NULL
                AND banco_restaurado IS NULL AND backup_removido_em IS NULL
            WHEN 'concluida' THEN
                    finalizado_em IS NOT NULL AND lidas IS NOT NULL AND aprovadas IS NOT NULL
                AND rejeitadas IS NOT NULL AND integradas IS NOT NULL AND carregadas IS NOT NULL
                AND tipo_erro IS NULL AND mensagem_erro IS NULL
                AND backup_verificado_em IS NOT NULL AND banco_restaurado IS NULL
                AND etapa = 'promocao'
            WHEN 'falhou' THEN
                    finalizado_em IS NOT NULL AND tipo_erro IS NOT NULL AND mensagem_erro IS NOT NULL
            ELSE 0 END),
        CHECK (lidas IS NULL OR (aprovadas IS NOT NULL AND rejeitadas IS NOT NULL
                                 AND lidas = aprovadas + rejeitadas)),
        CHECK (CASE WHEN etapa = 'promocao' THEN backup_verificado_em IS NOT NULL ELSE 1 END),
        CHECK (backup_verificado_em IS NULL OR etapa = 'promocao')
    ) STRICT
    """,
    # --- trava -------------------------------------------------------------------------
    f"""
    CREATE TABLE trava (
        id           INTEGER PRIMARY KEY CHECK (id = 1),
        token        TEXT NOT NULL CHECK ({_uuid('token')}),
        operacao     TEXT NOT NULL CHECK (operacao IN ('pre_validacao', 'execucao', 'retencao')),
        referencia   TEXT,
        instancia    TEXT NOT NULL CHECK ({_uuid('instancia')}),
        pid          INTEGER NOT NULL CHECK (pid > 0),
        adquirida_em TEXT NOT NULL CHECK ({_data('adquirida_em')}),
        renovada_em  TEXT NOT NULL CHECK ({_data('renovada_em')}),
        expira_em    TEXT NOT NULL CHECK ({_data('expira_em')}),
        CHECK (renovada_em >= adquirida_em AND expira_em > renovada_em),
        CHECK (CASE operacao WHEN 'retencao' THEN 1 ELSE referencia IS NOT NULL END)
    ) STRICT
    """,
    # --- índices -----------------------------------------------------------------------
    "CREATE UNIQUE INDEX ux_execucao_ativa ON execucoes(estado) WHERE estado = 'processando'",
    "CREATE INDEX ix_execucoes_finalizado ON execucoes(finalizado_em) WHERE finalizado_em IS NOT NULL",
    "CREATE INDEX ix_uploads_estado_criado ON uploads(estado, criado_em)",
    # --- T1: upload nasce 'recebida' ------------------------------------------------------
    f"""
    CREATE TRIGGER t1_upload_nasce_recebida BEFORE INSERT ON uploads
    WHEN NEW.estado IS NOT 'recebida'
    BEGIN {_abortar('T1: upload deve ser criado no estado recebida')} END
    """,
    # --- T2: transições e imutabilidade de uploads ---------------------------------------
    f"""
    CREATE TRIGGER t2_upload_atualizacao BEFORE UPDATE ON uploads
    WHEN NEW.id IS NOT OLD.id OR NEW.criado_em IS NOT OLD.criado_em
      OR NOT (OLD.estado = NEW.estado
              OR (OLD.estado = 'recebida' AND NEW.estado IN ('pre_validada', 'descartada'))
              OR (OLD.estado = 'pre_validada' AND NEW.estado = 'descartada'))
      OR (OLD.estado <> 'recebida' AND (NEW.pre_validado_em IS NOT OLD.pre_validado_em
            OR NEW.pre_lidas IS NOT OLD.pre_lidas OR NEW.pre_aprovadas IS NOT OLD.pre_aprovadas
            OR NEW.pre_rejeitadas IS NOT OLD.pre_rejeitadas))
      OR (OLD.estado = 'descartada' AND (NEW.descartado_em IS NOT OLD.descartado_em
            OR NEW.motivo_descarte IS NOT OLD.motivo_descarte OR NEW.mensagem IS NOT OLD.mensagem))
      OR (OLD.arquivos_removidos_em IS NOT NULL
          AND NEW.arquivos_removidos_em IS NOT OLD.arquivos_removidos_em)
    BEGIN {_abortar('T2: transicao ou alteracao de upload nao permitida')} END
    """,
    # --- T3: pre_validada exige os 3 arquivos ----------------------------------------------
    f"""
    CREATE TRIGGER t3_upload_pre_validada_exige_arquivos BEFORE UPDATE OF estado ON uploads
    WHEN OLD.estado = 'recebida' AND NEW.estado = 'pre_validada'
     AND (SELECT count(*) FROM arquivos_upload WHERE upload_id = NEW.id) <> 3
    BEGIN {_abortar('T3: pre-validacao exige os tres arquivos registrados')} END
    """,
    # --- T4: não descarta upload com execução ----------------------------------------------
    f"""
    CREATE TRIGGER t4_upload_descarte_sem_execucao BEFORE UPDATE OF estado ON uploads
    WHEN NEW.estado = 'descartada' AND OLD.estado <> 'descartada'
     AND EXISTS (SELECT 1 FROM execucoes WHERE upload_id = NEW.id)
    BEGIN {_abortar('T4: upload com execucao nao pode ser descartado')} END
    """,
    # --- T5: uploads nunca são apagados (D7) -----------------------------------------------
    f"""
    CREATE TRIGGER t5_upload_sem_exclusao BEFORE DELETE ON uploads
    BEGIN {_abortar('T5: uploads nao podem ser excluidos')} END
    """,
    # --- T6: arquivo só para upload existente em 'recebida' ---------------------------------
    f"""
    CREATE TRIGGER t6_arquivo_so_em_recebida BEFORE INSERT ON arquivos_upload
    WHEN (SELECT estado FROM uploads WHERE id = NEW.upload_id) IS NOT 'recebida'
    BEGIN {_abortar('T6: arquivo so pode ser registrado em upload recebida')} END
    """,
    # --- T7a / T7b: arquivos imutáveis ------------------------------------------------------
    f"""
    CREATE TRIGGER t7a_arquivo_sem_alteracao BEFORE UPDATE ON arquivos_upload
    BEGIN {_abortar('T7: arquivos de upload sao imutaveis')} END
    """,
    f"""
    CREATE TRIGGER t7b_arquivo_sem_exclusao BEFORE DELETE ON arquivos_upload
    BEGIN {_abortar('T7: arquivos de upload nao podem ser excluidos')} END
    """,
    # --- T8: criação de execução ------------------------------------------------------------
    f"""
    CREATE TRIGGER t8_execucao_criacao BEFORE INSERT ON execucoes
    WHEN NEW.estado IS NOT 'processando' OR NEW.etapa IS NOT 'limpeza'
      OR NEW.backup_verificado_em IS NOT NULL
      OR (SELECT estado FROM uploads WHERE id = NEW.upload_id) IS NOT 'pre_validada'
      OR NOT {_TRAVA_DA_EXECUCAO.format(ref='NEW.id')}
    BEGIN {_abortar('T8: execucao exige upload pre_validada, trava e inicio em limpeza')} END
    """,
    # --- T9: transições, avanço sequencial e imutabilidade de execuções ----------------------
    f"""
    CREATE TRIGGER t9_execucao_atualizacao BEFORE UPDATE ON execucoes
    WHEN NEW.id IS NOT OLD.id OR NEW.upload_id IS NOT OLD.upload_id
      OR NEW.iniciado_em IS NOT OLD.iniciado_em
      OR NOT (OLD.estado = NEW.estado
              OR (OLD.estado = 'processando' AND NEW.estado IN ('concluida', 'falhou')))
      OR (OLD.estado = 'processando' AND NEW.estado IN ('processando', 'concluida')
          AND NOT {_TRAVA_DA_EXECUCAO.format(ref='OLD.id')})
      OR (NEW.etapa IS NOT OLD.etapa
          AND {_ordinal_etapa('NEW.etapa')} IS NOT {_ordinal_etapa('OLD.etapa')} + 1)
      OR (OLD.backup_verificado_em IS NOT NULL
          AND NEW.backup_verificado_em IS NOT OLD.backup_verificado_em)
      OR (OLD.backup_removido_em IS NOT NULL
          AND NEW.backup_removido_em IS NOT OLD.backup_removido_em)
      OR (OLD.estado <> 'processando' AND (NEW.etapa IS NOT OLD.etapa
            OR NEW.finalizado_em IS NOT OLD.finalizado_em
            OR NEW.lidas IS NOT OLD.lidas OR NEW.aprovadas IS NOT OLD.aprovadas
            OR NEW.rejeitadas IS NOT OLD.rejeitadas OR NEW.integradas IS NOT OLD.integradas
            OR NEW.carregadas IS NOT OLD.carregadas OR NEW.tipo_erro IS NOT OLD.tipo_erro
            OR NEW.mensagem_erro IS NOT OLD.mensagem_erro
            OR NEW.backup_verificado_em IS NOT OLD.backup_verificado_em
            OR NEW.banco_restaurado IS NOT OLD.banco_restaurado))
    BEGIN {_abortar('T9: transicao ou alteracao de execucao nao permitida')} END
    """,
    # --- T10: execuções nunca são apagadas -------------------------------------------------
    f"""
    CREATE TRIGGER t10_execucao_sem_exclusao BEFORE DELETE ON execucoes
    BEGIN {_abortar('T10: execucoes nao podem ser excluidas')} END
    """,
]

# --- v2: hash do backup do operacional (migração aditiva) ---------------------------------
MIGRACAO_V2 = [
    # Só existe com o backup verificado (e o T8 impede backup verificado na criação).
    """
    ALTER TABLE execucoes ADD COLUMN backup_sha256 TEXT CHECK (backup_sha256 IS NULL OR (
        length(backup_sha256) = 64 AND backup_sha256 NOT GLOB '*[^0-9a-f]*'
        AND backup_verificado_em IS NOT NULL))
    """,
    # T11, estreito de propósito: só age na transição legítima backup → promocao e em
    # qualquer troca do hash. As demais violações continuam atribuídas ao T9 e aos CHECKs.
    # Execuções da v1 já em promocao ficam sem hash: a restauração as reprova (I6).
    f"""
    CREATE TRIGGER t11_execucao_hash_do_backup BEFORE UPDATE ON execucoes
    WHEN (OLD.etapa = 'backup' AND NEW.etapa = 'promocao' AND NEW.backup_verificado_em IS NOT NULL
          AND NEW.backup_sha256 IS NULL)
      OR (NEW.backup_sha256 IS NOT OLD.backup_sha256
          AND NOT (OLD.etapa = 'backup' AND NEW.etapa = 'promocao'))
    BEGIN {_abortar('T11: promocao exige o hash do backup, que e imutavel')} END
    """,
]

# --- v3: backup de ausência (primeira execução sem operacional), migração aditiva -----------
MIGRACAO_V3 = [
    # `<volume>:<índice>` do arquivo reservado; só com a ausência verificada e sem hash.
    """
    ALTER TABLE execucoes ADD COLUMN ausencia_reserva TEXT CHECK (ausencia_reserva IS NULL OR (
        ausencia_reserva GLOB '[0-9]*:[0-9]*' AND ausencia_reserva NOT GLOB '*[^0-9:]*'
        AND length(ausencia_reserva) - length(replace(ausencia_reserva, ':', '')) = 1
        AND length(ausencia_reserva) <= 80
        AND backup_sha256 IS NULL AND backup_verificado_em IS NOT NULL))
    """,
    "DROP TRIGGER t11_execucao_hash_do_backup",
    # Mesmo nome e mesmo escopo estreito do T11 da v2, agora com as duas referências.
    f"""
    CREATE TRIGGER t11_execucao_hash_do_backup BEFORE UPDATE ON execucoes
    WHEN (OLD.etapa = 'backup' AND NEW.etapa = 'promocao' AND NEW.backup_verificado_em IS NOT NULL
          AND (NEW.backup_sha256 IS NULL) = (NEW.ausencia_reserva IS NULL))
      OR ((NEW.backup_sha256 IS NOT OLD.backup_sha256 OR NEW.ausencia_reserva IS NOT OLD.ausencia_reserva)
          AND NOT (OLD.etapa = 'backup' AND NEW.etapa = 'promocao'))
    BEGIN {_abortar('T11: promocao exige o hash do backup ou o registro de ausencia (um dos dois); ambos imutaveis')} END
    """,
]

MIGRACOES = {1: DDL_V1, 2: MIGRACAO_V2, 3: MIGRACAO_V3}  # versão alcançada → comandos


# A troca para WAL num banco novo pode devolver SQLITE_BUSY/SQLITE_LOCKED de imediato
# (sem passar pelo busy timeout) quando vários processos a tentam ao mesmo tempo.
LIMITE_ATIVACAO_WAL = 5.0
INTERVALO_ATIVACAO_WAL = 0.01
_CODIGOS_REPETIVEIS = {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}


def _repetivel(erro):
    codigo = getattr(erro, "sqlite_errorcode", None)
    # códigos estendidos (ex.: SQLITE_BUSY_SNAPSHOT) carregam o primário no byte baixo
    return codigo is not None and (codigo & 0xFF) in _CODIGOS_REPETIVEIS


def _ativar_wal(conn, limite=LIMITE_ATIVACAO_WAL, intervalo=INTERVALO_ATIVACAO_WAL):
    modo = conn.execute("PRAGMA journal_mode").fetchone()[0]
    if str(modo).lower() != "wal":
        prazo = time.monotonic() + limite
        while True:
            try:
                modo = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
                break
            except sqlite3.OperationalError as erro:
                if not _repetivel(erro) or time.monotonic() >= prazo:
                    raise
                time.sleep(intervalo)
    if str(modo).lower() != "wal":
        raise ConfiguracaoBancoInvalida(
            f"journal_mode efetivo = {modo!r}, esperado 'wal' (o banco precisa estar em disco local)"
        )


def inicializar_banco_meta(settings, timeout=None):
    """Cria ou confere o app_meta.db de `settings.banco_meta`. Idempotente.

    - cria apenas `settings.data_dir` (nunca runs/ nem backups/);
    - ativa e verifica o modo WAL (persistente no arquivo);
    - numa transação IMMEDIATE: aplica, em ordem, as versões que faltam até
      `VERSAO_ESQUEMA` (0 → v1 → v2 → v3; 1 → v2 → v3; 2 → v3; 3 → nada); versão maior →
      EsquemaIncompativel, sem alterar nada. Falha no meio desfaz tudo.

    Retorna a versão do esquema após a inicialização.
    """
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    argumentos = {} if timeout is None else {"timeout": timeout}

    with conectar(settings.banco_meta, **argumentos) as conn:
        _ativar_wal(conn)
        with transacao(conn):
            versao = conn.execute("PRAGMA user_version").fetchone()[0]
            if versao > VERSAO_ESQUEMA:
                raise EsquemaIncompativel(
                    f"banco de metadados na versão {versao}; esta aplicação conhece até a "
                    f"{VERSAO_ESQUEMA}"
                )
            if versao < VERSAO_ESQUEMA:
                for alvo in range(versao + 1, VERSAO_ESQUEMA + 1):
                    for comando in MIGRACOES[alvo]:
                        conn.execute(comando)
                conn.execute(f"PRAGMA user_version = {VERSAO_ESQUEMA}")
        return conn.execute("PRAGMA user_version").fetchone()[0]
