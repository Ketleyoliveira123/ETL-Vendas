"""Processos filhos dos testes da coordenação do operacional (P4.6.2).

Ficam num módulo próprio porque o Windows só tem `spawn`: o alvo de um processo filho
precisa ser importável. Cada filho monta o próprio `Settings` para o diretório temporário.
"""
import os
import time
import traceback
from pathlib import Path

ESPERA_MAXIMA = 20.0


def _settings(data_dir):
    os.environ.pop("SALESFLOW_DATA_DIR", None)
    from api.config import Settings

    return Settings.para_diretorio(Path(data_dir))


def _gerente(tipo):
    from api import coordenacao_operacional as coord

    return coord.leitura_compartilhada if tipo == "leitura" else coord.escrita_exclusiva


def filho_segura(data_dir, tipo, pronto, soltar, fila, proibir_relogio_de_parede=False):
    """Segura o lock até `soltar` (ou até ser morto). Relata quando pegou e quando soltou."""
    try:
        settings = _settings(data_dir)
        gerente = _gerente(tipo)          # importa ANTES de proibir: `import logging` lê o relógio
        if proibir_relogio_de_parede:
            import datetime

            def proibido(*_args, **_kwargs):
                raise AssertionError("o relógio de parede foi usado")

            time.time = time.time_ns = proibido
            datetime.datetime = type("SemRelogio", (), {"now": staticmethod(proibido),
                                                        "utcnow": staticmethod(proibido)})
        with gerente(settings, prazo_s=ESPERA_MAXIMA):
            fila.put(("pegou", os.getpid(), time.monotonic()))
            pronto.set()
            soltar.wait(ESPERA_MAXIMA * 3)
            fila.put(("soltou", os.getpid(), time.monotonic()))
    except BaseException as erro:  # noqa: BLE001
        fila.put(("erro", os.getpid(), f"{type(erro).__name__}: {erro}\n{traceback.format_exc()}"))
        pronto.set()


def filho_tenta(data_dir, tipo, prazo_s, fila):
    """Uma tentativa com prazo; relata o desfecho e o tempo gasto."""
    from api.coordenacao_operacional import LockIndisponivel

    settings = _settings(data_dir)
    inicio = time.monotonic()
    try:
        with _gerente(tipo)(settings, prazo_s=prazo_s):
            fila.put(("obteve", time.monotonic() - inicio))
    except LockIndisponivel:
        fila.put(("indisponivel", time.monotonic() - inicio))
    except BaseException as erro:  # noqa: BLE001
        fila.put(("erro", f"{type(erro).__name__}: {erro}"))


def filho_prepara(data_dir, largada, fila):
    """`preparar_coordenacao` disparado junto com outros processos."""
    try:
        from api.coordenacao_operacional import preparar_coordenacao

        settings = _settings(data_dir)
        largada.wait(ESPERA_MAXIMA)
        preparar_coordenacao(settings)
        fila.put(("ok", os.getpid()))
    except BaseException as erro:  # noqa: BLE001
        fila.put(("erro", f"{type(erro).__name__}: {erro}\n{traceback.format_exc()}"))


TIPOS_DE_CICLO = ("promove", "falha", "orfa")


def filho_escritor_em_laco(data_dir, pasta, ciclos, saida, fila):
    """P4.6.5: `ciclos` escritas REAIS no operacional, em laço, anotando cada intervalo em que
    o lock exclusivo esteve seguro (`obtido`/`solto`, `time.monotonic`). Ciclo `k`:

    - toda execução passa pelo fluxo real: trava → etapas → `preparar_backup` (commit de
      `etapa = 'promocao'`: `t_promocao` é medido logo DEPOIS) → escrita;
    - `promove`: `promover_staging` com o staging `S<k>` (`LINHAS + k` linhas). O ciclo 0 é
      sempre `promove` e, sem operacional, é a primeira execução (backup de ausência);
    - `falha`: staging que não é SQLite → a promoção falha e restaura dentro da seção;
    - `orfa`: posse abandonada em `promocao` → `recuperar` com o restaurador real.

    Também anota cada escrita REAL no operacional ou na reserva (`copiar_banco`: `inicio`/`fim`),
    para o teste conferir que toda escrita aconteceu dentro de um intervalo de lock.
    Grava `{"ciclos": [...], "locks": [...], "copias": [...]}` em `saida` (JSON) e avisa
    `("fim", n)` na fila.
    """
    try:
        import json
        from contextlib import contextmanager

        import auxiliares_operacional as aux
        from api import banco_operacional as modulo
        from api.meta.execucoes import recuperar

        settings = _settings(data_dir)
        pasta = Path(pasta)
        atual, locks, registros, copias = {"k": None}, [], [], []
        original = modulo.escrita_exclusiva
        copiar_original = modulo.copiar_banco

        def copiar_anotado(origem, destino, *, prazo):
            inicio = time.monotonic()
            try:
                copiar_original(origem, destino, prazo=prazo)
            finally:
                copias.append({"ciclo": atual["k"], "destino": Path(destino).name, "inicio": inicio,
                               "fim": time.monotonic()})

        @contextmanager
        def anotado(configuracao, *, prazo_s):
            with original(configuracao, prazo_s=prazo_s):
                obtido = time.monotonic()
                try:
                    yield
                finally:
                    locks.append({"ciclo": atual["k"], "obtido": obtido, "solto": time.monotonic()})

        modulo.escrita_exclusiva = anotado
        modulo.copiar_banco = copiar_anotado
        for k in range(ciclos):
            atual["k"] = k
            tipo = "promove" if k == 0 else TIPOS_DE_CICLO[k % len(TIPOS_DE_CICLO)]
            trava = aux.execucao_em_backup(settings, aux.upload_pre_validado(settings))
            stat = modulo.preparar_backup(trava, settings)
            t_promocao = time.monotonic()
            staging = pasta / f"staging_{k}.db"
            if tipo == "orfa":
                trava.abandonar(invalidar=True)
                [recuperada] = recuperar(settings, modulo.RestauradorOperacional(settings))
                resultado = ["recuperada", recuperada.banco_restaurado]
            else:
                if tipo == "falha":
                    staging.write_bytes(b"isto nao e um banco sqlite" * 100)
                else:
                    aux.gravar_operacional(staging, f"S{k}", n=aux.LINHAS + k)
                promovida = modulo.promover_staging(trava, settings, staging, stat_referencia=stat)
                resultado = [promovida.motivo, promovida.banco_restaurado]
            registros.append({"k": k, "tipo": tipo, "ausente": stat is None, "t_promocao": t_promocao,
                              "t_fim": time.monotonic(), "resultado": resultado})
        Path(saida).write_text(json.dumps({"ciclos": registros, "locks": locks, "copias": copias}), encoding="utf-8")
        fila.put(("fim", len(registros)))
    except BaseException as erro:  # noqa: BLE001
        fila.put(("erro", f"{type(erro).__name__}: {erro}\n{traceback.format_exc()}"))
