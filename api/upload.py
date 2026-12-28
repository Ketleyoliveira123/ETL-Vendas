"""Gravação segura dos três CSVs de um upload (P4.3.2). Não conhece HTTP.

Invariante: se existe linha em `uploads`, então `runs/<id>/raw/` existe com os três
arquivos completos, e tamanhos e hashes conferem. O contrário não vale: uma pasta sem
linha é lixo inofensivo (ninguém a referencia).

Por isso a ordem é "dados primeiro, confirmação por último":
  1. valida tipos e nomes (sem tocar no disco);
  2. grava em `runs/.parcial-<id>/raw/<tipo>.csv`, calculando SHA-256 e tamanho em
     blocos, com limite por arquivo; `fsync` de cada arquivo;
  3. renomeia `runs/.parcial-<id>` → `runs/<id>` (atômico no mesmo volume);
  4. `registrar_upload(..., upload_id=id)`: o commit no banco é o ponto de confirmação.

Falhas:
  - até a renomeação: a pasta é desta requisição (o UUID é novo) e o registro ainda
    não foi tentado, então ela é removida;
  - no registro: se a falha garante que nada foi confirmado (`IntegrityError`,
    `ConfiguracaoBancoInvalida`), a pasta é removida;
    em qualquer outra, o banco é consultado: linha existe → upload confirmado;
    linha não existe → pasta removida; consulta impossível → a pasta FICA e sai
    `RegistroIndeterminado` (apagar poderia deixar uma linha sem arquivos).

Só a pasta da própria requisição é removida. Nenhuma varredura por idade é feita aqui.

Os nomes enviados pelo cliente nunca viram caminho: no disco, os arquivos usam nomes
canônicos (`vendas.csv`, `clientes.csv`, `produtos.csv`), que são os que o ETL lê; o
nome original, sanitizado, vai só para o banco.

Limitações conhecidas:
  - no Windows não existe `fsync` de diretório: a durabilidade da renomeação depois de
    uma queda de energia depende do journal do NTFS. O pior caso é o upload sumir
    junto com a linha, nunca uma linha apontando para arquivos incompletos;
  - a checagem prévia de espaço livre (D7) usa o Content-Length e fica na camada HTTP;
    aqui, disco cheio durante a gravação vira `EspacoInsuficiente`.
"""
import errno
import hashlib
import logging
import os
import shutil
import sqlite3
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from api.meta.conexao import ConfiguracaoBancoInvalida
from api.meta.repositorio import (
    TIPOS_ARQUIVO,
    ArquivoUpload,
    NaoEncontrado,
    Upload,
    buscar_upload,
    registrar_upload,
)

__all__ = [
    "TAMANHO_BLOCO",
    "LIMITE_ARQUIVO",
    "PREFIXO_PARCIAL",
    "ArquivoRecebido",
    "UploadGravado",
    "ErroUpload",
    "UploadRecusado",
    "ConjuntoInvalido",
    "NomeInvalido",
    "ExtensaoInvalida",
    "ArquivoVazio",
    "ArquivoGrandeDemais",
    "FalhaNoArmazenamento",
    "EspacoInsuficiente",
    "RegistroIndeterminado",
    "sanitizar_nome",
    "gravar_upload",
]

logger = logging.getLogger(__name__)

TAMANHO_BLOCO = 1024 * 1024          # 1 MiB
LIMITE_ARQUIVO = 50 * 1024 * 1024    # 50 MiB por arquivo (D2)
PREFIXO_PARCIAL = ".parcial-"
EXTENSAO = ".csv"
TAMANHO_MAXIMO_NOME = 255            # o mesmo do CHECK de arquivos_upload.nome_original

# Tentativas para operações de disco que o Windows recusa enquanto outro processo
# (antivírus, indexador) segura um arquivo aberto.
TENTATIVAS_DISCO = 5
ESPERA_DISCO = 0.05

# Falhas de registro que garantem que nada foi confirmado no banco: IntegrityError só
# nasce dentro da transação (que é desfeita) e ConfiguracaoBancoInvalida, antes do BEGIN.
# ValueError e TypeError NÃO entram: podem surgir depois do commit (na releitura), e então
# apagar a pasta deixaria uma linha sem arquivos. Eles seguem o caminho da consulta.
_FALHAS_SEM_CONFIRMACAO = (sqlite3.IntegrityError, ConfiguracaoBancoInvalida)

# ERROR_HANDLE_DISK_FULL (39) e ERROR_DISK_FULL (112) do Windows
_WINERROR_DISCO_CHEIO = {39, 112}


# --- tipos ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ArquivoRecebido:
    """Um arquivo como chegou: `conteudo` precisa ter `read(n) -> bytes`, já no início."""
    tipo: str
    nome_original: str
    conteudo: BinaryIO


@dataclass(frozen=True)
class UploadGravado:
    upload: Upload
    arquivos: tuple[ArquivoUpload, ...]   # ordenados por tipo
    pasta: Path                           # runs/<id>; uso interno, não expor ao cliente


class ErroUpload(Exception):
    """Base dos erros deste módulo."""


