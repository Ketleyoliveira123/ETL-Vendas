"""Processo morto em cada ponto da execução e recuperado (P5.5, cenários K e R).

Uvicorn real (fábrica de teste, restaurador REAL). Um servidor sem pausa cria o operacional
com uma primeira execução; outro, com `SALESFLOW_TESTE_PAUSA=<ponto>`, inicia a segunda e é
MORTO (TerminateProcess) assim que a execução chega ao ponto. A recuperação vem de uma nova
subida (R-a), de uma subida ANTES da expiração em promoção (R-b, `PromocaoComTravaViva`) ou da
próxima aquisição numa instância viva (R-c), com o GET mostrando `interrompida` (R-d). Um
cenário usa o prazo REAL da trava (60 s).

Nenhuma limpeza automática: a área `.exec-*` da execução morta tem de continuar lá depois da
recuperação. C18 (P5.6): áreas reais deixadas por mortes em `carga` e depois do commit,
envelhecidas, saem no próximo POST de outro upload (a subida não as toca). Sempre em tmp_path.
"""
import time
from pathlib import Path

import pytest

import auxiliares_uvicorn_execucao as aux
from api.limpeza import CONTEUDO_EXECUCAO
from auxiliares_limpeza import envelhecer, retrato
from api.meta.conexao import agora_utc
from auxiliares_uvicorn_execucao import ambiente  # noqa: F401 (fixture)
from test_uvicorn_meta import data_real_intocado, servidores  # noqa: F401 (fixtures)

ANTES_DA_PROMOCAO = {          # ponto → etapa gravada quando o processo morre
    "copia": "limpeza",
    "limpeza": "limpeza",
    "integracao": "integracao",
    "carga": "carga",
    "validacao": "validacao_staging",
    "backup_copiado": "backup",
}
NA_PROMOCAO = ("antes_lock", "lock_exclusivo", "copia_operacional")
NA_AUSENCIA = ("ausencia_reserva_conferida", "ausencia_renomeado")


# --- auxiliares ------------------------------------------------------------------------------------

def area(ambiente, upload_id, execucao_id):
    return Path(ambiente["settings"].runs_dir) / upload_id / f".exec-{execucao_id}"


def com_operacional(servidores, ambiente):
    """Primeira execução completa num servidor sem pausa; devolve (servidor, assinatura)."""
    base = aux.subir(servidores, ambiente, "base")
    upload_id = aux.enviar_pre_validado(base, ambiente, marca=0)
    status, _, corpo = aux.executar(base, ambiente, upload_id)
    assert status == 202, corpo
    assert aux.esperar_desfecho(base, ambiente, corpo["id"])["estado"] == "concluida"
    assert aux.esperar(lambda: aux.trava(ambiente) is None)
    return base, aux.assinatura_operacional(ambiente)


def iniciar_ate_a_pausa(servidores, ambiente, ponto, nome="pausado", prazo_trava=aux.TRAVA_CURTA, marca=1):
    servidor = aux.subir(servidores, ambiente, nome, pausa=ponto, prazo_trava=prazo_trava)
    upload_id = aux.enviar_pre_validado(servidor, ambiente, marca=marca)
    status, _, corpo = aux.executar(servidor, ambiente, upload_id)
    assert status == 202, corpo
    aux.esperar_pausa(ambiente, ponto, servidor)
    return servidor, upload_id, corpo["id"]


def expirou(ambiente):
    linha = aux.trava(ambiente)
    return linha is None or linha["expira_em"] <= agora_utc()


def morto_no_ponto(ambiente, servidor, execucao_id, etapa):
    """Mata e confere o estado deixado: processando na etapa, trava DESTA execução."""
    token = aux.trava(ambiente)["token"]
    aux.matar(servidor)
    linha = aux.execucao(ambiente, execucao_id)
    assert (linha["estado"], linha["etapa"]) == ("processando", etapa), linha
    assert aux.trava(ambiente)["referencia"] == execucao_id
    return token


def nova_subida(servidores, ambiente, nome):
    assert aux.esperar(lambda: expirou(ambiente), 30)
    servidor = aux.subir(servidores, ambiente, nome)
    assert aux.vivo(servidor), servidor.saida()
    return servidor


def codigo_seguro(servidor, ambiente, execucao_id):
    corpo = aux.consultar(servidor, ambiente, execucao_id)
    assert corpo["interrompida"] is False
    return corpo


