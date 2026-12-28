"""Testes do esquema v1 do banco de metadados (P4.2, Etapa 2).

As regras são verificadas com SQL direto, em conexões sqlite3 cruas, para provar
que são impostas pelo próprio SQLite e não por validações em Python.
Todos os bancos ficam em tmp_path.
"""
import sqlite3

import pytest

# --- Experimento F2: validação de data real no SQLite -------------------------------
# Critério aprovado: o reforço `strftime(...) IS col` só é adotado se TODOS os casos
# abaixo se comportarem como esperado nesta versão do SQLite.

CHECK_F2 = "strftime('%Y-%m-%dT%H:%M:%fZ', d) IS d"


@pytest.fixture
def tabela_f2(tmp_path):
    conn = sqlite3.connect(tmp_path / "f2.db", autocommit=True)
    conn.execute(f"CREATE TABLE exp (d TEXT CHECK ({CHECK_F2}))")
    yield conn
    conn.close()


@pytest.mark.parametrize(
    "valor",
    ["2026-12-19T14:03:22.517Z", "2028-02-29T00:00:00.000Z", "2026-12-31T23:59:59.999Z"],
)
def test_f2_aceita_data_valida(tabela_f2, valor):
    tabela_f2.execute("INSERT INTO exp VALUES (?)", (valor,))


def test_f2_aceita_null(tabela_f2):
    tabela_f2.execute("INSERT INTO exp VALUES (NULL)")


@pytest.mark.parametrize(
    "valor",
    [
        "2026-02-30T10:00:00.000Z",   # dia impossível
        "2026-02-29T10:00:00.000Z",   # 29/02 em ano não bissexto
        "2026-04-31T10:00:00.000Z",
        "2026-13-01T10:00:00.000Z",   # mês impossível
        "2026-12-19T25:00:00.000Z",   # hora impossível
        "2026-12-19T10:60:00.000Z",
        "2026-12-19T10:00:00Z",       # sem milissegundos
        "2026-12-19T10:00:00.5Z",
        "2026-12-19T10:00:00.000",    # sem Z
        "2026-12-19 10:00:00.000Z",   # espaço em vez de T
        "2026-12-19T10:00:00.000+00:00",
        "texto",
    ],
)
def test_f2_rejeita_data_invalida(tabela_f2, valor):
    with pytest.raises(sqlite3.IntegrityError):
        tabela_f2.execute("INSERT INTO exp VALUES (?)", (valor,))


# =====================================================================================
# Esquema v1
# =====================================================================================

import uuid  # noqa: E402

from api.meta.conexao import conectar  # noqa: E402
from api.meta.esquema import (  # noqa: E402
    ETAPAS,
    VERSAO_ESQUEMA,
    EsquemaIncompativel,
    inicializar_banco_meta,
)

TABELAS = {"uploads", "arquivos_upload", "execucoes", "trava"}
INDICES = {"ux_execucao_ativa", "ix_execucoes_finalizado", "ix_uploads_estado_criado"}
TRIGGERS = {
    "t1_upload_nasce_recebida", "t2_upload_atualizacao", "t3_upload_pre_validada_exige_arquivos",
    "t4_upload_descarte_sem_execucao", "t5_upload_sem_exclusao", "t6_arquivo_so_em_recebida",
    "t7a_arquivo_sem_alteracao", "t7b_arquivo_sem_exclusao", "t8_execucao_criacao",
    "t9_execucao_atualizacao", "t10_execucao_sem_exclusao", "t11_execucao_hash_do_backup",
}
TIPOS = ("vendas", "clientes", "produtos")
HASH_OK = "0123456789abcdef" * 4


def t(n):
    """Data válida do contrato, n segundos após uma base fixa (ordem garantida)."""
    return f"2026-12-19T10:{n // 60:02d}:{n % 60:02d}.000Z"


def novo_id():
    return str(uuid.uuid4())


def objetos(conn, tipo):
    linhas = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = ? AND name NOT LIKE 'sqlite_%'", (tipo,)
    )
    return {linha[0] for linha in linhas}


@pytest.fixture
def banco(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    return settings_tmp.banco_meta


@pytest.fixture(params=[True, False], ids=["fk_on", "fk_off"])
def sql(banco, request):
    """Conexão sqlite3 CRUA (sem conectar()), com foreign_keys ligado ou desligado.

    Com fk_off se prova que as regras não dependem do PRAGMA da aplicação.
    """
    conn = sqlite3.connect(banco, autocommit=True)
    conn.execute(f"PRAGMA foreign_keys = {'ON' if request.param else 'OFF'}")
    yield conn
    conn.close()


def viola(conn, comando, parametros=(), regra=None):
    with pytest.raises(sqlite3.IntegrityError) as info:
        conn.execute(comando, parametros)
    if regra:
        assert regra in str(info.value), str(info.value)
    return str(info.value)


# --- construtores de cenário, sempre por SQL direto --------------------------------------

def criar_upload(c, uid=None):
    uid = uid or novo_id()
    c.execute(
        "INSERT INTO uploads (id, estado, criado_em, atualizado_em) VALUES (?, 'recebida', ?, ?)",
        (uid, t(0), t(0)),
    )
    return uid


def registrar_arquivos(c, uid, tipos=TIPOS):
    for tipo in tipos:
        c.execute(
            "INSERT INTO arquivos_upload (upload_id, tipo, nome_original, tamanho_bytes, sha256) "
            "VALUES (?, ?, ?, 100, ?)",
            (uid, tipo, f"{tipo}.csv", HASH_OK),
        )


def pre_validar(c, uid):
    c.execute(
        "UPDATE uploads SET estado = 'pre_validada', pre_validado_em = ?, pre_lidas = 10, "
        "pre_aprovadas = 8, pre_rejeitadas = 2, atualizado_em = ? WHERE id = ?",
        (t(1), t(1), uid),
    )


def upload_pre_validado(c):
    uid = criar_upload(c)
    registrar_arquivos(c, uid)
    pre_validar(c, uid)
    return uid


def adquirir_trava(c, referencia, operacao="execucao"):
    c.execute(
        "INSERT INTO trava (id, token, operacao, referencia, instancia, pid, adquirida_em, "
        "renovada_em, expira_em) VALUES (1, ?, ?, ?, ?, 4321, ?, ?, ?)",
        (novo_id(), operacao, referencia, novo_id(), t(2), t(2), t(62)),
    )


def soltar_trava(c):
    c.execute("DELETE FROM trava")


def criar_execucao(c, uid=None):
    uid = uid or upload_pre_validado(c)
    eid = novo_id()
    adquirir_trava(c, eid)
    c.execute(
        "INSERT INTO execucoes (id, upload_id, estado, etapa, iniciado_em, atualizado_em) "
        "VALUES (?, ?, 'processando', 'limpeza', ?, ?)",
        (eid, uid, t(3), t(3)),
    )
    return eid


def mudar_etapa(c, eid, etapa, backup_verificado=None):
    if backup_verificado is None:
        c.execute("UPDATE execucoes SET etapa = ?, atualizado_em = ? WHERE id = ?", (etapa, t(10), eid))
    else:
        c.execute(
            "UPDATE execucoes SET etapa = ?, backup_verificado_em = ?, backup_sha256 = ?, atualizado_em = ? "
            "WHERE id = ?",
            (etapa, backup_verificado, HASH_OK, t(10), eid),
        )


def avancar_ate(c, eid, etapa_final):
    for etapa in ETAPAS[1 : ETAPAS.index(etapa_final) + 1]:
        mudar_etapa(c, eid, etapa, backup_verificado=t(9) if etapa == "promocao" else None)


SQL_CONCLUIR = (
    "UPDATE execucoes SET estado = 'concluida', finalizado_em = ?, atualizado_em = ?, lidas = 10, "
    "aprovadas = 8, rejeitadas = 2, integradas = 8, carregadas = 8 WHERE id = ?"
)
SQL_FALHAR = (
    "UPDATE execucoes SET estado = 'falhou', tipo_erro = 'tecnico', mensagem_erro = 'interrompida', "
    "finalizado_em = ?, atualizado_em = ? WHERE id = ?"
)


def concluir(c, eid):
    c.execute(SQL_CONCLUIR, (t(20), t(20), eid))


def falhar(c, eid):
    c.execute(SQL_FALHAR, (t(20), t(20), eid))


def estado_de(c, tabela, uid):
    return c.execute(f"SELECT estado FROM {tabela} WHERE id = ?", (uid,)).fetchone()[0]


# --- inicialização --------------------------------------------------------------------------

def test_inicializacao_retorna_versao_e_cria_o_banco(settings_tmp):
    assert inicializar_banco_meta(settings_tmp) == VERSAO_ESQUEMA == 3
    assert settings_tmp.banco_meta.is_file()


def test_inicializacao_cria_somente_data_dir_e_o_banco(tmp_path, monkeypatch):
    from api.config import ENV_DATA_DIR, Settings

    monkeypatch.delenv(ENV_DATA_DIR, raising=False)
    settings = Settings.para_diretorio(tmp_path / "novo")

    inicializar_banco_meta(settings)

    assert settings.data_dir.is_dir()
    assert not settings.runs_dir.exists() and not settings.backups_dir.exists()
    nomes = {p.name for p in settings.data_dir.iterdir()}
    assert nomes <= {"app_meta.db", "app_meta.db-wal", "app_meta.db-shm"}
    assert "app_meta.db" in nomes
    assert [p.name for p in tmp_path.iterdir()] == ["novo"]


def test_esquema_tem_as_quatro_tabelas_strict(banco):
    with conectar(banco) as conn:
        assert objetos(conn, "table") == TABELAS
        strict = {l["name"]: l["strict"] for l in conn.execute("PRAGMA table_list") if l["name"] in TABELAS}
        assert strict == {nome: 1 for nome in TABELAS}


def test_esquema_tem_os_indices(banco):
    with conectar(banco) as conn:
        assert INDICES <= objetos(conn, "index")
        definicao = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'ux_execucao_ativa'"
        ).fetchone()[0]
        assert "UNIQUE" in definicao and "WHERE estado = 'processando'" in definicao


