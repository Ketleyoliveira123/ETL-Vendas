"""Testes do serviço puro de pré-validação (P4.4.1): `api/pre_validacao.py`.

Tudo em `tmp_path`: as pastas de upload são simuladas (`<tmp>/runs/<uuid>/raw/`), sem
banco de metadados e sem trava. O ETL de src/ roda de verdade (ensaio completo), sempre
com caminhos temporários explícitos; quando um teste precisa de uma falha que os bytes
não produzem, substitui a função do módulo de src/ pelo monkeypatch (src/ não muda).
"""
import ast
import errno
import gc
import hashlib
import logging
import shutil
import sqlite3
import threading
import uuid
from pathlib import Path

import pandas as pd
import pytest

from api import pre_validacao as servico
from api.meta.repositorio import TIPOS_ARQUIVO, ArquivoUpload
from api.pre_validacao import (
    COLUNAS_ESPERADAS,
    LIMITE_MENSAGEM,
    PREFIXO_AREA,
    ArquivosAlterados,
    EspacoInsuficiente,
    FalhaInterna,
    FalhaNaPreValidacao,
    Ocorrencia,
    ResultadoPreValidacao,
    classificar_falha,
    inspecionar_estrutura,
    limitar_mensagem,
    pre_validar_arquivos,
)
from conftest import DATA_REAL
from src import clean_data, load_data, merge_data
from src.clean_data import limpar_dados

HV = "id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda\n"
HC = "id_cliente,nome,cidade,estado\n"
HP = "id_produto,nome_produto,categoria,preco_referencia\n"

# 4 vendas: 3 aprovadas (uma com quantidade por extenso) e 1 rejeitada (quantidade 0)
VENDAS = (HV + "1,10,100,2,5.50,2024-01-01\n2,11,101,três,3.00,2024-01-02\n"
          "3,10,101,0,3.00,2024-01-03\n4,11,100,1,2.50,2024-01-04\n")
CLIENTES = HC + "10,ana  silva,recife,pe\n11,BRUNO,são paulo, sp \n"
PRODUTOS = HP + "100,Caneta,Papelaria,2.0\n101,Caderno,Papelaria,15.0\n"
PADRAO = {"vendas": VENDAS, "clientes": CLIENTES, "produtos": PRODUTOS}


def _bytes(conteudo):
    return conteudo.encode("utf-8") if isinstance(conteudo, str) else conteudo


def montar(tmp_path, **conteudos):
    """Pasta de upload simulada + esperados (tamanho e SHA-256 do que foi gravado)."""
    diretorio = tmp_path / "runs" / str(uuid.uuid4())
    raw = diretorio / "raw"
    raw.mkdir(parents=True)
    esperados = {}
    for tipo in TIPOS_ARQUIVO:
        dados = _bytes(conteudos.get(tipo, PADRAO[tipo]))
        (raw / f"{tipo}.csv").write_bytes(dados)
        esperados[tipo] = ArquivoUpload(tipo, f"{tipo}.csv", len(dados),
                                        hashlib.sha256(dados).hexdigest())
    return diretorio, esperados


def retrato(diretorio):
    """Todos os arquivos sob `diretorio`: caminho relativo → (tamanho, mtime_ns, sha256)."""
    return {
        str(p.relative_to(diretorio)): (p.stat().st_size, p.stat().st_mtime_ns,
                                        hashlib.sha256(p.read_bytes()).hexdigest())
        for p in sorted(Path(diretorio).rglob("*")) if p.is_file()
    }


def areas(diretorio):
    return [p for p in Path(diretorio).iterdir() if p.name.startswith(PREFIXO_AREA)]


def validar(tmp_path, **conteudos):
    """Pré-valida e confere as garantias comuns: originais intactos e área removida."""
    diretorio, esperados = montar(tmp_path, **conteudos)
    antes = retrato(diretorio)
    resultado = pre_validar_arquivos(diretorio, esperados)
    assert retrato(diretorio) == antes
    assert areas(diretorio) == []
    return resultado


def codigos(ocorrencias):
    return [o.codigo for o in ocorrencias]


@pytest.fixture
def espiao(monkeypatch):
    """Registra as chamadas às três funções do ETL, sem mudar o comportamento delas."""
    chamadas = []

    def embrulhar(modulo, nome):
        original = getattr(modulo, nome)

        def espiado(*args, **kwargs):
            chamadas.append((nome, args, kwargs))
            return original(*args, **kwargs)

        monkeypatch.setattr(modulo, nome, espiado)

    embrulhar(clean_data, "limpar_dados")
    embrulhar(merge_data, "integrar_dados")
    embrulhar(load_data, "carregar_dados")
    return chamadas


@pytest.fixture
def sem_espera(monkeypatch):
    monkeypatch.setattr(servico, "ESPERA_REMOCAO", 0)


# --- 1. conjunto válido ------------------------------------------------------------------

def test_conjunto_valido_e_aprovado_com_as_contagens_do_etl(tmp_path):
    resultado = validar(tmp_path)

    assert resultado.aprovado and resultado.erros == () and resultado.avisos == ()
    assert (resultado.lidas, resultado.aprovadas, resultado.rejeitadas) == (4, 3, 1)
    assert resultado.rejeicoes_por_motivo == {"quantidade inválida": 1}
    assert resultado.mensagem is None


