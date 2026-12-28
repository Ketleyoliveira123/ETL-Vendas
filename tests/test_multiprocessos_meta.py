"""Testes com processos independentes (P4.2, Etapa 8): cenários P1–P9 da §9.4.

Cada cenário usa processos `spawn` (interpretadores novos, sem nada herdado), bancos
só em `tmp_path` e um arquivo "operacional" SIMULADO. Nada aqui abre `data/`.

Encerramento abrupto (P3 e P8b): `terminate()` no Windows é TerminateProcess — o filho
não executa `finally` e não envia "fim". Esses filhos são verificados só por
`is_alive()` e `exitcode`; o pai nunca espera mensagem deles depois do encerramento.
"""
import multiprocessing
import os
import time
import uuid

import pytest

import auxiliares_concorrencia as aux
from api.meta.conexao import agora_utc, conectar
from api.meta.esquema import inicializar_banco_meta
from api.meta.repositorio import ArquivoUpload, TIPOS_ARQUIVO, marcar_pre_validada, registrar_upload

PARAMS = {"prazo": 1.0, "renovacao": 0.2, "timeout": 0.5}   # decisões aprovadas (prazo ~1 s, aquisição 0,5 s)
LIMITE = 20.0


# --- infraestrutura ------------------------------------------------------------------

class Cenario:
    """Processos de um cenário: uma fila por processo, espera com falha rápida e limpeza garantida."""

    def __init__(self, data_dir):
        self.ctx = multiprocessing.get_context("spawn")
        self.data_dir = str(data_dir)
        self.processos, self.filas, self.mensagens = {}, {}, {}
        self.abruptos = set()

    def iniciar(self, nome, alvo, *args):
        fila = self.ctx.Queue()
        processo = self.ctx.Process(target=alvo, args=(nome, self.data_dir, fila, *args),
                                    name=f"teste-{nome}", daemon=True)
        self.processos[nome], self.filas[nome], self.mensagens[nome] = processo, fila, []
        processo.start()
        return processo

    def _puxar(self, nome, espera):
        try:
            self.mensagens[nome].append(self.filas[nome].get(timeout=espera))
            return True
        except Exception:  # queue.Empty
            return False

    def aguardar(self, nome, evento, limite=LIMITE):
        """Dados da primeira mensagem `evento` do processo; falha cedo se ele terminar sem enviá-la."""
        assert nome not in self.abruptos, "não se espera mensagem de processo encerrado abruptamente"
        fim = time.monotonic() + limite
        vistos = 0
        while True:
            for mensagem in self.mensagens[nome][vistos:]:
                vistos += 1
                if mensagem["evento"] == evento:
                    return mensagem["dados"]
                if mensagem["evento"] == "fim" and evento != "fim":
                    pytest.fail(f"{nome} terminou sem enviar '{evento}'. Erro: {mensagem['dados']}\n"
                                f"Mensagens: {self.eventos_de(nome)}")
            restante = fim - time.monotonic()
            if restante <= 0:
                pytest.fail(f"{nome} não enviou '{evento}' em {limite} s. Mensagens: {self.eventos_de(nome)}"
                            f"{self.pilhas(nome)}")
            if not self._puxar(nome, min(restante, 0.5)) and not self.processos[nome].is_alive():
                if not self._puxar(nome, 0.5):
                    pytest.fail(f"{nome} morreu (exitcode {self.processos[nome].exitcode}) sem enviar "
                                f"'{evento}'. Mensagens: {self.eventos_de(nome)}")

    def pilhas(self, nome):
        """Pilhas gravadas pelo faulthandler do filho, se ele ficou vivo além do limite de diagnóstico."""
        partes = []
        for prefixo in ("diario", "pilhas"):
            arquivo = os.path.join(self.data_dir, f"{prefixo}_{nome}.txt")
            if os.path.exists(arquivo):
                with open(arquivo, encoding="utf-8", errors="replace") as f:
                    conteudo = f.read().strip()
                if conteudo:
                    partes.append(f"\n--- {prefixo} de {nome} ---\n{conteudo}")
        return "".join(partes)

    def eventos_de(self, nome):
        return [m["evento"] for m in self.mensagens[nome]]

    def todos(self, nome, evento):
        return [m["dados"] for m in self.mensagens[nome] if m["evento"] == evento]

    def mensagem(self, nome, evento):
        return next(m for m in self.mensagens[nome] if m["evento"] == evento)

    def finalizar(self, nome, limite=LIMITE):
        """Término NORMAL: exige "fim" sem erro, exitcode 0 e processo morto."""
        erro = self.aguardar(nome, "fim", limite)
        processo = self.processos[nome]
        processo.join(timeout=10)
        assert erro is None, f"{nome} falhou: {erro['tipo']}: {erro['mensagem']}\n{erro['traceback']}"
        assert not processo.is_alive() and processo.exitcode == 0, (nome, processo.exitcode)

    def encerrar_abruptamente(self, nome):
        """TerminateProcess: sem `finally`, sem "fim". Verificado só por is_alive() e exitcode."""
        processo = self.processos[nome]
        self.abruptos.add(nome)
        processo.terminate()
        processo.join(timeout=10)
        assert not processo.is_alive(), f"{nome} continua vivo depois do terminate()"
        assert processo.exitcode not in (0, None), f"{nome} terminou com exitcode {processo.exitcode}"
        return processo.exitcode

    def limpar(self):
        """No finally: encerra qualquer filho ainda vivo e informa quem precisou ser encerrado à força."""
        forcados = []
        for nome, processo in self.processos.items():
            if processo.is_alive():
                forcados.append(nome)
                processo.terminate()
                processo.join(timeout=5)
                if processo.is_alive():
                    processo.kill()
                    processo.join(timeout=5)
        for fila in self.filas.values():
            fila.close()
            fila.cancel_join_thread()
        return forcados


