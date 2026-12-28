"""Repositório de uploads do banco de metadados (app_meta.db).

Cada função abre a própria conexão curta com `conectar()` (sempre fechada) e grava
dentro de `transacao()` (BEGIN IMMEDIATE / COMMIT / ROLLBACK).

As regras de integridade continuam no SQLite (CHECKs e triggers T1–T7). Aqui ficam só:
- o que o banco não consegue saber antes da hora: o upload precisa chegar com os três
  arquivos (o T3 só confere isso na pré-validação);
- as transições com CAS (`WHERE estado = ...`), que transformam "nada mudou" em uma
  exceção de domínio (`NaoEncontrado` ou `TransicaoInvalida`).

As transições também existem na forma `..._na_transacao(conn, ...)` (P4.4.2): rodam
numa transação JÁ ABERTA por quem chama e não confirmam nada. É o que permite fazer a
transição e liberar a trava no MESMO commit (`trava.liberar(ao_liberar=...)`, D3). As
funções sem o sufixo abrem a própria conexão e transação e delegam a elas.

Fora desta etapa: trava, execuções e retenção (motivo `expirada` e
`arquivos_removidos_em`). Este módulo não conhece o banco operacional.
"""
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime

from api.meta.conexao import DadoCorrompido, agora_utc, conectar, ler_data, transacao

__all__ = [
    "TIPOS_ARQUIVO",
    "MOTIVOS_DESCARTE",
    "ArquivoUpload",
    "Upload",
    "NaoEncontrado",
    "TransicaoInvalida",
    "DadoCorrompido",
    "registrar_upload",
    "buscar_upload",
    "listar_arquivos",
    "marcar_pre_validada",
    "descartar_upload",
    "marcar_pre_validada_na_transacao",
    "descartar_upload_na_transacao",
]

TIPOS_ARQUIVO = ("vendas", "clientes", "produtos")

# Motivo -> estados de origem aceitos. 'expirada' pertence à retenção (fora desta etapa).
# 'pre_validacao_falhou' só faz sentido antes da pré-validação ter dado certo.
_ORIGENS_DESCARTE = {
    "usuario": ("recebida", "pre_validada"),
    "pre_validacao_falhou": ("recebida",),
}
MOTIVOS_DESCARTE = tuple(_ORIGENS_DESCARTE)


class NaoEncontrado(Exception):
    """Não existe upload com o id informado (inclui ids fora do formato UUID v4)."""


class TransicaoInvalida(Exception):
    """O upload existe, mas o estado atual não permite a operação pedida."""


@dataclass(frozen=True)
class ArquivoUpload:
    tipo: str
    nome_original: str
    tamanho_bytes: int
    sha256: str


@dataclass(frozen=True)
class Upload:
    id: str
    estado: str
    criado_em: datetime
    atualizado_em: datetime
    pre_validado_em: datetime | None
    pre_lidas: int | None
    pre_aprovadas: int | None
    pre_rejeitadas: int | None
    descartado_em: datetime | None
    motivo_descarte: str | None
    mensagem: str | None
    arquivos_removidos_em: datetime | None


_COLUNAS_DATA = ("criado_em", "atualizado_em", "pre_validado_em", "descartado_em",
                 "arquivos_removidos_em")


def _upload_da_linha(linha):
    valores = dict(linha)
    for coluna in _COLUNAS_DATA:
        if valores[coluna] is not None:
            valores[coluna] = ler_data(valores[coluna])
    return Upload(**valores)


def _conferir_tipos(arquivos):
    """Exige exatamente um arquivo de cada tipo, antes de abrir qualquer transação."""
    tipos = [arquivo.tipo for arquivo in arquivos]
    if len(tipos) != len(TIPOS_ARQUIVO) or set(tipos) != set(TIPOS_ARQUIVO):
        raise ValueError(
            f"o upload exige exatamente um arquivo de cada tipo {TIPOS_ARQUIVO}; recebido: {tipos}"
        )


