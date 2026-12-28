"""Fábrica de aplicação para os testes com Uvicorn real (P4.2, Etapa 9.4).

Uso (sempre num subprocesso, a partir da raiz do projeto):

    python -m uvicorn aplicacao_uvicorn_teste:criar --factory --app-dir tests ...

Monta a aplicação REAL (`api.main.create_app`) com um restaurador simulado, porque a
aplicação padrão não tem como receber um pela linha de comando. Configuração por
variáveis de ambiente:

- SALESFLOW_DATA_DIR (obrigatória): diretório temporário dos dados. A fábrica se recusa a
  montar a aplicação sem ela ou se ela apontar para o data/ do projeto;
- SALESFLOW_TESTE_RESTAURACAO: "ok", "falha_backup" ou "falha_restauracao" (ausente:
  sem restaurador); "real" (P4.5.5): o restaurador REAL do operacional
  (`api.banco_operacional.RestauradorOperacional`), com o prazo de
  SALESFLOW_TESTE_PRAZO_S (ausente: o padrão de 30 s);
- SALESFLOW_TESTE_OPERACIONAL: arquivo que faz o papel do banco operacional (restaurar =
  regravar o conteúdo original);
- SALESFLOW_TESTE_REGISTRO: arquivo onde cada chamada do restaurador é anotada (uma por
  linha, em JSON), para o teste conferir a ordem das chamadas;
- SALESFLOW_TESTE_LIMITE_CORPO e SALESFLOW_TESTE_LIMITE_ARQUIVO (P4.3.5, opcionais):
  limites do upload em bytes, para os testes de 413 não precisarem enviar 160 MiB.
  Ausentes: os limites padrão aprovados.
- SALESFLOW_TESTE_ROTA_OPERACIONAL=1 (P4.5.5, opcional): monta `GET /api/teste/operacional`,
  rota de TESTE protegida por `exigir_operacional_disponivel`, que conta as linhas da tabela
  `t` do operacional pela `leitura_coordenada` (P4.6.3: lock de leitura, revalidação e
  `mode=ro`). Nenhuma rota de produção lê o operacional ainda.
- SALESFLOW_TESTE_REGISTRO_LEITURAS (P4.6.5, opcional; só com a rota acima): diretório onde
  cada leitura que chegou a ler anota, em `leituras_<pid>.jsonl`, os instantes
  (`time.monotonic`, o mesmo relógio em todos os processos) antes de pedir o lock (`t0`),
  logo depois de obtê-lo (`ti`) e antes de soltá-lo (`tf`). A rota passa a ler duas vezes
  na mesma transação (linhas e marcas do conteúdo) e aceita `?segurar=<s>`, que segura o
  lock de leitura por esse tempo entre as duas leituras. Sem a variável, a rota é a de sempre.
- SALESFLOW_TESTE_ROTA_OPERACIONAL=etl (P5.5): a mesma rota, mas lendo a tabela `vendas` do
  operacional REAL gravado pelo ETL (contagem e soma de quantidade, duas vezes na transação).

Execução do ETL (P5.5; tudo opcional, só de teste, NADA disso existe em `api/` ou `src/`: a
fábrica troca atributos de módulo dentro do PRÓPRIO processo do servidor de teste):
- SALESFLOW_TESTE_PRAZO_TRAVA="<prazo_s>,<renovacao_s>": `ConfigTrava` da trava de execução
  criada pela rota `POST` (ausente: o padrão de 60 s);
- SALESFLOW_TESTE_LIMITE_ENCERRAMENTO: `limite_encerramento_s` da aplicação (ausente: 30 s);
- SALESFLOW_TESTE_SINAIS: diretório de sinalização entre o teste e o servidor. Com ele:
  - SALESFLOW_TESTE_PAUSA=<ponto>: na PRIMEIRA vez que a execução chega ao ponto, grava
    `<ponto>.pronto` e espera o arquivo `<ponto>.soltar` (ou a morte do processo). Pontos em
    `PONTOS_DE_PAUSA`;
  - registros em `execucoes_<pid>.jsonl` (início/fim de cada `executar_execucao`) e
    `escritas_<pid>.jsonl` (posse do lock exclusivo do operacional), com `time.monotonic`;
  - SALESFLOW_TESTE_SINAL=<SIGINT|SIGBREAK>: quando o arquivo `sinal.disparar` aparecer, uma
    thread chama `signal.raise_signal` no próprio processo (a entrega é simulada; o
    tratamento é o do Uvicorn).
  - SALESFLOW_TESTE_REGISTRAR_LEITURAS=1 (P6.3): envolve `api.disponibilidade.leitura_compartilhada`
    e anota em `lockleitura_<pid>.jsonl` a POSSE do lock de leitura (`ti` logo depois de obtê-lo,
    `tf` logo antes de soltá-lo, `time.monotonic`), para QUALQUER rota real (consultas, painel,
    saúde). Mede o lock em si, não o bloco da rota.

Consultas (P6.3, opcional): SALESFLOW_TESTE_QUERIES_SQL=<arquivo> troca `settings.queries_sql`
(para provar, com um processo real, que um catálogo inválido impede a subida).
"""
import json
import os
from pathlib import Path