@pytest.fixture
def cenario(settings_tmp):
    atual = Cenario(settings_tmp.data_dir)
    falhou_antes = False
    try:
        yield atual
    except BaseException:
        falhou_antes = True
        raise
    finally:
        forcados = atual.limpar()
        vivos = [p.name for p in atual.processos.values() if p.is_alive()]
        assert vivos == [], f"processos-filho ainda vivos: {vivos}"
        assert [p for p in multiprocessing.active_children() if p.name.startswith("teste-")] == []
        if not falhou_antes:
            assert forcados == [], f"processos precisaram ser encerrados à força na limpeza: {forcados}"


@pytest.fixture
def meta(settings_tmp):
    inicializar_banco_meta(settings_tmp)
    return settings_tmp


@pytest.fixture
def arquivo(tmp_path):
    caminho = tmp_path / "operacional_simulado.bin"
    caminho.write_bytes(aux.ORIGINAL)
    return caminho


def upload_pre_validado(settings):
    arquivos = [ArquivoUpload(t, f"{t}.csv", 10, f"{i:064x}") for i, t in enumerate(TIPOS_ARQUIVO, 1)]
    upload = registrar_upload(settings, arquivos)
    return marcar_pre_validada(settings, upload.id, lidas=10, aprovadas=8, rejeitadas=2).id


def ler(settings, sql, parametros=()):
    with conectar(settings.banco_meta) as conn:
        return [dict(linha) for linha in conn.execute(sql, parametros).fetchall()]


def trava_atual(settings):
    linhas = ler(settings, "SELECT * FROM trava WHERE id = 1")
    return linhas[0] if linhas else None


def execucao(settings, execucao_id):
    return ler(settings, "SELECT * FROM execucoes WHERE id = ?", (execucao_id,))[0]


