"""Pré-validação do conteúdo dos três CSVs de um upload (P4.4.1). Serviço puro.

Não conhece HTTP, banco de metadados nem trava: recebe a pasta do upload
(`runs/<id>/`) e os tamanhos e hashes registrados, e devolve um resultado. Quem chama
(P4.4.3) decide a transição de estado.

Fluxo (tudo dentro de uma área temporária `runs/<id>/.pre-<uuid>/`, removida ao fim):
  1. copia `raw/<tipo>.csv` para a área calculando SHA-256 e tamanho durante a cópia e
     confere com o registrado (D2). Daqui em diante só a CÓPIA é lida: os originais
     nunca são abertos para escrita e não há janela entre conferir e ler;
  2. checagem estrutural da cópia (N1–N7): encoding, arquivo vazio, cabeçalho,
     separador, colunas ausentes, extras ou duplicadas; avisos de byte nulo e de linhas
     com campos a menos;
  3. ensaio completo do ETL existente (D1-B): `limpar_dados → integrar_dados →
     carregar_dados` com caminhos explícitos da área e um SQLite temporário. As regras
     aplicadas são exatamente as de `src/`, que não é modificado.

Três desfechos, que NÃO se confundem:
  - `ResultadoPreValidacao(aprovado=True)`: o ETL passou com esses bytes;
  - `ResultadoPreValidacao(aprovado=False)`: erro de conteúdo DETERMINÍSTICO e de causa
    comprovada (os mesmos bytes sempre falham igual). Só este desfecho pode levar ao
    descarte do upload;
  - exceção `FalhaNaPreValidacao` (`ArquivosAlterados`, `EspacoInsuficiente`,
    `FalhaInterna`): problema de armazenamento, de infraestrutura ou inesperado. O
    upload deve continuar `recebida`.

Classificação das falhas do ETL: só vira erro de conteúdo uma exceção que case com uma
causa conhecida em `_CAUSAS_CONHECIDAS` (etapa + tipo + mensagem exata de `src/`, do
pandas ou do SQLite, cada uma reproduzida em teste). Um `KeyError`, `ValueError` ou
`sqlite3.IntegrityError` qualquer não basta: fora da lista é `FalhaInterna`.

Windows: toda `sqlite3.Connection` forma um ciclo de referências com o próprio cache de
comandos; sem `close()`, ela só é destruída quando o coletor de ciclos roda, e até lá o
arquivo fica preso (WinError 32). Desde a P4.5.2, `load_data.carregar_dados` fecha a
conexão explicitamente, no sucesso e na falha; isso é testado com o coletor desligado
(`tests/test_load_data_fechamento.py`). Nenhum resultado guarda a exceção original, e a
remoção da área ainda tenta `gc.collect()` antes de uma nova tentativa, só como defesa
para outras causas: ela não é mais necessária para a carga.

Requisitos operacionais (medidos na P4.4.1 com arquivos sintéticos, upload máximo de
3 × 50 MiB; aprovados como requisito, sem limite de linhas):
  - tempo: ~73 s no pior caso medido, quase todo no ensaio. O endpoint é síncrono, então
    o proxy de produção precisa aceitar requisições de pelo menos 120 s;
  - memória: pico próximo de 1 GiB no processo (961 MiB medidos). A trava global
    garante um ensaio por vez, mas a máquina precisa ter essa folga: é risco de
    implantação;
  - disco: a área temporária chegou a 8,8× o tamanho da entrada; a pré-checagem exige
    `FATOR_DISCO` (10) × o total dos três arquivos + `MARGEM_DISCO` livres antes de copiar.
"""
import codecs
import csv
import errno
import gc
import hashlib
import logging
import re
import shutil
import sqlite3
import time
import traceback
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from api.meta.repositorio import TIPOS_ARQUIVO

