"""Alvos dos processos-filho dos testes multiprocessos (P4.2, Etapa 8).

Regras (plano §8 e §9.4):
- os filhos são criados com `spawn`: interpretador novo, sem conexões, threads ou
  estado herdados do pai;
- recebem só valores primitivos (o caminho do `tmp_path` como texto, números, ids) e
  objetos de sincronização; montam o próprio `Settings` e abrem as próprias conexões;
- removem `SALESFLOW_DATA_DIR` do próprio ambiente antes de qualquer import da API;
- cada filho tem a SUA fila de mensagens; quem termina normalmente envia "fim" no
  `finally` (com o erro, se houve). Filhos encerrados abruptamente (TerminateProcess)
  não executam o `finally`: o pai os verifica por `is_alive()` e `exitcode`;
- toda espera tem timeout: um filho nunca fica bloqueado para sempre.

Este módulo importa só `api.config`, `api.meta.*` e a biblioteca padrão (nada de FastAPI).
"""
import faulthandler
import os
import sqlite3
import time
import traceback
import uuid
from pathlib import Path

ESPERA_MAXIMA = 20.0
DIAGNOSTICO_APOS = 10.0  # filho vivo há mais que isso: grava a pilha de todas as threads (repete)
ORIGINAL = b"operacional-original"


# --- infraestrutura ------------------------------------------------------------------

def _preparar(data_dir):
    os.environ.pop("SALESFLOW_DATA_DIR", None)
    from api.config import Settings

    return Settings.para_diretorio(Path(data_dir))


_DIARIO = None


def _anotar(texto):
    """Diário do filho, com hora: mostra até onde ele chegou se travar."""
    if _DIARIO is not None:
        _DIARIO.write(f"{time.strftime('%H:%M:%S')}.{int(time.time() * 1000) % 1000:03d} {texto}\n")
        _DIARIO.flush()


def _enviar(fila, nome, evento, dados=None):
    _anotar(f"enviando {evento}")
    fila.put({"processo": nome, "pid": os.getpid(), "evento": evento, "dados": dados})
    _anotar(f"enfileirado {evento}")


def _erro(excecao):
    return {"tipo": type(excecao).__name__, "mensagem": str(excecao),
            "ocupante": getattr(excecao, "ocupante", None), "traceback": traceback.format_exc()}


def _pragmas(settings):
    from api.meta.conexao import conectar

    with conectar(settings.banco_meta) as conn:
        return (conn.execute("PRAGMA foreign_keys").fetchone()[0],
                conn.execute("PRAGMA synchronous").fetchone()[0],
                conn.execute("PRAGMA journal_mode").fetchone()[0])


def _rodar(nome, data_dir, fila, corpo, *, pragmas_antes=True):
    """Executa `corpo(settings, enviar)` e SEMPRE envia "fim" (se o processo não for morto)."""
    global _DIARIO
    erro = None
    _DIARIO = open(Path(data_dir) / f"diario_{nome}.txt", "w", encoding="utf-8")
    pilhas = open(Path(data_dir) / f"pilhas_{nome}.txt", "w", encoding="utf-8")
    # não é cancelado: também registra um travamento na SAÍDA do processo (fila ainda enviando)
    faulthandler.dump_traceback_later(DIAGNOSTICO_APOS, repeat=True, file=pilhas)
    _anotar(f"início pid={os.getpid()}")
    try:
        settings = _preparar(data_dir)

        def enviar(evento, dados=None):
            _enviar(fila, nome, evento, dados)

        if pragmas_antes:
            enviar("pragmas", _pragmas(settings))
        corpo(settings, enviar)
        _anotar("corpo terminou")
    except BaseException as excecao:  # noqa: BLE001 — tudo vai para o pai
        erro = _erro(excecao)
        _anotar(f"corpo falhou: {erro['tipo']}: {erro['mensagem']}")
    finally:
        _enviar(fila, nome, "fim", erro)
        _anotar("saindo de _rodar (a saída do processo espera a fila esvaziar)")