def esperar_expirar(settings, limite=LIMITE):
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        trava = trava_atual(settings)
        if trava is None or trava["expira_em"] <= agora_utc():
            return trava
        time.sleep(0.05)
    pytest.fail("a trava não expirou no prazo esperado")


def verificar_banco(settings, cenario):
    """Verificações finais de todo cenário: integridade, WAL, esquema, invariantes e PRAGMAs dos filhos."""
    with conectar(settings.banco_meta) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("SELECT count(*) FROM execucoes WHERE estado = 'processando'").fetchone()[0] <= 1
        assert conn.execute("SELECT count(*) FROM trava").fetchone()[0] <= 1
    for nome, mensagens in cenario.mensagens.items():
        for mensagem in mensagens:
            assert mensagem["pid"] != os.getpid(), f"{nome} rodou no processo do pai"
            if mensagem["evento"] == "pragmas":
                assert tuple(mensagem["dados"]) == (1, 2, "wal"), (nome, mensagem["dados"])
    for nome in cenario.processos:
        if nome not in cenario.abruptos:
            assert "pragmas" in cenario.eventos_de(nome), f"{nome} não reportou os PRAGMAs"


# --- P1: 6 processos, exatamente 1 adquire -----------------------------------------------------

def test_p1_seis_processos_exatamente_um_adquire(meta, cenario):
    barreira, pode_liberar = cenario.ctx.Barrier(6), cenario.ctx.Event()
    nomes = [f"p{i}" for i in range(6)]
    for nome in nomes:
        cenario.iniciar(nome, aux.filho_disputa, barreira, pode_liberar, PARAMS)

    respostas = {}
    for nome in nomes:
        fim = time.monotonic() + LIMITE
        while nome not in respostas and time.monotonic() < fim:
            cenario._puxar(nome, 0.2)
            for evento in ("adquiriu", "ocupada"):
                if evento in cenario.eventos_de(nome):
                    respostas[nome] = evento
        assert nome in respostas, f"{nome} não respondeu: {cenario.eventos_de(nome)}"

    vencedores = [n for n, r in respostas.items() if r == "adquiriu"]
    assert len(vencedores) == 1 and list(respostas.values()).count("ocupada") == 5
    dono = cenario.mensagem(vencedores[0], "adquiriu")
    linha = trava_atual(meta)
    assert (linha["token"], linha["pid"]) == (dono["dados"]["token"], dono["pid"])

    pode_liberar.set()
    for nome in nomes:
        cenario.finalizar(nome)
    assert cenario.todos(vencedores[0], "liberou") == [True]
    assert trava_atual(meta) is None
    verificar_banco(meta, cenario)


# --- P2: A segura 3 prazos com renovação; B só depois da liberação -----------------------------------

def test_p2_b_so_adquire_depois_da_liberacao(meta, cenario):
    liberou, largada = cenario.ctx.Event(), cenario.ctx.Event()
    cenario.iniciar("A", aux.filho_segura, liberou, {**PARAMS, "segurar": 3 * PARAMS["prazo"]})
    token_a = cenario.aguardar("A", "adquiriu")["token"]
    cenario.iniciar("B", aux.filho_tenta, largada, liberou,
                    {**PARAMS, "modo": "ate_conseguir", "intervalo": 0.2, "limite": 15})
    cenario.aguardar("B", "pronto")
    largada.set()

    time.sleep(2 * PARAMS["prazo"])
    linha = trava_atual(meta)  # só pode estar viva com o token de A se a renovação funcionou
    assert linha["token"] == token_a and linha["expira_em"] > agora_utc()
    assert linha["renovada_em"] > linha["adquirida_em"]

    resultado = cenario.aguardar("B", "adquiriu")
    cenario.finalizar("A")
    cenario.finalizar("B")
    assert resultado["liberou_antes"] is True
    assert len(resultado["recusas"]) >= 10
    assert trava_atual(meta) is None
    verificar_banco(meta, cenario)