ORIGINAL = b"operacional-original"
MODOS = ("ok", "falha_backup", "falha_restauracao")


class RestauradorPorAmbiente:
    def __init__(self, modo, operacional, registro):
        if modo not in MODOS:
            raise ValueError(f"SALESFLOW_TESTE_RESTAURACAO inválido: {modo!r}")
        self.modo, self.operacional, self.registro = modo, Path(operacional), Path(registro)

    def _anotar(self, chamada, execucao):
        with open(self.registro, "a", encoding="utf-8") as arquivo:
            arquivo.write(json.dumps({"chamada": chamada, "execucao_id": execucao.id, "pid": os.getpid()}) + "\n")

    def verificar_backup(self, execucao):
        self._anotar("verificar_backup", execucao)
        return self.modo != "falha_backup"

    def restaurar(self, execucao):
        self._anotar("restaurar", execucao)
        if self.modo == "falha_restauracao":
            return False
        self.operacional.write_bytes(ORIGINAL)
        return True


def criar():
    from api.config import BASE_DIR, ENV_DATA_DIR, Settings
    from api.main import create_app

    if not os.environ.get(ENV_DATA_DIR, "").strip():
        raise RuntimeError(f"{ENV_DATA_DIR} é obrigatória nos testes com Uvicorn")
    settings = Settings.padrao()
    if settings.data_dir == BASE_DIR / "data":
        raise RuntimeError("a fábrica de teste nunca sobe apontando para o data/ real")
    queries = os.environ.get("SALESFLOW_TESTE_QUERIES_SQL")
    if queries:
        from dataclasses import replace

        settings = replace(settings, queries_sql=Path(queries))

    modo = os.environ.get("SALESFLOW_TESTE_RESTAURACAO")
    restaurador = None
    if modo == "real":
        from api.banco_operacional import PRAZO_PADRAO_S, RestauradorOperacional

        restaurador = RestauradorOperacional(
            settings, prazo_s=float(os.environ.get("SALESFLOW_TESTE_PRAZO_S", PRAZO_PADRAO_S)))
    elif modo:
        restaurador = RestauradorPorAmbiente(modo, os.environ["SALESFLOW_TESTE_OPERACIONAL"],
                                             os.environ["SALESFLOW_TESTE_REGISTRO"])
    extra = {}
    if os.environ.get("SALESFLOW_TESTE_LIMITE_ENCERRAMENTO"):
        extra["limite_encerramento_s"] = float(os.environ["SALESFLOW_TESTE_LIMITE_ENCERRAMENTO"])
    app = create_app(settings, restaurador=restaurador, limites=_limites(), **extra)
    rota = os.environ.get("SALESFLOW_TESTE_ROTA_OPERACIONAL")
    if rota in ("1", "etl"):
        _montar_rota_operacional(app, settings, etl=rota == "etl")
    _instrumentar_execucao()
    return app


def _montar_rota_operacional(app, settings, etl=False):
    from fastapi import Depends, Request

    from api.disponibilidade import exigir_operacional_disponivel, leitura_coordenada

    def ler_operacional(request: Request):
        with leitura_coordenada(request) as conn:   # P4.6.3: lock de leitura + revalidação
            return {"linhas": conn.execute("SELECT count(*) FROM t").fetchone()[0]}

    registro = os.environ.get("SALESFLOW_TESTE_REGISTRO_LEITURAS")
    if registro:
        rota = _rota_registrada(Path(registro), leitura_coordenada, VERSAO_ETL if etl else VERSAO)
    else:
        rota = ler_operacional
    app.add_api_route("/api/teste/operacional", rota, methods=["GET"],
                      dependencies=[Depends(exigir_operacional_disponivel)])


VERSAO = ("SELECT count(*), group_concat(DISTINCT substr(texto, 1, instr(texto, '-') - 1)) FROM t")
VERSAO_ETL = "SELECT count(*), total(quantidade) FROM vendas"   # P5.5: o operacional real do ETL