def _esperar(evento, descricao):
    if not evento.wait(timeout=ESPERA_MAXIMA):
        raise TimeoutError(f"o sinal '{descricao}' não chegou em {ESPERA_MAXIMA} s")


def _config(params):
    from api.meta.trava import ConfigTrava

    return ConfigTrava(prazo_s=params["prazo"], renovacao_s=params["renovacao"],
                       timeout_aquisicao_s=params["timeout"])


def medir(arquivo):
    estado = os.stat(arquivo)
    return (estado.st_size, estado.st_mtime_ns)


class RestauradorPelaFila:
    """Restaurador simulado: cada chamada é reportada ao pai; restaurar = gravar o original."""

    def __init__(self, enviar, arquivo):
        self.enviar, self.arquivo = enviar, Path(arquivo)

    def verificar_backup(self, execucao):
        self.enviar("restaurador", {"chamada": "verificar_backup", "execucao_id": execucao.id})
        return True

    def restaurar(self, execucao):
        self.arquivo.write_bytes(ORIGINAL)
        self.enviar("restaurador", {"chamada": "restaurar", "execucao_id": execucao.id})
        return True


def _restaurador(params, enviar):
    arquivo = params.get("arquivo")
    return RestauradorPelaFila(enviar, arquivo) if arquivo else None


def _adquirir(settings, params, enviar, operacao="retencao", referencia=None):
    from api.meta.execucoes import adquirir_com_recuperacao

    return adquirir_com_recuperacao(settings, operacao, referencia, instancia=str(uuid.uuid4()),
                                    config=_config(params), restaurador=_restaurador(params, enviar))


def _ate_promocao(trava, upload_id):
    from api.meta.esquema import ETAPAS
    from api.meta.execucoes import avancar_etapa, criar_execucao, registrar_backup_verificado, registrar_contagens

    criar_execucao(trava, upload_id)
    registrar_contagens(trava, lidas=10, aprovadas=8, rejeitadas=2, integradas=8, carregadas=8)
    for etapa in ETAPAS[1:-1]:
        avancar_etapa(trava, etapa)
    registrar_backup_verificado(trava, backup_sha256="b" * 64)


# --- P1: disputa ---------------------------------------------------------------------------

def filho_disputa(nome, data_dir, fila, barreira, pode_liberar, params):
    def corpo(settings, enviar):
        from api.meta.trava import TravaOcupada

        barreira.wait(timeout=ESPERA_MAXIMA)
        try:
            trava = _adquirir(settings, params, enviar)
        except TravaOcupada as erro:
            enviar("ocupada", {"ocupante": erro.ocupante})
            return
        enviar("adquiriu", {"token": trava.token, "pid": os.getpid()})
        _esperar(pode_liberar, "pode liberar")
        enviar("liberou", trava.liberar())

    _rodar(nome, data_dir, fila, corpo)


# --- P2, P3, P8: segurar e tentar ----------------------------------------------------------------

def filho_segura(nome, data_dir, fila, liberou, params):
    """P2: adquire, segura por `segurar` s (com renovação), confere a posse e libera."""
    def corpo(settings, enviar):
        trava = _adquirir(settings, params, enviar)
        enviar("adquiriu", {"token": trava.token})
        time.sleep(params["segurar"])
        trava.verificar()
        trava.liberar()
        liberou.set()
        enviar("liberou")

    _rodar(nome, data_dir, fila, corpo)