# --- P3: A morre com a execução em limpeza ------------------------------------------------------------

def test_p3_queda_do_dono_em_limpeza(meta, cenario):
    upload_id = upload_pre_validado(meta)
    continuar, largada = cenario.ctx.Event(), cenario.ctx.Event()
    cenario.iniciar("A", aux.filho_executa, continuar,
                    {**PARAMS, "upload_id": upload_id, "etapa": "limpeza", "depois": "esperar_morte"})
    pronto = cenario.aguardar("A", "pronto")
    execucao_id = pronto["execucao_id"]
    assert trava_atual(meta)["pid"] == pronto["pid"] != os.getpid()
    cenario.iniciar("B", aux.filho_tenta, largada, None,
                    {**PARAMS, "modo": "ate_conseguir", "intervalo": 0.1, "limite": 15})
    cenario.aguardar("B", "pronto")

    exitcode = cenario.encerrar_abruptamente("A")
    trava_de_a = trava_atual(meta)
    assert trava_de_a["token"] == pronto["token"], "a trava de A continua registrada depois da queda"
    largada.set()

    resultado = cenario.aguardar("B", "adquiriu")
    cenario.finalizar("B")

    assert exitcode != 0
    assert len(resultado["recusas"]) >= 1, "B precisa receber 409 enquanto a trava de A não expira"
    assert resultado["adquirida_em"] >= trava_de_a["expira_em"], "B só adquire depois da expiração"
    gravada = execucao(meta, execucao_id)
    assert (gravada["estado"], gravada["etapa"], gravada["tipo_erro"]) == ("falhou", "limpeza", "tecnico")
    assert gravada["banco_restaurado"] is None and "interrompida" in gravada["mensagem_erro"]
    assert trava_atual(meta) is None
    verificar_banco(meta, cenario)
    RESULTADOS["P3"] = {"exitcode_A": exitcode, "recusas_B": len(resultado["recusas"]),
                        "expira_A": trava_de_a["expira_em"], "adquirida_B": resultado["adquirida_em"],
                        "execucao": (gravada["estado"], gravada["etapa"], gravada["banco_restaurado"])}


# --- P4: A vivo; B recupera várias vezes ---------------------------------------------------------------

def test_p4_recuperacao_nao_afeta_dono_vivo(meta, cenario):
    upload_id = upload_pre_validado(meta)
    continuar, largada = cenario.ctx.Event(), cenario.ctx.Event()
    cenario.iniciar("A", aux.filho_executa, continuar,
                    {**PARAMS, "upload_id": upload_id, "etapa": "carga", "depois": "avancar_e_falhar"})
    execucao_id = cenario.aguardar("A", "pronto")["execucao_id"]
    cenario.iniciar("B", aux.filho_recupera, largada,
                    {**PARAMS, "recuperacoes": 10, "aquisicoes": 3, "intervalo": 0.2})
    cenario.aguardar("B", "pronto")
    largada.set()

    resultado = cenario.aguardar("B", "resultado")
    assert execucao(meta, execucao_id)["estado"] == "processando"
    continuar.set()
    assert cenario.aguardar("A", "finalizou") == "validacao_staging"
    cenario.finalizar("A")
    cenario.finalizar("B")

    assert resultado["recuperacoes"] == [0] * 10
    assert resultado["aquisicoes"] == ["ocupada"] * 3
    gravada = execucao(meta, execucao_id)
    assert (gravada["estado"], gravada["etapa"], gravada["tipo_erro"]) == ("falhou", "validacao_staging", "dados")
    verificar_banco(meta, cenario)


# --- P5: 4 processos inicializam juntos ---------------------------------------------------------------

