"""Seção crítica da promoção (P4.2, Etapa 7).

Este módulo decide a ORDEM e as CONDIÇÕES da promoção; quem toca no banco operacional
são os callbacks injetados pela camada da P4.5 (`medir_stat`, `promotor`, `restaurador`).
O `api/meta` continua sem conhecer o caminho do operacional.

Dentro de `trava.secao_critica` (mutex: renovação suspensa → renovação imediata →
BEGIN IMMEDIATE → token conferido na transação):

 1. a execução precisa estar `processando` em `promocao` (backup verificado: CHECK 5);
 2. `stat` atual × referência medida depois do backup. Divergente (ou impossível de
    medir) → `falhou`, sem promover nem restaurar (I1), e liberação no mesmo commit;
 3. SAVEPOINT finalizacao → concluir a execução → apagar a trava. Tudo que pode falhar
    por regra do app_meta falha AQUI, antes de tocar no operacional;
 4. o SAVEPOINT continua aberto e o promotor é chamado;
 5. True → RELEASE finalizacao → COMMIT (conclusão + liberação juntas);
 6. outra coisa → ROLLBACK TO finalizacao → RELEASE finalizacao → restaurar (com
    verificação do backup, I6). Restaurou → registrar a falha (`banco_restaurado = 1`) →
    apagar a trava de novo → COMMIT. NÃO restaurou → `RestauracaoFalhou` (R1): nada é
    gravado e segue para o passo 7;
 7. qualquer erro depois de chamar o promotor (ex.: COMMIT falhou, restauração não
    concluída) → a transação é desfeita, a posse é ABANDONADA com tentativa de apagar a
    própria trava (G1) e a exceção original propaga. A execução fica pendente em
    `processando`/`promocao`: apagada a trava, a próxima recuperação (aquisição ou subida)
    já tenta restaurar; se não deu para apagá-la, ela expira sozinha antes (L3).

Erros antes do passo 4 desfazem tudo e propagam a exceção original; o operacional não
foi tocado e a trava continua do dono (a renovação volta).

Coordenação com as leituras (P4.6.4): antes de chamar `promover_execucao`, a camada da
P4.5 obtém o lock EXCLUSIVO de coordenação do operacional e só o solta depois do COMMIT
(ver `api/banco_operacional.promover_staging`). Se o lock não vier no orçamento dele,
nada foi tocado e o desfecho é `falhar_por_operacional_em_uso` (decisão 3 da P4.6):
`falhou`, motivo `operacional_em_uso`, `banco_restaurado` NULL e liberação no mesmo commit,
como na escrita externa.
"""
from dataclasses import dataclass
from typing import Protocol

from api.meta.execucoes import (
    Execucao,
    RestauracaoFalhou,
    TransicaoInvalida,
    concluir_na_transacao,
    falhar_na_transacao,
    ler_execucao,
    restaurar_com_verificacao,
)

__all__ = ["Promotor", "ResultadoPromocao", "falhar_por_operacional_em_uso", "promover_execucao"]

StatArquivo = tuple[int, int] | None  # (st_size, st_mtime_ns) — detecção limitada (R3, L1); None = ausente


class Promotor(Protocol):
    """Contrato da promoção, implementado pela camada da P4.5.

    Promove o staging para o operacional E confere a integridade do resultado.
    Só `True` conta como sucesso; qualquer outro valor ou exceção é falha.
    """

    def promover(self, execucao: Execucao) -> bool: ...


@dataclass(frozen=True)
class ResultadoPromocao:
    execucao_id: str
    estado: str                 # 'concluida' | 'falhou'
    motivo: str                 # 'promovida' | 'promocao_falhou' | 'escrita_externa' | 'operacional_em_uso'
    banco_restaurado: int | None   # None (não foi preciso) ou 1; nunca 0 (R1)
    mensagem: str
    causa: BaseException | None = None


def _validar_stat(stat_referencia):
    if stat_referencia is None:   # P4.5.7: o operacional não existia (backup de ausência)
        return
    if (not isinstance(stat_referencia, tuple) or len(stat_referencia) != 2
            or any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in stat_referencia)):
        raise ValueError("stat_referencia deve ser a tupla (st_size, st_mtime_ns) de inteiros não negativos; "
                         f"recebido {stat_referencia!r}")


def _exigir_em_promocao(execucao):
    if execucao.estado != "processando" or execucao.etapa != "promocao":
        raise TransicaoInvalida(f"a execução {execucao.id} está '{execucao.estado}' na etapa "
                                f"'{execucao.etapa}'; a promoção exige 'processando' em 'promocao'")