def test_esquema_tem_os_doze_triggers(banco):
    with conectar(banco) as conn:
        assert objetos(conn, "trigger") == TRIGGERS
        assert len(TRIGGERS) == 12


def test_versao_e_journal_mode(banco):
    with conectar(banco) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_inicializacao_repetida_e_idempotente(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    with conectar(settings_tmp.banco_meta) as conn:
        uid = criar_upload(conn)

    for _ in range(3):
        assert inicializar_banco_meta(settings_tmp) == 3

    with conectar(settings_tmp.banco_meta) as conn:
        assert objetos(conn, "table") == TABELAS
        assert objetos(conn, "trigger") == TRIGGERS
        assert conn.execute("SELECT id FROM uploads").fetchall()[0][0] == uid


def test_versao_futura_gera_erro_sem_alterar(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    with conectar(settings_tmp.banco_meta) as conn:
        conn.execute("PRAGMA user_version = 4")

    with pytest.raises(EsquemaIncompativel):
        inicializar_banco_meta(settings_tmp)

    with conectar(settings_tmp.banco_meta) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert objetos(conn, "table") == TABELAS


def test_inicializacao_e_atomica_quando_o_ddl_falha(settings_tmp):
    """Versão 0 com um objeto conflitante: nada do esquema fica criado pela metade."""
    settings_tmp.data_dir.mkdir(parents=True, exist_ok=True)
    with conectar(settings_tmp.banco_meta) as conn:
        conn.execute("CREATE TABLE trava (x INTEGER)")  # conflita com o 4º CREATE TABLE

    with pytest.raises(sqlite3.OperationalError, match="already exists"):
        inicializar_banco_meta(settings_tmp)

    with conectar(settings_tmp.banco_meta) as conn:
        assert objetos(conn, "table") == {"trava"}
        assert objetos(conn, "trigger") == set()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0


# --- tipos (STRICT), UUID, hash, datas ------------------------------------------------------

@pytest.mark.parametrize(
    "valor",
    [
        "../../etc", "", "0123456789ABCDEF0123456789ABCDEF",
        str(uuid.uuid4()).upper(),                      # maiúsculo
        str(uuid.uuid1()),                              # versão 1
        str(uuid.uuid4()).replace("-", ""),             # sem hífens
        str(uuid.uuid4()) + "0",                        # 37 caracteres
        "12345678-1234-4234-c234-123456789012",         # variante inválida
    ],
)
def test_uuid_invalido_e_rejeitado(sql, valor):
    viola(sql, "INSERT INTO uploads (id, estado, criado_em, atualizado_em) VALUES (?, 'recebida', ?, ?)",
          (valor, t(0), t(0)))


def test_uuid_valido_e_aceito(sql):
    uid = criar_upload(sql)
    assert estado_de(sql, "uploads", uid) == "recebida"


@pytest.mark.parametrize(
    "campo, valor",
    [("token", "nao-e-uuid"), ("instancia", str(uuid.uuid4()).upper())],
)
def test_uuid_invalido_na_trava(sql, campo, valor):
    valores = {"token": novo_id(), "instancia": novo_id(), campo: valor}
    viola(sql, "INSERT INTO trava (id, token, operacao, referencia, instancia, pid, adquirida_em, "
               "renovada_em, expira_em) VALUES (1, ?, 'retencao', NULL, ?, 1, ?, ?, ?)",
          (valores["token"], valores["instancia"], t(0), t(0), t(60)))


def test_uuid_invalido_na_execucao(sql):
    uid = upload_pre_validado(sql)
    adquirir_trava(sql, "x")
    viola(sql, "INSERT INTO execucoes (id, upload_id, estado, etapa, iniciado_em, atualizado_em) "
               "VALUES ('x', ?, 'processando', 'limpeza', ?, ?)", (uid, t(3), t(3)))


@pytest.mark.parametrize(
    "valor", ["a" * 63, "a" * 65, "A" * 64, "g" * 64, "", "0123456789abcdef" * 3 + "0123456789abcde-"]
)
def test_hash_invalido_e_rejeitado(sql, valor):
    uid = criar_upload(sql)
    viola(sql, "INSERT INTO arquivos_upload VALUES (?, 'vendas', 'v.csv', 10, ?)", (uid, valor))


def test_hash_valido_e_aceito(sql):
    uid = criar_upload(sql)
    registrar_arquivos(sql, uid)
    assert sql.execute("SELECT count(*) FROM arquivos_upload").fetchone()[0] == 3


@pytest.mark.parametrize(
    "valor",
    ["2026-02-30T10:00:00.000Z", "2026-12-19T25:00:00.000Z", "2026-12-19T10:00:00Z",
     "2026-12-19 10:00:00.000Z", "2026-12-19T10:00:00.000+00:00"],
)
def test_data_invalida_e_rejeitada_no_esquema(sql, valor):
    viola(sql, "INSERT INTO uploads (id, estado, criado_em, atualizado_em) VALUES (?, 'recebida', ?, ?)",
          (novo_id(), valor, valor))


def test_data_opcional_aceita_null(sql):
    uid = criar_upload(sql)
    linha = sql.execute("SELECT pre_validado_em, descartado_em FROM uploads WHERE id = ?", (uid,)).fetchone()
    assert linha == (None, None)


def test_atualizado_em_anterior_ao_criado_em_e_rejeitado(sql):
    viola(sql, "INSERT INTO uploads (id, estado, criado_em, atualizado_em) VALUES (?, 'recebida', ?, ?)",
          (novo_id(), t(5), t(4)))


def test_strict_impede_texto_em_coluna_inteira(sql):
    """Sem STRICT, 'abc' passaria por CHECK (tamanho_bytes > 0): texto > número no SQLite."""
    uid = criar_upload(sql)
    viola(sql, "INSERT INTO arquivos_upload VALUES (?, 'vendas', 'v.csv', 'abc', ?)", (uid, HASH_OK))


@pytest.mark.parametrize(
    "tipo, nome, tamanho",
    [("outro", "x.csv", 10), ("vendas", "", 10), ("vendas", "n" * 256, 10), ("vendas", "v.csv", 0)],
)
def test_arquivo_com_campos_invalidos_e_rejeitado(sql, tipo, nome, tamanho):
    uid = criar_upload(sql)
    viola(sql, "INSERT INTO arquivos_upload VALUES (?, ?, ?, ?, ?)", (uid, tipo, nome, tamanho, HASH_OK))


def test_arquivo_duplicado_do_mesmo_tipo_e_rejeitado(sql):
    uid = criar_upload(sql)
    registrar_arquivos(sql, uid, tipos=("vendas",))
    viola(sql, "INSERT INTO arquivos_upload VALUES (?, 'vendas', 'outro.csv', 5, ?)", (uid, HASH_OK),
          regra="UNIQUE")


# --- uploads: T1 a T5 e CHECKs de coerência ---------------------------------------------

@pytest.mark.parametrize("estado", ["pre_validada", "descartada"])
def test_t1_upload_nao_nasce_fora_de_recebida(sql, estado):
    viola(sql, "INSERT INTO uploads (id, estado, criado_em, atualizado_em, descartado_em, motivo_descarte) "
               "VALUES (?, ?, ?, ?, ?, 'usuario')", (novo_id(), estado, t(0), t(0), t(0)), regra="T1")


def test_t2_transicoes_permitidas(sql):
    a = upload_pre_validado(sql)                                         # recebida → pre_validada
    sql.execute("UPDATE uploads SET estado = 'descartada', descartado_em = ?, motivo_descarte = 'usuario', "
                "atualizado_em = ? WHERE id = ?", (t(5), t(5), a))       # pre_validada → descartada
    b = criar_upload(sql)
    sql.execute("UPDATE uploads SET estado = 'descartada', descartado_em = ?, motivo_descarte = "
                "'pre_validacao_falhou', mensagem = 'erro', atualizado_em = ? WHERE id = ?", (t(5), t(5), b))
    assert estado_de(sql, "uploads", a) == estado_de(sql, "uploads", b) == "descartada"


@pytest.mark.parametrize(
    "inicial, novo",
    [("descartada", "recebida"), ("descartada", "pre_validada"), ("pre_validada", "recebida")],
)
def test_t2_transicoes_proibidas(sql, inicial, novo):
    uid = upload_pre_validado(sql)
    if inicial == "descartada":
        sql.execute("UPDATE uploads SET estado = 'descartada', descartado_em = ?, motivo_descarte = 'usuario', "
                    "atualizado_em = ? WHERE id = ?", (t(5), t(5), uid))
    viola(sql, "UPDATE uploads SET estado = ? WHERE id = ?", (novo, uid), regra="T2")
    assert estado_de(sql, "uploads", uid) == inicial


@pytest.mark.parametrize(
    "atribuicao",
    ["id = '11111111-1111-4111-8111-111111111111'", f"criado_em = '{t(0).replace('10:00:00', '09:00:00')}'",
     "pre_lidas = 99, pre_aprovadas = 97"],
)
def test_t2_campos_imutaveis_de_upload_pre_validada(sql, atribuicao):
    uid = upload_pre_validado(sql)
    viola(sql, f"UPDATE uploads SET {atribuicao} WHERE id = ?", (uid,), regra="T2")


def test_t2_dados_de_descarte_sao_imutaveis(sql):
    uid = criar_upload(sql)
    sql.execute("UPDATE uploads SET estado = 'descartada', descartado_em = ?, motivo_descarte = 'usuario', "
                "atualizado_em = ? WHERE id = ?", (t(5), t(5), uid))
    viola(sql, "UPDATE uploads SET mensagem = 'outra' WHERE id = ?", (uid,), regra="T2")
    viola(sql, "UPDATE uploads SET motivo_descarte = 'expirada' WHERE id = ?", (uid,), regra="T2")


def test_arquivos_removidos_em_pode_ser_preenchido_uma_vez(sql):
    pre = upload_pre_validado(sql)
    sql.execute("UPDATE uploads SET arquivos_removidos_em = ?, atualizado_em = ? WHERE id = ?", (t(30), t(30), pre))
    viola(sql, "UPDATE uploads SET arquivos_removidos_em = ? WHERE id = ?", (t(40), pre), regra="T2")


def test_arquivos_removidos_em_nunca_em_recebida(sql):
    uid = criar_upload(sql)
    viola(sql, "UPDATE uploads SET arquivos_removidos_em = ?, atualizado_em = ? WHERE id = ?", (t(30), t(30), uid),
          regra="CHECK")


@pytest.mark.parametrize("quantidade", [0, 2])
def test_t3_pre_validacao_exige_tres_arquivos(sql, quantidade):
    uid = criar_upload(sql)
    registrar_arquivos(sql, uid, tipos=TIPOS[:quantidade])
    viola(sql, "UPDATE uploads SET estado = 'pre_validada', pre_validado_em = ?, pre_lidas = 1, "
               "pre_aprovadas = 1, pre_rejeitadas = 0, atualizado_em = ? WHERE id = ?", (t(1), t(1), uid), regra="T3")


def test_pre_validada_exige_contagens_coerentes(sql):
    uid = criar_upload(sql)
    registrar_arquivos(sql, uid)
    viola(sql, "UPDATE uploads SET estado = 'pre_validada', pre_validado_em = ?, pre_lidas = 10, "
               "pre_aprovadas = 8, pre_rejeitadas = 1, atualizado_em = ? WHERE id = ?", (t(1), t(1), uid),
          regra="CHECK")


def test_descartada_exige_motivo_e_data(sql):
    uid = criar_upload(sql)
    viola(sql, "UPDATE uploads SET estado = 'descartada', atualizado_em = ? WHERE id = ?", (t(1), uid), regra="CHECK")


def test_descarte_por_pre_validacao_exige_mensagem_e_origem_recebida(sql):
    uid = criar_upload(sql)
    viola(sql, "UPDATE uploads SET estado = 'descartada', descartado_em = ?, motivo_descarte = "
               "'pre_validacao_falhou', atualizado_em = ? WHERE id = ?", (t(1), t(1), uid), regra="CHECK")
    pre = upload_pre_validado(sql)
    viola(sql, "UPDATE uploads SET estado = 'descartada', descartado_em = ?, motivo_descarte = "
               "'pre_validacao_falhou', mensagem = 'x', atualizado_em = ? WHERE id = ?", (t(5), t(5), pre),
          regra="CHECK")


def test_t4_upload_com_execucao_nao_e_descartado(sql):
    uid = upload_pre_validado(sql)
    criar_execucao(sql, uid)
    viola(sql, "UPDATE uploads SET estado = 'descartada', descartado_em = ?, motivo_descarte = 'usuario', "
               "atualizado_em = ? WHERE id = ?", (t(5), t(5), uid), regra="T4")


def test_t5_upload_nao_e_excluido(sql):
    sem_arquivos = criar_upload(sql)
    com_execucao = upload_pre_validado(sql)
    criar_execucao(sql, com_execucao)
    for uid in (sem_arquivos, com_execucao):
        viola(sql, "DELETE FROM uploads WHERE id = ?", (uid,), regra="T5")
    assert sql.execute("SELECT count(*) FROM uploads").fetchone()[0] == 2


# --- arquivos: T6 e T7 ------------------------------------------------------------------

def test_t6_arquivo_so_em_upload_recebida(sql):
    pre = upload_pre_validado(sql)
    viola(sql, "INSERT INTO arquivos_upload VALUES (?, 'vendas', 'novo.csv', 1, ?)", (pre, HASH_OK), regra="T6")


def test_t6_arquivo_de_upload_inexistente(sql):
    """Vale também com foreign_keys OFF: o trigger confere a existência do upload."""
    viola(sql, "INSERT INTO arquivos_upload VALUES (?, 'vendas', 'v.csv', 1, ?)", (novo_id(), HASH_OK), regra="T6")


def test_t7_arquivo_e_imutavel_e_nao_excluivel(sql):
    uid = criar_upload(sql)
    registrar_arquivos(sql, uid)
    viola(sql, "UPDATE arquivos_upload SET sha256 = ? WHERE upload_id = ?", ("f" * 64, uid), regra="T7")
    viola(sql, "UPDATE arquivos_upload SET nome_original = 'x' WHERE upload_id = ?", (uid,), regra="T7")
    viola(sql, "DELETE FROM arquivos_upload WHERE upload_id = ?", (uid,), regra="T7")
    assert sql.execute("SELECT count(*) FROM arquivos_upload").fetchone()[0] == 3


# --- execuções: T8 ------------------------------------------------------------------------

SQL_INSERIR_EXECUCAO = (
    "INSERT INTO execucoes (id, upload_id, estado, etapa, iniciado_em, atualizado_em, backup_verificado_em) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)"
)


def test_t8_execucao_valida_e_aceita(sql):
    eid = criar_execucao(sql)
    assert estado_de(sql, "execucoes", eid) == "processando"


def test_t8_sem_trava_e_rejeitada(sql):
    uid = upload_pre_validado(sql)
    viola(sql, SQL_INSERIR_EXECUCAO, (novo_id(), uid, "processando", "limpeza", t(3), t(3), None), regra="T8")


@pytest.mark.parametrize("operacao, referencia_propria", [("execucao", False), ("pre_validacao", True)])
def test_t8_trava_de_outra_operacao_ou_referencia(sql, operacao, referencia_propria):
    uid = upload_pre_validado(sql)
    eid = novo_id()
    adquirir_trava(sql, eid if referencia_propria else novo_id(), operacao=operacao)
    viola(sql, SQL_INSERIR_EXECUCAO, (eid, uid, "processando", "limpeza", t(3), t(3), None), regra="T8")


@pytest.mark.parametrize(
    "estado, etapa, backup",
    [("concluida", "limpeza", None), ("processando", "carga", None), ("processando", "limpeza", "2026-12-19T10:00:03.000Z")],
)
def test_t8_execucao_nasce_processando_em_limpeza(sql, estado, etapa, backup):
    uid = upload_pre_validado(sql)
    eid = novo_id()
    adquirir_trava(sql, eid)
    viola(sql, SQL_INSERIR_EXECUCAO, (eid, uid, estado, etapa, t(3), t(3), backup), regra="T8")


@pytest.mark.parametrize("cenario", ["recebida", "inexistente"])
def test_t8_upload_precisa_estar_pre_validada(sql, cenario):
    uid = criar_upload(sql) if cenario == "recebida" else novo_id()
    eid = novo_id()
    adquirir_trava(sql, eid)
    viola(sql, SQL_INSERIR_EXECUCAO, (eid, uid, "processando", "limpeza", t(3), t(3), None), regra="T8")


def test_no_maximo_uma_execucao_por_upload(sql):
    uid = upload_pre_validado(sql)
    primeira = criar_execucao(sql, uid)
    soltar_trava(sql)
    falhar(sql, primeira)
    segunda = novo_id()
    adquirir_trava(sql, segunda)
    viola(sql, SQL_INSERIR_EXECUCAO, (segunda, uid, "processando", "limpeza", t(30), t(30), None),
          regra="execucoes.upload_id")


def test_no_maximo_uma_execucao_processando(sql):
    criar_execucao(sql)
    outra = novo_id()
    uid = upload_pre_validado(sql)
    sql.execute("UPDATE trava SET referencia = ?", (outra,))  # trava forjada para a 2ª execução
    viola(sql, SQL_INSERIR_EXECUCAO, (outra, uid, "processando", "limpeza", t(3), t(3), None),
          regra="execucoes.estado")


# --- execuções: T9 avanço sequencial ------------------------------------------------------

def test_t9_avanco_sequencial_completo_e_conclusao(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "promocao")
    concluir(sql, eid)
    linha = sql.execute("SELECT estado, etapa FROM execucoes WHERE id = ?", (eid,)).fetchone()
    assert linha == ("concluida", "promocao")


def test_t9_atualizacao_na_mesma_etapa_e_permitida(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "carga")
    sql.execute("UPDATE execucoes SET lidas = 10, aprovadas = 8, rejeitadas = 2, integradas = 8, "
                "atualizado_em = ? WHERE id = ?", (t(11), eid))
    assert sql.execute("SELECT etapa, integradas FROM execucoes WHERE id = ?", (eid,)).fetchone() == ("carga", 8)


@pytest.mark.parametrize(
    "atual, destino",
    [("limpeza", "carga"), ("limpeza", "promocao"), ("integracao", "backup"),
     ("carga", "integracao"), ("backup", "limpeza"), ("promocao", "backup")],
)
def test_t9_rejeita_salto_e_retrocesso(sql, atual, destino):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, atual)
    backup = t(9) if destino == "promocao" else None
    viola(sql, "UPDATE execucoes SET etapa = ?, backup_verificado_em = coalesce(?, backup_verificado_em) "
               "WHERE id = ?", (destino, backup, eid), regra="T9")


def test_t9_promocao_sem_passar_por_backup(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "validacao_staging")
    viola(sql, "UPDATE execucoes SET etapa = 'promocao', backup_verificado_em = ? WHERE id = ?", (t(9), eid),
          regra="T9")


def test_t9_recuperacao_falha_mantendo_a_etapa_sem_trava(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "carga")
    soltar_trava(sql)
    falhar(sql, eid)
    assert sql.execute("SELECT estado, etapa FROM execucoes WHERE id = ?", (eid,)).fetchone() == ("falhou", "carga")


def test_t9_falha_avancando_uma_etapa_e_permitida(sql):
    eid = criar_execucao(sql)
    sql.execute("UPDATE execucoes SET estado = 'falhou', etapa = 'integracao', tipo_erro = 'dados', "
                "mensagem_erro = 'x', finalizado_em = ?, atualizado_em = ? WHERE id = ?", (t(20), t(20), eid))


def test_t9_falha_com_salto_de_etapa_e_rejeitada(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "carga")
    viola(sql, "UPDATE execucoes SET estado = 'falhou', etapa = 'backup', tipo_erro = 'tecnico', "
               "mensagem_erro = 'x', finalizado_em = ?, atualizado_em = ? WHERE id = ?", (t(20), t(20), eid),
          regra="T9")


def test_t9_processando_sem_trava_nao_avanca(sql):
    eid = criar_execucao(sql)
    soltar_trava(sql)
    viola(sql, "UPDATE execucoes SET etapa = 'integracao' WHERE id = ?", (eid,), regra="T9")


def test_t9_trava_de_outra_execucao_nao_autoriza(sql):
    eid = criar_execucao(sql)
    sql.execute("UPDATE trava SET referencia = ?", (novo_id(),))
    viola(sql, "UPDATE execucoes SET etapa = 'integracao' WHERE id = ?", (eid,), regra="T9")


def test_t9_conclusao_exige_trava(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "promocao")
    soltar_trava(sql)
    viola(sql, SQL_CONCLUIR, (t(20), t(20), eid), regra="T9")


@pytest.mark.parametrize("atribuicao", ["id = '11111111-1111-4111-8111-111111111111'",
                                        "upload_id = '11111111-1111-4111-8111-111111111111'",
                                        "iniciado_em = '2026-12-19T09:00:00.000Z'"])
def test_t9_identidade_da_execucao_e_imutavel(sql, atribuicao):
    eid = criar_execucao(sql)
    viola(sql, f"UPDATE execucoes SET {atribuicao} WHERE id = ?", (eid,), regra="T9")


@pytest.mark.parametrize("final", ["concluida", "falhou"])
def test_t9_estado_terminal_nao_volta_nem_muda(sql, final):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "promocao")
    concluir(sql, eid) if final == "concluida" else falhar(sql, eid)
    outro = "falhou" if final == "concluida" else "concluida"
    viola(sql, "UPDATE execucoes SET estado = 'processando', finalizado_em = NULL WHERE id = ?", (eid,), regra="T9")
    viola(sql, f"UPDATE execucoes SET estado = '{outro}' WHERE id = ?", (eid,), regra="T9")
    viola(sql, "UPDATE execucoes SET carregadas = 999 WHERE id = ?", (eid,), regra="T9")
    viola(sql, "UPDATE execucoes SET mensagem_erro = 'reescrita' WHERE id = ?", (eid,), regra="T9")