__all__ = [
    "TAMANHO_BLOCO",
    "LIMITE_MENSAGEM",
    "PREFIXO_AREA",
    "MARGEM_DISCO",
    "FATOR_DISCO",
    "COLUNAS_ESPERADAS",
    "Ocorrencia",
    "ResultadoEnsaio",
    "ResultadoPreValidacao",
    "FalhaNaPreValidacao",
    "ArquivosAlterados",
    "EspacoInsuficiente",
    "FalhaInterna",
    "limitar_mensagem",
    "area_temporaria",
    "copiar_verificando",
    "inspecionar_estrutura",
    "classificar_falha",
    "ensaiar_etl",
    "pre_validar_arquivos",
]

logger = logging.getLogger(__name__)

MIB = 1024 * 1024
TAMANHO_BLOCO = 1 * MIB
LIMITE_MENSAGEM = 500  # D7
PREFIXO_AREA = ".pre-"
MARGEM_DISCO = 100 * MIB  # a mesma margem do upload (LimitesUpload.margem_disco)
FATOR_DISCO = 10  # área temporária medida: até 8,8× a entrada (cópia + processed + integrado + SQLite)
TENTATIVAS_REMOCAO = 3
ESPERA_REMOCAO = 0.05

# Colunas de cada CSV (E3). Origem: uso implícito em src/clean_data.py e src/merge_data.py
# e o esquema fixo de src/load_data.py:15-28. A ordem não importa para o ETL.
COLUNAS_ESPERADAS = {
    "vendas": ("id_venda", "id_cliente", "id_produto", "quantidade", "preco_unitario", "data_venda"),
    "clientes": ("id_cliente", "nome", "cidade", "estado"),
    "produtos": ("id_produto", "nome_produto", "categoria", "preco_referencia"),
}

# Colunas NOT NULL de vendas (load_data.py:22-27) que vêm de clientes e de produtos.
_COLUNA_PARA_ARQUIVO = {
    "nome": "clientes", "cidade": "clientes", "estado": "clientes",
    "nome_produto": "produtos", "categoria": "produtos", "preco_referencia": "produtos",
}


# --- resultados -------------------------------------------------------------------------

@dataclass(frozen=True)
class Ocorrencia:
    """Um erro ou aviso, com mensagem compreensível de até `LIMITE_MENSAGEM` caracteres."""
    codigo: str
    mensagem: str
    arquivo: str | None = None
    linha: int | None = None

    def __post_init__(self):
        object.__setattr__(self, "mensagem", limitar_mensagem(self.mensagem))


@dataclass(frozen=True)
class ResultadoEnsaio:
    """Saída de `ensaiar_etl`: contagens do ETL ou o erro de conteúdo que o parou."""
    erros: tuple = ()
    lidas: int | None = None
    aprovadas: int | None = None
    rejeitadas: int | None = None
    rejeicoes_por_motivo: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ResultadoPreValidacao:
    """Desfecho de conteúdo. `aprovado` ⇔ sem erros; aprovado ⇒ contagens coerentes e ao
    menos uma venda aprovada (N8): o que o CHECK de `uploads` vai exigir na transição.
    """
    aprovado: bool
    erros: tuple = ()
    avisos: tuple = ()
    lidas: int | None = None
    aprovadas: int | None = None
    rejeitadas: int | None = None
    rejeicoes_por_motivo: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.aprovado == bool(self.erros):
            raise ValueError("aprovado deve ser equivalente a não haver erros")
        if self.aprovado:
            contagens = (self.lidas, self.aprovadas, self.rejeitadas)
            if any(not isinstance(c, int) or c < 0 for c in contagens):
                raise ValueError(f"contagens inválidas num resultado aprovado: {contagens}")
            if self.lidas != self.aprovadas + self.rejeitadas or self.aprovadas == 0:
                raise ValueError(f"contagens incoerentes num resultado aprovado: {contagens}")

    @property
    def mensagem(self):
        """Resumo dos erros para `descartar_upload(..., mensagem=)`; None se aprovado."""
        if self.aprovado:
            return None
        return limitar_mensagem("; ".join(e.mensagem for e in self.erros))


# --- falhas que NÃO são de conteúdo (o upload continua `recebida`) -------------------------

class FalhaNaPreValidacao(Exception):
    """Base das falhas que não dizem nada sobre o conteúdo: nunca descartar por elas."""


