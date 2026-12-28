"""Concorrência real entre leituras e escritas do operacional (P4.6.5).

Dois Uvicorn reais (fábrica de teste: restaurador real e a rota de leitura coordenada,
instrumentada por SALESFLOW_TESTE_REGISTRO_LEITURAS) atendem leitoras em várias threads,
enquanto um processo escritor promove e restaura em laço pelo fluxo real. Todos os instantes
vêm de `time.monotonic` (QueryPerformanceCounter no Windows: o mesmo relógio para todos os
processos). Critérios do plano da P4.6:

1. zero sobreposição entre leituras (lock compartilhado seguro) e escritas (exclusivo
   seguro), em pelo menos 200 promoções e restaurações;
2. nenhum 200 de uma leitura que revalidou com a porta fechada (`etapa = 'promocao'`);
3. leitura presa além do orçamento: operacional idêntico, `operacional_em_uso`, sem R1;
4. processo morto segurando qualquer um dos locks: a próxima aquisição vem logo;
5. leitura sem operacional: nenhum arquivo criado;
6. sobrecarga do lock compartilhado: p95 abaixo de 5 ms.

Sempre em `tmp_path`; nunca o data/ real.
"""
import hashlib
import http.client
import json
import multiprocessing
import os
import signal
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import auxiliares_coordenacao as aux_coord
import auxiliares_operacional as aux
from api import disponibilidade
from api.banco_operacional import RestauradorOperacional, preparar_backup, promover_staging
from api.config import ENV_DATA_DIR
from api.coordenacao_operacional import (
    LockIndisponivel,
    escrita_exclusiva,
    leitura_compartilhada,
    preparar_coordenacao,
)
from api.meta.execucoes import buscar_execucao, recuperar
from test_leitura_coordenada import requisicao
from test_uvicorn_disponibilidade import PRAZO_S, ROTA
from test_uvicorn_meta import (RAIZ_PROJETO, Servidor, ambiente, data_real_intocado,  # noqa: F401 (fixtures)
                               pid_do_servidor, porta_livre, servidores)
from test_uvicorn_upload import _esperar_subida, requisitar

CONTEXTO = multiprocessing.get_context("spawn")
CICLOS = 210                 # critério 1: pelo menos 200 escritas com o lock exclusivo
LEITORAS = 6
ESPERA_ESCRITOR_S = 600.0
CODIGOS_ACEITOS = {"operacional_ausente", "promocao_em_andamento", "recuperacao_pendente"}


# --- infraestrutura ---------------------------------------------------------------------------

def lancar(servidores, ambiente, nome, registro):
    """Uvicorn com a fábrica de teste, a rota instrumentada e sem limite prático de requisições
    (encerrado no fim do teste)."""
    porta = porta_livre()
    variaveis = {k: v for k, v in os.environ.items()
                 if k != ENV_DATA_DIR and not k.startswith("SALESFLOW_TESTE_")}
    variaveis.update({ENV_DATA_DIR: str(ambiente["dados"]), "PYTHONUTF8": "1",
                      "SALESFLOW_TESTE_RESTAURACAO": "real", "SALESFLOW_TESTE_PRAZO_S": str(PRAZO_S),
                      "SALESFLOW_TESTE_ROTA_OPERACIONAL": "1", "SALESFLOW_TESTE_REGISTRO_LEITURAS": str(registro)})
    log = ambiente["logs"] / f"uvicorn_{nome}_{len(servidores)}.log"
    arquivo_log = open(log, "w", encoding="utf-8")
    processo = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "aplicacao_uvicorn_teste:criar", "--factory", "--app-dir", "tests",
         "--host", "127.0.0.1", "--port", str(porta), "--limit-max-requests", "1000000"],
        cwd=RAIZ_PROJETO, env=variaveis, stdout=arquivo_log, stderr=subprocess.STDOUT,
    )
    servidor = Servidor(nome, processo, porta, log, arquivo_log)
    servidores.append(servidor)
    return servidor


def subir(servidores, ambiente, nome, registro):
    for _ in range(3):   # porta tomada entre a reserva e o bind: tenta outra
        servidor = lancar(servidores, ambiente, nome, registro)
        if _esperar_subida(servidor):
            return servidor
    pytest.fail(f"{nome}: não foi possível subir em 3 portas")