# --- K: antes da promoção (com operacional) -----------------------------------------------------------

@pytest.mark.parametrize("ponto", list(ANTES_DA_PROMOCAO))
def test_k_morte_antes_da_promocao_nao_toca_no_operacional(servidores, ambiente, ponto):
    base, antes = com_operacional(servidores, ambiente)
    aux.matar(base)
    servidor, upload_id, execucao_id = iniciar_ate_a_pausa(servidores, ambiente, ponto)
    morto_no_ponto(ambiente, servidor, execucao_id, ANTES_DA_PROMOCAO[ponto])
    assert aux.assinatura_operacional(ambiente) == antes

    novo = nova_subida(servidores, ambiente, "recupera")
    linha = aux.execucao(ambiente, execucao_id)
    assert (linha["estado"], linha["tipo_erro"], linha["banco_restaurado"]) == ("falhou", "tecnico", None)
    assert linha["etapa"] == ANTES_DA_PROMOCAO[ponto]
    assert aux.assinatura_operacional(ambiente) == antes           # mesmo SHA-256 e conteúdo
    assert aux.sobras_operacional(ambiente) == []
    corpo = codigo_seguro(novo, ambiente, execucao_id)
    assert corpo["codigo_erro"] == "falha_tecnica"
    assert area(ambiente, upload_id, execucao_id).exists()        # sem limpeza automática (P5.6)
    assert aux.trava(ambiente) is None
    # o upload foi consumido (D2): só um novo upload executa de novo, e executa
    status, _, repetido = aux.executar(novo, ambiente, upload_id)
    assert status == 409 and repetido["detail"]["codigo"] == "execucao_existente"
    aux.matar(novo)


# --- K: na promoção (com operacional) ------------------------------------------------------------------

@pytest.mark.parametrize("ponto", NA_PROMOCAO)
def test_k_morte_na_promocao_restaura_o_operacional(servidores, ambiente, ponto):
    base, antes = com_operacional(servidores, ambiente)
    aux.matar(base)
    servidor, upload_id, execucao_id = iniciar_ate_a_pausa(servidores, ambiente, ponto)
    morto_no_ponto(ambiente, servidor, execucao_id, "promocao")
    if ponto == "copia_operacional":
        assert aux.assinatura_operacional(ambiente)[1] != antes[1]   # o operacional JÁ foi sobrescrito

    novo = nova_subida(servidores, ambiente, "recupera")
    linha = aux.execucao(ambiente, execucao_id)
    assert (linha["estado"], linha["tipo_erro"], linha["banco_restaurado"]) == ("falhou", "tecnico", 1), linha
    assert aux.assinatura_operacional(ambiente)[1] == antes[1]     # conteúdo lógico anterior
    assert aux.sobras_operacional(ambiente) == []
    assert codigo_seguro(novo, ambiente, execucao_id)["codigo_erro"] == "falha_tecnica_banco_restaurado"
    assert aux.trava(ambiente) is None
    aux.matar(novo)


def test_k_morte_depois_do_commit_fica_concluida(servidores, ambiente):
    base, antes = com_operacional(servidores, ambiente)
    aux.matar(base)
    servidor, upload_id, execucao_id = iniciar_ate_a_pausa(servidores, ambiente, "apos_commit")
    aux.matar(servidor)
    linha = aux.execucao(ambiente, execucao_id)
    assert linha["estado"] == "concluida"
    assert aux.trava(ambiente) is None                            # apagada no mesmo COMMIT
    depois = aux.assinatura_operacional(ambiente)
    assert depois[1] != antes[1]
    novo = aux.subir(servidores, ambiente, "recupera")
    assert aux.execucao(ambiente, execucao_id)["estado"] == "concluida"   # nada a recuperar
    assert aux.assinatura_operacional(ambiente) == depois
    assert area(ambiente, upload_id, execucao_id).exists()        # área pendente, sem marcador
    assert not area(ambiente, upload_id, execucao_id).with_name(f".exec-{execucao_id}.limpeza.json").exists()
    aux.matar(novo)


# --- K: primeira execução (ausência) --------------------------------------------------------------------