class ArquivosAlterados(FalhaNaPreValidacao):
    """Arquivo ausente ou com tamanho/hash diferente do registrado (409 `arquivos_alterados`)."""

    def __init__(self, tipo, motivo):
        self.tipo = tipo
        self.motivo = motivo
        super().__init__(f"{tipo}.csv: {motivo}")


class EspacoInsuficiente(FalhaNaPreValidacao):
    """Sem espaço em disco para a área temporária (507)."""


class FalhaInterna(FalhaNaPreValidacao):
    """Falha inesperada ou de infraestrutura (memória, disco, banco temporário, causa não
    comprovada). Guarda só textos: nunca a exceção original (ver docstring do módulo).
    """

    def __init__(self, etapa, tipo_causa, mensagem_causa, detalhe=""):
        self.etapa = etapa
        self.tipo_causa = tipo_causa
        self.mensagem_causa = mensagem_causa
        self.detalhe = detalhe
        super().__init__(f"falha interna na etapa {etapa}: {tipo_causa}: {mensagem_causa}")


def _falha_interna(etapa, erro):
    return FalhaInterna(
        etapa, type(erro).__name__, limitar_mensagem(str(erro)),
        "".join(traceback.format_exception(erro)),
    )


def _disco_cheio(erro):
    if isinstance(erro, OSError):
        return erro.errno == errno.ENOSPC or getattr(erro, "winerror", None) in (39, 112)
    if isinstance(erro, sqlite3.OperationalError):
        return "database or disk is full" in str(erro)
    return False


def limitar_mensagem(texto, limite=LIMITE_MENSAGEM):
    """Corta `texto` em `limite` caracteres (com reticências) e normaliza espaços."""
    texto = " ".join(str(texto).split())
    return texto if len(texto) <= limite else texto[: limite - 1] + "…"


# --- 1. área temporária e cópia verificada ------------------------------------------------

def _remover_area(area):
    """Remove a área; nunca levanta. Se não conseguir, ela fica como lixo inofensivo."""
    for tentativa in range(TENTATIVAS_REMOCAO):
        try:
            shutil.rmtree(area)
            return True
        except FileNotFoundError:
            return True
        except OSError as erro:
            ultimo = erro
            # defesa: libera objetos presos a ciclos (a carga já fecha a conexão desde a P4.5.2)
            gc.collect()
            time.sleep(ESPERA_REMOCAO * (tentativa + 1))
    logger.warning("não foi possível remover a área temporária %s: %s", area, ultimo)
    return False


@contextmanager
def area_temporaria(diretorio_upload):
    """Cria `diretorio_upload/.pre-<uuid4>` (exclusiva desta chamada) e a remove ao sair."""
    area = Path(diretorio_upload) / f"{PREFIXO_AREA}{uuid.uuid4()}"
    area.mkdir()
    try:
        yield area
    finally:
        _remover_area(area)


def copiar_verificando(origem, destino, esperados):
    """Copia `origem/<tipo>.csv` para `destino/<tipo>.csv` conferindo tamanho e SHA-256.

    `esperados[tipo]` tem `tamanho_bytes` e `sha256` (ex.: `ArquivoUpload`). Arquivo
    ausente ou divergente → `ArquivosAlterados`; disco cheio → `EspacoInsuficiente`.
    A leitura para assim que passar do tamanho registrado.
    """
    origem, destino = Path(origem), Path(destino)
    destino.mkdir(parents=True, exist_ok=False)
    for tipo in TIPOS_ARQUIVO:
        esperado = esperados[tipo]
        hash_ = hashlib.sha256()
        tamanho = 0
        try:
            with open(origem / f"{tipo}.csv", "rb") as entrada, \
                    open(destino / f"{tipo}.csv", "xb") as saida:
                while bloco := entrada.read(TAMANHO_BLOCO):
                    tamanho += len(bloco)
                    if tamanho > esperado.tamanho_bytes:
                        raise ArquivosAlterados(tipo, "tamanho maior que o registrado")
                    hash_.update(bloco)
                    saida.write(bloco)
        except FileNotFoundError as erro:
            if not (origem / f"{tipo}.csv").is_file():
                raise ArquivosAlterados(tipo, "arquivo ausente") from None
            raise _falha_interna("copia", erro) from None
        except OSError as erro:
            if _disco_cheio(erro):
                raise EspacoInsuficiente("sem espaço em disco para a cópia de pré-validação") from None
            raise _falha_interna("copia", erro) from None
        if tamanho != esperado.tamanho_bytes:
            raise ArquivosAlterados(tipo, "tamanho diferente do registrado")
        if hash_.hexdigest() != esperado.sha256:
            raise ArquivosAlterados(tipo, "SHA-256 diferente do registrado")