def matar(servidor):
    """Mata o INTERPRETADOR do servidor (o `Popen.pid` pode ser só o lançador do venv)."""
    os.kill(pid_do_servidor(servidor), signal.SIGTERM)   # Windows: TerminateProcess
    servidor.processo.wait(timeout=30)


def sem_traceback(servidor):
    saida = servidor.saida()
    assert "Traceback" not in saida, saida
    return saida


@pytest.fixture
def registro(tmp_path):
    pasta = tmp_path / "leituras"
    pasta.mkdir()
    return pasta


def leituras_registradas(pasta):
    return [json.loads(linha) for arquivo in sorted(pasta.glob("leituras_*.jsonl"))
            for linha in arquivo.read_text(encoding="utf-8").splitlines()]


def ler(servidor, segurar=None, timeout=30):
    caminho = ROTA if segurar is None else f"{ROTA}?segurar={segurar}"
    status, _, corpo = requisitar(servidor, "GET", caminho, timeout=timeout)
    return status, json.loads(corpo)


class Leitoras:
    """`n` threads lendo sem parar, alternando entre os servidores. Anota cada resposta."""

    def __init__(self, servidores, n=LEITORAS):
        self.alvos, self.parar, self.respostas = servidores, threading.Event(), []
        self._threads = [threading.Thread(target=self._ler, args=(i,), daemon=True) for i in range(n)]
        self._trava = threading.Lock()

    def _ler(self, i):
        # uma conexão PERSISTENTE por servidor: abrir uma por requisição esgota as portas
        # efêmeras do Windows (WinError 10048, milhares de conexões em TIME_WAIT)
        conexoes = {}
        vez = i
        try:
            while not self.parar.is_set():
                servidor = self.alvos[vez % len(self.alvos)]
                vez += 1
                try:
                    conexao = conexoes.get(servidor.nome)
                    if conexao is None:
                        conexao = conexoes[servidor.nome] = http.client.HTTPConnection(
                            "127.0.0.1", servidor.porta, timeout=30)
                    conexao.request("GET", ROTA)
                    retorno = conexao.getresponse()
                    status, corpo = retorno.status, json.loads(retorno.read())
                    resposta = (servidor.nome, status, corpo if status == 200 else corpo["detail"]["codigo"])
                except Exception as erro:   # noqa: BLE001 (o teste confere: nenhuma pode ocorrer)
                    quebrada = conexoes.pop(servidor.nome, None)
                    if quebrada is not None:
                        quebrada.close()
                    resposta = (servidor.nome, "erro", repr(erro))
                with self._trava:
                    self.respostas.append(resposta)
        finally:
            for conexao in conexoes.values():
                conexao.close()

    def __enter__(self):
        for thread in self._threads:
            thread.start()
        return self

    def __exit__(self, *_):
        self.parar.set()
        for thread in self._threads:
            thread.join(60)
        assert not any(thread.is_alive() for thread in self._threads)


def algum_lock_seguro(settings):
    """True se alguém segura o lock (o exclusivo não vem em 50 ms)."""
    try:
        with escrita_exclusiva(settings, prazo_s=0.05):
            return False
    except LockIndisponivel:
        return True


def esperar(condicao, limite=20.0):
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(0.02)
    return condicao()


def em_thread(funcao):
    saida = {}

    def alvo():
        try:
            saida["valor"] = funcao()
        except BaseException as erro:   # noqa: BLE001
            saida["erro"] = erro

    thread = threading.Thread(target=alvo, daemon=True)
    thread.start()
    return thread, saida


def percentil(valores, p):
    ordenados = sorted(valores)
    return ordenados[min(len(ordenados) - 1, int(round(p / 100 * (len(ordenados) - 1))))]


def arquivos(pasta):
    return sorted(p.name for p in Path(pasta).iterdir())


def arquivos_duraveis(pasta):
    """Sem o `-wal`/`-shm` do app_meta, que o SQLite cria e apaga conforme as conexões da
    porta abrem e fecham (WAL): não são arquivos criados pela leitura do operacional."""
    return [nome for nome in arquivos(pasta) if nome not in ("app_meta.db-wal", "app_meta.db-shm")]


# --- critérios 1, 2 e 5: carga com duas instâncias -------------------------------------------