def _ler_upload(conn, upload_id):
    linha = conn.execute("SELECT * FROM uploads WHERE id = ?", (upload_id,)).fetchone()
    if linha is None:
        raise NaoEncontrado(f"upload não encontrado: {upload_id!r}")
    return _upload_da_linha(linha)


def registrar_upload(settings, arquivos, *, upload_id=None, timeout=None):
    """Cria um upload 'recebida' com os três arquivos, numa única transação.

    `upload_id` omitido (None): o id é gerado aqui, como UUID v4.
    `upload_id` informado: é usado como id. Serve para quem precisa do id ANTES do
    registro (a P4.3 grava os arquivos em `runs/<id>` e só depois confirma no banco).
    O valor não é validado em Python: o banco continua sendo a única regra. Fora do
    formato UUID v4 minúsculo, o CHECK recusa; repetido, a chave primária recusa.
    Nos dois casos sai `sqlite3.IntegrityError` e nada fica gravado.

    Qualquer falha (hash inválido, tamanho zero, id recusado, ...) desfaz tudo.
    Retorna o `Upload` como ficou persistido.
    """
    arquivos = list(arquivos)
    _conferir_tipos(arquivos)
    if upload_id is None:
        upload_id = str(uuid.uuid4())
    agora = agora_utc()

    with conectar(settings.banco_meta, **_timeout(timeout)) as conn:
        with transacao(conn):
            conn.execute(
                "INSERT INTO uploads (id, estado, criado_em, atualizado_em) "
                "VALUES (?, 'recebida', ?, ?)",
                (upload_id, agora, agora),
            )
            conn.executemany(
                "INSERT INTO arquivos_upload (upload_id, tipo, nome_original, tamanho_bytes, sha256) "
                "VALUES (?, ?, ?, ?, ?)",
                [(upload_id, a.tipo, a.nome_original, a.tamanho_bytes, a.sha256) for a in arquivos],
            )
        return _ler_upload(conn, upload_id)


def buscar_upload(settings, upload_id, *, timeout=None):
    """Upload pelo id; `NaoEncontrado` se não existir; `DadoCorrompido` se uma data estiver fora do contrato."""
    with conectar(settings.banco_meta, **_timeout(timeout)) as conn:
        return _ler_upload(conn, upload_id)


def listar_arquivos(settings, upload_id, *, timeout=None):
    """Arquivos do upload, ordenados por tipo; `NaoEncontrado` se o upload não existir.

    Sem transação de leitura: os arquivos são gravados junto com o upload e são imutáveis (T7).
    """
    with conectar(settings.banco_meta, **_timeout(timeout)) as conn:
        _ler_upload(conn, upload_id)
        linhas = conn.execute(
            "SELECT tipo, nome_original, tamanho_bytes, sha256 FROM arquivos_upload "
            "WHERE upload_id = ? ORDER BY tipo",
            (upload_id,),
        ).fetchall()
        return tuple(ArquivoUpload(**dict(linha)) for linha in linhas)


def marcar_pre_validada(settings, upload_id, *, lidas, aprovadas, rejeitadas, timeout=None):
    """recebida → pre_validada, gravando as contagens da pré-validação.

    A coerência das contagens (lidas = aprovadas + rejeitadas, não negativas) é do CHECK:
    se falhar, propaga `sqlite3.IntegrityError` e nada muda.
    """
    return _em_transacao_propria(
        settings, upload_id, timeout,
        lambda conn: marcar_pre_validada_na_transacao(
            conn, upload_id, lidas=lidas, aprovadas=aprovadas, rejeitadas=rejeitadas),
    )


