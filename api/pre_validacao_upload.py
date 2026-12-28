"""Orquestração da pré-validação de um upload (P4.4.3): trava, estados e serviço puro.

Não conhece HTTP. Junta três peças já existentes:
  - a trava global (`adquirir_com_recuperacao`, operação `pre_validacao`, referência =
    id do upload): uma operação pesada por vez no sistema;
  - o serviço puro `api.pre_validacao.pre_validar_arquivos` (cópia verificada, checagem
    estrutural e ensaio completo do ETL em área temporária);
  - as transições do repositório na transação da trava (`..._na_transacao`).

Fluxo de `pre_validar_upload`:
  1. leitura prévia, SEM trava: o upload existe e está `recebida`. Evita tomar a trava
     global por um pedido que não pode dar certo. O id só vira caminho em disco depois
     de confirmado no banco (o CHECK exige UUID v4): não há como sair de `runs/`;
  2. `adquirir_com_recuperacao(...)`: `TravaOcupada` e `RecuperacaoPendente` propagam
     sem que nada tenha mudado;
  3. sob a trava, relê o upload (o estado pode ter mudado entre 1 e 2) e lista os
     arquivos registrados (tamanho e SHA-256);
  3a. (P4.5.6) ainda sob a trava e antes de criar a própria área, remove as áreas
     `.pre-*` abandonadas há 24 h ou mais (`api.limpeza`). A trava global prova que
     nenhuma pré-validação está ativa; a limpeza nunca levanta nem muda o desfecho;
  3b. (P5.6, D7) também remove as áreas `.exec-*` de execuções finalizadas há 24 h ou
     mais e os marcadores delas (`limpar_areas_de_execucao`); mesmas garantias;
  4. `pre_validar_arquivos(runs/<id>, esperados)`;
  5. desfecho, sempre com a transição e a liberação da trava no MESMO commit (D3):
     - aprovado → `recebida → pre_validada` com as contagens do ETL;
     - erro de conteúdo comprovado → `recebida → descartada` com motivo
       `pre_validacao_falhou` e a mensagem do resultado (≤ 500 caracteres);
     - qualquer exceção (`FalhaNaPreValidacao` = arquivos alterados, disco, falha
       interna; `TravaPerdida`; `TransicaoInvalida` porque o estado mudou no meio;
       `MemoryError`; interrupção...) → a trava é solta SEM transição e a exceção
       propaga: o upload continua como estava (`recebida`, salvo se outra operação o
       mudou). Falha de infraestrutura nunca descarta.

Se a liberação simples também falhar, a posse é abandonada com `invalidar=True` (uma
tentativa de apagar só a própria trava; se não der, ela expira sozinha) e a exceção
ORIGINAL é a que propaga.

Depois do commit, o `Upload` é relido para o retorno. Se essa leitura falhar, sai
`DesfechoConfirmadoSemLeitura` (P4.4.4): a transição JÁ está confirmada e não é desfeita;
a exceção diz qual foi o desfecho, para que a camada HTTP não a confunda com uma falha
de pré-validação (nem de conteúdo, nem de infraestrutura).

Requisitos operacionais (tempo ≥ 120 s no proxy, pico de memória perto de 1 GiB, fator
de disco 10×) e a limitação do `gc.collect()` no Windows para a P4.5: ver a docstring de
`api.pre_validacao`.
"""
import logging
from dataclasses import dataclass
from pathlib import Path

from api.limpeza import limpar_areas_abandonadas, limpar_areas_de_execucao
from api.meta.execucoes import adquirir_com_recuperacao
from api.meta.repositorio import (
    TransicaoInvalida,
    Upload,
    buscar_upload,
    descartar_upload_na_transacao,
    listar_arquivos,
    marcar_pre_validada_na_transacao,
)
from api.pre_validacao import MARGEM_DISCO, FalhaInterna, ResultadoPreValidacao, pre_validar_arquivos

__all__ = ["OPERACAO", "PreValidacaoConcluida", "DesfechoConfirmadoSemLeitura", "pre_validar_upload"]

logger = logging.getLogger(__name__)

OPERACAO = "pre_validacao"