def test_carga_leituras_e_escritas_nunca_se_sobrepoem(servidores, ambiente, registro, tmp_path,
                                                       data_real_intocado):
    settings = ambiente["settings"]
    um = subir(servidores, ambiente, "carga_um", registro)
    dois = subir(servidores, ambiente, "carga_dois", registro)

    # critério 5: sem operacional, leituras em carga não criam nada
    antes = arquivos_duraveis(settings.data_dir)
    with Leitoras([um, dois]) as ausencia:
        time.sleep(1.0)
    assert ausencia.respostas and {(s, c) for _, s, c in ausencia.respostas} == {(503, "operacional_ausente")}
    assert arquivos_duraveis(settings.data_dir) == antes
    assert not [n for n in arquivos(settings.data_dir) if n.startswith(Path(settings.banco_operacional).name)]
    assert not Path(settings.banco_operacional).exists() and leituras_registradas(registro) == []

    # critérios 1 e 2: o escritor real em laço contra as leitoras nas duas instâncias
    pasta, saida_escritor, fila = tmp_path / "escritor", tmp_path / "escritor.json", CONTEXTO.Queue()
    pasta.mkdir()
    escritor = CONTEXTO.Process(target=aux_coord.filho_escritor_em_laco,
                                args=(str(settings.data_dir), str(pasta), CICLOS, str(saida_escritor), fila))
    with Leitoras([um, dois]) as carga:
        escritor.start()
        try:
            evento = fila.get(timeout=ESPERA_ESCRITOR_S)
        finally:
            escritor.join(30)
            if escritor.is_alive():
                escritor.kill()
    assert evento == ("fim", CICLOS), evento
    escrito = json.loads(saida_escritor.read_text(encoding="utf-8"))
    ciclos, locks = escrito["ciclos"], escrito["locks"]
    # escritas no operacional ou na reserva (o backup também usa `copiar_banco`, mas só LÊ o operacional)
    copias = [c for c in escrito["copias"] if c["destino"].startswith(Path(settings.banco_operacional).name)]

    # o escritor: cada ciclo com o desfecho esperado e exatamente um intervalo de lock exclusivo
    esperado = {"promove": ["promovida", None], "falha": ["promocao_falhou", 1], "orfa": ["recuperada", 1]}
    assert ciclos[0]["ausente"] and not any(c["ausente"] for c in ciclos[1:])     # primeira execução
    assert [c["resultado"] for c in ciclos] == [esperado[c["tipo"]] for c in ciclos]
    assert sorted(l["ciclo"] for l in locks) == list(range(CICLOS))               # >= 200 escritas
    assert all(l["obtido"] < l["solto"] for l in locks)
    # toda escrita real (cópia para o operacional ou a reserva) aconteceu com o lock seguro
    lock_do_ciclo = {l["ciclo"]: l for l in locks}
    assert sorted({c["ciclo"] for c in copias}) == list(range(CICLOS))
    assert [c for c in copias if not (lock_do_ciclo[c["ciclo"]]["obtido"] <= c["inicio"]
                                      and c["fim"] <= lock_do_ciclo[c["ciclo"]]["solto"])] == []

    # as leituras que chegaram a ler (200), vistas pelos servidores
    leituras = leituras_registradas(registro)
    duzentos = [r for r in carga.respostas if r[1] == 200]
    assert len(leituras) == len(duzentos) >= 200
    assert {r["pid"] for r in leituras} == {pid_do_servidor(um), pid_do_servidor(dois)}

    # critério 1: nenhum intervalo de leitura cruza um intervalo de escrita
    cruzamentos = [(r, l) for r in leituras for l in locks if r["ti"] < l["solto"] and l["obtido"] < r["tf"]]
    assert cruzamentos == []
    assert [(r, c) for r in leituras for c in copias if r["ti"] < c["fim"] and c["inicio"] < r["tf"]] == []

    # critério 2: nenhuma leitura revalidou com a porta fechada. A revalidação acontece entre
    # `t0` e `ti`; a porta está certamente fechada de `t_promocao` (logo depois do commit de
    # 'promocao') até o escritor obter o lock (o desfecho só é gravado com o lock seguro).
    # Uma leitura que pede o lock depois do COMMIT final e lê depois da soltura é legítima.
    obtencao = {l["ciclo"]: l["obtido"] for l in locks}
    janelas = [(c["t_promocao"], obtencao[c["k"]]) for c in ciclos]
    assert [(r, j) for r in leituras for j in janelas if j[0] <= r["t0"] and r["ti"] <= j[1]] == []
    pedidas_na_janela = sum(1 for r in leituras for c in ciclos if c["t_promocao"] <= r["t0"] <= obtencao[c["k"]])

    # cada leitura viu UMA versão inteira, a mesma nas duas consultas da transação
    linhas_por_versao = {f"S{c['k']}": aux.LINHAS + c["k"] for c in ciclos if c["tipo"] == "promove"}
    for leitura in leituras:
        assert (leitura["linhas"], leitura["marcas"]) == (leitura["linhas2"], leitura["marcas2"]), leitura
        assert linhas_por_versao.get(leitura["marcas"]) == leitura["linhas"], leitura

    # recusas só com os códigos da porta; nenhum erro, nenhum 500, nenhum servico_indisponivel
    recusas = {codigo for _, status, codigo in carga.respostas if status != 200}
    assert [r for r in carga.respostas if r[1] == "erro"] == []
    assert {status for _, status, _ in carga.respostas} <= {200, 503}
    assert recusas <= CODIGOS_ACEITOS, recusas

    # estado final: nada sobrou do operacional (journal, reserva, descarte)
    nome = Path(settings.banco_operacional).name
    assert [p for p in arquivos(settings.data_dir) if p.startswith(nome)] == [nome]
    for servidor in (um, dois):
        sem_traceback(servidor)
        matar(servidor)

    # métricas (registradas na saída do teste)
    espera_leitura = [(r["ti"] - r["t0"]) * 1000 for r in leituras]
    segurado = [(l["solto"] - l["obtido"]) * 1000 for l in locks]
    print(f"\n[P4.6.5] escritas={len(locks)} copias={len(copias)} leituras_200={len(leituras)} respostas={len(carga.respostas)} "
          f"recusas={sorted(recusas)} cruzamentos=0 pedidas_com_a_porta_fechada={pedidas_na_janela} | lock+revalidação+abertura ms: "
          f"p50={statistics.median(espera_leitura):.2f} p95={percentil(espera_leitura, 95):.2f} "
          f"max={max(espera_leitura):.2f} | exclusivo segurado ms: p50={statistics.median(segurado):.1f} "
          f"max={max(segurado):.1f}")