def test_p5_inicializacao_simultanea(settings_tmp, cenario):
    assert not settings_tmp.banco_meta.exists()
    barreira = cenario.ctx.Barrier(4)
    nomes = [f"i{i}" for i in range(4)]
    for nome in nomes:
        cenario.iniciar(nome, aux.filho_inicializa, barreira)
    for nome in nomes:
        cenario.finalizar(nome)
        assert cenario.todos(nome, "inicializou") == [3]

    with conectar(settings_tmp.banco_meta) as conn:
        tipos = dict(conn.execute("SELECT type, count(*) FROM sqlite_master "
                                  "WHERE name NOT LIKE 'sqlite_%' GROUP BY type").fetchall())
    assert tipos == {"table": 4, "index": 3, "trigger": 12}
    verificar_banco(settings_tmp, cenario)


# --- P6: 2 execuções de uploads diferentes --------------------------------------------------------------

def test_p6_duas_execucoes_concorrentes(meta, cenario):
    uploads = [upload_pre_validado(meta), upload_pre_validado(meta)]
    barreira, pode_finalizar = cenario.ctx.Barrier(2), cenario.ctx.Event()
    for nome, upload_id in zip(("X", "Y"), uploads):
        cenario.iniciar(nome, aux.filho_inicia_execucao, barreira, pode_finalizar,
                        {**PARAMS, "upload_id": upload_id})

    respostas = {}
    fim = time.monotonic() + LIMITE
    while len(respostas) < 2 and time.monotonic() < fim:
        for nome in ("X", "Y"):
            cenario._puxar(nome, 0.1)
            for evento in ("criou", "ocupada"):
                if evento in cenario.eventos_de(nome):
                    respostas[nome] = evento
    assert sorted(respostas.values()) == ["criou", "ocupada"], respostas

    vencedor = next(n for n, r in respostas.items() if r == "criou")
    criada = cenario.aguardar(vencedor, "criou")
    linhas = ler(meta, "SELECT id, upload_id, estado FROM execucoes")
    assert linhas == [{"id": criada["execucao_id"], "upload_id": criada["upload_id"], "estado": "processando"}]

    pode_finalizar.set()
    for nome in ("X", "Y"):
        cenario.finalizar(nome)
    assert ler(meta, "SELECT count(*) AS n FROM execucoes")[0]["n"] == 1
    verificar_banco(meta, cenario)


# --- P7: escrita contínua × leitura ----------------------------------------------------------------------

def test_p7_leitor_nunca_recebe_database_locked(meta, cenario):
    largada = cenario.ctx.Event()
    parametros = {"duracao": 2.0, "timeout_leitura": 1.0}
    cenario.iniciar("A", aux.filho_escreve, largada, parametros)
    cenario.iniciar("B", aux.filho_le, largada, parametros)
    cenario.aguardar("A", "pronto")
    cenario.aguardar("B", "pronto")
    largada.set()

    escrita = cenario.aguardar("A", "resultado")
    leitura = cenario.aguardar("B", "resultado")
    cenario.finalizar("A")
    cenario.finalizar("B")

    assert leitura["erros"] == []
    assert leitura["leituras"] >= 50 and escrita["escritas"] >= 20
    contagens = ler(meta, "SELECT (SELECT count(*) FROM uploads) AS u, (SELECT count(*) FROM arquivos_upload) AS a")
    assert contagens == [{"u": escrita["escritas"], "a": 3 * escrita["escritas"]}]
    verificar_banco(meta, cenario)
    RESULTADOS["P7"] = {"escritas": escrita["escritas"], "leituras": leitura["leituras"], "erros": 0}


# --- P8a: pausa de 3 prazos dentro da seção crítica --------------------------------------------------------

