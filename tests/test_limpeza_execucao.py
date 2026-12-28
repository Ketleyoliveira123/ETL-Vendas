"""Limpeza das áreas `.exec-*` e dos marcadores da execução (P5.6, D7).

Tudo em `tmp_path`: app_meta, `runs/`, `backups/` e operacional. As execuções são REAIS
(`iniciar_execucao` + `falhar_sem_iniciar` dão `falhou`; o ETL real sobre CSVs sintéticos dá
`concluida`); a área deixada para trás é recriada com a forma que a execução deixa (`raw`,
`processed`, `staging.db`, `staging.db-journal`) e envelhecida com `os.utime` (nunca há
espera de 24 h). Cada teste compara o retrato completo de `runs/` (pastas, tamanhos, datas
e SHA-256) antes e depois: o que não devia sair continua byte a byte igual.

C1–C14: a função `limpar_areas_de_execucao`. C15–C17: onde ela roda (antes da conferência
de disco 1 na execução, na pré-validação, nunca na subida) e que a falha dela não muda o
desfecho. C18 (servidor real) está em test_uvicorn_execucao_morte.py.
"""
import _winapi
import os
import shutil
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import execucao as modulo
from api import limpeza
from api.banco_operacional import RestauradorOperacional
from api.execucao import falhar_sem_iniciar
from api.limpeza import IDADE_MINIMA_S, MAXIMO_POR_CHAMADA, ResultadoLimpeza, limpar_areas_de_execucao
from api.main import create_app
from api.meta.trava import TravaPerdida
from api.pre_validacao_upload import pre_validar_upload
from auxiliares_limpeza import envelhecer, retrato
from test_execucao_servico import (  # noqa: F401 — fixtures
    CONFIG,
    INSTANCIA,
    area_de,
    cru,
    diretorio_upload,
    enviar,
    executar,
    iniciar,
    linha_execucao,
    marcador_de,
    meta,
    pre_validado,
    remocao_rapida,
    travas,
    travas_no_banco,
)


# --- infraestrutura -----------------------------------------------------------------------------

NADA = ResultadoLimpeza()      # nada removido e nenhuma falha

class TravaFalsa:
    """Só o que a limpeza usa da trava: `verificar()`. Conta as chamadas, pode perder a posse
    na N-ésima e pode rodar um gancho antes (para mexer no disco entre conferir e remover)."""

    def __init__(self, perder_na=None, antes=None):
        self.chamadas = 0
        self.perder_na = perder_na
        self.antes = antes

    def verificar(self):
        self.chamadas += 1
        if self.antes is not None:
            self.antes(self.chamadas)
        if self.perder_na is not None and self.chamadas >= self.perder_na:
            raise TravaPerdida("posse perdida (simulada)")


def falhou(meta, travas):
    """Upload com execução `falhou` (real) e trava liberada. Devolve (upload_id, execucao_id)."""
    upload_id = pre_validado(meta)
    iniciada = iniciar(meta, travas, upload_id)
    falhar_sem_iniciar(iniciada, meta, RuntimeError("falha simulada"))
    return upload_id, iniciada.execucao_id


def concluida(meta, travas):
    upload_id = pre_validado(meta)
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert desfecho.estado == "concluida"
    return upload_id, iniciada.execucao_id


def area_exec(meta, upload_id, execucao_id, *, journal=False, velha=True):
    """A área como a execução a deixa ao morrer (forma conferida contra o C18 real)."""
    area = area_de(meta, upload_id, execucao_id)
    (area / "raw").mkdir(parents=True)
    for tipo in ("vendas", "clientes", "produtos"):
        (area / "raw" / f"{tipo}.csv").write_bytes(f"copia de {tipo}\n".encode())
    (area / "processed").mkdir()
    (area / "processed" / "vendas.csv").write_bytes(b"a,b\n1,2\n")
    with closing(sqlite3.connect(area / "staging.db")) as conn, conn:
        conn.execute("CREATE TABLE vendas (id INTEGER)")
    if journal:
        (area / "staging.db-journal").write_bytes(b"journal")
    if velha:
        envelhecer(area)
    return area