def filho_tenta(nome, data_dir, fila, largada, liberou, params):
    """Tenta adquirir depois da `largada`.

    modo "ate_conseguir": tenta a cada `intervalo` até conseguir (ou até `limite` s);
    modo "durante": tenta por `duracao` s e registra cada tentativa e sua duração.
    """
    def corpo(settings, enviar):
        from api.meta.trava import TravaOcupada

        enviar("pronto")
        _esperar(largada, "largada")
        recusas, duracoes = [], []
        fim = time.monotonic() + (params["duracao"] if params["modo"] == "durante" else params["limite"])
        while time.monotonic() < fim:
            inicio = time.monotonic()
            try:
                trava = _adquirir(settings, params, enviar)
            except TravaOcupada as erro:
                duracoes.append(time.monotonic() - inicio)
                recusas.append({"ocupante": erro.ocupante})
                time.sleep(params["intervalo"])
                continue
            enviar("adquiriu", {"liberou_antes": liberou.is_set() if liberou is not None else None,
                                "adquirida_em": trava.adquirida_em, "recusas": recusas,
                                "duracoes": duracoes, "token": trava.token})
            trava.liberar()
            return
        enviar("nao_adquiriu", {"recusas": recusas, "duracoes": duracoes})

    _rodar(nome, data_dir, fila, corpo)


# --- P3 e P4: dono de execução ------------------------------------------------------------------

def filho_executa(nome, data_dir, fila, continuar, params):
    """Adquire a trava de execução, cria a execução e avança até `etapa`; envia "pronto".

    depois = "esperar_morte": espera um sinal que nunca vem (o pai encerra o processo);
    depois = "avancar_e_falhar": ao `continuar`, avança uma etapa e finaliza como falhou.
    """
    def corpo(settings, enviar):
        from api.meta.esquema import ETAPAS
        from api.meta.execucoes import avancar_etapa, criar_execucao, falhar_execucao

        execucao_id = str(uuid.uuid4())
        trava = _adquirir(settings, params, enviar, "execucao", execucao_id)
        criar_execucao(trava, params["upload_id"])
        for etapa in ETAPAS[1:ETAPAS.index(params["etapa"]) + 1]:
            avancar_etapa(trava, etapa)
        enviar("pronto", {"execucao_id": execucao_id, "token": trava.token, "pid": os.getpid()})
        if params["depois"] == "esperar_morte":
            continuar.wait(timeout=ESPERA_MAXIMA)  # o pai encerra o processo antes disso
            return
        _esperar(continuar, "continuar")
        proxima = ETAPAS[ETAPAS.index(params["etapa"]) + 1]
        avancar_etapa(trava, proxima)
        falhar_execucao(trava, tipo_erro="dados", mensagem="finalizado pelo próprio dono")
        enviar("finalizou", proxima)

    _rodar(nome, data_dir, fila, corpo)


def filho_recupera(nome, data_dir, fila, largada, params):
    """P4: roda a recuperação várias vezes e tenta adquirir, com o dono vivo."""
    def corpo(settings, enviar):
        from api.meta.execucoes import recuperar
        from api.meta.trava import TravaOcupada

        enviar("pronto")
        _esperar(largada, "largada")
        recuperacoes, aquisicoes = [], []
        for _ in range(params["recuperacoes"]):
            recuperacoes.append(len(recuperar(settings)))
            time.sleep(params["intervalo"])
        for _ in range(params["aquisicoes"]):
            try:
                _adquirir(settings, params, enviar).liberar()
                aquisicoes.append("adquiriu")
            except TravaOcupada:
                aquisicoes.append("ocupada")
            time.sleep(params["intervalo"])
        enviar("resultado", {"recuperacoes": recuperacoes, "aquisicoes": aquisicoes})

    _rodar(nome, data_dir, fila, corpo)


# --- P5: inicialização ---------------------------------------------------------------------------

def filho_inicializa(nome, data_dir, fila, barreira):
    def corpo(settings, enviar):
        from api.meta.esquema import inicializar_banco_meta

        barreira.wait(timeout=ESPERA_MAXIMA)
        enviar("inicializou", inicializar_banco_meta(settings))
        enviar("pragmas", _pragmas(settings))

    _rodar(nome, data_dir, fila, corpo, pragmas_antes=False)


# --- P6: execuções concorrentes ---------------------------------------------------------------------