# --- 2. checagem estrutural ----------------------------------------------------------------

def _varrer_bytes(tipo, caminho):
    """Uma passada em blocos: valida UTF-8 (N6) e conta bytes nulos (N3).

    Devolve (erro_de_encoding | None, aviso_de_byte_nulo | None).
    """
    decodificador = codecs.getincrementaldecoder("utf-8")("strict")
    deslocamento = 0
    linhas_antes = 0
    nulos = 0
    linha_primeiro_nulo = None
    inicio = b""
    with open(caminho, "rb") as arquivo:
        while True:
            bloco = arquivo.read(TAMANHO_BLOCO)
            if not inicio:
                inicio = bloco[:4]
            pendente = len(decodificador.getstate()[0])
            try:
                decodificador.decode(bloco, final=not bloco)
            except UnicodeDecodeError as erro:
                posicao = max(deslocamento - pendente + erro.start, 0)
                relativa = max(posicao - deslocamento, 0)
                linha = linhas_antes + bloco[:relativa].count(b"\n") + 1
                dica = ""
                if inicio.startswith((b"\xff\xfe", b"\xfe\xff")):
                    dica = " (o arquivo parece estar em UTF-16)"
                return Ocorrencia(
                    "encoding_invalido",
                    f"{tipo}.csv não está em UTF-8: byte inválido na posição {posicao} "
                    f"(linha {linha}){dica}. Salve o arquivo como UTF-8.",
                    tipo, linha,
                ), None
            if not bloco:
                break
            quantos = bloco.count(b"\x00")
            if quantos and linha_primeiro_nulo is None:
                linha_primeiro_nulo = linhas_antes + bloco[:bloco.index(b"\x00")].count(b"\n") + 1
            nulos += quantos
            linhas_antes += bloco.count(b"\n")
            deslocamento += len(bloco)
    aviso = None
    if nulos:
        aviso = Ocorrencia(
            "byte_nulo",
            f"{tipo}.csv contém {nulos} byte(s) nulo(s) (o primeiro na linha "
            f"{linha_primeiro_nulo}); o conteúdo foi mantido como está.",
            tipo, linha_primeiro_nulo,
        )
    return None, aviso


def _ler_cabecalho(tipo, caminho):
    """Nomes do cabeçalho como o pandas do ETL os vê, mas SEM a renomeação de duplicadas.

    Usa o mesmo tokenizador (mesmo tratamento de BOM, aspas e linhas em branco).
    Devolve (nomes | None, erro | None).
    """
    try:
        df = pd.read_csv(caminho, header=None, nrows=1, dtype=str,
                         keep_default_na=False, na_filter=False)
    except pd.errors.EmptyDataError:
        return None, Ocorrencia("arquivo_vazio",
                                f"{tipo}.csv está vazio: não há cabeçalho nem dados.", tipo)
    except pd.errors.ParserError as erro:
        if "out of memory" in str(erro):
            raise _falha_interna("estrutura", erro) from None
        return None, Ocorrencia("csv_malformado",
                                f"{tipo}.csv tem o cabeçalho malformado: {erro}", tipo, 1)
    except Exception as erro:  # nada além do previsto é atribuído ao conteúdo
        raise _falha_interna("estrutura", erro) from None
    return [str(nome) for nome in df.iloc[0].tolist()], None