def marcador(meta, upload_id, execucao_id, *, velho=True):
    caminho = marcador_de(meta, upload_id, execucao_id)
    caminho.write_text('{"execucao_id": "%s"}' % execucao_id, encoding="utf-8")
    if velho:
        envelhecer(caminho)
    return caminho


def resto(meta, upload_id, execucao_id, *, velho=True):
    caminho = marcador_de(meta, upload_id, execucao_id).with_name(
        f".exec-{execucao_id}.limpeza.json.tmp-{uuid.uuid4()}")
    caminho.write_text("{", encoding="utf-8")
    if velho:
        envelhecer(caminho)
    return caminho


def runs(meta):
    return Path(meta.runs_dir)


def sem(itens, *caminhos, base):
    """O retrato sem as subárvores dos caminhos (o que deve sobrar depois de removê-los)."""
    prefixos = [str(Path(c).relative_to(base)) for c in caminhos]
    return {k: v for k, v in itens.items()
            if not any(k == p or k.startswith(p + os.sep) for p in prefixos)}


def junction(link, alvo):
    _winapi.CreateJunction(str(alvo), str(link))


def limpar(meta, trava=None):
    return limpar_areas_de_execucao(meta, trava or TravaFalsa())


# --- C1–C2: o que sai ---------------------------------------------------------------------------

def test_c1_area_de_execucao_falhou_antiga_sai_e_o_marcador_sai_depois(meta, cru, travas):
    upload_id, execucao_id = falhou(meta, travas)
    area = area_exec(meta, upload_id, execucao_id, journal=True)
    marca = marcador(meta, upload_id, execucao_id)
    antes = retrato(runs(meta))
    trava = TravaFalsa()

    resultado = limpar(meta, trava)

    assert resultado.removidas == (area, marca)          # a área ANTES do marcador
    assert resultado.falhas == ()
    assert trava.chamadas == 2                            # posse conferida antes de CADA remoção
    assert retrato(runs(meta)) == sem(antes, area, marca, base=runs(meta))
    assert linha_execucao(cru, execucao_id)["estado"] == "falhou"   # o app_meta não muda


def test_c2_area_de_execucao_concluida_antiga_sai(meta, cru, travas):
    upload_id, execucao_id = concluida(meta, travas)
    area = area_exec(meta, upload_id, execucao_id)
    antes = retrato(runs(meta))

    assert limpar(meta).removidas == (area,)
    assert retrato(runs(meta)) == sem(antes, area, base=runs(meta))
    assert Path(meta.banco_operacional).is_file()


def test_c2b_a_limpeza_com_a_trava_global_real(meta, cru, travas):
    """Mesmo caminho com a trava de verdade (adquirida pela pré-validação de outro upload)."""
    upload_id, execucao_id = falhou(meta, travas)
    area = area_exec(meta, upload_id, execucao_id)
    outro = enviar(meta)
    pre_validar_upload(meta, outro, instancia=INSTANCIA, config_trava=CONFIG)
    assert not area.exists()
    assert travas_no_banco(cru) == 0


# --- C3–C5: o app_meta decide (id, upload e estado juntos) ----------------------------------------

def test_c3_execucao_processando_nunca_sai(meta, cru, travas):
    upload_id = pre_validado(meta)
    iniciada = iniciar(meta, travas, upload_id)            # processando, trava segura
    area = area_exec(meta, upload_id, iniciada.execucao_id)
    marcador(meta, upload_id, iniciada.execucao_id)
    antes = retrato(runs(meta))

    resultado = limpar_areas_de_execucao(meta, iniciada.trava)

    assert resultado.removidas == ()
    assert retrato(runs(meta)) == antes
    shutil.rmtree(area)                                     # marcador órfão de processando também fica
    antes = retrato(runs(meta))
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(runs(meta)) == antes
    falhar_sem_iniciar(iniciada, meta, RuntimeError("fim do teste"))