def test_contagens_sao_identicas_as_de_limpar_dados_rodado_a_parte(tmp_path):
    diretorio, esperados = montar(tmp_path / "a")
    referencia = limpar_dados(diretorio / "raw", tmp_path / "ref_processed")

    resultado = pre_validar_arquivos(diretorio, esperados)

    assert (resultado.lidas, resultado.aprovadas, resultado.rejeitadas) == (
        referencia["lidas"], referencia["aprovadas"], referencia["rejeitadas"])


@pytest.mark.parametrize("nome, conteudos", [
    ("bom_utf8", {"vendas": "\ufeff" + VENDAS, "clientes": "\ufeff" + CLIENTES}),
    ("crlf", {t: c.replace("\n", "\r\n") for t, c in PADRAO.items()}),
    ("cr_puro", {"produtos": PRODUTOS.replace("\n", "\r")}),
    ("linhas_em_branco_antes_do_cabecalho", {"clientes": "\n  \n\t\n" + CLIENTES}),
    ("linha_so_com_espacos_no_meio", {"vendas": VENDAS + "   \n"}),
    ("colunas_em_outra_ordem", {"clientes": "estado,cidade,nome,id_cliente\npe,recife,ana,10\nsp,natal,bia,11\n"}),
])
def test_variacoes_que_o_etl_aceita_continuam_aprovadas(tmp_path, nome, conteudos):
    resultado = validar(tmp_path, **conteudos)

    assert resultado.aprovado, resultado.erros
    assert resultado.aprovadas == 3


# --- 2. cópia verificada (D2) ------------------------------------------------------------

def test_hash_divergente_com_mesmo_tamanho_gera_arquivos_alterados(tmp_path, espiao):
    diretorio, esperados = montar(tmp_path)
    original = (diretorio / "raw" / "clientes.csv").read_bytes()
    (diretorio / "raw" / "clientes.csv").write_bytes(original.replace(b"ana", b"ANA"))

    with pytest.raises(ArquivosAlterados) as erro:
        pre_validar_arquivos(diretorio, esperados)

    assert erro.value.tipo == "clientes" and "SHA-256" in erro.value.motivo
    assert espiao == [] and areas(diretorio) == []


@pytest.mark.parametrize("mudanca, trecho", [
    (lambda dados: dados + b"5,10,100,1,1.0,2024-01-05\n", "maior"),
    (lambda dados: dados[:-10], "diferente"),
])
def test_tamanho_divergente_gera_arquivos_alterados(tmp_path, espiao, mudanca, trecho):
    diretorio, esperados = montar(tmp_path)
    caminho = diretorio / "raw" / "vendas.csv"
    caminho.write_bytes(mudanca(caminho.read_bytes()))

    with pytest.raises(ArquivosAlterados) as erro:
        pre_validar_arquivos(diretorio, esperados)

    assert erro.value.tipo == "vendas" and trecho in erro.value.motivo
    assert espiao == [] and areas(diretorio) == []


def test_arquivo_ausente_gera_arquivos_alterados(tmp_path, espiao):
    diretorio, esperados = montar(tmp_path)
    (diretorio / "raw" / "produtos.csv").unlink()

    with pytest.raises(ArquivosAlterados) as erro:
        pre_validar_arquivos(diretorio, esperados)

    assert erro.value.tipo == "produtos" and erro.value.motivo == "arquivo ausente"
    assert espiao == [] and areas(diretorio) == []


def test_pasta_raw_ausente_gera_arquivos_alterados_sem_criar_area(tmp_path):
    diretorio, esperados = montar(tmp_path)
    shutil.rmtree(diretorio / "raw")

    with pytest.raises(ArquivosAlterados):
        pre_validar_arquivos(diretorio, esperados)

    assert list(diretorio.iterdir()) == []


def test_esperados_incompletos_sao_erro_de_programacao(tmp_path):
    diretorio, esperados = montar(tmp_path)
    del esperados["clientes"]

    with pytest.raises(ValueError):
        pre_validar_arquivos(diretorio, esperados)


def test_falhas_de_armazenamento_nunca_sao_resultado_de_conteudo():
    for classe in (ArquivosAlterados, EspacoInsuficiente, FalhaInterna):
        assert issubclass(classe, FalhaNaPreValidacao)


# --- 3. disco ----------------------------------------------------------------------------

def _fixar_espaco_livre(monkeypatch, tmp_path, livre):
    uso = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(servico.shutil, "disk_usage", lambda _: uso._replace(free=livre))


def test_espaco_livre_insuficiente_e_recusado_antes_da_copia(tmp_path, monkeypatch, espiao):
    diretorio, esperados = montar(tmp_path)
    total = sum(e.tamanho_bytes for e in esperados.values())
    # decisão da P4.4.3: 10× o total dos três arquivos + 100 MiB
    _fixar_espaco_livre(monkeypatch, tmp_path, 10 * total + 100 * 1024 * 1024 - 1)

    with pytest.raises(EspacoInsuficiente):
        pre_validar_arquivos(diretorio, esperados)

    assert espiao == [] and list(diretorio.iterdir()) == [diretorio / "raw"]