def filho_inicia_execucao(nome, data_dir, fila, barreira, pode_finalizar, params):
    def corpo(settings, enviar):
        from api.meta.execucoes import criar_execucao, falhar_execucao
        from api.meta.trava import TravaOcupada

        execucao_id = str(uuid.uuid4())
        barreira.wait(timeout=ESPERA_MAXIMA)
        try:
            trava = _adquirir(settings, params, enviar, "execucao", execucao_id)
        except TravaOcupada:
            enviar("ocupada")
            return
        criar_execucao(trava, params["upload_id"])
        enviar("criou", {"execucao_id": execucao_id, "upload_id": params["upload_id"]})
        _esperar(pode_finalizar, "pode finalizar")
        falhar_execucao(trava, tipo_erro="dados", mensagem="fim do teste P6")
        enviar("finalizou")

    _rodar(nome, data_dir, fila, corpo)


# --- P7: escrita e leitura simultâneas ----------------------------------------------------------------

def filho_escreve(nome, data_dir, fila, largada, params):
    def corpo(settings, enviar):
        from api.meta.repositorio import ArquivoUpload, TIPOS_ARQUIVO, registrar_upload

        arquivos = [ArquivoUpload(t, f"{t}.csv", 10, f"{i:064x}") for i, t in enumerate(TIPOS_ARQUIVO, 1)]
        enviar("pronto")
        _esperar(largada, "largada")
        escritas, fim = 0, time.monotonic() + params["duracao"]
        while time.monotonic() < fim:
            registrar_upload(settings, arquivos)
            escritas += 1
        enviar("resultado", {"escritas": escritas})

    _rodar(nome, data_dir, fila, corpo)


def filho_le(nome, data_dir, fila, largada, params):
    """Lê continuamente, abrindo uma conexão nova por leitura, com timeout curto."""
    def corpo(settings, enviar):
        from api.meta.conexao import ConfiguracaoBancoInvalida, conectar
        from api.meta.repositorio import buscar_upload

        enviar("pronto")
        _esperar(largada, "largada")
        leituras, erros, fim = 0, [], time.monotonic() + params["duracao"]
        while time.monotonic() < fim:
            try:
                with conectar(settings.banco_meta, timeout=params["timeout_leitura"]) as conn:
                    linha = conn.execute("SELECT id FROM uploads ORDER BY criado_em DESC LIMIT 1").fetchone()
                    conn.execute("SELECT count(*) FROM arquivos_upload").fetchone()
                if linha is not None:
                    buscar_upload(settings, linha[0], timeout=params["timeout_leitura"])
                leituras += 1
            except (sqlite3.OperationalError, ConfiguracaoBancoInvalida) as erro:
                erros.append(f"{type(erro).__name__}: {erro}")
        enviar("resultado", {"leituras": leituras, "erros": erros})

    _rodar(nome, data_dir, fila, corpo)


# --- P8 e P9: promoção ---------------------------------------------------------------------------------

class PromotorPelaFila:
    """Promotor simulado: grava bytes no arquivo "operacional" e reporta ao pai.

    Com `retomar`, faz a pausa cooperativa: avisa "entrou" e espera o sinal.
    Com `parcial`, grava esses bytes ANTES da pausa (promoção interrompida no meio).
    """

    def __init__(self, enviar, arquivo, conteudo, retomar=None, parcial=None):
        self.enviar, self.arquivo, self.conteudo = enviar, Path(arquivo), conteudo
        self.retomar, self.parcial = retomar, parcial

    def promover(self, execucao):
        self.enviar("promotor_chamado", execucao.id)
        if self.parcial is not None:
            self.arquivo.write_bytes(self.parcial)
        if self.retomar is not None:
            self.enviar("entrou", execucao.id)
            _esperar(self.retomar, "retomar")
        self.arquivo.write_bytes(self.conteudo)
        return True