def test_c4_id_desconhecido_fica(meta, travas):
    upload_id, _ = falhou(meta, travas)
    desconhecido = str(uuid.uuid4())
    area_exec(meta, upload_id, desconhecido)
    marcador(meta, upload_id, str(uuid.uuid4()))
    antes = retrato(runs(meta))
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(runs(meta)) == antes


def test_c5_execucao_de_outro_upload_fica(meta, travas):
    """O id existe e está finalizado, mas é de OUTRO upload: a consulta conjunta recusa."""
    dono, execucao_id = falhou(meta, travas)
    outro = pre_validado(meta)
    area_exec(meta, outro, execucao_id)
    marcador(meta, outro, execucao_id)
    estranho = runs(meta) / str(uuid.uuid4())               # pasta de upload não registrado
    estranho.mkdir()
    area_exec(meta, estranho.name, execucao_id)
    antes = retrato(runs(meta))
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(runs(meta)) == antes


def test_c5b_sem_app_meta_nada_sai_e_nenhum_banco_e_criado(meta, travas, tmp_path):
    upload_id, execucao_id = falhou(meta, travas)
    area_exec(meta, upload_id, execucao_id)
    guardado = tmp_path / "guardado.db"
    os.replace(meta.banco_meta, guardado)
    antes = retrato(runs(meta))
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(runs(meta)) == antes
    assert not Path(meta.banco_meta).exists()


# --- C6: idade ------------------------------------------------------------------------------------

@pytest.mark.parametrize("caso", ["nova", "arquivo_recente_no_fundo", "data_no_futuro", "quase_24h"])
def test_c6_area_recente_ou_com_data_no_futuro_fica(meta, travas, caso):
    upload_id, execucao_id = falhou(meta, travas)
    area = area_exec(meta, upload_id, execucao_id, velha=(caso != "nova"))
    agora = time.time()
    if caso == "arquivo_recente_no_fundo":       # um zumbi que voltou a escrever
        os.utime(area / "processed" / "vendas.csv", (agora, agora))
    elif caso == "data_no_futuro":
        futuro = agora + 2 * IDADE_MINIMA_S
        os.utime(area / "staging.db", (futuro, futuro))
    elif caso == "quase_24h":
        envelhecer(area, IDADE_MINIMA_S - 600)
    antes = retrato(runs(meta))
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(runs(meta)) == antes


# --- C7: forma ----------------------------------------------------------------------------------

@pytest.mark.parametrize("intruso", ["outro.txt", "trabalho", "staging.db-wal"])
def test_c7_conteudo_que_a_execucao_nao_cria_mantem_a_area(meta, travas, intruso):
    upload_id, execucao_id = falhou(meta, travas)
    area = area_exec(meta, upload_id, execucao_id, velha=False)
    if intruso == "trabalho":
        (area / intruso).mkdir()
    else:
        (area / intruso).write_bytes(b"x")
    envelhecer(area)
    antes = retrato(runs(meta))
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(runs(meta)) == antes


def test_c7b_o_conteudo_permitido_e_exatamente_o_que_a_execucao_cria():
    assert limpeza.CONTEUDO_EXECUCAO == {"raw", "processed", "staging.db", "staging.db-journal"}


# --- C8: links, junctions e pontos de reanálise -----------------------------------------------------

@pytest.fixture
def fora(tmp_path):
    """Pasta FORA de runs/ com a forma de uma área de execução: só a recusa do link a protege."""
    pasta = tmp_path / "fora"
    (pasta / "raw").mkdir(parents=True)
    (pasta / "raw" / "precioso.csv").write_bytes(b"nao pode sumir")
    (pasta / "processed").mkdir()
    envelhecer(pasta)
    return pasta