def test_p8a_pausa_na_secao_critica_ninguem_toma_a_trava(meta, cenario, arquivo):
    upload_id = upload_pre_validado(meta)
    retomar, continuar, largada = cenario.ctx.Event(), cenario.ctx.Event(), cenario.ctx.Event()
    cenario.iniciar("A", aux.filho_promove, retomar, continuar,
                    {**PARAMS, "upload_id": upload_id, "arquivo": str(arquivo), "conteudo": b"A", "modo": "pausa"})
    execucao_id = cenario.aguardar("A", "entrou")
    cenario.iniciar("B", aux.filho_tenta, largada, None,
                    {**PARAMS, "modo": "durante", "duracao": 3 * PARAMS["prazo"], "intervalo": 0.2,
                     "arquivo": str(arquivo)})
    cenario.aguardar("B", "pronto")
    largada.set()

    nao_adquiriu = cenario.aguardar("B", "nao_adquiriu", limite=3 * PARAMS["prazo"] + LIMITE)
    venceu_na_pausa = trava_atual(meta)["expira_em"] <= agora_utc()
    retomar.set()
    resultado = cenario.aguardar("A", "resultado")
    cenario.finalizar("A")
    cenario.finalizar("B")

    assert venceu_na_pausa, "o prazo de A venceu durante a pausa e mesmo assim ninguém tomou a trava"
    assert "adquiriu" not in cenario.eventos_de("B")
    assert len(nao_adquiriu["recusas"]) >= 3
    assert max(nao_adquiriu["duracoes"]) <= PARAMS["timeout"] + 1.0
    assert any(r["ocupante"] is None for r in nao_adquiriu["recusas"]), "depois do prazo, quem barra é o lock"
    assert cenario.todos("B", "restaurador") == []
    assert resultado == {"estado": "concluida", "motivo": "promovida", "execucao_id": execucao_id}
    assert arquivo.read_bytes() == b"A"
    assert execucao(meta, execucao_id)["estado"] == "concluida" and trava_atual(meta) is None
    verificar_banco(meta, cenario)


# --- P8b: A morre durante a pausa na seção crítica ----------------------------------------------------------

def test_p8b_queda_dentro_da_secao_critica(meta, cenario, arquivo):
    upload_id = upload_pre_validado(meta)
    retomar, continuar, largada_b, largada_c = (cenario.ctx.Event() for _ in range(4))
    cenario.iniciar("A", aux.filho_promove, retomar, continuar,
                    {**PARAMS, "upload_id": upload_id, "arquivo": str(arquivo), "conteudo": b"A-final",
                     "parcial": b"A-parcial", "modo": "pausa"})
    execucao_id = cenario.aguardar("A", "entrou")
    token_a = trava_atual(meta)["token"]
    assert arquivo.read_bytes() == b"A-parcial"
    params_tenta = {**PARAMS, "modo": "ate_conseguir", "intervalo": 0.1, "limite": 15, "arquivo": str(arquivo)}
    cenario.iniciar("B", aux.filho_tenta, largada_b, None, params_tenta)
    cenario.iniciar("C", aux.filho_tenta, largada_c, None, params_tenta)
    cenario.aguardar("B", "pronto")
    cenario.aguardar("C", "pronto")

    exitcode = cenario.encerrar_abruptamente("A")
    # o SQLite desfez a transação de A (nada confirmado) e o lock foi liberado pelo sistema operacional
    antes = execucao(meta, execucao_id)
    assert (antes["estado"], antes["etapa"]) == ("processando", "promocao")
    assert trava_atual(meta)["token"] == token_a
    expira_a = trava_atual(meta)["expira_em"]

    largada_b.set()
    resultado_b = cenario.aguardar("B", "adquiriu")
    cenario.finalizar("B")
    largada_c.set()  # nova aquisição: o restaurador não pode ser chamado de novo
    cenario.aguardar("C", "adquiriu")
    cenario.finalizar("C")

    chamadas = cenario.todos("B", "restaurador") + cenario.todos("C", "restaurador")
    assert [c["chamada"] for c in chamadas] == ["verificar_backup", "restaurar"]
    assert all(c["execucao_id"] == execucao_id for c in chamadas)
    assert resultado_b["adquirida_em"] >= expira_a
    depois = execucao(meta, execucao_id)
    assert (depois["estado"], depois["etapa"], depois["banco_restaurado"]) == ("falhou", "promocao", 1)
    assert arquivo.read_bytes() == aux.ORIGINAL
    verificar_banco(meta, cenario)
    RESULTADOS["P8b"] = {"exitcode_A": exitcode, "recusas_B": len(resultado_b["recusas"]),
                         "restaurador": [c["chamada"] for c in chamadas],
                         "execucao": (depois["estado"], depois["etapa"], depois["banco_restaurado"]),
                         "arquivo_final": arquivo.read_bytes()}