def test_t9_backup_removido_em_uma_unica_vez_em_terminal(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "promocao")
    concluir(sql, eid)
    sql.execute("UPDATE execucoes SET backup_removido_em = ?, atualizado_em = ? WHERE id = ?", (t(40), t(40), eid))
    viola(sql, "UPDATE execucoes SET backup_removido_em = ? WHERE id = ?", (t(50), eid), regra="T9")


def test_t9_backup_verificado_em_e_imutavel(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "promocao")
    viola(sql, "UPDATE execucoes SET backup_verificado_em = ? WHERE id = ?", (t(15), eid), regra="T9")


# --- execuções: CHECKs de conclusão, promoção e backup -----------------------------------

def test_check_concluida_exige_etapa_promocao(sql):
    """T9 permite concluir (estado válido, trava presente); quem barra é o CHECK."""
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "carga")
    erro = viola(sql, SQL_CONCLUIR, (t(20), t(20), eid), regra="CHECK")
    assert "T9" not in erro


def test_check_concluida_fora_de_promocao_mesmo_com_backup_no_mesmo_update(sql):
    """Concluir em 'backup' preenchendo backup_verificado_em no mesmo comando.

    Barrado pelo par: concluida ⇒ etapa = 'promocao' e backup_verificado_em ⇒ etapa = 'promocao'.
    """
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "backup")
    viola(sql, "UPDATE execucoes SET estado = 'concluida', backup_verificado_em = :f, finalizado_em = :f, "
               "atualizado_em = :f, lidas = 10, aprovadas = 8, rejeitadas = 2, integradas = 8, carregadas = 8 "
               "WHERE id = :id", {"f": t(20), "id": eid}, regra="CHECK")