# --- critério 3: leitura presa além do orçamento ---------------------------------------------

def test_leitura_presa_alem_do_orcamento_da_operacional_em_uso_sem_r1(servidores, ambiente, registro,
                                                                       tmp_path, data_real_intocado):
    settings = ambiente["settings"]
    servidor = subir(servidores, ambiente, "presa", registro)
    aux.gravar_operacional(settings.banco_operacional, "A")
    staging = tmp_path / "staging.db"
    aux.gravar_operacional(staging, "S1", n=aux.LINHAS + 1)

    thread, lenta = em_thread(lambda: ler(servidor, segurar=3.0))
    assert esperar(lambda: algum_lock_seguro(settings))
    trava = aux.execucao_em_backup(settings, aux.upload_pre_validado(settings))
    try:
        stat = preparar_backup(trava, settings)
        antes = hashlib.sha256(Path(settings.banco_operacional).read_bytes()).hexdigest()
        inicio = time.monotonic()
        resultado = promover_staging(trava, settings, staging, stat_referencia=stat, prazo_lock_s=0.5)
        gasto = time.monotonic() - inicio
    finally:
        trava.abandonar()
    thread.join(30)

    assert (resultado.estado, resultado.motivo, resultado.banco_restaurado) == ("falhou", "operacional_em_uso", None)
    assert 0.5 <= gasto < 2.0
    assert hashlib.sha256(Path(settings.banco_operacional).read_bytes()).hexdigest() == antes
    final = buscar_execucao(settings, trava.referencia)
    assert (final.estado, final.banco_restaurado) == ("falhou", None)        # nada pendente (sem R1)
    assert lenta["valor"][0] == 200 and lenta["valor"][1]["marcas"] == "A"   # a leitura terminou inteira
    status, corpo = ler(servidor)
    assert (status, corpo["marcas"], corpo["linhas"]) == (200, "A", aux.LINHAS)   # porta aberta de novo
    sem_traceback(servidor)
    matar(servidor)


# --- critério 4: processo morto segurando um dos locks ---------------------------------------