def test_c8_area_que_e_junction_fica_e_o_alvo_nao_e_tocado(meta, travas, fora):
    upload_id, execucao_id = falhou(meta, travas)
    link = area_de(meta, upload_id, execucao_id)
    junction(link, fora)
    envelhecer(link)
    antes, alvo = retrato(runs(meta)), retrato(fora)
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(runs(meta)) == antes and retrato(fora) == alvo
    assert link.is_junction()


def test_c8b_junction_dentro_da_area_mantem_a_area_inteira(meta, travas, fora):
    upload_id, execucao_id = falhou(meta, travas)
    area = area_exec(meta, upload_id, execucao_id, velha=False)
    junction(area / "processed" / "atalho", fora)
    envelhecer(area)
    antes, alvo = retrato(runs(meta)), retrato(fora)
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(runs(meta)) == antes and retrato(fora) == alvo


def test_c8c_pasta_de_upload_que_e_junction_nao_e_percorrida(meta, travas, tmp_path):
    upload_id, execucao_id = falhou(meta, travas)
    real = tmp_path / "upload-de-verdade"
    shutil.move(diretorio_upload(meta, upload_id), real)
    junction(diretorio_upload(meta, upload_id), real)
    area_exec(meta, upload_id, execucao_id)                 # criada através do link
    alvo = retrato(real)
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(real) == alvo


def test_c8d_marcador_que_nao_e_arquivo_comum_fica(meta, travas, fora):
    upload_a, id_a = falhou(meta, travas)
    junction(marcador_de(meta, upload_a, id_a), fora)       # nome de marcador, mas é junction
    upload_b, id_b = falhou(meta, travas)
    pasta = marcador_de(meta, upload_b, id_b)               # nome de marcador, mas é pasta
    pasta.mkdir()
    (pasta / "dentro.txt").write_bytes(b"x")
    envelhecer(pasta)
    antes, alvo = retrato(runs(meta)), retrato(fora)
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(runs(meta)) == antes and retrato(fora) == alvo


# --- C9: identidade reconferida antes de remover -----------------------------------------------------

def test_c9_diretorio_trocado_entre_conferir_e_remover_fica(meta, travas, tmp_path):
    upload_id, execucao_id = falhou(meta, travas)
    area = area_exec(meta, upload_id, execucao_id)
    original = tmp_path / "original"

    def trocar(chamada):
        if chamada == 1:                                    # depois da conferência, antes da remoção
            os.replace(area, original)
            area_exec(meta, upload_id, execucao_id)         # outro diretório, mesmo nome e forma

    antes_original = retrato(area)
    resultado = limpar(meta, TravaFalsa(antes=trocar))
    assert resultado.removidas == ()
    assert area.is_dir() and retrato(original) == antes_original


# --- C10: posse perdida interrompe na hora ---------------------------------------------------------

@pytest.mark.parametrize("perder_na", [1, 2, 3])
def test_c10_trava_perdida_interrompe_a_limpeza_na_hora(meta, travas, perder_na):
    execucoes = [falhou(meta, travas) for _ in range(2)]  # antes das áreas: a pré-validação limpa
    itens = []
    for upload_id, execucao_id in execucoes:
        itens += [area_exec(meta, upload_id, execucao_id), marcador(meta, upload_id, execucao_id)]
    itens.sort(key=lambda p: (str(p.parent), 0 if p.suffix != ".json" else 1))
    antes = retrato(runs(meta))
    trava = TravaFalsa(perder_na=perder_na)

    resultado = limpar(meta, trava)

    assert trava.chamadas == perder_na                      # parou na primeira recusa
    assert resultado.removidas == tuple(itens[:perder_na - 1])
    assert retrato(runs(meta)) == sem(antes, *itens[:perder_na - 1], base=runs(meta))


# --- C11: no máximo 20 remoções por chamada -------------------------------------------------------