def test_check_promocao_exige_backup_verificado(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "backup")
    erro = viola(sql, "UPDATE execucoes SET etapa = 'promocao' WHERE id = ?", (eid,), regra="CHECK")
    assert "T9" not in erro


@pytest.mark.parametrize("etapa", ["limpeza", "validacao_staging", "backup"])
def test_check_backup_verificado_so_em_promocao(sql, etapa):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, etapa) if etapa != "limpeza" else None
    viola(sql, "UPDATE execucoes SET backup_verificado_em = ? WHERE id = ?", (t(9), eid), regra="CHECK")


@pytest.mark.parametrize(
    "comando",
    [
        # concluída sem contagem
        "UPDATE execucoes SET estado = 'concluida', finalizado_em = :f, atualizado_em = :f, lidas = 10, "
        "aprovadas = 8, rejeitadas = 2, integradas = 8 WHERE id = :id",
        # concluída com banco_restaurado
        "UPDATE execucoes SET estado = 'concluida', finalizado_em = :f, atualizado_em = :f, lidas = 10, "
        "aprovadas = 8, rejeitadas = 2, integradas = 8, carregadas = 8, banco_restaurado = 1 WHERE id = :id",
        # falhou sem mensagem
        "UPDATE execucoes SET estado = 'falhou', tipo_erro = 'tecnico', finalizado_em = :f, atualizado_em = :f "
        "WHERE id = :id",
        # falhou com tipo de erro inválido
        "UPDATE execucoes SET estado = 'falhou', tipo_erro = 'outro', mensagem_erro = 'x', finalizado_em = :f, "
        "atualizado_em = :f WHERE id = :id",
        # banco_restaurado fora de 0/1
        "UPDATE execucoes SET estado = 'falhou', tipo_erro = 'tecnico', mensagem_erro = 'x', finalizado_em = :f, "
        "atualizado_em = :f, banco_restaurado = 2 WHERE id = :id",
        # lidas incoerente
        "UPDATE execucoes SET lidas = 10, aprovadas = 8, rejeitadas = 1 WHERE id = :id",
        # processando com finalizado_em, banco_restaurado ou backup_removido_em
        "UPDATE execucoes SET finalizado_em = :f WHERE id = :id",
        "UPDATE execucoes SET banco_restaurado = 1 WHERE id = :id",
        "UPDATE execucoes SET backup_removido_em = :f WHERE id = :id",
    ],
    ids=["concluida_sem_carregadas", "concluida_com_restauracao", "falhou_sem_mensagem", "tipo_erro_invalido",
         "restaurado_invalido", "lidas_incoerente", "processando_finalizado", "processando_restaurado",
         "processando_backup_removido"],
)
def test_checks_de_coerencia_da_execucao(sql, comando):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "promocao")
    with pytest.raises(sqlite3.IntegrityError):
        sql.execute(comando, {"f": t(20), "id": eid})