def _conferir_cabecalho(tipo, nomes):
    """Separador (N5), duplicadas (N2), sem nome/extras (N4) e ausentes (E3)."""
    if len(nomes) == 1 and ";" in nomes[0]:
        return [Ocorrencia(
            "separador_invalido",
            f"{tipo}.csv usa ';' como separador; o ETL aceita somente vírgula.", tipo, 1)]

    erros = []
    esperadas = COLUNAS_ESPERADAS[tipo]
    repetidas = sorted(n for n, q in Counter(nomes).items() if q > 1)
    if repetidas:
        erros.append(Ocorrencia(
            "cabecalho_duplicado",
            f"{tipo}.csv tem coluna(s) repetida(s) no cabeçalho: {', '.join(repetidas)}.", tipo, 1))

    sem_nome = [i + 1 for i, n in enumerate(nomes) if not n.strip()]
    if sem_nome:
        erros.append(Ocorrencia(
            "coluna_sem_nome",
            f"{tipo}.csv tem coluna sem nome na(s) posição(ões) {', '.join(map(str, sem_nome))}.",
            tipo, 1))

    presentes = set(nomes)
    extras = [n for n in dict.fromkeys(nomes) if n.strip() and n not in esperadas]
    ausentes = [c for c in esperadas if c not in presentes]
    if ausentes:
        partes = []
        for coluna in ausentes:
            parecidas = [n for n in extras if n.strip().lower() == coluna]
            partes.append(f"{coluna} (encontrada {parecidas[0]!r}: diferença de espaços ou "
                          f"maiúsculas)" if parecidas else coluna)
        erros.append(Ocorrencia(
            "coluna_ausente", f"{tipo}.csv não tem a(s) coluna(s): {', '.join(partes)}.", tipo, 1))
    if extras:
        erros.append(Ocorrencia(
            "coluna_extra",
            f"{tipo}.csv tem coluna(s) que o ETL não aceita: {', '.join(map(repr, extras))}. "
            f"Esperadas: {', '.join(esperadas)}.", tipo, 1))
    return erros


def _linha_em_branco(registro):
    # o tokenizador do pandas pula linhas vazias ou só com espaços/tabulações
    return not registro or (len(registro) == 1 and not registro[0].strip(" \t"))


def _contar_campos(tipo, caminho, quantidade_colunas):
    """Avisos sobre a quantidade de campos por linha (N7), em streaming.

    É uma aproximação (módulo csv, não o tokenizador do pandas) usada SÓ para avisos:
    linhas com campos a mais não são tratadas aqui, porque o ensaio as recusa com o
    próprio pandas (`ParserError`).
    """
    avisos = []
    curtas = 0
    primeira_curta = None
    try:
        with open(caminho, encoding="utf-8-sig", newline="") as arquivo:
            leitor = csv.reader(arquivo)
            registros = (r for r in leitor if not _linha_em_branco(r))
            if next(registros, None) is None:  # cabeçalho
                return avisos
            primeiro_dado = True
            for registro in registros:
                if primeiro_dado and len(registro) == quantidade_colunas + 1:
                    avisos.append(Ocorrencia(
                        "primeira_coluna_descartada",
                        f"{tipo}.csv: a primeira linha de dados tem um campo a mais que o "
                        f"cabeçalho; o pandas passa a usar o primeiro campo de cada linha "
                        f"como índice e o ETL o descarta.", tipo, leitor.line_num))
                primeiro_dado = False
                if len(registro) < quantidade_colunas:
                    curtas += 1
                    if primeira_curta is None:
                        primeira_curta = leitor.line_num
    except csv.Error as erro:  # ex.: campo maior que o limite do módulo csv: só deixa de avisar
        logger.info("contagem de campos de %s.csv interrompida: %s", tipo, erro)
    if curtas:
        avisos.append(Ocorrencia(
            "campos_ausentes",
            f"{tipo}.csv tem {curtas} linha(s) com menos campos que o cabeçalho (a primeira na "
            f"linha {primeira_curta}); os campos que faltam ficam vazios.", tipo, primeira_curta))
    return avisos