def _rota_registrada(pasta, leitura_coordenada, consulta=VERSAO):
    """P4.6.5: a mesma leitura coordenada, com os instantes anotados (ver o docstring)."""
    import threading
    import time

    from fastapi import Request

    arquivo = pasta / f"leituras_{os.getpid()}.jsonl"
    escrita = threading.Lock()

    def ler_operacional(request: Request, segurar: float = 0.0):
        t0 = time.monotonic()
        with leitura_coordenada(request) as conn:
            ti = time.monotonic()
            linhas, marcas = conn.execute(consulta).fetchone()
            if segurar > 0:
                time.sleep(segurar)
            linhas2, marcas2 = conn.execute(consulta).fetchone()
            tf = time.monotonic()
        leitura = {"pid": os.getpid(), "t0": t0, "ti": ti, "tf": tf, "linhas": linhas, "marcas": marcas,
                   "linhas2": linhas2, "marcas2": marcas2}
        with escrita, open(arquivo, "a", encoding="utf-8") as saida:
            saida.write(json.dumps(leitura) + "\n")
        return leitura

    return ler_operacional


def _limites():
    from api.routers.uploads import LimitesUpload

    corpo = os.environ.get("SALESFLOW_TESTE_LIMITE_CORPO")
    arquivo = os.environ.get("SALESFLOW_TESTE_LIMITE_ARQUIVO")
    if corpo is None and arquivo is None:
        return None
    padrao = LimitesUpload()
    return LimitesUpload(corpo_total=int(corpo) if corpo else padrao.corpo_total,
                         por_arquivo=int(arquivo) if arquivo else padrao.por_arquivo,
                         margem_disco=padrao.margem_disco)


# --- execução do ETL (P5.5) -------------------------------------------------------------------

PONTOS_DE_PAUSA = (
    "copia",                      # depois da cópia verificada, antes do ETL (etapa limpeza)
    "limpeza",                    # limpeza do ETL feita, antes de gravar as contagens
    "integracao",                 # integração feita (etapa integracao), antes de gravar
    "carga",                      # staging gravado (etapa carga), antes de gravar
    "validacao",                  # etapa validacao_staging, antes de validar
    "backup_copiado",             # backup copiado, ainda não registrado (etapa backup)
    "antes_lock",                 # etapa promocao, antes de pedir o lock exclusivo
    "lock_exclusivo",             # lock exclusivo em mãos, antes da seção crítica
    "copia_operacional",          # staging copiado SOBRE o operacional, antes de conferir/COMMIT
    "ausencia_reserva_conferida",  # primeira execução: reserva conferida, antes do rename
    "ausencia_renomeado",         # primeira execução: operacional publicado, antes do COMMIT
    "apos_commit",                # promoção confirmada no app_meta, antes de limpar a área
)


def _instrumentar_execucao():
    """Liga as opções de execução da P5.5 (ver o docstring). Sem as variáveis, não faz nada."""
    prazo = os.environ.get("SALESFLOW_TESTE_PRAZO_TRAVA")
    if prazo:
        import functools

        from api.meta.trava import ConfigTrava
        from api.routers import execucoes as rotas

        prazo_s, renovacao_s = (float(v) for v in prazo.split(","))
        rotas.iniciar_execucao = functools.partial(
            rotas.iniciar_execucao,
            config_trava=ConfigTrava(prazo_s=prazo_s, renovacao_s=renovacao_s, timeout_aquisicao_s=0.3))

    sinais = os.environ.get("SALESFLOW_TESTE_SINAIS")
    if not sinais:
        return
    sinais = Path(sinais)
    _registrar_execucoes(sinais)
    _registrar_escritas(sinais)
    if os.environ.get("SALESFLOW_TESTE_REGISTRAR_LEITURAS") == "1":
        _registrar_lock_de_leitura(sinais)
    ponto = os.environ.get("SALESFLOW_TESTE_PAUSA")
    if ponto:
        if ponto not in PONTOS_DE_PAUSA:
            raise ValueError(f"SALESFLOW_TESTE_PAUSA inválido: {ponto!r}")
        _instalar_pausa(sinais, ponto)
    nome_sinal = os.environ.get("SALESFLOW_TESTE_SINAL")
    if nome_sinal:
        _gatilho_de_sinal(sinais, nome_sinal)


def _registrar_lock_de_leitura(sinais):
    """P6.3: a posse do lock de leitura de cada `leitura_coordenada` deste processo."""
    import threading
    import time
    from contextlib import contextmanager

    from api import disponibilidade

    original = disponibilidade.leitura_compartilhada
    arquivo = sinais / f"lockleitura_{os.getpid()}.jsonl"
    escrita = threading.Lock()

    @contextmanager
    def registrada(settings, **kw):
        with original(settings, **kw):
            ti = time.monotonic()
            try:
                yield
            finally:
                tf = time.monotonic()
                with escrita:
                    _anotar_jsonl(arquivo, {"pid": os.getpid(), "ti": ti, "tf": tf})

    disponibilidade.leitura_compartilhada = registrada