def test_falha_na_promocao_pode_registrar_restauracao(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "promocao")
    sql.execute("UPDATE execucoes SET estado = 'falhou', tipo_erro = 'tecnico', mensagem_erro = 'restaurado', "
                "banco_restaurado = 1, finalizado_em = ?, atualizado_em = ? WHERE id = ?", (t(20), t(20), eid))


def test_t10_execucao_nao_e_excluida(sql):
    eid = criar_execucao(sql)
    viola(sql, "DELETE FROM execucoes WHERE id = ?", (eid,), regra="T10")


# --- trava ------------------------------------------------------------------------------

SQL_TRAVA = (
    "INSERT INTO trava (id, token, operacao, referencia, instancia, pid, adquirida_em, renovada_em, expira_em) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def valores_trava(**mudancas):
    base = {"id": 1, "token": novo_id(), "operacao": "retencao", "referencia": None, "instancia": novo_id(),
            "pid": 10, "adquirida_em": t(0), "renovada_em": t(0), "expira_em": t(60)}
    base.update(mudancas)
    return tuple(base.values())


def test_trava_valida_e_aceita(sql):
    sql.execute(SQL_TRAVA, valores_trava())
    assert sql.execute("SELECT count(*) FROM trava").fetchone()[0] == 1


def test_trava_tem_no_maximo_uma_linha(sql):
    sql.execute(SQL_TRAVA, valores_trava())
    viola(sql, SQL_TRAVA, valores_trava(), regra="UNIQUE")
    viola(sql, SQL_TRAVA, valores_trava(id=2), regra="CHECK")


@pytest.mark.parametrize(
    "mudancas",
    [{"operacao": "backup"}, {"operacao": "execucao", "referencia": None},
     {"operacao": "pre_validacao", "referencia": None}, {"pid": 0},
     {"expira_em": "2026-12-19T10:00:00.000Z"}, {"renovada_em": "2026-12-19T09:59:00.000Z"},
     {"expira_em": "2026-12-19T10:01:00Z"}],
    ids=["operacao_invalida", "execucao_sem_referencia", "pre_validacao_sem_referencia", "pid_zero",
         "expira_igual_renovada", "renovada_antes_da_aquisicao", "data_invalida"],
)
def test_trava_invalida_e_rejeitada(sql, mudancas):
    viola(sql, SQL_TRAVA, valores_trava(**mudancas))


# =====================================================================================
# Etapa 3 — complementos da §9.2 (SQL direto)
# =====================================================================================

from api.meta.conexao import transacao  # noqa: E402


def linha(c, tabela, uid):
    """Linha completa, para provar que uma violação não alterou nada."""
    return c.execute(f"SELECT * FROM {tabela} WHERE id = ?", (uid,)).fetchone()


def test_t9_promocao_sem_backup_vindo_de_validacao_staging(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "validacao_staging")
    viola(sql, "UPDATE execucoes SET etapa = 'promocao' WHERE id = ?", (eid,), regra="T9")
    assert sql.execute("SELECT etapa FROM execucoes WHERE id = ?", (eid,)).fetchone()[0] == "validacao_staging"


def test_t9_retrocesso_de_backup_para_carga(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "backup")
    viola(sql, "UPDATE execucoes SET etapa = 'carga' WHERE id = ?", (eid,), regra="T9")


@pytest.mark.parametrize("nova_etapa", ["validacao_staging", "integracao", "promocao"])
def test_t9_etapa_de_execucao_falhou_e_imutavel(sql, nova_etapa):
    """Nem o avanço de +1 é permitido depois do estado terminal."""
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "carga")
    falhar(sql, eid)
    backup = t(30) if nova_etapa == "promocao" else None
    viola(sql, "UPDATE execucoes SET etapa = ?, backup_verificado_em = coalesce(?, backup_verificado_em) "
               "WHERE id = ?", (nova_etapa, backup, eid), regra="T9")