def test_espaco_livre_exatamente_suficiente_segue_para_a_pre_validacao(tmp_path, monkeypatch):
    diretorio, esperados = montar(tmp_path)
    total = sum(e.tamanho_bytes for e in esperados.values())
    _fixar_espaco_livre(monkeypatch, tmp_path, 10 * total + 100 * 1024 * 1024)

    assert pre_validar_arquivos(diretorio, esperados).aprovado


def test_constantes_de_disco_seguem_a_decisao_aprovada():
    assert servico.FATOR_DISCO == 10 and servico.MARGEM_DISCO == 100 * 1024 * 1024


def test_disco_cheio_durante_a_copia_gera_espaco_insuficiente(tmp_path, monkeypatch):
    diretorio, esperados = montar(tmp_path)
    abrir = open

    class EscritaSemEspaco:
        def __init__(self, arquivo):
            self._arquivo = arquivo

        def write(self, _):
            raise OSError(errno.ENOSPC, "No space left on device")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._arquivo.close()

    def abrir_falso(caminho, modo="r", *args, **kwargs):
        arquivo = abrir(caminho, modo, *args, **kwargs)
        return EscritaSemEspaco(arquivo) if modo == "xb" else arquivo

    monkeypatch.setattr(servico, "open", abrir_falso, raising=False)

    with pytest.raises(EspacoInsuficiente):
        pre_validar_arquivos(diretorio, esperados)
    assert areas(diretorio) == []


@pytest.mark.parametrize("modulo, nome, erro", [
    (clean_data, "limpar_dados", OSError(errno.ENOSPC, "No space left on device")),
    (load_data, "carregar_dados", sqlite3.OperationalError("database or disk is full")),
])
def test_disco_cheio_durante_o_ensaio_gera_espaco_insuficiente(tmp_path, monkeypatch, modulo, nome, erro):
    diretorio, esperados = montar(tmp_path)

    def falhar(*_, **__):
        raise erro

    monkeypatch.setattr(modulo, nome, falhar)

    with pytest.raises(EspacoInsuficiente):
        pre_validar_arquivos(diretorio, esperados)
    assert areas(diretorio) == []


# --- 4. checagem estrutural (N1–N6), em cada um dos três arquivos ------------------------

def _corpo(tipo):
    return PADRAO[tipo].split("\n", 1)[1]


def _cabecalho(tipo):
    return PADRAO[tipo].split("\n", 1)[0]


CASOS_ESTRUTURA = {
    "zero_bytes": (lambda t: b"", "arquivo_vazio"),
    "so_espacos_e_linhas_em_branco": (lambda t: b"\n  \n\t\n", "arquivo_vazio"),
    "utf16": (lambda t: PADRAO[t].encode("utf-16"), "encoding_invalido"),
    "latin1": (lambda t: (PADRAO[t] + "não\n").encode("latin-1"), "encoding_invalido"),
    "binario": (lambda t: bytes(range(256)) * 4, "encoding_invalido"),
    "multibyte_truncado_no_fim": (lambda t: PADRAO[t].encode() + b"\xe2\x82", "encoding_invalido"),
    "ponto_e_virgula": (lambda t: PADRAO[t].replace(",", ";"), "separador_invalido"),
    "cabecalho_duplicado": (lambda t: f"{_cabecalho(t)},{COLUNAS_ESPERADAS[t][1]}\n", "cabecalho_duplicado"),
    "coluna_ausente": (lambda t: ",".join(COLUNAS_ESPERADAS[t][:-1]) + "\n", "coluna_ausente"),
    "coluna_extra": (lambda t: _cabecalho(t) + ",obs\n", "coluna_extra"),
    "coluna_sem_nome": (lambda t: _cabecalho(t) + ",\n", "coluna_sem_nome"),
    "aspas_sem_fechar_no_cabecalho": (lambda t: '"' + PADRAO[t], "csv_malformado"),
}


@pytest.mark.parametrize("tipo", TIPOS_ARQUIVO)
@pytest.mark.parametrize("caso", sorted(CASOS_ESTRUTURA))
def test_erro_estrutural_reprova_sem_rodar_o_etl(tmp_path, espiao, tipo, caso):
    gerar, codigo = CASOS_ESTRUTURA[caso]

    resultado = validar(tmp_path, **{tipo: gerar(tipo)})

    assert not resultado.aprovado
    assert codigo in codigos(resultado.erros)
    assert all(e.arquivo == tipo for e in resultado.erros)
    assert resultado.lidas is None and espiao == []
    assert resultado.mensagem and len(resultado.mensagem) <= LIMITE_MENSAGEM


def test_encoding_invalido_informa_posicao_e_linha(tmp_path):
    clientes = (HC + "10,ana,recife,pe\n11,joão,natal,rn\n").encode("latin-1")

    resultado = validar(tmp_path, clientes=clientes)

    [erro] = resultado.erros
    assert erro.codigo == "encoding_invalido" and erro.linha == 3
    assert f"posição {clientes.index(b'\xe3')}" in erro.mensagem