def _anotar_jsonl(arquivo, dados):
    with open(arquivo, "a", encoding="utf-8") as saida:
        saida.write(json.dumps(dados) + "\n")
        saida.flush()
        os.fsync(saida.fileno())


def _registrar_execucoes(sinais):
    import time

    from api import trabalhador_execucao

    original = trabalhador_execucao.executar_execucao
    arquivo = sinais / f"execucoes_{os.getpid()}.jsonl"

    def registrada(iniciada, settings):
        _anotar_jsonl(arquivo, {"pid": os.getpid(), "id": iniciada.execucao_id, "evento": "inicio",
                                "t": time.monotonic()})
        try:
            return original(iniciada, settings)
        finally:
            _anotar_jsonl(arquivo, {"pid": os.getpid(), "id": iniciada.execucao_id, "evento": "fim",
                                    "t": time.monotonic()})

    trabalhador_execucao.executar_execucao = registrada


def _registrar_escritas(sinais):
    import time
    from contextlib import contextmanager

    from api import banco_operacional

    original = banco_operacional.escrita_exclusiva
    arquivo = sinais / f"escritas_{os.getpid()}.jsonl"

    @contextmanager
    def registrada(settings, **kw):
        with original(settings, **kw):
            ti = time.monotonic()
            try:
                yield
            finally:
                _anotar_jsonl(arquivo, {"pid": os.getpid(), "ti": ti, "tf": time.monotonic()})

    banco_operacional.escrita_exclusiva = registrada


def _instalar_pausa(sinais, ponto):
    import threading
    import time

    from api import banco_operacional
    from api import execucao as orquestrador

    usada = threading.Event()

    def pausar(nome):
        if nome != ponto or usada.is_set():
            return
        usada.set()
        _anotar_jsonl(sinais / f"{ponto}.pronto", {"pid": os.getpid(), "t": time.monotonic()})
        soltar = sinais / f"{ponto}.soltar"
        while not soltar.exists():
            time.sleep(0.05)

    def depois(modulo, nome_funcao, nome_ponto, condicao=None):
        original = getattr(modulo, nome_funcao)

        def embrulhada(*args, **kw):
            resultado = original(*args, **kw)
            if condicao is None or condicao(*args, **kw):
                pausar(nome_ponto)
            return resultado

        setattr(modulo, nome_funcao, embrulhada)

    def antes(modulo, nome_funcao, nome_ponto, condicao=None):
        original = getattr(modulo, nome_funcao)

        def embrulhada(*args, **kw):
            if condicao is None or condicao(*args, **kw):
                pausar(nome_ponto)
            return original(*args, **kw)

        setattr(modulo, nome_funcao, embrulhada)

    contagens = {"n": 0}

    def ponto_das_contagens(*args, **kw):
        contagens["n"] += 1
        return {1: "limpeza", 2: "integracao", 3: "carga"}.get(contagens["n"])

    original_registrar = orquestrador.registrar_contagens

    def registrar(*args, **kw):
        nome = ponto_das_contagens()
        if nome:
            pausar(nome)
        return original_registrar(*args, **kw)

    orquestrador.registrar_contagens = registrar
    depois(orquestrador, "copiar_verificando", "copia")
    antes(orquestrador, "_validar_staging", "validacao")
    depois(banco_operacional, "criar_backup", "backup_copiado")
    antes(orquestrador, "promover_staging", "antes_lock")
    antes(orquestrador, "_limpar_area", "apos_commit")

    operacional = None

    def para_o_operacional(origem, destino, **kw):
        from api.config import Settings

        nonlocal operacional
        if operacional is None:
            operacional = Path(Settings.padrao().banco_operacional).resolve()
        return Path(destino).resolve() == operacional

    depois(banco_operacional, "copiar_banco", "copia_operacional", para_o_operacional)

    original_exclusiva = banco_operacional.escrita_exclusiva   # já registrada, se houver registro

    from contextlib import contextmanager

    @contextmanager
    def exclusiva_com_pausa(settings, **kw):
        with original_exclusiva(settings, **kw):
            pausar("lock_exclusivo")
            yield

    banco_operacional.escrita_exclusiva = exclusiva_com_pausa
    original_marco = banco_operacional._marco

    def marco(nome):
        original_marco(nome)
        pausar(nome)

    banco_operacional._marco = marco


def _gatilho_de_sinal(sinais, nome_sinal):
    import signal
    import threading
    import time

    numero = getattr(signal, nome_sinal)
    disparo = sinais / "sinal.disparar"

    def vigiar():
        while not disparo.exists():
            time.sleep(0.05)
        signal.raise_signal(numero)

    threading.Thread(target=vigiar, name="gatilho-de-sinal", daemon=True).start()