# --- a linha fica intacta depois de cada violação --------------------------------------

def _upload_descartado(c):
    uid = criar_upload(c)
    c.execute("UPDATE uploads SET estado = 'descartada', descartado_em = ?, motivo_descarte = 'usuario', "
              "atualizado_em = ? WHERE id = ?", (t(5), t(5), uid))
    return uid


def _execucao_concluida(c):
    eid = criar_execucao(c)
    avancar_ate(c, eid, "promocao")
    concluir(c, eid)
    return eid


CASOS_LINHA_INTACTA = {
    "upload_pre_validada_alterar_contagens": (
        "uploads", upload_pre_validado, "UPDATE uploads SET pre_lidas = 50, pre_aprovadas = 50 WHERE id = ?"),
    "upload_descartada_reabrir": (
        "uploads", _upload_descartado, "UPDATE uploads SET estado = 'recebida', descartado_em = NULL, "
                                       "motivo_descarte = NULL WHERE id = ?"),
    "upload_recebida_dados_incoerentes": (
        "uploads", criar_upload, "UPDATE uploads SET pre_lidas = 3 WHERE id = ?"),
    "execucao_concluida_reescrever": (
        "execucoes", _execucao_concluida, "UPDATE execucoes SET carregadas = 0, integradas = 0 WHERE id = ?"),
    "execucao_concluida_reabrir": (
        "execucoes", _execucao_concluida, "UPDATE execucoes SET estado = 'processando', finalizado_em = NULL "
                                          "WHERE id = ?"),
    "execucao_processando_saltar": (
        "execucoes", criar_execucao, "UPDATE execucoes SET etapa = 'carga' WHERE id = ?"),
}


@pytest.mark.parametrize("caso", CASOS_LINHA_INTACTA, ids=list(CASOS_LINHA_INTACTA))
def test_violacao_nao_altera_a_linha(sql, caso):
    tabela, criar, comando = CASOS_LINHA_INTACTA[caso]
    uid = criar(sql)
    antes = linha(sql, tabela, uid)

    viola(sql, comando, (uid,))

    assert linha(sql, tabela, uid) == antes


def test_arquivos_intactos_depois_de_tentativas_de_alteracao(sql):
    uid = criar_upload(sql)
    registrar_arquivos(sql, uid)
    antes = sql.execute("SELECT * FROM arquivos_upload ORDER BY tipo").fetchall()

    viola(sql, "UPDATE arquivos_upload SET tamanho_bytes = 1 WHERE upload_id = ?", (uid,))
    viola(sql, "DELETE FROM arquivos_upload WHERE tipo = 'vendas'")

    assert sql.execute("SELECT * FROM arquivos_upload ORDER BY tipo").fetchall() == antes


# --- atomicidade: comando com várias linhas e transação com vários comandos -------------