# --- P9: dono antigo tenta promover depois que B concluiu ------------------------------------------------------

def test_p9_dono_antigo_nao_escreve_depois_de_substituido(meta, cenario, arquivo):
    upload_a, upload_b = upload_pre_validado(meta), upload_pre_validado(meta)
    retomar, continuar_a, continuar_b = (cenario.ctx.Event() for _ in range(3))
    cenario.iniciar("A", aux.filho_promove, retomar, continuar_a,
                    {**PARAMS, "upload_id": upload_a, "arquivo": str(arquivo), "conteudo": b"A",
                     "modo": "perde_renovacao"})
    execucao_a = cenario.aguardar("A", "pronto")["execucao_id"]
    esperar_expirar(meta)

    cenario.iniciar("B", aux.filho_promove, retomar, continuar_b,
                    {**PARAMS, "upload_id": upload_b, "arquivo": str(arquivo), "conteudo": b"B", "modo": "normal"})
    resultado_b = cenario.aguardar("B", "resultado")
    cenario.finalizar("B")
    recuperada = execucao(meta, execucao_a)
    assert arquivo.read_bytes() == b"B"

    continuar_a.set()
    perdida = cenario.aguardar("A", "trava_perdida")
    cenario.finalizar("A")

    assert "promotor_chamado" not in cenario.eventos_de("A")
    assert "medir_chamado" not in cenario.eventos_de("A")
    assert "promoveu_indevidamente" not in cenario.eventos_de("A")
    assert arquivo.read_bytes() == b"B", "o arquivo é byte a byte o deixado por B"
    assert execucao(meta, execucao_a) == recuperada, "a linha de A não foi sobrescrita"
    assert (recuperada["estado"], recuperada["etapa"], recuperada["banco_restaurado"]) == ("falhou", "promocao", 1)
    assert resultado_b["estado"] == "concluida"
    assert execucao(meta, resultado_b["execucao_id"])["estado"] == "concluida"
    assert [c["chamada"] for c in cenario.todos("B", "restaurador")] == ["verificar_backup", "restaurar"]
    assert trava_atual(meta) is None
    verificar_banco(meta, cenario)
    RESULTADOS["P9"] = {"erro_A": perdida, "arquivo_final": arquivo.read_bytes(),
                        "execucao_A": (recuperada["estado"], recuperada["etapa"], recuperada["banco_restaurado"]),
                        "execucao_B": resultado_b["estado"]}


# --- resumo para o checkpoint (só exibido com -s) ------------------------------------------------------------

RESULTADOS = {}


# --- P10: recuperação isolada x dono VIVO na promoção (Etapa 9.3, G2/G3) ----------------------------