def test_servidor_morto_segurando_a_leitura_libera_o_lock(servidores, ambiente, registro, tmp_path,
                                                          data_real_intocado):
    settings = ambiente["settings"]
    servidor = subir(servidores, ambiente, "morto_lendo", registro)
    aux.gravar_operacional(settings.banco_operacional, "A")
    staging = tmp_path / "staging.db"
    aux.gravar_operacional(staging, "S1", n=aux.LINHAS + 1)

    em_thread(lambda: ler(servidor, segurar=120, timeout=150))
    assert esperar(lambda: algum_lock_seguro(settings))
    matar(servidor)
    inicio = time.monotonic()
    with escrita_exclusiva(settings, prazo_s=10.0):
        liberado_em = time.monotonic() - inicio
    assert liberado_em < 2.0

    trava = aux.execucao_em_backup(settings, aux.upload_pre_validado(settings))
    try:
        resultado = promover_staging(trava, settings, staging, stat_referencia=preparar_backup(trava, settings))
    finally:
        trava.abandonar()
    assert resultado.motivo == "promovida"
    assert aux.conteudo(settings.banco_operacional) == aux.conteudo(staging)


def test_escritor_morto_segurando_o_exclusivo_libera_o_lock(servidores, ambiente, registro, tmp_path,
                                                            data_real_intocado):
    settings = ambiente["settings"]
    servidor = subir(servidores, ambiente, "escritor_morto", registro)
    aux.gravar_operacional(settings.banco_operacional, "A")
    original = aux.conteudo(settings.banco_operacional)
    staging = tmp_path / "staging.db"
    aux.gravar_operacional(staging, "S1", n=aux.LINHAS + 1)

    fila = CONTEXTO.Queue()
    filho = CONTEXTO.Process(target=aux.filho_promove_e_e_morto,
                             args=(str(settings.data_dir), str(staging), aux.upload_pre_validado(settings), fila,
                                   "no_meio_da_copia"))
    filho.start()
    try:
        evento, execucao_id = fila.get(timeout=aux.ESPERA_MAXIMA * 2)
        assert evento == "parado", execucao_id
        with pytest.raises(LockIndisponivel):                       # o escritor segura o exclusivo
            with leitura_compartilhada(settings, prazo_s=0.2):
                pass
        status, corpo = ler(servidor)
        # porta fechada; qual código depende de a trava do filho (2 s, renovação suspensa na
        # seção crítica) já ter vencido ou não
        assert status == 503 and corpo["detail"]["codigo"] in ("promocao_em_andamento", "recuperacao_pendente")
    finally:
        filho.kill()
        filho.join(aux.ESPERA_MAXIMA)

    inicio = time.monotonic()
    with leitura_compartilhada(settings, prazo_s=10.0):
        liberado_em = time.monotonic() - inicio
    assert liberado_em < 2.0

    # a trava do morto vence (2 s); a recuperação restaura com o lock e a leitura volta
    def recuperada():
        try:
            return recuperar(settings, RestauradorOperacional(settings))
        except Exception:   # noqa: BLE001 (PromocaoComTravaViva até a trava vencer)
            return None
    assert esperar(lambda: recuperada() is not None, limite=aux.ESPERA_MAXIMA)
    final = buscar_execucao(settings, execucao_id)
    assert (final.estado, final.banco_restaurado) == ("falhou", 1)
    assert aux.conteudo(settings.banco_operacional) == original
    status, corpo = ler(servidor)
    assert (status, corpo["marcas"], corpo["linhas"]) == (200, "A", aux.LINHAS)
    sem_traceback(servidor)
    matar(servidor)


# --- critério 6: sobrecarga do lock compartilhado --------------------------------------------

def test_sobrecarga_do_lock_compartilhado(settings_tmp):
    from api.meta.esquema import inicializar_banco_meta

    inicializar_banco_meta(settings_tmp)
    preparar_coordenacao(settings_tmp)
    aux.gravar_operacional(settings_tmp.banco_operacional, "A", n=50)

    so_lock, leitura_inteira = [], []
    for _ in range(500):
        inicio = time.perf_counter()
        with leitura_compartilhada(settings_tmp, prazo_s=1.0):
            pass
        so_lock.append((time.perf_counter() - inicio) * 1000)
    for _ in range(200):
        inicio = time.perf_counter()
        with disponibilidade.leitura_coordenada(requisicao(settings_tmp)):
            pass
        leitura_inteira.append((time.perf_counter() - inicio) * 1000)

    print(f"\n[P4.6.5] lock compartilhado ms: p50={statistics.median(so_lock):.3f} "
          f"p95={percentil(so_lock, 95):.3f} | leitura coordenada sem consulta ms: "
          f"p50={statistics.median(leitura_inteira):.3f} p95={percentil(leitura_inteira, 95):.3f}")
    assert percentil(so_lock, 95) < 5.0