def test_c11_limite_de_remocoes_por_chamada(meta, travas):
    upload_id, execucao_id = falhou(meta, travas)
    area = area_exec(meta, upload_id, execucao_id)
    marca = marcador(meta, upload_id, execucao_id)
    restos = [resto(meta, upload_id, execucao_id) for _ in range(25)]
    assert MAXIMO_POR_CHAMADA == 20

    primeira = limpar(meta)
    assert len(primeira.removidas) == 20
    assert primeira.removidas[:2] == (area, marca)          # áreas, depois marcadores, depois restos
    segunda = limpar(meta)
    assert len(segunda.removidas) == 7
    assert not any(p.exists() for p in [area, marca, *restos])


def test_c11b_falhas_contam_no_limite(meta, travas, monkeypatch):
    upload_id, execucao_id = falhou(meta, travas)
    for _ in range(25):
        resto(meta, upload_id, execucao_id)
    monkeypatch.setattr(limpeza.os, "unlink", lambda *_: (_ for _ in ()).throw(PermissionError("negado")))
    resultado = limpar(meta)
    assert (len(resultado.removidas), len(resultado.falhas)) == (0, 20)


# --- C12: nunca levanta ---------------------------------------------------------------------------

def test_c12_falha_ao_remover_uma_area_e_registrada_e_a_limpeza_segue(meta, travas, monkeypatch):
    a = falhou(meta, travas)
    b = falhou(meta, travas)
    area_a, area_b = area_exec(meta, *a), area_exec(meta, *b)
    marca_a = marcador(meta, *a)
    real = limpeza._remover

    def remover(area):
        if area == area_a:
            raise OSError("arquivo em uso (simulado)")
        real(area)

    monkeypatch.setattr(limpeza, "_remover", remover)
    resultado = limpar(meta)
    assert resultado.falhas == (area_a,)
    assert resultado.removidas == (area_b,)
    assert area_a.is_dir() and marca_a.is_file()            # a área ficou: o marcador também


@pytest.mark.parametrize("onde", ["_itens_de_execucao", "_execucao_finalizada", "_diretorio_real"])
def test_c12b_erro_inesperado_nunca_escapa(meta, travas, monkeypatch, onde):
    upload_id, execucao_id = falhou(meta, travas)
    area_exec(meta, upload_id, execucao_id)
    marcador(meta, upload_id, execucao_id)
    antes = retrato(runs(meta))

    def quebrar(*_, **__):
        raise RuntimeError("inesperado")

    monkeypatch.setattr(limpeza, onde, quebrar)
    resultado = limpar(meta)
    assert resultado.removidas == ()
    assert retrato(runs(meta)) == antes


def test_c12c_runs_ausente_ou_banco_ocupado_nao_levanta(meta, travas, monkeypatch):
    upload_id, execucao_id = falhou(meta, travas)
    area_exec(meta, upload_id, execucao_id)
    marcador(meta, upload_id, execucao_id)
    antes = retrato(runs(meta))

    def ocupado(*_, **__):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(limpeza, "conectar", ocupado)
    assert limpar(meta).removidas == ()  # vira falha: conta no limite
    assert retrato(runs(meta)) == antes
    monkeypatch.undo()
    vazio = meta.__class__.para_diretorio(Path(meta.banco_meta).parent / "sem-runs")
    assert limpar(vazio).removidas == ()


# --- C13: marcadores e restos ---------------------------------------------------------------------

def test_c13_marcador_com_a_area_presente_fica(meta, travas):
    upload_id, execucao_id = falhou(meta, travas)
    area_exec(meta, upload_id, execucao_id, velha=False)    # recente: a área fica
    marcador(meta, upload_id, execucao_id)
    antes = retrato(runs(meta))
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(runs(meta)) == antes


def test_c13b_marcador_orfao_de_execucao_finalizada_sai_mesmo_recente(meta, travas):
    upload_id, execucao_id = falhou(meta, travas)
    marca = marcador(meta, upload_id, execucao_id, velho=False)
    assert limpar(meta).removidas == (marca,)