def test_comando_com_varias_linhas_e_atomico(sql):
    """Uma linha inválida aborta o UPDATE inteiro: as válidas também não mudam."""
    com_arquivos = criar_upload(sql)
    registrar_arquivos(sql, com_arquivos)
    sem_arquivos = criar_upload(sql)

    viola(sql, "UPDATE uploads SET estado = 'pre_validada', pre_validado_em = ?, pre_lidas = 1, "
               "pre_aprovadas = 1, pre_rejeitadas = 0, atualizado_em = ?", (t(1), t(1)), regra="T3")

    assert estado_de(sql, "uploads", com_arquivos) == "recebida"
    assert estado_de(sql, "uploads", sem_arquivos) == "recebida"


def test_transacao_desfaz_upload_quando_o_terceiro_arquivo_e_invalido(sql):
    """Upload + 3 arquivos numa transação: um hash inválido desfaz tudo."""
    uid = novo_id()
    with pytest.raises(sqlite3.IntegrityError):
        with transacao(sql):
            criar_upload(sql, uid)
            registrar_arquivos(sql, uid, tipos=("vendas", "clientes"))
            sql.execute("INSERT INTO arquivos_upload VALUES (?, 'produtos', 'p.csv', 10, 'invalido')", (uid,))

    assert not sql.in_transaction
    assert sql.execute("SELECT count(*) FROM uploads").fetchone()[0] == 0
    assert sql.execute("SELECT count(*) FROM arquivos_upload").fetchone()[0] == 0


def test_transacao_desfaz_trava_quando_a_execucao_e_rejeitada(sql):
    """Trava + execução na mesma transação: execução rejeitada não deixa trava órfã."""
    uid = criar_upload(sql)  # 'recebida': T8 rejeita a execução
    with pytest.raises(sqlite3.IntegrityError, match="T8"):
        with transacao(sql):
            eid = novo_id()
            adquirir_trava(sql, eid)
            sql.execute(SQL_INSERIR_EXECUCAO, (eid, uid, "processando", "limpeza", t(3), t(3), None))

    assert sql.execute("SELECT count(*) FROM trava").fetchone()[0] == 0
    assert sql.execute("SELECT count(*) FROM execucoes").fetchone()[0] == 0


def test_transacao_confirma_finalizacao_e_liberacao_juntas(sql):
    """Ordem I11: UPDATE da execução antes do DELETE da trava, no mesmo commit."""
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "promocao")
    with transacao(sql):
        concluir(sql, eid)
        soltar_trava(sql)

    assert estado_de(sql, "execucoes", eid) == "concluida"
    assert sql.execute("SELECT count(*) FROM trava").fetchone()[0] == 0


def test_ordem_invertida_da_finalizacao_e_rejeitada_e_desfeita(sql):
    """Liberar a trava ANTES de concluir: T9 barra a conclusão e o rollback devolve a trava."""
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "promocao")
    with pytest.raises(sqlite3.IntegrityError, match="T9"):
        with transacao(sql):
            soltar_trava(sql)
            concluir(sql, eid)

    assert estado_de(sql, "execucoes", eid) == "processando"
    assert sql.execute("SELECT referencia FROM trava").fetchone()[0] == eid


# =====================================================================================
# Ativação do WAL com repetição limitada (correção do P5, Etapa 8)
# =====================================================================================

import time  # noqa: E402

from api.meta.conexao import ConfiguracaoBancoInvalida  # noqa: E402
from api.meta.esquema import _ativar_wal  # noqa: E402

CONSULTA_MODO = "PRAGMA journal_mode"
ATIVA_WAL = "PRAGMA journal_mode = WAL"


def erro_sqlite(codigo):
    erro = sqlite3.OperationalError("simulado")
    erro.sqlite_errorcode = codigo
    return erro


class ConexaoRoteirizada:
    """Conexão falsa: responde à consulta do modo e segue um roteiro para a ativação."""

    def __init__(self, modo_atual, roteiro):
        self.modo_atual = modo_atual
        self.roteiro = list(roteiro)
        self.comandos = []

    def execute(self, sql):
        self.comandos.append(sql)
        if sql == CONSULTA_MODO:
            return _Cursor(self.modo_atual)
        assert sql == ATIVA_WAL, sql
        passo = self.roteiro.pop(0) if self.roteiro else self.ultimo
        self.ultimo = passo
        if isinstance(passo, Exception):
            raise passo
        return _Cursor(passo)

    def ativacoes(self):
        return self.comandos.count(ATIVA_WAL)


class _Cursor:
    def __init__(self, valor):
        self.valor = valor

    def fetchone(self):
        return (self.valor,)


def test_wal_ja_ativo_nao_tenta_ativar_de_novo():
    conn = ConexaoRoteirizada("wal", [])
    _ativar_wal(conn)
    assert conn.comandos == [CONSULTA_MODO]


@pytest.mark.parametrize(
    "codigo",
    [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY_SNAPSHOT],
    ids=["busy", "locked", "busy_estendido"],
)
def test_wal_repete_em_busy_e_locked(codigo):
    conn = ConexaoRoteirizada("delete", [erro_sqlite(codigo), erro_sqlite(codigo), "wal"])
    _ativar_wal(conn, limite=1.0, intervalo=0.001)
    assert conn.ativacoes() == 3


@pytest.mark.parametrize(
    "codigo",
    [sqlite3.SQLITE_IOERR, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN, None],
    ids=["ioerr", "readonly", "cantopen", "sem_codigo"],
)
def test_wal_propaga_outros_erros_sem_repetir(codigo):
    erro = erro_sqlite(codigo)
    conn = ConexaoRoteirizada("delete", [erro, "wal"])
    with pytest.raises(sqlite3.OperationalError) as capturado:
        _ativar_wal(conn, limite=1.0, intervalo=0.001)
    assert capturado.value is erro
    assert conn.ativacoes() == 1


def test_wal_propaga_erro_que_nao_e_operational_sem_repetir():
    erro = sqlite3.DatabaseError("corrompido")
    conn = ConexaoRoteirizada("delete", [erro, "wal"])
    with pytest.raises(sqlite3.DatabaseError) as capturado:
        _ativar_wal(conn, limite=1.0, intervalo=0.001)
    assert capturado.value is erro
    assert conn.ativacoes() == 1


def test_wal_desiste_no_limite_e_propaga_o_busy():
    conn = ConexaoRoteirizada("delete", [erro_sqlite(sqlite3.SQLITE_BUSY)])  # BUSY para sempre
    inicio = time.monotonic()
    with pytest.raises(sqlite3.OperationalError) as capturado:
        _ativar_wal(conn, limite=0.2, intervalo=0.01)
    decorrido = time.monotonic() - inicio
    assert capturado.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
    assert 0.2 <= decorrido < 2.0
    assert conn.ativacoes() > 1


def test_wal_confirma_o_modo_ao_final():
    conn = ConexaoRoteirizada("delete", [erro_sqlite(sqlite3.SQLITE_BUSY), "memory"])
    with pytest.raises(ConfiguracaoBancoInvalida):
        _ativar_wal(conn, limite=1.0, intervalo=0.001)
    assert conn.ativacoes() == 2


