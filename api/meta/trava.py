"""Trava global (lease) do banco de metadados — uma operação longa por vez.

Modelo:
- a linha única da tabela `trava` (id = 1) guarda dono (token), operação, prazo e
  quem segura (instância + PID);
- a trava só VALE se o token é o meu E `expira_em > agora`. Expirou → perdida,
  mesmo que ninguém a tenha tomado ainda (a renovação não ressuscita trava expirada);
- fencing: toda escrita protegida abre `BEGIN IMMEDIATE` e confere o token DENTRO
  da transação. Como tomar a trava exige o mesmo lock de escrita, um dono antigo
  nunca escreve depois de ter sido substituído;
- na seção crítica a exclusão é garantida pelo lock de escrita do SQLite (arquivo
  do sistema operacional), não pelo prazo: a renovação fica suspensa e o prazo é
  estendido no fim, na mesma transação.

Fora desta etapa: recuperação de execuções abandonadas e escritas em `execucoes`.
Este módulo não conhece o banco operacional.
"""
import math
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta

from api.meta.conexao import agora_utc, conectar, ler_data, transacao

__all__ = ["ConfigTrava", "Trava", "TravaOcupada", "TravaPerdida", "adquirir"]

_RESOLUCAO_S = 0.001  # as datas do contrato têm milissegundos


class TravaOcupada(Exception):
    """Outra operação segura a trava (409). `ocupante` é None quando o que bloqueou foi
    o lock de escrita do SQLite (seção crítica ou aquisição em andamento)."""

    def __init__(self, mensagem, ocupante=None):
        super().__init__(mensagem)
        self.ocupante = ocupante


class TravaPerdida(Exception):
    """Esta instância não é mais dona da trava (expirou, foi tomada ou já foi liberada)."""


@dataclass(frozen=True)
class ConfigTrava:
    prazo_s: float = 60
    renovacao_s: float = 15
    timeout_aquisicao_s: float = 1.0

    def __post_init__(self):
        for nome in ("prazo_s", "renovacao_s", "timeout_aquisicao_s"):
            valor = getattr(self, nome)
            if isinstance(valor, bool) or not isinstance(valor, (int, float)):
                raise TypeError(f"{nome} deve ser numérico; recebido {valor!r}")
            if not math.isfinite(valor) or valor <= 0:
                raise ValueError(f"{nome} deve ser finito e positivo; recebido {valor!r}")
        if self.prazo_s < _RESOLUCAO_S:
            raise ValueError(f"prazo_s deve ser ao menos {_RESOLUCAO_S} s (resolução das datas)")
        if self.renovacao_s >= self.prazo_s:
            raise ValueError("renovacao_s deve ser menor que prazo_s, senão a trava expira entre renovações")


def _somar(agora_texto, segundos):
    momento = ler_data(agora_texto) + timedelta(seconds=segundos)
    return momento.strftime("%Y-%m-%dT%H:%M:%S") + f".{momento.microsecond // 1000:03d}Z"


