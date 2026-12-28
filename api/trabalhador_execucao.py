"""Trabalhador das execuções do ETL (P5.4): o lado assíncrono da D1 e o encerramento (D3).

`GerenciadorExecucoes` nasce na subida (lifespan) e fica em `app.state.execucoes`:
  - `admitir()`: envolve TODO o início de uma execução na requisição (`iniciar_execucao` +
    `lancar`). Recusa com `Encerrando` depois que o encerramento começou e, até sair, conta
    um início em andamento: o encerramento espera por ele;
  - `lancar(iniciada)`: cria a thread do trabalhador, NÃO daemon (condição 1 da P5), e a
    inicia. É chamado mesmo que o encerramento tenha começado durante o `iniciar`: uma
    execução criada nunca fica sem trabalhador. Se a thread não puder ser criada, a
    execução é registrada como `falhou` com a trava liberada na mesma transação; se nem
    isso der, a posse é abandonada e a recuperação assume (P5.2/P5.3). Em qualquer caso,
    `TrabalhadorNaoIniciado` leva o desfecho real (nada é dado como encerrado normalmente);
  - `encerrar(limite_s, ao_esvaziar)`: recusa novos inícios e espera, até o limite, os inícios
    em andamento e os trabalhadores ativos. NUNCA toca na trava (condição 2). Com o limite
    estourado, a thread não daemon segura o processo até o ETL terminar quando o encerramento
    veio sem sinal ou por SIGINT; com SIGBREAK, o Uvicorn relança o sinal depois do shutdown e
    o processo morre com a execução em curso (o limite é a janela de graça; ver `api.main`).
    Em qualquer morte do processo, a trava fica até expirar e a recuperação assume (D8); o
    upload consumido (D2) precisa ser reenviado. `ao_esvaziar` roda uma única
    vez, quando não resta mais nada: na hora, se tudo terminou dentro do limite, ou no fim
    do último trabalhador (é assim que o lifespan só limpa `app.state.meta` sem trabalhador
    ativo).

O trabalhador chama `executar_execucao`, que tem a própria rede de segurança e nunca relança
`Exception`. Se uma escapar mesmo assim (defeito), a rede final abandona a posse: é seguro,
porque o ETL roda na MESMA thread e já terminou quando a exceção chega aqui.
"""
import logging
import threading
import time
from contextlib import contextmanager

from api.execucao import executar_execucao, falhar_sem_iniciar

__all__ = ["Encerrando", "TrabalhadorNaoIniciado", "GerenciadorExecucoes"]

logger = logging.getLogger(__name__)

PREFIXO_THREAD = "execucao-"


class Encerrando(Exception):
    """O encerramento da aplicação já começou: nenhuma execução nova é aceita."""


class TrabalhadorNaoIniciado(Exception):
    """A execução foi criada, mas a thread do trabalhador não subiu.

    `desfecho` é o `DesfechoExecucao` real: `falha_tecnica` (o `falhou` foi gravado e a trava
    liberada na mesma transação) ou `falha_nao_registrada` (posse abandonada; a execução
    aguarda a recuperação).
    """

    def __init__(self, execucao_id, desfecho):
        self.execucao_id = execucao_id
        self.desfecho = desfecho
        super().__init__(f"o trabalhador da execução {execucao_id} não pôde ser iniciado ({desfecho.motivo})")