def test_encoding_invalido_alem_do_primeiro_bloco_e_localizado(tmp_path, monkeypatch):
    monkeypatch.setattr(servico, "TAMANHO_BLOCO", 16)
    vendas = (VENDAS + "5,10,100,1,1.0,2024-01-05ã\n").encode("utf-8")
    vendas = vendas[:-3] + b"\xff\n"  # troca o "ã" por um byte inválido

    resultado = validar(tmp_path, vendas=vendas)

    [erro] = resultado.erros
    assert erro.linha == 6 and f"posição {vendas.index(b'\xff')}" in erro.mensagem


def test_utf16_recebe_dica(tmp_path):
    resultado = validar(tmp_path, produtos=PRODUTOS.encode("utf-16"))

    assert "UTF-16" in resultado.erros[0].mensagem


def test_cabecalho_com_espaco_ou_maiuscula_aponta_a_coluna_parecida(tmp_path):
    resultado = validar(tmp_path, vendas=VENDAS.replace("quantidade", " Quantidade", 1))

    assert codigos(resultado.erros) == ["coluna_ausente", "coluna_extra"]
    assert "' Quantidade'" in resultado.erros[0].mensagem


def test_erros_de_varios_arquivos_sao_todos_relatados(tmp_path):
    resultado = validar(tmp_path, vendas=b"", clientes=CLIENTES.replace(",", ";"))

    assert [(e.arquivo, e.codigo) for e in resultado.erros] == [
        ("vendas", "arquivo_vazio"), ("clientes", "separador_invalido")]


# --- 5. avisos (N3, N7 e primeira coluna descartada) --------------------------------------

def test_byte_nulo_e_aviso_e_nao_reprova(tmp_path):
    resultado = validar(tmp_path, clientes=CLIENTES.replace("BRUNO", "BRU\x00NO"))

    assert resultado.aprovado
    [aviso] = resultado.avisos
    assert aviso.codigo == "byte_nulo" and aviso.arquivo == "clientes" and aviso.linha == 3


def test_linha_com_campos_a_menos_e_aviso_e_segue_o_comportamento_do_etl(tmp_path):
    resultado = validar(tmp_path, vendas=VENDAS + "5,10,100\n")

    assert resultado.aprovado
    assert (resultado.lidas, resultado.aprovadas, resultado.rejeitadas) == (5, 3, 2)
    [aviso] = resultado.avisos
    assert aviso.codigo == "campos_ausentes" and aviso.linha == 6


def test_primeiro_campo_a_mais_em_todas_as_linhas_e_aviso(tmp_path):
    vendas = HV + "".join(f"9,{linha}\n" for linha in _corpo("vendas").splitlines())

    resultado = validar(tmp_path, vendas=vendas)

    assert resultado.aprovado
    assert codigos(resultado.avisos) == ["primeira_coluna_descartada"]


# --- 6. erros de conteúdo do ensaio: cada causa conhecida reproduzida com bytes reais ----

def _vendas(*linhas):
    return HV + "".join(linha + "\n" for linha in linhas)


CASOS_CONTEUDO = {
    "id_venda_conflitante": ({"vendas": VENDAS + "1,11,101,9,9.0,2024-02-01\n"}, "vendas"),
    "id_cliente_texto": ({"vendas": _vendas("1,abc,100,2,5.5,2024-01-01")}, "vendas"),
    "id_cliente_inf": ({"vendas": _vendas("1,inf,100,2,5.5,2024-01-01")}, "vendas"),
    "id_cliente_gigante": ({"vendas": _vendas("1,-99999999999999999999999,100,2,5.5,2024-01-01")}, "vendas"),
    "estado_vazio": ({"clientes": HC + "10,ana,recife,\n11,bia,natal,\n"}, "clientes"),
    "estado_numerico": ({"clientes": HC + "10,ana,recife,35\n11,bia,natal,24\n"}, "clientes"),
    # "1" e "01" só viram o mesmo id depois que a linha "abc" é rejeitada na limpeza
    "id_venda_duplicado": ({"vendas": _vendas("1,10,100,2,5.5,2024-01-01", "01,11,101,3,4.0,2024-01-02",
                                               "abc,10,100,0,1.0,2024-01-03")}, "vendas"),
    "id_cliente_duplicado": ({"clientes": CLIENTES + "10,outra,natal,rn\n"}, "clientes"),
    "id_produto_duplicado": ({"produtos": PRODUTOS + "100,Lapis,Papelaria,1.0\n"}, "produtos"),
    "cliente_inexistente": ({"vendas": VENDAS + "5,99,100,1,1.0,2024-01-05\n"}, "vendas"),
    "clientes_so_cabecalho": ({"clientes": HC}, "vendas"),
    "produto_inexistente": ({"vendas": VENDAS + "5,10,999,1,1.0,2024-01-05\n"}, "vendas"),
    "nome_vazio": ({"clientes": HC + "10,,recife,pe\n11,bia,natal,rn\n"}, "clientes"),
    "cidade_vazia": ({"clientes": HC + "10,ana,,pe\n11,bia,natal,rn\n"}, "clientes"),
    "estado_vazio_em_cliente_usado": ({"clientes": HC + "10,ana,recife,pe\n11,bia,natal,\n"}, "clientes"),
    "nome_produto_vazio": ({"produtos": HP + "100,,Papelaria,2.0\n101,Caderno,Papelaria,15.0\n"}, "produtos"),
    "categoria_vazia": ({"produtos": HP + "100,Caneta,,2.0\n101,Caderno,Papelaria,15.0\n"}, "produtos"),
    "preco_referencia_vazio": ({"produtos": HP + "100,Caneta,Papelaria,\n101,Caderno,Papelaria,15.0\n"}, "produtos"),
    "id_venda_texto": ({"vendas": VENDAS + "abc,10,100,1,1.0,2024-01-05\n"}, "vendas"),
    "id_venda_decimal": ({"vendas": VENDAS + "5.5,10,100,1,1.0,2024-01-05\n"}, "vendas"),
    "quantidade_acima_do_int64": ({"vendas": VENDAS + "5,10,100,1e30,1.0,2024-01-05\n"}, "vendas"),
    "campo_a_mais_em_vendas": ({"vendas": VENDAS + "5,10,100,1,1.0,2024-01-05,X\n"}, "vendas"),
    "campo_a_mais_em_clientes": ({"clientes": CLIENTES + "12,c,d,e,X\n"}, "clientes"),
    "campo_a_mais_em_produtos": ({"produtos": PRODUTOS + "102,a,b,1.0,X\n"}, "produtos"),
    "aspas_sem_fechar_nos_dados": ({"vendas": VENDAS + '5,10,100,1,"1.0,2024-01-05\n'}, "vendas"),
    "vendas_so_cabecalho": ({"vendas": HV}, "vendas"),
    "todas_as_vendas_rejeitadas": ({"vendas": _vendas("1,10,100,0,5.5,2024-01-01",
                                                       "2,,100,1,5.5,2024-01-01")}, "vendas"),
}