class UploadRecusado(ErroUpload):
    """O conteúdo enviado não é aceitável. Nada foi gravado."""
    codigo = "upload_recusado"

    def __init__(self, mensagem, *, tipo=None):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.tipo = tipo


class ConjuntoInvalido(UploadRecusado):
    codigo = "conjunto_invalido"


class NomeInvalido(UploadRecusado):
    codigo = "nome_invalido"


class ExtensaoInvalida(UploadRecusado):
    codigo = "extensao_invalida"


class ArquivoVazio(UploadRecusado):
    codigo = "arquivo_vazio"


class ArquivoGrandeDemais(UploadRecusado):
    codigo = "arquivo_grande_demais"

    def __init__(self, mensagem, *, tipo=None, limite=None):
        super().__init__(mensagem, tipo=tipo)
        self.limite = limite


class FalhaNoArmazenamento(ErroUpload):
    """Erro técnico de disco. A pasta da requisição foi removida (ou a remoção foi registrada no log)."""


class EspacoInsuficiente(FalhaNoArmazenamento):
    """O disco encheu durante a gravação."""


class RegistroIndeterminado(ErroUpload):
    """O registro falhou e não foi possível saber se foi confirmado. A pasta foi PRESERVADA."""

    def __init__(self, upload_id, causa):
        super().__init__(
            f"não foi possível confirmar o registro do upload {upload_id}: {causa!r}; "
            "a pasta foi preservada"
        )
        self.upload_id = upload_id


# --- validação ------------------------------------------------------------------------

def sanitizar_nome(nome):
    """Nome original seguro para guardar no banco. Nunca é usado como caminho.

    Fica só o último componente (separadores `/` e `\\`), normalizado em NFC, sem
    caracteres de controle, formato, substitutos ou privados (categoria Unicode C), sem
    espaços nas pontas. Exige extensão `.csv` (qualquer caixa), algo antes dela e no
    máximo 255 caracteres. Nome longo é recusado, não truncado: truncar poderia
    cortar a extensão ou juntar dois nomes diferentes.
    """
    if not isinstance(nome, str):
        raise NomeInvalido(f"nome de arquivo ausente ou inválido: {type(nome).__name__}")
    base = nome.replace("\\", "/").rsplit("/", 1)[-1]
    base = unicodedata.normalize("NFC", base)
    base = "".join(c for c in base if not unicodedata.category(c).startswith("C")).strip()
    if base in ("", ".", ".."):
        raise NomeInvalido("nome de arquivo vazio")
    if len(base) > TAMANHO_MAXIMO_NOME:
        raise NomeInvalido(f"nome de arquivo com mais de {TAMANHO_MAXIMO_NOME} caracteres")
    if not base.lower().endswith(EXTENSAO) or not base[: -len(EXTENSAO)].strip():
        raise ExtensaoInvalida(f"o arquivo precisa ter extensão {EXTENSAO}: {base!r}")
    return base


def _conferir_conjunto(arquivos):
    tipos = [getattr(a, "tipo", None) for a in arquivos]
    if len(tipos) != len(TIPOS_ARQUIVO) or set(tipos) != set(TIPOS_ARQUIVO):
        raise ConjuntoInvalido(
            f"o upload exige exatamente um arquivo de cada tipo {TIPOS_ARQUIVO}; recebido: {tipos}"
        )


# --- disco ----------------------------------------------------------------------------

def _disco_cheio(erro):
    return erro.errno == errno.ENOSPC or getattr(erro, "winerror", None) in _WINERROR_DISCO_CHEIO


def _com_tentativas(operacao, *args):
    """Repete só em PermissionError (arquivo preso no Windows); outros erros saem na hora."""
    for tentativa in range(1, TENTATIVAS_DISCO + 1):
        try:
            return operacao(*args)
        except PermissionError:
            if tentativa == TENTATIVAS_DISCO:
                raise
            time.sleep(ESPERA_DISCO)


def _remover_pasta(pasta):
    """Remove a pasta desta requisição. Nunca lança: uma falha aqui fica no log."""
    if not os.path.lexists(pasta):
        return True
    try:
        _com_tentativas(shutil.rmtree, pasta)
        return True
    except Exception:
        logger.exception("não foi possível remover a pasta do upload que falhou: %s", pasta)
        return False


def _copiar(origem, destino, tipo, limite, tamanho_bloco):
    """Copia em blocos, calculando SHA-256 e tamanho; `fsync` no fim."""
    resumo = hashlib.sha256()
    tamanho = 0
    with open(destino, "xb") as saida:
        while True:
            bloco = origem.read(tamanho_bloco)
            if not bloco:
                break
            tamanho += len(bloco)
            if tamanho > limite:
                raise ArquivoGrandeDemais(
                    f"o arquivo de {tipo} passa do limite de {limite} bytes", tipo=tipo, limite=limite
                )
            resumo.update(bloco)
            saida.write(bloco)
        saida.flush()
        os.fsync(saida.fileno())
    if tamanho == 0:
        raise ArquivoVazio(f"o arquivo de {tipo} está vazio", tipo=tipo)
    return tamanho, resumo.hexdigest()