def test_c13c_restos_de_marcador_saem_so_com_mais_de_24h(meta, travas):
    upload_id, execucao_id = falhou(meta, travas)
    velho = resto(meta, upload_id, execucao_id)
    novo = resto(meta, upload_id, execucao_id, velho=False)
    assert limpar(meta).removidas == (velho,)
    assert novo.is_file()


@pytest.mark.parametrize("nome", [".exec-nao-e-uuid", ".exec-{id}.limpeza.json.tmp-x", ".exec-{id}.outra",
                                  ".exec-{id}.limpeza.json.bak", ".exec-{ID}"])
def test_c13d_nomes_fora_do_padrao_ficam(meta, travas, nome):
    upload_id, execucao_id = falhou(meta, travas)
    caminho = diretorio_upload(meta, upload_id) / nome.format(id=execucao_id, ID=execucao_id.upper())
    if nome.endswith("{ID}"):
        area_exec(meta, upload_id, execucao_id)
        os.replace(area_de(meta, upload_id, execucao_id), caminho)
    else:
        caminho.write_bytes(b"x")
        envelhecer(caminho)
    antes = retrato(runs(meta))
    assert limpar(meta) == NADA                         # mantida como não elegível, nunca como falha
    assert retrato(runs(meta)) == antes


# --- C14: fora do alcance -------------------------------------------------------------------------

def test_c14_nada_fora_das_areas_de_execucao_e_tocado(meta, travas):
    upload_id, execucao_id = falhou(meta, travas)
    area = area_exec(meta, upload_id, execucao_id)
    pasta = diretorio_upload(meta, upload_id)
    pre = pasta / f".pre-{uuid.uuid4()}"
    (pre / "raw").mkdir(parents=True)
    parcial = runs(meta) / f".parcial-{uuid.uuid4()}"
    (parcial / "raw").mkdir(parents=True)
    operacional = Path(meta.banco_operacional)
    operacional.parent.mkdir(parents=True, exist_ok=True)
    operacional.write_bytes(b"operacional")
    reserva = Path(f"{operacional}.promocao-{execucao_id}")
    reserva.write_bytes(b"reserva")
    descarte = Path(f"{operacional}.descartado-{execucao_id}")
    descarte.write_bytes(b"descarte")
    backups = Path(meta.backups_dir)
    backups.mkdir(parents=True, exist_ok=True)
    (backups / f"{execucao_id}.db").write_bytes(b"backup")
    for caminho in (pre, parcial, operacional, reserva, descarte, backups, pasta / "raw"):
        envelhecer(caminho)
    base = Path(meta.banco_meta).parent
    antes = retrato(base)

    assert limpar(meta).removidas == (area,)
    depois = retrato(base)
    assert depois == sem(antes, area, base=base)


def test_c14b_nomes_iguais_aos_da_execucao():
    """Os nomes ficam duplicados (api.execucao importa api.limpeza): têm de ser iguais."""
    assert limpeza.PREFIXO_EXECUCAO == modulo.PREFIXO_AREA_EXECUCAO
    assert limpeza.SUFIXO_MARCADOR == modulo.SUFIXO_MARCADOR


# --- C15–C17: onde a limpeza roda ----------------------------------------------------------------

def test_c15_na_execucao_a_limpeza_roda_sob_a_trava_antes_da_conferencia_1(meta, cru, travas, monkeypatch):
    ordem = []
    real_limpeza, real_disco = modulo.limpar_areas_de_execucao, modulo._conferir_disco

    def espiar_limpeza(settings, trava):
        trava.verificar()                                   # a posse está em mãos
        assert cru.execute("SELECT count(*) FROM execucoes WHERE estado = 'processando'").fetchone()[0] == 0
        ordem.append("limpeza")
        return real_limpeza(settings, trava)

    def espiar_disco(*args):
        ordem.append("disco")
        return real_disco(*args)

    monkeypatch.setattr(modulo, "limpar_areas_de_execucao", espiar_limpeza)
    monkeypatch.setattr(modulo, "_conferir_disco", espiar_disco)
    iniciar(meta, travas, pre_validado(meta))
    assert ordem[:2] == ["limpeza", "disco"]