CODIGO_ESPERADO = {
    "id_cliente_texto": "id_cliente_invalido", "id_cliente_inf": "id_cliente_invalido",
    "id_cliente_gigante": "id_cliente_invalido", "estado_vazio": "estado_invalido",
    "estado_numerico": "estado_invalido", "clientes_so_cabecalho": "cliente_inexistente",
    "nome_vazio": "campo_obrigatorio_vazio", "cidade_vazia": "campo_obrigatorio_vazio",
    "estado_vazio_em_cliente_usado": "campo_obrigatorio_vazio",
    "nome_produto_vazio": "campo_obrigatorio_vazio", "categoria_vazia": "campo_obrigatorio_vazio",
    "preco_referencia_vazio": "campo_obrigatorio_vazio", "id_venda_texto": "id_venda_invalido",
    "id_venda_decimal": "id_venda_invalido", "quantidade_acima_do_int64": "quantidade_fora_do_intervalo",
    "campo_a_mais_em_vendas": "csv_malformado", "campo_a_mais_em_clientes": "csv_malformado",
    "campo_a_mais_em_produtos": "csv_malformado", "aspas_sem_fechar_nos_dados": "csv_malformado",
    "vendas_so_cabecalho": "sem_vendas_aprovadas", "todas_as_vendas_rejeitadas": "sem_vendas_aprovadas",
}


@pytest.mark.parametrize("caso", sorted(CASOS_CONTEUDO))
def test_erro_de_conteudo_comprovado_reprova(tmp_path, caso):
    conteudos, arquivo = CASOS_CONTEUDO[caso]

    resultado = validar(tmp_path, **conteudos)

    assert not resultado.aprovado
    [erro] = resultado.erros
    assert erro.codigo == CODIGO_ESPERADO.get(caso, caso)
    assert erro.arquivo == arquivo
    assert 0 < len(erro.mensagem) <= LIMITE_MENSAGEM
    assert resultado.mensagem == erro.mensagem


def test_toda_causa_conhecida_tem_caso_reproduzido_com_bytes_reais():
    reproduzidos = {CODIGO_ESPERADO.get(c, c) for c in CASOS_CONTEUDO}
    declarados = {causa[3] for causa in servico._CAUSAS_CONHECIDAS} | {"csv_malformado"}

    assert declarados <= reproduzidos


def test_campo_obrigatorio_vazio_cita_a_coluna(tmp_path):
    resultado = validar(tmp_path, **CASOS_CONTEUDO["categoria_vazia"][0])

    assert "coluna categoria" in resultado.erros[0].mensagem


def test_sem_vendas_aprovadas_guarda_contagens_e_motivos(tmp_path):
    resultado = validar(tmp_path, **CASOS_CONTEUDO["todas_as_vendas_rejeitadas"][0])

    assert (resultado.lidas, resultado.aprovadas, resultado.rejeitadas) == (2, 0, 2)
    assert resultado.rejeicoes_por_motivo == {"cliente não identificado": 1, "quantidade inválida": 1}
    assert "nenhuma das 2" in resultado.mensagem