# --- serviço --------------------------------------------------------------------------

def gravar_upload(settings, arquivos, *, limite_arquivo=LIMITE_ARQUIVO,
                  tamanho_bloco=TAMANHO_BLOCO, timeout=None):
    """Grava os três arquivos em `runs/<id>/raw/` e confirma o upload no banco.

    Retorna `UploadGravado`. Erros:
      - `UploadRecusado` (e subclasses): conteúdo inaceitável; nada gravado;
      - `FalhaNoArmazenamento` / `EspacoInsuficiente`: erro de disco; pasta removida;
      - erros do registro (`sqlite3.Error`, ...): pasta removida, salvo se o banco
        mostrar que o upload foi confirmado (então retorna normalmente);
      - `RegistroIndeterminado`: não deu para saber; pasta preservada.
    """
    arquivos = list(arquivos)
    _conferir_conjunto(arquivos)
    nomes = {}
    for arquivo in arquivos:
        try:
            nomes[arquivo.tipo] = sanitizar_nome(arquivo.nome_original)
        except UploadRecusado as erro:
            erro.tipo = arquivo.tipo
            raise

    upload_id = str(uuid.uuid4())
    runs = Path(settings.runs_dir)
    parcial = runs / f"{PREFIXO_PARCIAL}{upload_id}"
    final = runs / upload_id

    registros = _gravar_parcial(arquivos, nomes, runs, parcial, limite_arquivo, tamanho_bloco)
    _renomear(parcial, final)
    upload = _confirmar(settings, upload_id, registros, final, timeout)
    logger.info("upload %s gravado e confirmado", upload_id)
    return UploadGravado(upload=upload, arquivos=registros, pasta=final)


def _gravar_parcial(arquivos, nomes, runs, parcial, limite, tamanho_bloco):
    """Passo 2. Qualquer falha remove a pasta parcial, mas só se foi esta requisição que a criou."""
    criada = False
    try:
        raw = parcial / "raw"
        runs.mkdir(parents=True, exist_ok=True)
        parcial.mkdir()                 # sem exist_ok: se já existe, não é nossa
        criada = True
        raw.mkdir()
        registros = []
        for arquivo in sorted(arquivos, key=lambda a: a.tipo):
            tamanho, sha256 = _copiar(arquivo.conteudo, raw / f"{arquivo.tipo}{EXTENSAO}",
                                      arquivo.tipo, limite, tamanho_bloco)
            registros.append(ArquivoUpload(arquivo.tipo, nomes[arquivo.tipo], tamanho, sha256))
        return tuple(registros)
    except BaseException as erro:
        if criada:
            _remover_pasta(parcial)
        if isinstance(erro, OSError):
            classe = EspacoInsuficiente if _disco_cheio(erro) else FalhaNoArmazenamento
            raise classe(f"falha ao gravar o upload: {erro}") from erro
        raise


def _renomear(parcial, final):
    """Passo 3. O registro ainda não foi tentado.

    Se a parcial continua lá, a renomeação não aconteceu: remove a parcial e NÃO toca no
    destino (se ele existir, é de outra requisição). Se a parcial sumiu e o destino
    existe, a renomeação aconteceu apesar do erro: o destino é desta requisição.
    """
    try:
        _com_tentativas(os.rename, parcial, final)
    except BaseException as erro:
        if os.path.lexists(parcial):
            _remover_pasta(parcial)
        elif os.path.lexists(final):
            _remover_pasta(final)
        if isinstance(erro, OSError):
            raise FalhaNoArmazenamento(f"falha ao confirmar a pasta do upload: {erro}") from erro
        raise


def _confirmar(settings, upload_id, registros, final, timeout):
    """Passo 4: o commit no banco é o ponto de confirmação."""
    try:
        return registrar_upload(settings, registros, upload_id=upload_id, timeout=timeout)
    except _FALHAS_SEM_CONFIRMACAO:
        _remover_pasta(final)
        raise
    except Exception as erro:
        confirmado = _consultar(settings, upload_id, timeout)
        if confirmado is None:
            logger.error("registro do upload %s indeterminado; pasta preservada", upload_id)
            raise RegistroIndeterminado(upload_id, erro) from erro
        if confirmado is False:
            _remover_pasta(final)
            raise
        logger.warning("registro do upload %s falhou depois do commit (%r); upload confirmado",
                       upload_id, erro)
        return confirmado
    except BaseException:
        # KeyboardInterrupt/SystemExit: não dá para consultar com segurança; a pasta fica.
        logger.error("registro do upload %s interrompido; pasta preservada", upload_id)
        raise


def _consultar(settings, upload_id, timeout):
    """`Upload` se a linha existe; False se com certeza não existe; None se não deu para saber."""
    try:
        return buscar_upload(settings, upload_id, **({} if timeout is None else {"timeout": timeout}))
    except NaoEncontrado:
        return False
    except Exception:
        logger.exception("falha ao consultar o registro do upload %s", upload_id)
        return None