@pytest.mark.parametrize("ponto", ["carga", "antes_lock", *NA_AUSENCIA])
def test_k_morte_na_primeira_execucao_restaura_a_ausencia(servidores, ambiente, ponto):
    servidor, upload_id, execucao_id = iniciar_ate_a_pausa(servidores, ambiente, ponto, marca=0)
    etapa = "carga" if ponto == "carga" else "promocao"
    morto_no_ponto(ambiente, servidor, execucao_id, etapa)
    if ponto == "ausencia_renomeado":
        assert aux.assinatura_operacional(ambiente) is not None   # publicado, sem COMMIT

    novo = nova_subida(servidores, ambiente, "recupera")
    linha = aux.execucao(ambiente, execucao_id)
    esperado_restaurado = None if ponto == "carga" else 1
    assert (linha["estado"], linha["tipo_erro"], linha["banco_restaurado"]) == (
        "falhou", "tecnico", esperado_restaurado), linha
    assert aux.assinatura_operacional(ambiente) is None            # o operacional volta a não existir
    assert aux.sobras_operacional(ambiente) == []                  # nem reserva, nem descarte, nem auxiliares
    assert aux.trava(ambiente) is None
    aux.matar(novo)


# --- R-b: subida ANTES da expiração, com a execução na promoção -------------------------------------------

def test_rb_subida_com_trava_viva_na_promocao_nao_sobe_e_depois_restaura(servidores, ambiente):
    base, antes = com_operacional(servidores, ambiente)
    aux.matar(base)
    servidor, upload_id, execucao_id = iniciar_ate_a_pausa(servidores, ambiente, "copia_operacional",
                                                           prazo_trava="20,0.5")
    morto_no_ponto(ambiente, servidor, execucao_id, "promocao")
    meio = aux.assinatura_operacional(ambiente)
    assert not expirou(ambiente)

    cedo = aux.subir(servidores, ambiente, "cedo")
    assert not aux.vivo(cedo)
    assert "PromocaoComTravaViva" in cedo.saida()
    assert aux.execucao(ambiente, execucao_id)["estado"] == "processando"   # nada foi alterado
    assert aux.assinatura_operacional(ambiente) == meio

    novo = nova_subida(servidores, ambiente, "depois")
    linha = aux.execucao(ambiente, execucao_id)
    assert (linha["estado"], linha["banco_restaurado"]) == ("falhou", 1)
    assert aux.assinatura_operacional(ambiente)[1] == antes[1]
    aux.matar(novo)


# --- R-c e R-d: a instância viva recupera na próxima aquisição -------------------------------------------

@pytest.mark.parametrize(("ponto", "restaurado"), [("carga", None), ("copia_operacional", 1)])
def test_rc_instancia_viva_recupera_na_proxima_aquisicao(servidores, ambiente, ponto, restaurado):
    base, antes = com_operacional(servidores, ambiente)       # `base` continua viva: é a instância B
    proximo = aux.enviar_pre_validado(base, ambiente, marca=2)
    a, upload_id, execucao_id = iniciar_ate_a_pausa(servidores, ambiente, ponto, nome="a")
    etapa = "carga" if ponto == "carga" else "promocao"
    morto_no_ponto(ambiente, a, execucao_id, etapa)

    # R-d: enquanto a trava vale, a execução não está interrompida; depois, está
    assert aux.consultar(base, ambiente, execucao_id)["interrompida"] is False
    assert aux.esperar(lambda: expirou(ambiente), 30)
    corpo = aux.consultar(base, ambiente, execucao_id)
    assert (corpo["estado"], corpo["interrompida"]) == ("processando", True)

    status, _, nova = aux.executar(base, ambiente, proximo)   # a aquisição recupera antes de criar
    assert status == 202, nova
    linha = aux.execucao(ambiente, execucao_id)
    assert (linha["estado"], linha["tipo_erro"], linha["banco_restaurado"]) == ("falhou", "tecnico", restaurado)
    assert aux.esperar_desfecho(base, ambiente, nova["id"])["estado"] == "concluida"
    assert aux.assinatura_operacional(ambiente)[1] != antes[1]   # agora é o conteúdo do novo upload
    assert aux.esperar(lambda: aux.trava(ambiente) is None)
    aux.matar(base)


# --- prazo REAL da trava (60 s) ---------------------------------------------------------------------------