def test_falha_na_carga_nao_deixa_a_area_presa_no_windows(tmp_path):
    # a falha acontece dentro da conexão do load_data (o traceback segura os frames da carga)
    diretorio, esperados = montar(tmp_path, **CASOS_CONTEUDO["nome_vazio"][0])

    resultado = pre_validar_arquivos(diretorio, esperados)

    assert resultado.erros[0].codigo == "campo_obrigatorio_vazio"
    assert areas(diretorio) == []


class _GcEspiao:
    """Substitui o `gc` do serviço: registra se a remoção precisou do coletor."""

    def __init__(self):
        self.chamadas = 0

    def collect(self, *args):
        self.chamadas += 1
        return 0


@pytest.mark.parametrize("conteudos, aprovado", [
    ({}, True),
    (CASOS_CONTEUDO["nome_vazio"][0], False),
], ids=["carga_bem_sucedida", "falha_na_carga"])
def test_area_removida_na_primeira_tentativa_sem_coletor(tmp_path, monkeypatch, conteudos, aprovado):
    # P4.5.2: o load_data fecha a conexão; a remoção não depende mais do gc.collect()
    espiao = _GcEspiao()
    monkeypatch.setattr(servico, "gc", espiao)
    diretorio, esperados = montar(tmp_path, **conteudos)
    gc.collect()
    estava_ligado = gc.isenabled()
    gc.disable()
    try:
        resultado = pre_validar_arquivos(diretorio, esperados)
    finally:
        if estava_ligado:
            gc.enable()

    assert resultado.aprovado is aprovado
    assert areas(diretorio) == []
    assert espiao.chamadas == 0


def test_mensagem_longa_do_etl_e_limitada(tmp_path):
    # conteúdo diferente em cada linha: senão a limpeza as descarta como "venda duplicada" (E4)
    linhas = [f"{i},10,100,{i},1.0,2024-01-01\n{i},11,101,{i},2.0,2024-01-02" for i in range(1, 400)]

    resultado = validar(tmp_path, vendas=_vendas(*linhas))

    [erro] = resultado.erros
    assert erro.codigo == "id_venda_conflitante"
    assert len(erro.mensagem) == LIMITE_MENSAGEM and erro.mensagem.endswith("…")
    assert "np.int64" not in erro.mensagem


# --- 7. ressalva do D6: só causa comprovada descarta -------------------------------------