def inspecionar_estrutura(raw_dir):
    """Checagem estrutural dos três CSVs de `raw_dir`. Devolve (erros, avisos).

    Lê cada arquivo em streaming (o cabeçalho, só a primeira linha): não carrega
    arquivos inteiros na memória.
    """
    raw_dir = Path(raw_dir)
    erros, avisos = [], []
    for tipo in TIPOS_ARQUIVO:
        caminho = raw_dir / f"{tipo}.csv"
        erro_encoding, aviso_nulo = _varrer_bytes(tipo, caminho)
        if erro_encoding:
            erros.append(erro_encoding)
            continue
        if aviso_nulo:
            avisos.append(aviso_nulo)
        nomes, erro_cabecalho = _ler_cabecalho(tipo, caminho)
        if erro_cabecalho:
            erros.append(erro_cabecalho)
            continue
        erros_cabecalho = _conferir_cabecalho(tipo, nomes)
        if erros_cabecalho:
            erros.extend(erros_cabecalho)
            continue
        avisos.extend(_contar_campos(tipo, caminho, len(nomes)))
    return erros, avisos


# --- 3. ensaio do ETL e classificação das falhas -------------------------------------------

# (etapa, tipos, mensagem exata [fullmatch], código, arquivo, modelo da mensagem)
# Cada linha foi reproduzida com bytes reais (tests/test_pre_validacao_servico.py).
_CAUSAS_CONHECIDAS = (
    # clean_data.py:73-77 (E5)
    ("limpeza", (ValueError,), r"id_venda repetido com valores conflitantes: (.*)",
     "id_venda_conflitante", "vendas", "vendas.csv tem id_venda repetido com valores diferentes: {0}"),
    # clean_data.py:111 — id_cliente não numérico, infinito ou grande demais
    ("limpeza", (ValueError,), r"invalid literal for int\(\) with base 10: (.*)",
     "id_cliente_invalido", "vendas", "vendas.csv tem id_cliente que não é número inteiro: {0}"),
    ("limpeza", (ValueError,), r"Cannot convert non-finite values \(NA or inf\) to integer",
     "id_cliente_invalido", "vendas", "vendas.csv tem id_cliente infinito (inf)."),
    ("limpeza", (OverflowError,), r"int too big to convert",
     "id_cliente_invalido", "vendas", "vendas.csv tem id_cliente grande demais para um inteiro de 64 bits."),
    # clean_data.py:124 — coluna estado sem nenhum texto
    ("limpeza", (AttributeError,), r"Can only use \.str accessor with string values!?",
     "estado_invalido", "clientes",
     "clientes.csv: a coluna estado não tem nenhum valor de texto (está vazia ou só tem números)."),
    # merge_data.py:20-34 (E7)
    ("integracao", (ValueError,), r"Existem IDs de vendas duplicados\.",
     "id_venda_duplicado", "vendas", "vendas.csv tem id_venda repetido."),
    ("integracao", (ValueError,), r"Existem IDs de clientes duplicados\.",
     "id_cliente_duplicado", "clientes", "clientes.csv tem id_cliente repetido."),
    ("integracao", (ValueError,), r"Existem IDs de produtos duplicados\.",
     "id_produto_duplicado", "produtos", "produtos.csv tem id_produto repetido."),
    ("integracao", (ValueError,), r"Existem vendas com clientes inexistentes\.",
     "cliente_inexistente", "vendas",
     "vendas.csv tem venda aprovada com id_cliente que não existe em clientes.csv."),
    ("integracao", (ValueError,), r"Existem vendas com produtos inexistentes\.",
     "produto_inexistente", "vendas",
     "vendas.csv tem venda aprovada com id_produto que não existe em produtos.csv."),
    # load_data.py:15-28 (E8)
    ("carga", (sqlite3.IntegrityError,),
     r"NOT NULL constraint failed: vendas\.(nome|cidade|estado|nome_produto|categoria|preco_referencia)",
     "campo_obrigatorio_vazio", None,
     "{arquivo}.csv: a coluna {0} está vazia em registro usado por alguma venda aprovada."),
    # só INTEGER PRIMARY KEY (id_venda) gera "datatype mismatch" numa tabela não STRICT
    ("carga", (sqlite3.IntegrityError,), r"datatype mismatch",
     "id_venda_invalido", "vendas", "vendas.csv tem id_venda que não é número inteiro."),
    # a limpeza já recusou quantidade <= 0: só o estouro do int64 chega aqui
    ("carga", (sqlite3.IntegrityError,), r"CHECK constraint failed: quantidade > 0",
     "quantidade_fora_do_intervalo", "vendas",
     "vendas.csv tem quantidade grande demais para um inteiro de 64 bits."),
)