def descartar_upload(settings, upload_id, motivo, mensagem=None, *, timeout=None):
    """→ descartada, com motivo 'usuario' (de recebida ou pre_validada) ou
    'pre_validacao_falhou' (só de recebida; a mensagem é exigida pelo CHECK).

    Um upload que já tem execução não pode ser descartado (T4): `TransicaoInvalida`.
    """
    _conferir_motivo(motivo)  # antes de abrir o banco, como sempre foi
    return _em_transacao_propria(
        settings, upload_id, timeout,
        lambda conn: descartar_upload_na_transacao(conn, upload_id, motivo, mensagem),
    )


def marcar_pre_validada_na_transacao(conn, upload_id, *, lidas, aprovadas, rejeitadas):
    """recebida → pre_validada dentro da transação aberta em `conn` (não confirma).

    Mesmas regras de `marcar_pre_validada`. Em erro (`NaoEncontrado`,
    `TransicaoInvalida`, `sqlite3.IntegrityError`) nada desta chamada fica aplicado; a
    transação continua aberta e quem chamou decide (normalmente o ROLLBACK de
    `transacao()` ou da trava).
    """
    agora = agora_utc()
    _transitar_na_transacao(
        conn, upload_id, ("recebida",),
        "estado = 'pre_validada', pre_validado_em = ?, pre_lidas = ?, pre_aprovadas = ?, "
        "pre_rejeitadas = ?, atualizado_em = ?",
        (agora, lidas, aprovadas, rejeitadas, agora),
    )


def descartar_upload_na_transacao(conn, upload_id, motivo, mensagem=None):
    """→ descartada dentro da transação aberta em `conn` (não confirma).

    Mesmas regras de `descartar_upload`; motivo fora desta camada → `ValueError` sem
    executar SQL.
    """
    _conferir_motivo(motivo)
    agora = agora_utc()
    try:
        _transitar_na_transacao(
            conn, upload_id, _ORIGENS_DESCARTE[motivo],
            "estado = 'descartada', descartado_em = ?, motivo_descarte = ?, mensagem = ?, "
            "atualizado_em = ?",
            (agora, motivo, mensagem, agora),
        )
    except sqlite3.IntegrityError as erro:
        if str(erro).startswith("T4:"):
            raise TransicaoInvalida(f"o upload {upload_id!r} já tem execução e não pode ser descartado") from erro
        raise


def _conferir_motivo(motivo):
    if motivo not in _ORIGENS_DESCARTE:
        raise ValueError(f"motivo de descarte não suportado nesta camada: {motivo!r}; "
                         f"use um de {MOTIVOS_DESCARTE}")


def _em_transacao_propria(settings, upload_id, timeout, transicao):
    """Conexão e transação próprias; o Upload é lido DEPOIS do commit (contrato original:
    um `DadoCorrompido` na leitura não desfaz a transição)."""
    with conectar(settings.banco_meta, **_timeout(timeout)) as conn:
        with transacao(conn):
            transicao(conn)
        return _ler_upload(conn, upload_id)


def _transitar_na_transacao(conn, upload_id, origens, atribuicoes, valores):
    """UPDATE com CAS no estado. 0 linhas → distingue inexistente de estado errado.

    Exige transação aberta: em autocommit, o UPDATE seria confirmado na hora e a
    atomicidade prometida a quem chama não existiria.
    """
    if not conn.in_transaction:
        raise RuntimeError("as transições _na_transacao exigem uma transação aberta em conn")
    marcadores = ", ".join("?" for _ in origens)
    cursor = conn.execute(
        f"UPDATE uploads SET {atribuicoes} WHERE id = ? AND estado IN ({marcadores})",
        (*valores, upload_id, *origens),
    )
    if cursor.rowcount != 1:
        linha = conn.execute("SELECT estado FROM uploads WHERE id = ?", (upload_id,)).fetchone()
        if linha is None:
            raise NaoEncontrado(f"upload não encontrado: {upload_id!r}")
        raise TransicaoInvalida(
            f"upload {upload_id!r} está em {linha['estado']!r}; a operação exige {origens}"
        )


def _timeout(timeout):
    return {} if timeout is None else {"timeout": timeout}