@pytest.mark.parametrize("etapa, erro", [
    ("limpeza", KeyError("quantidade")),
    ("integracao", KeyError("id_cliente")),
    ("carga", KeyError("x")),
    ("limpeza", ValueError("qualquer outra coisa")),
    ("limpeza", MemoryError()),
    ("limpeza", pd.errors.ParserError("Error tokenizing data. C error: out of memory")),
    ("limpeza", UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")),
    ("limpeza", pd.errors.EmptyDataError("No columns to parse from file")),
    ("integracao", pd.errors.MergeError("Merge keys are not unique in right dataset")),
    ("carga", sqlite3.IntegrityError("UNIQUE constraint failed: vendas.id_venda")),
    ("carga", sqlite3.IntegrityError("CHECK constraint failed: preco_unitario > 0")),
    ("carga", sqlite3.IntegrityError("NOT NULL constraint failed: vendas.id_cliente")),
    ("carga", sqlite3.OperationalError("table vendas has no column named obs")),
    ("carga", sqlite3.OperationalError("database is locked")),
    ("carga", OSError(errno.EACCES, "Permission denied")),
    # mensagem conhecida, mas na etapa errada
    ("carga", ValueError("Existem IDs de clientes duplicados.")),
    ("integracao", AttributeError("Can only use .str accessor with string values!")),
    ("limpeza", sqlite3.IntegrityError("datatype mismatch")),
    # tipo errado com mensagem conhecida
    ("integracao", RuntimeError("Existem vendas com clientes inexistentes.")),
    ("resumo", ValueError("id_venda repetido com valores conflitantes: [1]")),
])
def test_falha_sem_causa_comprovada_nao_e_classificada_como_conteudo(tmp_path, etapa, erro):
    assert classificar_falha(etapa, erro, tmp_path) is None


def test_parser_error_que_nao_se_reproduz_nos_arquivos_nao_e_conteudo(tmp_path):
    diretorio, _ = montar(tmp_path)
    erro = pd.errors.ParserError("Error tokenizing data. C error: Expected 6 fields in line 3, saw 7")

    assert classificar_falha("limpeza", erro, diretorio / "raw") is None
    assert classificar_falha("limpeza", erro, None) is None


def test_parser_error_de_falta_de_memoria_nunca_e_conteudo_mesmo_se_reproduzido(tmp_path, monkeypatch):
    mensagem = "Error tokenizing data. C error: out of memory"
    monkeypatch.setattr(servico, "_localizar_csv_malformado", lambda _: ("vendas", mensagem))

    assert classificar_falha("limpeza", pd.errors.ParserError(mensagem), tmp_path) is None


@pytest.mark.parametrize("modulo, nome, erro, etapa", [
    (clean_data, "limpar_dados", KeyError("quantidade"), "limpeza"),
    (clean_data, "limpar_dados", ValueError("algo inesperado"), "limpeza"),
    (clean_data, "limpar_dados", MemoryError(), "limpeza"),
    (clean_data, "limpar_dados", pd.errors.ParserError("Error tokenizing data. C error: out of memory"), "limpeza"),
    (clean_data, "limpar_dados",
     pd.errors.ParserError("Error tokenizing data. C error: Expected 6 fields in line 3, saw 7"), "limpeza"),
    (merge_data, "integrar_dados", KeyError("id_produto"), "integracao"),
    (merge_data, "integrar_dados", AttributeError("Can only use .str accessor with string values!"), "integracao"),
    (load_data, "carregar_dados", ValueError("Existem IDs de clientes duplicados."), "carga"),
    (load_data, "carregar_dados", sqlite3.IntegrityError("UNIQUE constraint failed: vendas.id_venda"), "carga"),
    (load_data, "carregar_dados", sqlite3.OperationalError("database is locked"), "carga"),
    (load_data, "carregar_dados", sqlite3.OperationalError("table vendas has no column named obs"), "carga"),
])
def test_falha_inesperada_no_etl_vira_falha_interna_e_nao_reprova(tmp_path, monkeypatch, modulo, nome, erro, etapa):
    diretorio, esperados = montar(tmp_path)
    antes = retrato(diretorio)

    def falhar(*_, **__):
        raise erro

    monkeypatch.setattr(modulo, nome, falhar)

    with pytest.raises(FalhaInterna) as falha:
        pre_validar_arquivos(diretorio, esperados)

    assert falha.value.etapa == etapa
    assert falha.value.tipo_causa == type(erro).__name__
    assert type(erro).__name__ in falha.value.detalhe
    assert falha.value.__cause__ is None and falha.value.__context__ is None
    assert retrato(diretorio) == antes and areas(diretorio) == []


def test_contagens_incoerentes_da_limpeza_viram_falha_interna(tmp_path, monkeypatch):
    diretorio, esperados = montar(tmp_path)
    original = clean_data.limpar_dados

    def incoerente(raw, processed):
        contagens = original(raw, processed)
        return {**contagens, "aprovadas": contagens["aprovadas"] + 1}

    monkeypatch.setattr(clean_data, "limpar_dados", incoerente)

    with pytest.raises(FalhaInterna) as falha:
        pre_validar_arquivos(diretorio, esperados)
    assert falha.value.etapa == "conferencia"


def test_carga_com_contagem_diferente_vira_falha_interna(tmp_path, monkeypatch):
    diretorio, esperados = montar(tmp_path)
    original = load_data.carregar_dados
    monkeypatch.setattr(load_data, "carregar_dados", lambda p, b: original(p, b) - 1)

    with pytest.raises(FalhaInterna) as falha:
        pre_validar_arquivos(diretorio, esperados)
    assert falha.value.etapa == "conferencia" and areas(diretorio) == []


def test_falha_inesperada_ao_ler_o_cabecalho_vira_falha_interna(tmp_path, monkeypatch):
    diretorio, esperados = montar(tmp_path)
    ler = pd.read_csv

    def ler_falhando(caminho, *args, **kwargs):
        if kwargs.get("nrows") == 1:
            raise MemoryError()
        return ler(caminho, *args, **kwargs)

    monkeypatch.setattr(servico.pd, "read_csv", ler_falhando)

    with pytest.raises(FalhaInterna) as falha:
        pre_validar_arquivos(diretorio, esperados)
    assert falha.value.etapa == "estrutura"


def test_interrupcao_propaga_e_remove_a_area(tmp_path, monkeypatch):
    diretorio, esperados = montar(tmp_path)

    def interromper(*_, **__):
        raise KeyboardInterrupt

    monkeypatch.setattr(merge_data, "integrar_dados", interromper)

    with pytest.raises(KeyboardInterrupt):
        pre_validar_arquivos(diretorio, esperados)
    assert areas(diretorio) == []


# --- 8. caminhos explícitos e temporários ------------------------------------------------

def test_etl_recebe_somente_caminhos_explicitos_da_area_temporaria(tmp_path, espiao):
    diretorio, esperados = montar(tmp_path)

    assert pre_validar_arquivos(diretorio, esperados).aprovado

    assert [nome for nome, _, _ in espiao] == ["limpar_dados", "integrar_dados", "carregar_dados"]
    for nome, args, kwargs in espiao:
        assert kwargs == {}
        assert len(args) == (1 if nome == "integrar_dados" else 2), nome
        for caminho in map(Path, args):
            assert caminho.parent.parent.name.startswith(PREFIXO_AREA) or \
                caminho.parent.name.startswith(PREFIXO_AREA), caminho
            assert caminho.parents[1] == diretorio or caminho.parents[2] == diretorio
            assert DATA_REAL not in caminho.parents and caminho != DATA_REAL
            assert caminho != diretorio / "raw"


def test_servico_nao_importa_o_run_etl_nem_usa_os_caminhos_padrao():
    arvore = ast.parse(Path(servico.__file__).read_text(encoding="utf-8"))
    importados = set()
    for no in ast.walk(arvore):
        if isinstance(no, ast.ImportFrom) and no.module == "src":
            importados |= {alias.name for alias in no.names}
        elif isinstance(no, ast.ImportFrom) and (no.module or "").startswith("src."):
            importados.add(no.module)
        elif isinstance(no, ast.Import):
            importados |= {a.name for a in no.names if a.name.startswith("src")}
    assert importados == {"clean_data", "merge_data", "load_data"}

    nomes = {no.attr for no in ast.walk(arvore) if isinstance(no, ast.Attribute)}
    assert not nomes & {"RAW_DIR", "PROCESSED_DIR", "DB_PATH", "executar_etl"}


# --- 9. área temporária ------------------------------------------------------------------

def test_area_e_criada_dentro_da_pasta_do_upload_com_nome_exclusivo(tmp_path, espiao):
    diretorio, esperados = montar(tmp_path)

    pre_validar_arquivos(diretorio, esperados)
    pre_validar_arquivos(diretorio, esperados)

    areas_usadas = {Path(args[0]).parent for nome, args, _ in espiao if nome == "limpar_dados"}
    assert len(areas_usadas) == 2
    assert all(a.parent == diretorio and a.name.startswith(PREFIXO_AREA) for a in areas_usadas)


def test_falha_ao_remover_a_area_nao_mascara_o_resultado(tmp_path, monkeypatch, caplog, sem_espera):
    diretorio, esperados = montar(tmp_path)
    remover = shutil.rmtree

    def nunca_remove(caminho, *args, **kwargs):
        raise PermissionError(13, "arquivo em uso", str(caminho))

    monkeypatch.setattr(servico.shutil, "rmtree", nunca_remove)

    with caplog.at_level(logging.WARNING, logger="api.pre_validacao"):
        resultado = pre_validar_arquivos(diretorio, esperados)

    assert resultado.aprovado
    assert "não foi possível remover a área temporária" in caplog.text
    [sobra] = areas(diretorio)
    monkeypatch.undo()
    remover(sobra)


def test_pre_validacoes_simultaneas_do_mesmo_upload_nao_interferem(tmp_path):
    diretorio, esperados = montar(tmp_path)
    resultados, erros = [], []

    def rodar():
        try:
            resultados.append(pre_validar_arquivos(diretorio, esperados))
        except BaseException as erro:  # pragma: no cover - aparece na asserção
            erros.append(erro)

    threads = [threading.Thread(target=rodar) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert erros == [] and len(resultados) == 3
    assert all(r.aprovado and r.aprovadas == 3 for r in resultados)
    assert areas(diretorio) == []


# --- 10. mensagens e invariantes do resultado --------------------------------------------

def test_limitar_mensagem():
    assert limitar_mensagem("  a \n b  ") == "a b"
    assert limitar_mensagem("x" * LIMITE_MENSAGEM) == "x" * LIMITE_MENSAGEM
    cortada = limitar_mensagem("x" * (LIMITE_MENSAGEM + 1))
    assert len(cortada) == LIMITE_MENSAGEM and cortada.endswith("…")


def test_ocorrencia_limita_a_mensagem():
    assert len(Ocorrencia("c", "y" * 2000).mensagem) == LIMITE_MENSAGEM


def test_mensagem_do_resultado_com_muitos_erros_e_limitada():
    erros = tuple(Ocorrencia("c", "erro " * 50) for _ in range(10))

    assert len(ResultadoPreValidacao(aprovado=False, erros=erros).mensagem) == LIMITE_MENSAGEM


@pytest.mark.parametrize("argumentos", [
    {"aprovado": True, "erros": (Ocorrencia("c", "m"),), "lidas": 1, "aprovadas": 1, "rejeitadas": 0},
    {"aprovado": False},
    {"aprovado": True, "lidas": 1, "aprovadas": 0, "rejeitadas": 1},
    {"aprovado": True, "lidas": 3, "aprovadas": 1, "rejeitadas": 1},
    {"aprovado": True, "lidas": None, "aprovadas": 1, "rejeitadas": 0},
    {"aprovado": True, "lidas": 0, "aprovadas": -1, "rejeitadas": 1},
])
def test_resultado_recusa_combinacoes_que_o_banco_nao_aceitaria(argumentos):
    with pytest.raises(ValueError):
        ResultadoPreValidacao(**argumentos)


# --- 11. troca do original entre a conferência do hash e a leitura (P4.4.7) ---------------

def test_original_trocado_depois_da_copia_nao_afeta_o_ensaio(tmp_path, monkeypatch):
    # critério da P4.4.5: o ETL só lê a CÓPIA verificada; trocar o original depois da
    # conferência (janela TOCTOU) não muda o que é pré-validado
    diretorio, esperados = montar(tmp_path)
    copiar = servico.copiar_verificando

    def copiar_e_trocar_o_original(origem, destino, esperados_):
        copiar(origem, destino, esperados_)
        (Path(origem) / "vendas.csv").write_bytes(HV.encode())  # só cabeçalho: reprovaria (N8)

    monkeypatch.setattr(servico, "copiar_verificando", copiar_e_trocar_o_original)

    resultado = pre_validar_arquivos(diretorio, esperados)

    assert resultado.aprovado and (resultado.lidas, resultado.aprovadas) == (4, 3)