@pytest.mark.parametrize("fim_do_dono", ["liberacao", "morte"])
def test_p10_recuperacao_isolada_recusa_promocao_com_dono_vivo(meta, cenario, arquivo, fim_do_dono):
    upload_id = upload_pre_validado(meta)
    liberar = cenario.ctx.Event()
    cenario.iniciar("A", aux.filho_segura_ate, liberar, {**PARAMS, "upload_id": upload_id, "etapa": "promocao"})
    pronto = cenario.aguardar("A", "pronto")
    execucao_id, token_a = pronto["execucao_id"], pronto["token"]
    params_recuperacao = {**PARAMS, "arquivo": str(arquivo)}

    # B: a recuperação da subida, num processo independente, com o dono A vivo e renovando
    cenario.iniciar("B", aux.filho_recupera_isolada, params_recuperacao)
    recusa = cenario.aguardar("B", "recusada")
    cenario.finalizar("B")
    assert (recusa["tipo"], recusa["execucao_id"]) == ("PromocaoComTravaViva", execucao_id)
    assert cenario.todos("B", "restaurador") == []
    time.sleep(3 * PARAMS["renovacao"])
    atual = trava_atual(meta)
    assert atual["token"] == token_a and atual["expira_em"] > agora_utc()  # A continua dono
    assert atual["expira_em"] >= recusa["expira_em"]
    gravada = execucao(meta, execucao_id)
    assert (gravada["estado"], gravada["etapa"]) == ("processando", "promocao")
    assert arquivo.read_bytes() == aux.ORIGINAL

    if fim_do_dono == "liberacao":
        liberar.set()
        cenario.aguardar("A", "liberou")
        cenario.finalizar("A")
        esperado, final = [], ("falhou", "promocao", None)
    else:
        exitcode = cenario.encerrar_abruptamente("A")
        arquivo.write_bytes(b"A-tocou-no-operacional")  # o pior caso: A morreu depois de alterá-lo
        esperar_expirar(meta)
        esperado, final = [[execucao_id, "promocao", 1]], ("falhou", "promocao", 1)

    # C: nova subida depois da liberação ou da expiração — agora a recuperação prossegue
    cenario.iniciar("C", aux.filho_recupera_isolada, params_recuperacao)
    resultado = cenario.aguardar("C", "recuperou")
    cenario.finalizar("C")

    assert resultado == esperado
    depois = execucao(meta, execucao_id)
    assert (depois["estado"], depois["etapa"], depois["banco_restaurado"]) == final
    chamadas = [c["chamada"] for c in cenario.todos("C", "restaurador")]
    if fim_do_dono == "morte":
        assert chamadas == ["verificar_backup", "restaurar"]
        assert arquivo.read_bytes() == aux.ORIGINAL
    else:
        assert chamadas == [] and arquivo.read_bytes() == aux.ORIGINAL
    assert trava_atual(meta) is None
    verificar_banco(meta, cenario)
    RESULTADOS[f"P10-{fim_do_dono}"] = {
        "recusa_B": recusa["tipo"], "dono_intacto": atual["token"] == token_a,
        "exitcode_A": exitcode if fim_do_dono == "morte" else 0,
        "recuperacao_C": resultado, "restaurador_C": chamadas, "execucao": final,
        "arquivo_final": arquivo.read_bytes(),
    }


# --- P11: recuperação isolada x dono vivo FORA da promoção (Etapa 9.3) ------------------------------

def test_p11_recuperacao_isolada_ignora_dono_vivo_em_carga(meta, cenario):
    upload_id = upload_pre_validado(meta)
    liberar = cenario.ctx.Event()
    cenario.iniciar("A", aux.filho_segura_ate, liberar, {**PARAMS, "upload_id": upload_id, "etapa": "carga"})
    pronto = cenario.aguardar("A", "pronto")

    cenario.iniciar("B", aux.filho_recupera_isolada, dict(PARAMS))
    resultado = cenario.aguardar("B", "recuperou")
    cenario.finalizar("B")

    assert resultado == []
    assert trava_atual(meta)["token"] == pronto["token"]
    gravada = execucao(meta, pronto["execucao_id"])
    assert (gravada["estado"], gravada["etapa"]) == ("processando", "carga")
    liberar.set()
    cenario.aguardar("A", "liberou")
    cenario.finalizar("A")
    verificar_banco(meta, cenario)


def test_zz_resumo_dos_cenarios_criticos(capsys):
    with capsys.disabled():
        for nome, dados in RESULTADOS.items():
            print(f"\n[{nome}] {dados}")