def test_wal_limite_padrao_e_de_cinco_segundos_com_intervalo_de_10ms():
    import inspect

    parametros = inspect.signature(_ativar_wal).parameters
    assert parametros["limite"].default == 5.0
    assert parametros["intervalo"].default == 0.01


def test_wal_ativa_em_banco_real_novo(tmp_path):
    with conectar(tmp_path / "novo.db") as conn:
        _ativar_wal(conn)
        assert conn.execute(CONSULTA_MODO).fetchone()[0] == "wal"


# =====================================================================================
# Esquema v2 (P4.5.3): hash do backup do operacional, migração aditiva
# =====================================================================================

from api.meta.esquema import DDL_V1, MIGRACAO_V2  # noqa: E402

HASH_B = "b" * 64


def _esquema_completo(caminho):
    with conectar(caminho) as conn:
        return sorted(tuple(linha) for linha in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))


def _banco_v1(settings):
    """Banco criado como a versão 1 o criaria (DDL_V1 + user_version 1), com dados."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with conectar(settings.banco_meta) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        for comando in DDL_V1:
            conn.execute(comando)
        conn.execute("PRAGMA user_version = 1")
        legado = criar_execucao(conn)            # v1: chegou à promoção sem hash
        avancar_ate(conn, legado, "backup")
        conn.execute("UPDATE execucoes SET etapa = 'promocao', backup_verificado_em = ?, atualizado_em = ? "
                     "WHERE id = ?", (t(9), t(10), legado))
        soltar_trava(conn)
        return legado


def test_v2_migra_banco_v1_preservando_dados(settings_tmp, tmp_path):
    legado = _banco_v1(settings_tmp)

    assert inicializar_banco_meta(settings_tmp) == 3   # v1 → v2 → v3 (P4.5.7)

    with conectar(settings_tmp.banco_meta) as conn:
        linha = conn.execute("SELECT estado, etapa, backup_verificado_em, backup_sha256 FROM execucoes "
                             "WHERE id = ?", (legado,)).fetchone()
        assert tuple(linha) == ("processando", "promocao", t(9), None)
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    from api.config import Settings
    novo = Settings.para_diretorio(tmp_path / "novo")
    inicializar_banco_meta(novo)
    assert _esquema_completo(settings_tmp.banco_meta) == _esquema_completo(novo.banco_meta)


def test_v2_migracao_e_atomica(settings_tmp):
    """Conflito no meio da migração v2: nada dela fica aplicado e a versão continua 1."""
    _banco_v1(settings_tmp)
    with conectar(settings_tmp.banco_meta) as conn:
        conn.execute("CREATE TRIGGER t11_execucao_hash_do_backup AFTER DELETE ON trava BEGIN SELECT 1; END")
    antes = _esquema_completo(settings_tmp.banco_meta)

    with pytest.raises(sqlite3.OperationalError, match="already exists"):
        inicializar_banco_meta(settings_tmp)

    assert _esquema_completo(settings_tmp.banco_meta) == antes
    with conectar(settings_tmp.banco_meta) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        colunas = {linha[1] for linha in conn.execute("PRAGMA table_info(execucoes)")}
        assert "backup_sha256" not in colunas


def test_v2_aplica_v1_e_v2_num_banco_novo(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    with conectar(settings_tmp.banco_meta) as conn:
        colunas = {linha[1] for linha in conn.execute("PRAGMA table_info(execucoes)")}
    assert "backup_sha256" in colunas
    assert len(MIGRACAO_V2) == 2


def test_t11_promocao_com_backup_verificado_exige_hash(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "backup")
    viola(sql, "UPDATE execucoes SET etapa = 'promocao', backup_verificado_em = ? WHERE id = ?", (t(9), eid),
          regra="T11")
    assert sql.execute("SELECT etapa FROM execucoes WHERE id = ?", (eid,)).fetchone()[0] == "backup"


def test_t11_promocao_com_hash_valido(sql):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "promocao")
    assert sql.execute("SELECT backup_sha256 FROM execucoes WHERE id = ?", (eid,)).fetchone()[0] == HASH_OK


@pytest.mark.parametrize("valor", ["B" * 64, "b" * 63, "b" * 65, "g" * 64, "b" * 63 + " "])
def test_check_formato_do_hash_do_backup(sql, valor):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "backup")
    viola(sql, "UPDATE execucoes SET etapa = 'promocao', backup_verificado_em = ?, backup_sha256 = ? "
               "WHERE id = ?", (t(9), valor, eid), regra="CHECK")


@pytest.mark.parametrize("etapa", ["limpeza", "backup"])
def test_hash_sem_backup_verificado_e_recusado(sql, etapa):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, etapa) if etapa != "limpeza" else None
    viola(sql, "UPDATE execucoes SET backup_sha256 = ? WHERE id = ?", (HASH_B, eid))


def test_hash_na_criacao_e_recusado(sql):
    uid = upload_pre_validado(sql)
    eid = novo_id()
    adquirir_trava(sql, eid)
    viola(sql, "INSERT INTO execucoes (id, upload_id, estado, etapa, iniciado_em, atualizado_em, backup_sha256) "
               "VALUES (?, ?, 'processando', 'limpeza', ?, ?, ?)", (eid, uid, t(3), t(3), HASH_B))


@pytest.mark.parametrize("novo", [HASH_B, None])
@pytest.mark.parametrize("situacao", ["processando", "concluida", "falhou"])
def test_t11_hash_do_backup_e_imutavel(sql, situacao, novo):
    eid = criar_execucao(sql)
    avancar_ate(sql, eid, "promocao")
    if situacao == "concluida":
        concluir(sql, eid)
    elif situacao == "falhou":
        falhar(sql, eid)
    viola(sql, "UPDATE execucoes SET backup_sha256 = ? WHERE id = ?", (novo, eid), regra="T11")
    assert sql.execute("SELECT backup_sha256 FROM execucoes WHERE id = ?", (eid,)).fetchone()[0] == HASH_OK


def test_t11_execucao_legada_nao_ganha_hash_depois(settings_tmp):
    """Uma execução da v1 já em promoção não pode 'adotar' um hash: a restauração a reprova."""
    legado = _banco_v1(settings_tmp)
    inicializar_banco_meta(settings_tmp)
    with conectar(settings_tmp.banco_meta) as conn:
        viola(conn, "UPDATE execucoes SET backup_sha256 = ? WHERE id = ?", (HASH_B, legado), regra="T11")


def test_v2_banco_novo_com_conflito_na_v2_nao_fica_na_v1(settings_tmp):
    """0 → v1 → v2 é uma transação só: falhar na v2 desfaz também a v1."""
    settings_tmp.data_dir.mkdir(parents=True, exist_ok=True)
    with conectar(settings_tmp.banco_meta) as conn:
        conn.execute("CREATE TABLE auxiliar (x INTEGER)")
        # tabelas e triggers têm nomes em espaços separados: o conflito precisa ser um trigger
        conn.execute("CREATE TRIGGER t11_execucao_hash_do_backup AFTER INSERT ON auxiliar BEGIN SELECT 1; END")

    with pytest.raises(sqlite3.OperationalError, match="already exists"):
        inicializar_banco_meta(settings_tmp)

    with conectar(settings_tmp.banco_meta) as conn:
        assert objetos(conn, "table") == {"auxiliar"}
        assert objetos(conn, "trigger") == {"t11_execucao_hash_do_backup"}
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