def falhar_por_operacional_em_uso(trava, *, detalhe, causa=None):
    """Decisão 3 da P4.6: o lock exclusivo do operacional não foi obtido → `falhou`.

    Chamada SEM o lock e antes de qualquer escrita no operacional: nada foi tocado, então
    `banco_restaurado` fica NULL. Numa única transação do dono (`secao_critica`): a execução
    precisa estar `processando` em `promocao`; vira `falhou`/`tecnico` e a trava é liberada.
    Devolve `ResultadoPromocao(..., 'falhou', 'operacional_em_uso', None, ...)`. Exceções
    (`TravaPerdida`, `TransicaoInvalida`, `sqlite3.Error`) desfazem tudo e propagam.
    """
    execucao_id = trava.referencia
    mensagem = (f"banco operacional em uso: {detalhe}; promoção NÃO realizada e nada foi restaurado "
                "(o operacional não foi tocado)")

    def operacao(conn):
        _exigir_em_promocao(ler_execucao(conn, execucao_id))
        falhar_na_transacao(conn, execucao_id, tipo_erro="tecnico", mensagem=mensagem, banco_restaurado=None)
        trava.liberar_na_transacao(conn)
        return ResultadoPromocao(execucao_id, "falhou", "operacional_em_uso", None, mensagem, causa)

    return trava.secao_critica(operacao)


def promover_execucao(trava, *, stat_referencia, medir_stat, promotor, restaurador):
    """Promove a execução `trava.referencia` dentro da seção crítica. Ver o docstring do módulo.

    Devolve `ResultadoPromocao` quando o desfecho foi registrado no banco (promovida,
    promoção que falhou ou escrita externa). Exceções: `TravaPerdida`, `TransicaoInvalida`,
    `NaoEncontrado`, `sqlite3.Error` — sempre a original.
    """
    _validar_stat(stat_referencia)
    for nome, valor, metodo in (("medir_stat", medir_stat, "__call__"), ("promotor", promotor, "promover"),
                                ("restaurador", restaurador, "verificar_backup"),
                                ("restaurador", restaurador, "restaurar")):
        if valor is None or not callable(getattr(valor, metodo, None)):
            raise TypeError(f"{nome} é obrigatório e precisa implementar {metodo}")

    execucao_id = trava.referencia
    promotor_chamado = False

    def operacao(conn):
        nonlocal promotor_chamado
        execucao = ler_execucao(conn, execucao_id)
        _exigir_em_promocao(execucao)

        # passo 2: stat atual × referência medida depois do backup
        erro_stat = None
        try:
            atual = medir_stat()
        except Exception as erro:
            atual, erro_stat = None, erro
        if atual != stat_referencia:
            detalhe = (f"não foi possível medir o banco operacional ({erro_stat!r})" if erro_stat is not None
                       else f"o banco operacional mudou depois do backup ({stat_referencia} → {atual})")
            mensagem = f"escrita externa detectada: {detalhe}; promoção NÃO realizada e nada foi restaurado"
            falhar_na_transacao(conn, execucao_id, tipo_erro="tecnico", mensagem=mensagem, banco_restaurado=None)
            trava.liberar_na_transacao(conn)
            return ResultadoPromocao(execucao_id, "falhou", "escrita_externa", None, mensagem, erro_stat)

        # passo 3: tudo que pode falhar no app_meta falha antes de tocar no operacional
        conn.execute("SAVEPOINT finalizacao")
        concluir_na_transacao(conn, execucao_id)
        trava.liberar_na_transacao(conn)

        # passo 4: o SAVEPOINT continua aberto durante a promoção
        promotor_chamado = True
        causa = None
        try:
            promovida = promotor.promover(execucao) is True
        except Exception as erro:
            promovida, causa = False, erro

        if promovida:  # passo 5
            conn.execute("RELEASE finalizacao")
            return ResultadoPromocao(execucao_id, "concluida", "promovida", None,
                                     "promoção concluída e trava liberada")

        # passo 6: desfaz conclusão e liberação, restaura, registra a falha e libera de novo
        conn.execute("ROLLBACK TO finalizacao")
        conn.execute("RELEASE finalizacao")
        restaurado, mensagem = restaurar_com_verificacao(
            restaurador, execucao,
            prefixo=f"a promoção falhou ({causa!r})" if causa is not None else "a promoção não foi confirmada",
        )
        if restaurado != 1:  # R1: nada é gravado; a execução fica pendente (passo 7)
            raise RestauracaoFalhou(execucao_id, mensagem) from causa
        falhar_na_transacao(conn, execucao_id, tipo_erro="tecnico", mensagem=mensagem, banco_restaurado=1)
        trava.liberar_na_transacao(conn)
        return ResultadoPromocao(execucao_id, "falhou", "promocao_falhou", 1, mensagem, causa)

    try:
        return trava.secao_critica(operacao)
    except BaseException as erro:
        if promotor_chamado:  # passo 7
            if trava.abandonar(invalidar=True):
                erro.add_note("o banco operacional pode ter sido alterado e o app_meta foi desfeito: a posse foi "
                              "abandonada e a trava apagada; a execução ficou pendente em processando/promocao "
                              "e a próxima recuperação restaurará o operacional")
            else:
                motivo = (repr(trava.ultimo_erro_invalidacao) if trava.ultimo_erro_invalidacao is not None
                          else "a trava já não era desta instância")
                erro.add_note("o banco operacional pode ter sido alterado e o app_meta foi desfeito: a posse foi "
                              f"abandonada, mas a trava não pôde ser apagada ({motivo}); ela expira sozinha e "
                              "só então a recuperação restaurará o operacional")
        raise