class DesfechoConfirmadoSemLeitura(Exception):
    """A transição foi confirmada no banco, mas o `Upload` não pôde ser relido.

    `estado` é o estado já gravado (`pre_validada` ou `descartada`) e `resultado` é o
    desfecho do conteúdo. Nada deve ser desfeito nem reclassificado por causa disso.
    """

    def __init__(self, upload_id, resultado):
        self.upload_id = upload_id
        self.resultado = resultado
        self.estado = "pre_validada" if resultado.aprovado else "descartada"
        super().__init__(f"upload {upload_id} já está {self.estado}, mas não pôde ser relido")


@dataclass(frozen=True)
class PreValidacaoConcluida:
    """Desfecho confirmado no banco: `upload` já está `pre_validada` ou `descartada`."""
    upload: Upload
    resultado: ResultadoPreValidacao


def _exigir_recebida(upload):
    if upload.estado != "recebida":
        raise TransicaoInvalida(
            f"upload {upload.id!r} está em {upload.estado!r}; a pré-validação exige 'recebida'")


def _soltar(trava):
    """Libera a trava sem transição; nunca levanta (não pode mascarar a exceção original)."""
    try:
        trava.liberar()
    except Exception as erro:
        logger.warning("não foi possível liberar a trava de pré-validação %s (%s); "
                       "abandonando a posse", trava.referencia, erro)
        trava.abandonar(invalidar=True)


def pre_validar_upload(settings, upload_id, *, instancia, restaurador=None, config_trava=None,
                       margem_disco=MARGEM_DISCO):
    """Pré-valida o upload e confirma o desfecho no banco (ver docstring do módulo).

    Retorna `PreValidacaoConcluida`. Exceções (o upload não muda em nenhuma delas):
      - `NaoEncontrado`: upload inexistente ou id inválido (sem tocar na trava);
      - `TransicaoInvalida`: o upload não está (ou deixou de estar) `recebida`;
      - `TravaOcupada`: outra operação segura a trava;
      - `RecuperacaoPendente`: a recuperação de uma execução órfã não pôde ser feita;
      - `ArquivosAlterados`, `EspacoInsuficiente`, `FalhaInterna`: ver `api.pre_validacao`;
      - `TravaPerdida`: a posse foi perdida antes do commit;
      - qualquer outra exceção inesperada.
    Exceção em que o upload JÁ mudou: `DesfechoConfirmadoSemLeitura` (só a releitura
    final falhou).
    """
    _exigir_recebida(buscar_upload(settings, upload_id))

    trava = adquirir_com_recuperacao(settings, OPERACAO, upload_id, instancia=instancia,
                                     config=config_trava, restaurador=restaurador)
    try:
        _exigir_recebida(buscar_upload(settings, upload_id))
        esperados = {arquivo.tipo: arquivo for arquivo in listar_arquivos(settings, upload_id)}
        limpar_areas_abandonadas(settings, trava)
        limpar_areas_de_execucao(settings, trava)   # P5.6 (D7); nunca levanta
        resultado = pre_validar_arquivos(Path(settings.runs_dir) / upload_id, esperados,
                                         margem_disco=margem_disco)

        if resultado.aprovado:
            def transicao(conn):
                marcar_pre_validada_na_transacao(
                    conn, upload_id, lidas=resultado.lidas, aprovadas=resultado.aprovadas,
                    rejeitadas=resultado.rejeitadas)
        else:
            def transicao(conn):
                descartar_upload_na_transacao(conn, upload_id, "pre_validacao_falhou",
                                              resultado.mensagem)

        trava.liberar(ao_liberar=transicao)
    except FalhaInterna as falha:
        logger.error("pré-validação do upload %s: %s\n%s", upload_id, falha, falha.detalhe)
        _soltar(trava)
        raise
    except BaseException:
        _soltar(trava)
        raise

    if resultado.aprovado:
        logger.info("upload %s pré-validado: %d lidas, %d aprovadas, %d rejeitadas",
                    upload_id, resultado.lidas, resultado.aprovadas, resultado.rejeitadas)
    else:
        logger.info("upload %s descartado na pré-validação: %s", upload_id, resultado.mensagem)
    try:
        upload = buscar_upload(settings, upload_id)
    except Exception as erro:
        logger.error("upload %s: desfecho confirmado, mas a releitura falhou: %s", upload_id, erro)
        raise DesfechoConfirmadoSemLeitura(upload_id, resultado) from erro
    return PreValidacaoConcluida(upload, resultado)