def _ocupado(erro):
    codigo = getattr(erro, "sqlite_errorcode", None)
    return codigo is not None and (codigo & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _ocupante(linha):
    return {"operacao": linha["operacao"], "referencia": linha["referencia"], "expira_em": linha["expira_em"]}


def adquirir(settings, operacao, referencia, *, instancia, config=None, ao_adquirir=None):
    """Adquire a trava ou gera `TravaOcupada` em ~`timeout_aquisicao_s` (mais a sobrecarga).

    1. pré-checagem por leitura: trava viva → TravaOcupada na hora, sem pedir lock;
    2. BEGIN IMMEDIATE com timeout curto: não conseguiu → TravaOcupada;
    3. dentro da transação: confere de novo, substitui a trava expirada (se houver),
       grava a nova com token novo, roda `ao_adquirir(conn)` e confirma.

    Operação, referência e instância são validadas pelos CHECKs da tabela.
    """
    config = config or ConfigTrava()
    caminho = settings.banco_meta
    token = str(uuid.uuid4())
    pid = os.getpid()

    with conectar(caminho, timeout=config.timeout_aquisicao_s) as conn:
        try:
            _recusar_se_viva(conn, agora_utc())
        except sqlite3.OperationalError as erro:
            if _ocupado(erro):
                raise TravaOcupada("banco de metadados ocupado na pré-checagem") from erro
            raise

        iniciou = False
        try:
            with transacao(conn):
                iniciou = True
                agora = agora_utc()
                _recusar_se_viva(conn, agora)
                conn.execute("DELETE FROM trava WHERE id = 1")  # só pode ser uma trava expirada
                expira = _somar(agora, config.prazo_s)
                conn.execute(
                    "INSERT INTO trava (id, token, operacao, referencia, instancia, pid, adquirida_em, "
                    "renovada_em, expira_em) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (token, operacao, referencia, instancia, pid, agora, agora, expira),
                )
                if ao_adquirir is not None:
                    ao_adquirir(conn)
        except sqlite3.OperationalError as erro:
            if not iniciou and _ocupado(erro):
                raise TravaOcupada("outra operação está escrevendo no banco de metadados") from erro
            raise

    trava = Trava(caminho, config, token, operacao, referencia, instancia, pid, agora, expira)
    trava._iniciar_renovacao()
    return trava


def _recusar_se_viva(conn, agora):
    linha = conn.execute(
        "SELECT operacao, referencia, expira_em FROM trava WHERE id = 1 AND expira_em > ?", (agora,)
    ).fetchone()
    if linha is not None:
        raise TravaOcupada(f"trava ocupada por '{linha['operacao']}'", _ocupante(linha))


class Trava:
    """Posse da trava. Obtida só por `adquirir()`; use como gerenciador de contexto.

    Todas as escritas desta instância passam por um mutex interno: enquanto uma
    transação do dono, a seção crítica ou a liberação está em curso, a thread de
    renovação espera e não tenta escrever. Por isso esses métodos não podem ser
    aninhados (ex.: `renovar_agora()` dentro de `transacao_do_dono()`).
    """

    def __init__(self, caminho, config, token, operacao, referencia, instancia, pid, adquirida_em, expira_em):
        self._caminho = caminho
        self.config = config
        self.token = token
        self.operacao = operacao
        self.referencia = referencia
        self.instancia = instancia
        self.pid = pid
        self.adquirida_em = adquirida_em
        self.expira_em = expira_em
        self.perdida = threading.Event()
        self.ultimo_erro_renovacao = None
        self.ultimo_erro_invalidacao = None
        self._liberada = False
        self._abandonada = False
        self._invalidada = False
        self._conn_secao = None  # conexão da seção crítica em curso (só para liberar_na_transacao)
        self._mutex = threading.Lock()
        self._parar = threading.Event()
        self._thread = None

    # --- estado ------------------------------------------------------------------------

    @property
    def liberada(self):
        return self._liberada

    @property
    def abandonada(self):
        return self._abandonada

    def __repr__(self):
        return (f"<Trava {self.operacao} ref={self.referencia!r} token={self.token[:8]}… "
                f"perdida={self.perdida.is_set()} liberada={self._liberada}>")

    def _perder(self, motivo):
        if not self._liberada:
            self.perdida.set()
        return TravaPerdida(motivo)

    def _conferir_posse(self, conn):
        """Dentro (ou fora) de uma transação: o token é o meu e não expirou."""
        if self._liberada:
            raise TravaPerdida("a trava já foi liberada por esta instância")
        if self._abandonada:
            raise TravaPerdida("a posse foi abandonada por esta instância")
        linha = conn.execute("SELECT token, expira_em FROM trava WHERE id = 1").fetchone()
        if linha is None or linha["token"] != self.token:
            raise self._perder("a trava foi tomada ou removida por outra operação")
        if linha["expira_em"] <= agora_utc():
            raise self._perder("a trava expirou")

    # --- renovação -------------------------------------------------------------------------

    def _iniciar_renovacao(self):
        self._thread = threading.Thread(
            target=self._ciclo_renovacao, name=f"renovacao-trava-{self.token[:8]}", daemon=True
        )
        self._thread.start()

    def _ciclo_renovacao(self):
        while not self._parar.wait(self.config.renovacao_s):
            with self._mutex:
                if self._parar.is_set():
                    return
                try:
                    self._renovar()
                except TravaPerdida:
                    return
                except Exception as erro:  # erro transitório: tenta de novo até o prazo acabar
                    self.ultimo_erro_renovacao = erro
                    if self.expira_em <= agora_utc():
                        self.perdida.set()
                        return

    def _renovar(self):
        """Estende o prazo. Exige o mutex. Só renova trava minha e ainda viva."""
        if self._liberada:
            raise TravaPerdida("a trava já foi liberada por esta instância")
        if self._abandonada:
            raise TravaPerdida("a posse foi abandonada por esta instância")
        if self.perdida.is_set():
            raise TravaPerdida("a trava já foi perdida")
        agora = agora_utc()
        expira = _somar(agora, self.config.prazo_s)
        with conectar(self._caminho) as conn, transacao(conn):
            cursor = conn.execute(
                "UPDATE trava SET renovada_em = ?, expira_em = ? WHERE id = 1 AND token = ? AND expira_em > ?",
                (agora, expira, self.token, agora),
            )
            if cursor.rowcount != 1:
                raise self._perder("não foi possível renovar: a trava expirou ou foi tomada")
        self.expira_em = expira

    def _encerrar_renovacao(self):
        self._parar.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            # o ciclo só pode estar no meio de uma renovação, limitada pelo timeout da conexão
            thread.join(timeout=30)

    def renovar_agora(self):
        """Renova imediatamente (prazo cheio). `TravaPerdida` se não for mais o dono."""
        with self._mutex:
            self._renovar()

    def verificar(self):
        """Confere a posse por leitura (sem lock de escrita). `TravaPerdida` se perdeu."""
        if self.perdida.is_set():
            raise TravaPerdida("a trava já foi perdida")
        with conectar(self._caminho) as conn:
            self._conferir_posse(conn)

    # --- escritas protegidas -----------------------------------------------------------------

    @contextmanager
    def transacao_do_dono(self):
        """BEGIN IMMEDIATE + conferência do token: escritas curtas do dono.

        Se não for mais o dono: ROLLBACK e `TravaPerdida`, sem tocar em nada.
        """
        with self._mutex:
            with conectar(self._caminho) as conn, transacao(conn):
                self._conferir_posse(conn)
                yield conn

    def secao_critica(self, operacao, *, liberar_ao_final=False):
        """Roda `operacao(conn)` com exclusão garantida pelo lock de escrita.

        renovar (prazo cheio) → suspender a renovação → BEGIN IMMEDIATE (timeout normal)
        → conferir o token (não é meu: ROLLBACK + TravaPerdida, operação não chamada)
        → operacao(conn) → estender o prazo ou, com `liberar_ao_final`, apagar a trava
        → COMMIT → retomar (ou encerrar) a renovação.

        A operação também pode liberar a trava ela mesma, com `liberar_na_transacao(conn)`
        (ex.: antes de tocar num recurso externo). O que vale é o estado NO BANCO ao fim
        da operação: se a linha com o meu token não existe mais, a trava foi liberada por
        ela (com o lock de escrita, ninguém mais poderia apagá-la); se um SAVEPOINT desfez
        o DELETE, a linha voltou e a trava continua minha.
        Erro na operação: ROLLBACK e a exceção original é propagada.
        """
        liberou = False
        with self._mutex:
            self._renovar()
            with conectar(self._caminho) as conn, transacao(conn):
                self._conferir_posse(conn)
                self._conn_secao = conn
                try:
                    resultado = operacao(conn)
                finally:
                    self._conn_secao = None
                ainda_minha = conn.execute(
                    "SELECT 1 FROM trava WHERE id = 1 AND token = ?", (self.token,)
                ).fetchone() is not None
                if not ainda_minha:
                    liberou = True
                elif liberar_ao_final:
                    conn.execute("DELETE FROM trava WHERE id = 1 AND token = ?", (self.token,))
                    liberou = True
                else:
                    agora = agora_utc()
                    expira = _somar(agora, self.config.prazo_s)
                    conn.execute(
                        "UPDATE trava SET renovada_em = ?, expira_em = ? WHERE id = 1 AND token = ?",
                        (agora, expira, self.token),
                    )
            if liberou:
                self._liberada = True
                self._parar.set()
            else:
                self.expira_em = expira
        if liberou:
            self._encerrar_renovacao()
        return resultado

    def liberar_na_transacao(self, conn):
        """Apaga a trava DENTRO da seção crítica em curso (a mesma conexão).

        Fica valendo só se a transação da seção for confirmada; um ROLLBACK (ou um
        ROLLBACK TO de um SAVEPOINT anterior) traz a trava de volta.
        """
        if conn is not self._conn_secao or conn is None:
            raise RuntimeError("liberar_na_transacao só pode ser usado dentro de secao_critica, "
                               "com a conexão recebida pela operação")
        apagadas = conn.execute("DELETE FROM trava WHERE id = 1 AND token = ?", (self.token,)).rowcount
        if apagadas != 1:
            raise TravaPerdida("a trava não está mais registrada com este token")

    def abandonar(self, *, invalidar=False):
        """Desiste da posse: a renovação para e esta instância não opera mais.

        Usado quando algo falhou depois de tocar num recurso externo e o estado precisa
        ser tratado pela recuperação. Idempotente. Depois disso, toda operação desta
        instância gera `TravaPerdida` e `liberar()` não faz nada.

        - `invalidar=False` (padrão): não escreve no banco; a trava expira sozinha.
        - `invalidar=True`: tenta UMA vez apagar a própria trava (`DELETE ... AND token =
          meu`), numa transação própria com `timeout_aquisicao_s`, para que a recuperação
          não precise esperar o prazo. Nunca apaga a trava de outro dono (o token filtra)
          e nunca lança exceção: uma falha fica em `ultimo_erro_invalidacao` e a trava
          continua protegida pelo prazo. Não usa o mutex (pode ser chamado em qualquer
          ponto); se o lock de escrita estiver ocupado, a tentativa expira e devolve False.

        Devolve True só se esta chamada apagou a trava.
        """
        self._abandonada = True
        self._encerrar_renovacao()
        if not invalidar or self._liberada or self._invalidada:
            return False
        try:
            with conectar(self._caminho, timeout=self.config.timeout_aquisicao_s) as conn, transacao(conn):
                apagadas = conn.execute(
                    "DELETE FROM trava WHERE id = 1 AND token = ?", (self.token,)
                ).rowcount
        except Exception as erro:
            self.ultimo_erro_invalidacao = erro
            return False
        self._invalidada = apagadas == 1
        return self._invalidada

    def liberar(self, ao_liberar=None):
        """Libera a trava. Idempotente: chamadas seguintes não fazem nada e devolvem False.

        - sem `ao_liberar`: apaga a linha só se o token for o meu (nunca a de outro dono);
        - com `ao_liberar(conn)` (ex.: finalização): exige posse válida, roda o callback e
          apaga a trava na MESMA transação (ordem I11); sem posse → `TravaPerdida`.
        Se falhar, nada muda e a renovação continua: dá para tentar de novo.
        Depois de `abandonar()`, não toca no banco e devolve False.
        Devolve True se esta chamada apagou a trava.
        """
        with self._mutex:
            if self._liberada or self._abandonada:
                return False
            with conectar(self._caminho) as conn, transacao(conn):
                if ao_liberar is not None:
                    self._conferir_posse(conn)
                    ao_liberar(conn)
                apagadas = conn.execute(
                    "DELETE FROM trava WHERE id = 1 AND token = ?", (self.token,)
                ).rowcount
            self._liberada = True
            self._parar.set()
        self._encerrar_renovacao()
        return apagadas == 1

    # --- gerenciador de contexto -------------------------------------------------------------

    def __enter__(self):
        return self

    def __exit__(self, tipo, excecao, rastro):
        try:
            self.liberar()
        except Exception as erro:
            # não fica renovando uma trava que não conseguimos liberar: ela expira sozinha
            self._encerrar_renovacao()
            if excecao is None:
                raise
            excecao.add_note(f"além disso, a liberação da trava falhou: {erro!r}")
        return False