def test_c15b_iniciar_outra_execucao_remove_a_area_antiga(meta, cru, travas):
    upload_id, execucao_id = falhou(meta, travas)
    area = area_exec(meta, upload_id, execucao_id)
    marca = marcador(meta, upload_id, execucao_id)
    outro = pre_validado(meta)                              # a pré-validação também limpa...
    area_exec(meta, upload_id, execucao_id)                 # ...então a área volta antes de iniciar
    marcador(meta, upload_id, execucao_id)
    iniciada = iniciar(meta, travas, outro)
    assert not area.exists() and not marca.exists()
    assert linha_execucao(cru, iniciada.execucao_id)["estado"] == "processando"
    falhar_sem_iniciar(iniciada, meta, RuntimeError("fim do teste"))


def test_c16_falha_da_limpeza_nao_impede_a_execucao(meta, cru, travas, monkeypatch):
    def quebrar(*_):
        raise RuntimeError("limpeza quebrada")

    monkeypatch.setattr(modulo, "limpar_areas_de_execucao", quebrar)
    upload_id = pre_validado(meta)
    iniciada, desfecho = executar(meta, travas, upload_id)
    assert desfecho.estado == "concluida"
    assert linha_execucao(cru, iniciada.execucao_id)["estado"] == "concluida"


def test_c16b_falha_da_limpeza_mantem_o_202_pelo_http(meta, cru, monkeypatch):
    def quebrar(*_):
        raise RuntimeError("limpeza quebrada")

    monkeypatch.setattr(modulo, "limpar_areas_de_execucao", quebrar)
    upload_id = pre_validado(meta)
    app = create_app(meta, restaurador=RestauradorOperacional(meta), limite_encerramento_s=10)
    with TestClient(app) as cliente:
        resposta = cliente.post(f"/api/uploads/{upload_id}/execucao")
        assert resposta.status_code == 202, resposta.text
        execucao_id = resposta.json()["id"]
        fim = time.monotonic() + 60
        while time.monotonic() < fim and cliente.get(f"/api/execucoes/{execucao_id}").json()["estado"] == "processando":
            time.sleep(0.05)
        assert cliente.get(f"/api/execucoes/{execucao_id}").json()["estado"] == "concluida"


def test_c17_a_pre_validacao_tambem_limpa(meta, travas):
    upload_id, execucao_id = falhou(meta, travas)
    area = area_exec(meta, upload_id, execucao_id)
    resto_velho = resto(meta, upload_id, execucao_id)
    pre_validado(meta)
    assert not area.exists() and not resto_velho.exists()


def test_c17b_a_subida_nao_limpa(meta, travas, monkeypatch):
    upload_id, execucao_id = falhou(meta, travas)
    area_exec(meta, upload_id, execucao_id)
    marcador(meta, upload_id, execucao_id)
    antes = retrato(runs(meta))
    chamadas = []
    monkeypatch.setattr(limpeza, "limpar_areas_de_execucao", lambda *a: chamadas.append(a))
    monkeypatch.setattr(modulo, "limpar_areas_de_execucao", lambda *a: chamadas.append(a))
    monkeypatch.setattr(limpeza, "limpar_areas_abandonadas", lambda *a: chamadas.append(a))
    app = create_app(meta, restaurador=RestauradorOperacional(meta), limite_encerramento_s=10)
    with TestClient(app) as cliente:
        assert cliente.get(f"/api/uploads/{upload_id}/execucao").status_code == 200
    assert chamadas == []
    assert retrato(runs(meta)) == antes