def filho_promove(nome, data_dir, fila, retomar, continuar, params):
    """Leva uma execução até `promocao` e chama `promover_execucao`.

    modo "pausa": promotor com pausa cooperativa (P8a; P8b com `parcial`);
    modo "normal": promove direto (B do P9);
    modo "perde_renovacao": desliga a própria renovação, avisa "pronto" e só tenta
    promover depois de `continuar` (A do P9).
    """
    def corpo(settings, enviar):
        from api.meta.promocao import promover_execucao
        from api.meta.trava import TravaPerdida

        execucao_id = str(uuid.uuid4())
        trava = _adquirir(settings, params, enviar, "execucao", execucao_id)
        _ate_promocao(trava, params["upload_id"])
        arquivo = params["arquivo"]
        referencia = medir(arquivo)

        def medir_e_avisar():
            enviar("medir_chamado")
            return medir(arquivo)

        promotor = PromotorPelaFila(enviar, arquivo, params["conteudo"],
                                    retomar=retomar if params["modo"] == "pausa" else None,
                                    parcial=params.get("parcial"))
        restaurador = RestauradorPelaFila(enviar, arquivo)

        if params["modo"] == "perde_renovacao":
            trava._encerrar_renovacao()  # privado, só em teste (D-E5-6): instância congelada
            enviar("pronto", {"execucao_id": execucao_id, "token": trava.token})
            _esperar(continuar, "continuar")
            try:
                promover_execucao(trava, stat_referencia=referencia, medir_stat=medir_e_avisar,
                                  promotor=promotor, restaurador=restaurador)
            except TravaPerdida as erro:
                enviar("trava_perdida", str(erro))
                return
            enviar("promoveu_indevidamente")
            return

        enviar("pronto", {"execucao_id": execucao_id, "token": trava.token})
        resultado = promover_execucao(trava, stat_referencia=referencia, medir_stat=medir_e_avisar,
                                      promotor=promotor, restaurador=restaurador)
        enviar("resultado", {"estado": resultado.estado, "motivo": resultado.motivo,
                             "execucao_id": resultado.execucao_id})

    _rodar(nome, data_dir, fila, corpo)


# --- P10/P11: recuperação isolada (a da subida) x dono vivo — Etapa 9.3 ---------------------------

def filho_segura_ate(nome, data_dir, fila, liberar, params):
    """Adquire a trava de execução, leva a execução até `etapa` (inclusive `promocao`) e
    continua dono (renovando). Ao `liberar`, finaliza como falhou (liberação normal); sem o
    sinal, fica até o pai encerrá-lo abruptamente."""
    def corpo(settings, enviar):
        from api.meta.esquema import ETAPAS
        from api.meta.execucoes import avancar_etapa, criar_execucao, falhar_execucao

        execucao_id = str(uuid.uuid4())
        trava = _adquirir(settings, params, enviar, "execucao", execucao_id)
        if params["etapa"] == "promocao":
            _ate_promocao(trava, params["upload_id"])
        else:
            criar_execucao(trava, params["upload_id"])
            for etapa in ETAPAS[1:ETAPAS.index(params["etapa"]) + 1]:
                avancar_etapa(trava, etapa)
        enviar("pronto", {"execucao_id": execucao_id, "token": trava.token})
        if not liberar.wait(timeout=ESPERA_MAXIMA):
            return  # o pai encerra o processo antes disso
        falhar_execucao(trava, tipo_erro="tecnico", mensagem="finalizada pelo próprio dono")
        enviar("liberou")

    _rodar(nome, data_dir, fila, corpo)


def filho_recupera_isolada(nome, data_dir, fila, params):
    """Roda `recuperar()` uma vez, como a subida da aplicação, e reporta o resultado ou a recusa."""
    def corpo(settings, enviar):
        from api.meta.execucoes import RecuperacaoPendente, recuperar

        try:
            recuperadas = recuperar(settings, _restaurador(params, enviar))
        except RecuperacaoPendente as erro:
            enviar("recusada", {"tipo": type(erro).__name__, "execucao_id": erro.execucao_id,
                                "expira_em": getattr(erro, "expira_em", None)})
            return
        enviar("recuperou", [[r.execucao_id, r.etapa, r.banco_restaurado] for r in recuperadas])

    _rodar(nome, data_dir, fila, corpo)