def _localizar_csv_malformado(raw_dir):
    """Reproduz a leitura da limpeza (mesma ordem, clean_data.py:57-59) para achar o arquivo."""
    for tipo in ("vendas", "clientes", "produtos"):
        try:
            pd.read_csv(Path(raw_dir) / f"{tipo}.csv")
        except pd.errors.ParserError as erro:
            return tipo, str(erro)
        except Exception:
            return None, None
    return None, None


def classificar_falha(etapa, erro, raw_dir=None):
    """`Ocorrencia` se a falha for um erro de conteúdo de causa comprovada; senão None.

    None significa "não provado": quem chama trata como `FalhaInterna`.
    """
    mensagem = str(erro)
    if etapa == "limpeza" and isinstance(erro, pd.errors.ParserError):
        if "out of memory" in mensagem or raw_dir is None:
            return None
        tipo, reproduzida = _localizar_csv_malformado(raw_dir)
        if tipo is None or reproduzida != mensagem:  # não reproduziu: causa não comprovada
            return None
        return Ocorrencia("csv_malformado", f"{tipo}.csv está malformado: {mensagem.strip()}", tipo)
    for etapa_causa, tipos, padrao, codigo, arquivo, modelo in _CAUSAS_CONHECIDAS:
        if etapa != etapa_causa or not isinstance(erro, tipos):
            continue
        casou = re.fullmatch(padrao, mensagem.strip())
        if casou:
            arquivo = arquivo or _COLUNA_PARA_ARQUIVO.get(casou.group(1))
            grupos = [_sem_tipos_numpy(g) for g in casou.groups()]
            return Ocorrencia(codigo, modelo.format(*grupos, arquivo=arquivo), arquivo)
    return None


def _sem_tipos_numpy(texto):
    # "[np.int64(1), np.int64(7)]" → "[1, 7]": só para a mensagem ficar legível
    return re.sub(r"np\.\w+\(([^()]*)\)", r"\1", texto or "")


def _rejeicoes_por_motivo(processed):
    rejeitadas = pd.read_csv(processed / "vendas_rejeitadas.csv", usecols=["motivo_rejeicao"],
                             dtype=str, keep_default_na=False)
    return dict(sorted(Counter(rejeitadas["motivo_rejeicao"]).items()))


def _sem_vendas_aprovadas(lidas, rejeicoes):
    if lidas == 0:
        texto = "vendas.csv não tem nenhuma linha de dados."
    else:
        motivos = ", ".join(f"{m}: {q}" for m, q in rejeicoes.items())
        texto = f"nenhuma das {lidas} venda(s) de vendas.csv foi aprovada ({motivos})."
    return Ocorrencia("sem_vendas_aprovadas", texto, "vendas")