class GerenciadorExecucoes:
    def __init__(self, settings):
        self._settings = settings
        self._condicao = threading.Condition()
        self._encerrando = False
        self._inicios = 0
        self._ativas = {}            # execucao_id -> (thread, iniciada)
        self._ao_esvaziar = None

    # --- estado ----------------------------------------------------------------------------

    @property
    def encerrando(self):
        with self._condicao:
            return self._encerrando

    def ativas(self):
        """Ids das execuções com trabalhador vivo (cópia)."""
        with self._condicao:
            return tuple(self._ativas)

    def _vazio(self):
        return self._inicios == 0 and not self._ativas

    def _retirar_ao_esvaziar(self):
        """Sob a condição: devolve o callback se for a hora de chamá-lo (uma vez só)."""
        if self._encerrando and self._vazio() and self._ao_esvaziar is not None:
            callback, self._ao_esvaziar = self._ao_esvaziar, None
            return callback
        return None

    def _chamar(self, callback):
        if callback is None:
            return
        try:
            callback()
        except Exception:  # noqa: BLE001 — o callback nunca derruba o trabalhador
            logger.exception("encerramento: o callback de fim dos trabalhadores falhou")

    # --- início (na requisição) ----------------------------------------------------------

    @contextmanager
    def admitir(self):
        with self._condicao:
            if self._encerrando:
                raise Encerrando("a aplicação está encerrando")
            self._inicios += 1
        try:
            yield
        finally:
            with self._condicao:
                self._inicios -= 1
                callback = self._retirar_ao_esvaziar()
                self._condicao.notify_all()
            self._chamar(callback)

    def lancar(self, iniciada):
        """Inicia o trabalhador. Só deve ser chamado dentro de `admitir()`."""
        try:
            thread = threading.Thread(target=self._trabalhar, args=(iniciada,),
                                      name=f"{PREFIXO_THREAD}{iniciada.execucao_id[:8]}", daemon=False)
            with self._condicao:
                self._ativas[iniciada.execucao_id] = (thread, iniciada)
            thread.start()
        except Exception as erro:
            with self._condicao:
                self._ativas.pop(iniciada.execucao_id, None)
                self._condicao.notify_all()
            logger.error("execução %s: a thread do trabalhador não pôde ser iniciada (%s)",
                         iniciada.execucao_id, type(erro).__name__)
            desfecho = falhar_sem_iniciar(iniciada, self._settings, erro)
            if desfecho.motivo == "falha_tecnica":
                logger.error("execução %s: registrada como falhou; trava liberada", iniciada.execucao_id)
            else:
                logger.error("execução %s: o registro da falha não foi confirmado; posse abandonada (%s); "
                             "a recuperação assume", iniciada.execucao_id, desfecho.situacao_posse)
            raise TrabalhadorNaoIniciado(iniciada.execucao_id, desfecho) from None
        logger.info("execução %s: trabalhador iniciado", iniciada.execucao_id)

    # --- trabalhador ------------------------------------------------------------------------

    def _trabalhar(self, iniciada):
        try:
            desfecho = executar_execucao(iniciada, self._settings)
        except Exception:
            logger.critical("execução %s: exceção escapou do orquestrador; abandonando a posse para a "
                            "recuperação", iniciada.execucao_id, exc_info=True)
            self._rede_final(iniciada)
        except BaseException:
            # o orquestrador já abandonou a posse antes de relançar (Q7)
            logger.critical("execução %s: interrupção no trabalhador", iniciada.execucao_id, exc_info=True)
            raise
        else:
            _registrar_desfecho(desfecho)
        finally:
            with self._condicao:
                self._ativas.pop(iniciada.execucao_id, None)
                callback = self._retirar_ao_esvaziar()
                self._condicao.notify_all()
            self._chamar(callback)

    @staticmethod
    def _rede_final(iniciada):
        trava = iniciada.trava
        try:
            if not (trava.liberada or trava.abandonada):
                trava.abandonar(invalidar=True)
        except Exception:  # noqa: BLE001
            logger.critical("execução %s: o abandono da posse também falhou; a trava expira sozinha",
                            iniciada.execucao_id, exc_info=True)

    # --- encerramento (D3) -----------------------------------------------------------------

    def encerrar(self, limite_s, ao_esvaziar=None):
        """Recusa novos inícios e espera até `limite_s`. Devolve os ids que continuam ativos
        (vazio = terminou tudo). Nunca libera nem abandona trava."""
        with self._condicao:
            self._encerrando = True
            self._ao_esvaziar = ao_esvaziar
            fim = time.monotonic() + limite_s
            while not self._vazio():
                restante = fim - time.monotonic()
                if restante <= 0:
                    break
                self._condicao.wait(restante)
            restantes = tuple(self._ativas)
            inicios = self._inicios
            callback = self._retirar_ao_esvaziar()
        self._chamar(callback)
        if restantes or inicios:
            logger.error("encerramento: o limite de %s s passou com %d início(s) e a(s) execução(ões) %s em "
                         "andamento; a trava NÃO foi liberada e o processo espera o trabalhador terminar "
                         "(uma morte forçada fica para a recuperação)", limite_s, inicios,
                         ", ".join(restantes) or "-")
        return restantes


def _registrar_desfecho(desfecho):
    texto = (f"execução {desfecho.execucao_id}: desfecho {desfecho.motivo} (estado {desfecho.estado}, etapa "
             f"{desfecho.etapa}, categoria {desfecho.categoria}, posse {desfecho.situacao_posse}, "
             f"pendente {desfecho.pendente}, área pendente {desfecho.area_pendente})")
    if desfecho.situacao_posse == "critica":
        logger.critical(texto)
    elif desfecho.pendente or desfecho.area_pendente or desfecho.motivo == "falha_nao_registrada":
        logger.error(texto)
    else:
        logger.info(texto)