def test_prazo_real_de_60_s(servidores, ambiente):
    base, antes = com_operacional(servidores, ambiente)
    proximo = aux.enviar_pre_validado(base, ambiente, marca=2)
    a, upload_id, execucao_id = iniciar_ate_a_pausa(servidores, ambiente, "carga", nome="a", prazo_trava=None)
    inicio = time.monotonic()
    morto_no_ponto(ambiente, a, execucao_id, "carga")
    # a 1ª tentativa de outra execução, com a trava ainda viva, é recusada sem recuperar nada
    status, _, corpo = aux.executar(base, ambiente, proximo)
    assert status == 409 and corpo["detail"]["codigo"] == "operacao_em_andamento"
    assert aux.consultar(base, ambiente, execucao_id)["interrompida"] is False
    assert aux.esperar(lambda: expirou(ambiente), 90)
    decorrido = time.monotonic() - inicio
    assert 40 < decorrido < 90, decorrido                     # prazo padrão: 60 s desde a última renovação
    assert aux.consultar(base, ambiente, execucao_id)["interrompida"] is True
    status, _, nova = aux.executar(base, ambiente, proximo)
    assert status == 202, nova
    assert aux.execucao(ambiente, execucao_id)["estado"] == "falhou"
    assert aux.esperar_desfecho(base, ambiente, nova["id"])["estado"] == "concluida"
    assert aux.assinatura_operacional(ambiente)[1] != antes[1]
    aux.matar(base)


# --- C18 (P5.6): a limpeza remove as áreas reais deixadas pelas mortes ----------------------------------

def test_c18_post_seguinte_remove_as_areas_das_execucoes_mortas(servidores, ambiente):
    settings = ambiente["settings"]
    base, _ = com_operacional(servidores, ambiente)
    aux.matar(base)
    # morte antes da promoção (vira falhou na recuperação)
    a, upload_a, exec_a = iniciar_ate_a_pausa(servidores, ambiente, "carga", nome="a", marca=1)
    morto_no_ponto(ambiente, a, exec_a, "carga")
    r1 = nova_subida(servidores, ambiente, "r1")
    assert aux.execucao(ambiente, exec_a)["estado"] == "falhou"
    aux.matar(r1)
    # morte depois do commit (concluida, área pendente)
    b, upload_b, exec_b = iniciar_ate_a_pausa(servidores, ambiente, "apos_commit", nome="b", marca=2)
    aux.matar(b)
    assert aux.execucao(ambiente, exec_b)["estado"] == "concluida"

    areas = [area(ambiente, upload_a, exec_a), area(ambiente, upload_b, exec_b)]
    for pasta in areas:   # a forma REAL deixada pela execução é a permitida pela limpeza
        conteudo = {p.name for p in pasta.iterdir()}
        assert conteudo and conteudo <= CONTEUDO_EXECUCAO, conteudo
    marca_b = areas[1].with_name(areas[1].name + ".limpeza.json")   # histórico de remoção falha
    marca_b.write_text('{"execucao_id": "%s"}' % exec_b, encoding="utf-8")

    servidor = aux.subir(servidores, ambiente, "c18")                 # a subida NÃO limpa
    assert all(p.is_dir() for p in areas) and marca_b.is_file()
    proximo = aux.enviar_pre_validado(servidor, ambiente, marca=3)    # pré-validação antes de envelhecer
    for pasta in areas:
        envelhecer(pasta)
    runs = Path(settings.runs_dir)
    raws = {u: retrato(runs / u / "raw") for u in (upload_a, upload_b)}
    backups = retrato(settings.backups_dir)

    status, _, corpo = aux.executar(servidor, ambiente, proximo)
    assert status == 202, corpo
    assert aux.esperar_desfecho(servidor, ambiente, corpo["id"])["estado"] == "concluida"
    assert not any(p.exists() for p in areas) and not marca_b.exists()
    assert {u: retrato(runs / u / "raw") for u in (upload_a, upload_b)} == raws   # originais intactos
    depois = retrato(settings.backups_dir)
    assert {k: depois.get(k) for k in backups} == backups                         # backups intactos
    assert (aux.execucao(ambiente, exec_a)["estado"], aux.execucao(ambiente, exec_b)["estado"]) == (
        "falhou", "concluida")                                                    # o app_meta não muda
    assert aux.sobras_operacional(ambiente) == []
    assert aux.esperar(lambda: aux.trava(ambiente) is None)
    aux.matar(servidor)