def ensaiar_etl(raw_dir, trabalho_dir):
    """Roda o ETL existente inteiro sobre `raw_dir`, escrevendo só em `trabalho_dir`.

    Sempre com caminhos explícitos (nunca os padrões de src/, que apontam para data/).
    Erro de conteúdo comprovado → `ResultadoEnsaio(erros=...)`; qualquer outra falha →
    `FalhaInterna` (ou `EspacoInsuficiente`).
    """
    # importado só aqui: subir a API não pode importar o ETL (test_api_fundacao, P4.1)
    from src import clean_data, load_data, merge_data

    raw_dir, trabalho = Path(raw_dir), Path(trabalho_dir)
    processed = trabalho / "processed"
    banco = trabalho / "ensaio.db"
    if processed.exists() or banco.exists():
        raise ValueError(f"a área de trabalho {trabalho} já foi usada")

    etapa = "limpeza"
    falha = None
    resultado = None
    try:
        contagens = clean_data.limpar_dados(raw_dir, processed)
        etapa = "resumo"
        rejeicoes = _rejeicoes_por_motivo(processed)
        lidas, aprovadas, rejeitadas = (contagens["lidas"], contagens["aprovadas"],
                                        contagens["rejeitadas"])
        if lidas != aprovadas + rejeitadas or sum(rejeicoes.values()) != rejeitadas:
            falha = FalhaInterna("conferencia", "ContagemIncoerente",
                                 f"limpeza devolveu {contagens} e {rejeicoes}")
        elif aprovadas == 0:  # N8
            resultado = ResultadoEnsaio(erros=(_sem_vendas_aprovadas(lidas, rejeicoes),),
                                        lidas=lidas, aprovadas=0, rejeitadas=rejeitadas,
                                        rejeicoes_por_motivo=rejeicoes)
        else:
            etapa = "integracao"
            integradas = merge_data.integrar_dados(processed)
            etapa = "carga"
            carregadas = load_data.carregar_dados(processed, banco)
            if not (integradas == aprovadas == carregadas):
                falha = FalhaInterna(
                    "conferencia", "ContagemIncoerente",
                    f"aprovadas={aprovadas}, integradas={integradas}, carregadas={carregadas}")
            else:
                resultado = ResultadoEnsaio(lidas=lidas, aprovadas=aprovadas,
                                            rejeitadas=rejeitadas, rejeicoes_por_motivo=rejeicoes)
    except Exception as erro:
        if _disco_cheio(erro):
            falha = EspacoInsuficiente(f"sem espaço em disco na etapa {etapa} do ensaio")
        else:
            ocorrencia = classificar_falha(etapa, erro, raw_dir)
            if ocorrencia is None:
                falha = _falha_interna(etapa, erro)
            else:
                resultado = ResultadoEnsaio(erros=(ocorrencia,))
    # levantada fora do `except`: assim a falha não carrega a exceção original como contexto
    if falha is not None:
        raise falha
    return resultado


# --- orquestração pura ---------------------------------------------------------------------

def pre_validar_arquivos(diretorio_upload, esperados, *, margem_disco=MARGEM_DISCO):
    """Pré-valida os CSVs de `diretorio_upload/raw/` (ver docstring do módulo).

    `esperados`: mapeamento tipo → objeto com `tamanho_bytes` e `sha256`, com exatamente
    os três tipos. Não altera nada fora de `diretorio_upload/.pre-<uuid>/`, que é removida.
    """
    if set(esperados) != set(TIPOS_ARQUIVO):
        raise ValueError(f"esperados deve ter exatamente os tipos {TIPOS_ARQUIVO}")
    diretorio = Path(diretorio_upload)
    if not (diretorio / "raw").is_dir():
        raise ArquivosAlterados("raw", "pasta do upload ausente")

    total = sum(esperados[t].tamanho_bytes for t in TIPOS_ARQUIVO)
    necessario = FATOR_DISCO * total + margem_disco
    livre = shutil.disk_usage(diretorio).free
    if livre < necessario:
        raise EspacoInsuficiente(
            f"espaço livre ({livre} bytes) menor que o necessário ({necessario} bytes)")

    inicio = time.perf_counter()
    try:
        with area_temporaria(diretorio) as area:
            copia = area / "raw"
            copiar_verificando(diretorio / "raw", copia, esperados)
            erros, avisos = inspecionar_estrutura(copia)
            if erros:
                return ResultadoPreValidacao(aprovado=False, erros=tuple(erros), avisos=tuple(avisos))
            ensaio = ensaiar_etl(copia, area / "trabalho")
            if ensaio.erros:
                return ResultadoPreValidacao(
                    aprovado=False, erros=ensaio.erros, avisos=tuple(avisos),
                    lidas=ensaio.lidas, aprovadas=ensaio.aprovadas, rejeitadas=ensaio.rejeitadas,
                    rejeicoes_por_motivo=ensaio.rejeicoes_por_motivo)
            return ResultadoPreValidacao(
                aprovado=True, avisos=tuple(avisos), lidas=ensaio.lidas,
                aprovadas=ensaio.aprovadas, rejeitadas=ensaio.rejeitadas,
                rejeicoes_por_motivo=ensaio.rejeicoes_por_motivo)
    finally:
        logger.info("pré-validação de %s em %.2f s", diretorio.name, time.perf_counter() - inicio)
