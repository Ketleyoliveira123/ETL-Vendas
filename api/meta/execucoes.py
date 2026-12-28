"""Execuções do ETL e recuperação de execuções abandonadas (app_meta.db).

Posse e fencing:
- toda escrita numa execução em andamento é feita com a `Trava` da execução
  (`operacao = 'execucao'`, `referencia = id da execução`) e passa por
  `transacao_do_dono()` ou `liberar(ao_liberar=...)`: o token é conferido DENTRO
  da transação, e o T8/T9 exigem no banco a trava que referencia a execução;
- a finalização e a liberação acontecem na mesma transação (ordem I11).

Recuperação (§6.5): roda dentro do BEGIN IMMEDIATE de quem está adquirindo a trava
(`adquirir_com_recuperacao`) ou isolada (`recuperar`). Órfã = execução `processando`
que não é a referência de uma trava VIVA de execução. Nas etapas antes da promoção,
a órfã vira `falhou`/`tecnico` preservando a etapa. Em `promocao`, exige um
restaurador (injetado pela camada da P4.5): sem ele, `RecuperacaoPendente`; se a
restauração não for concluída, `RestauracaoFalhou` (R1). Nos dois casos NADA é marcado:
a execução continua `processando`/`promocao` (o que a mantém pendente e com o backup
fora do alcance da retenção) e a próxima recuperação tenta de novo. Uma falha nunca é
gravada com `banco_restaurado = 0`. Sem restauração possível, a saída é a declaração
manual (`declarar_restauracao_manual`). Uma órfã nunca é promovida. Se a recuperação cair
no meio, a transação é desfeita e a próxima tenta de novo (idempotente).

Consulta (P5.1): `consultar_execucao` e `consultar_execucao_do_upload` leem a execução e
se ela está `interrompida` (em `processando` sem trava de execução válida que a referencie,
ou seja, à espera da recuperação) num único SELECT, sem transação de escrita.

A recuperação isolada (`recuperar`, usada na subida) recusa com `PromocaoComTravaViva`
uma execução em `promocao` ainda protegida por trava válida: não há como saber se o dono
está vivo ou morreu depois de tocar no operacional (G2).

Este módulo não conhece o banco operacional: restaurar é tarefa do restaurador.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from api.meta.conexao import agora_utc, conectar, ler_data, transacao
from api.meta.esquema import ETAPAS
from api.meta.repositorio import NaoEncontrado, TransicaoInvalida
from api.meta.trava import TravaOcupada, adquirir

__all__ = [
    "CONTAGENS",
    "Execucao",
    "ExecucaoRecuperada",
    "Restaurador",
    "RecuperacaoPendente",
    "RestauracaoFalhou",
    "PromocaoComTravaViva",
    "NaoEncontrado",
    "TransicaoInvalida",
    "criar_execucao",
    "avancar_etapa",
    "registrar_contagens",
    "registrar_backup_verificado",
    "registrar_ausencia_verificada",
    "concluir_execucao",
    "falhar_execucao",
    "concluir_na_transacao",
    "falhar_na_transacao",
    "buscar_execucao",
    "ler_execucao",
    "ConsultaExecucao",
    "consultar_execucao",
    "consultar_execucao_do_upload",
    "SituacaoOperacional",
    "situacao_do_operacional",
    "restaurar_com_verificacao",
    "recuperar_abandonadas",
    "adquirir_com_recuperacao",
    "recuperar",
    "declarar_restauracao_manual",
]

CONTAGENS = ("lidas", "aprovadas", "rejeitadas", "integradas", "carregadas")


class RecuperacaoPendente(Exception):
    """Há execução abandonada em `promocao` e nenhum restaurador: nada foi marcado (I4)."""

    def __init__(self, execucao_id):
        super().__init__(
            f"a execução {execucao_id} foi abandonada na promoção e só pode ser recuperada "
            "com restauração do banco operacional; nenhum restaurador está disponível"
        )
        self.execucao_id = execucao_id


class RestauracaoFalhou(RecuperacaoPendente):
    """A restauração necessária (execução abandonada na promoção) não foi concluída (R1).

    Nada foi gravado: a execução continua `processando`/`promocao` e a próxima
    recuperação tenta de novo. `motivo` descreve a falha (backup reprovado, erro...).
    """

    def __init__(self, execucao_id, motivo):
        Exception.__init__(
            self,
            f"a execução {execucao_id} foi abandonada na promoção e a restauração do banco operacional "
            f"não foi concluída ({motivo}). Nada foi gravado: a execução continua pendente e será "
            "recuperada numa próxima tentativa ou por declaração manual",
        )
        self.execucao_id = execucao_id
        self.motivo = motivo


class PromocaoComTravaViva(RecuperacaoPendente):
    """Recuperação isolada encontrou execução em `promocao` com trava ainda válida (G2).

    O dono pode estar promovendo agora ou ter morrido depois de tocar no operacional:
    nada é alterado e quem chamou deve tentar de novo depois de `expira_em`.
    """

    def __init__(self, execucao_id, expira_em):
        Exception.__init__(
            self,
            f"a execução {execucao_id} está na promoção com trava válida até {expira_em}: pode estar "
            "em andamento em outro processo ou ter sido interrompida; tente de novo depois desse horário",
        )
        self.execucao_id = execucao_id
        self.expira_em = expira_em


@dataclass(frozen=True)
class Execucao:
    id: str
    upload_id: str
    estado: str
    etapa: str
    iniciado_em: datetime
    atualizado_em: datetime
    finalizado_em: datetime | None
    lidas: int | None
    aprovadas: int | None
    rejeitadas: int | None
    integradas: int | None
    carregadas: int | None
    tipo_erro: str | None
    mensagem_erro: str | None
    backup_verificado_em: datetime | None
    banco_restaurado: int | None
    backup_removido_em: datetime | None
    backup_sha256: str | None   # v2 (P4.5.3); None antes do backup verificado
    ausencia_reserva: str | None   # v3 (P4.5.7); operacional ausente: identidade do arquivo reservado


@dataclass(frozen=True)
class ExecucaoRecuperada:
    execucao_id: str
    etapa: str
    banco_restaurado: int | None
    mensagem: str


class Restaurador(Protocol):
    """Contrato da restauração, implementado pela camada da P4.5.

    A recuperação chama `verificar_backup` IMEDIATAMENTE antes de `restaurar` (I6) e só
    chama `restaurar` se a verificação devolver exatamente True. `restaurar` deve
    restaurar o operacional a partir do backup da execução e conferir a integridade do
    resultado, devolvendo True só se tudo deu certo. Exceções contam como falha.
    """

    def verificar_backup(self, execucao: Execucao) -> bool: ...

    def restaurar(self, execucao: Execucao) -> bool: ...


_COLUNAS_DATA = ("iniciado_em", "atualizado_em", "finalizado_em", "backup_verificado_em",
                 "backup_removido_em")


def _execucao_da_linha(linha):
    valores = dict(linha)
    for coluna in _COLUNAS_DATA:
        if valores[coluna] is not None:
            valores[coluna] = ler_data(valores[coluna])
    return Execucao(**valores)


def ler_execucao(conn, execucao_id):
    """Lê a execução por uma conexão já aberta (ex.: dentro da seção crítica)."""
    linha = conn.execute("SELECT * FROM execucoes WHERE id = ?", (execucao_id,)).fetchone()
    if linha is None:
        raise NaoEncontrado(f"execução não encontrada: {execucao_id!r}")
    return _execucao_da_linha(linha)



def _atualizar_em_andamento(conn, execucao_id, atribuicoes, valores, condicao="", parametros=()):
    """UPDATE com CAS (`estado = 'processando'` + condição extra). 0 linhas → exceção de domínio."""
    cursor = conn.execute(
        f"UPDATE execucoes SET {atribuicoes} WHERE id = ? AND estado = 'processando' {condicao}",
        (*valores, execucao_id, *parametros),
    )
    if cursor.rowcount != 1:
        atual = ler_execucao(conn, execucao_id)
        if atual.estado != "processando":
            raise TransicaoInvalida(f"a execução {execucao_id} já está '{atual.estado}'")
        raise TransicaoInvalida(f"a execução {execucao_id} está na etapa '{atual.etapa}'")


# --- consulta --------------------------------------------------------------------------

def buscar_execucao(settings, execucao_id, *, timeout=None):
    with conectar(settings.banco_meta, **({} if timeout is None else {"timeout": timeout})) as conn:
        return ler_execucao(conn, execucao_id)


@dataclass(frozen=True)
class SituacaoOperacional:
    """O que o app_meta diz sobre o banco operacional (bloqueio R4, P4.5.5).

    - `disponivel`: nenhuma execução em `processando`/`promocao`;
    - `promocao_em_andamento`: há uma, protegida por trava de execução válida (a promoção
      pode estar escrevendo agora, ou o dono morreu e a trava ainda não expirou);
    - `recuperacao_pendente`: há uma sem trava válida (R4): o operacional pode estar
      inconsistente até a recuperação restaurar ou a resolução manual ser declarada.

    `execucao_id` é a execução que bloqueia; `expira_em` (texto do contrato), o prazo da
    trava quando em andamento.
    """
    situacao: str
    execucao_id: str | None = None
    expira_em: str | None = None


def situacao_do_operacional(settings, *, timeout=None):
    """Lê a situação do operacional SÓ no app_meta: um único SELECT, sem transação de escrita.

    Derivada do banco, a situação vale para todas as instâncias e deixa de bloquear sozinha
    quando a recuperação (subida ou próxima aquisição) conclui ou a resolução manual é
    declarada. Não tenta recuperar nada. Com o app_meta em WAL, não espera o lock de escrita
    (ex.: uma restauração em curso, que segura o BEGIN IMMEDIATE): enxerga o último estado
    confirmado, em que a execução ainda está pendente. Pendente tem precedência.
    """
    with conectar(settings.banco_meta, **({} if timeout is None else {"timeout": timeout})) as conn:
        linha = conn.execute(
            "SELECT execucoes.id, trava.expira_em FROM execucoes LEFT JOIN trava ON trava.id = 1 "
            "  AND trava.operacao = 'execucao' AND trava.referencia = execucoes.id AND trava.expira_em > ? "
            "WHERE execucoes.estado = 'processando' AND execucoes.etapa = 'promocao' "
            "ORDER BY trava.expira_em IS NOT NULL, execucoes.id LIMIT 1",
            (agora_utc(),),
        ).fetchone()
    if linha is None:
        return SituacaoOperacional("disponivel")
    if linha["expira_em"] is None:
        return SituacaoOperacional("recuperacao_pendente", linha["id"])
    return SituacaoOperacional("promocao_em_andamento", linha["id"], linha["expira_em"])


@dataclass(frozen=True)
class ConsultaExecucao:
    """Uma execução e se ela está interrompida, lidas no MESMO snapshot.

    `interrompida`: a execução está `processando` e nenhuma trava VÁLIDA de execução a
    referencia (o dono morreu ou perdeu a posse); ela espera a recuperação (subida ou
    próxima aquisição). Execuções finalizadas nunca estão interrompidas. É o mesmo critério
    de órfã da recuperação e de `situacao_do_operacional`.
    """
    execucao: Execucao
    interrompida: bool


# trava válida da execução da linha: mesmo critério de recuperar_abandonadas
_JUNCAO_TRAVA_VIVA = (
    "LEFT JOIN trava ON trava.id = 1 AND trava.operacao = 'execucao' "
    "  AND trava.referencia = execucoes.id AND trava.expira_em > ? "
)


def _consulta_da_linha(linha):
    valores = dict(linha)
    trava_viva = valores.pop("trava_viva")
    execucao = _execucao_da_linha(valores)
    return ConsultaExecucao(execucao, execucao.estado == "processando" and not trava_viva)


def consultar_execucao(settings, execucao_id, *, timeout=None):
    """Execução pelo id, com `interrompida`, num único SELECT (sem transação de escrita).

    Id inexistente ou fora do formato → `NaoEncontrado`.
    """
    with conectar(settings.banco_meta, **({} if timeout is None else {"timeout": timeout})) as conn:
        linha = conn.execute(
            "SELECT execucoes.*, trava.referencia IS NOT NULL AS trava_viva FROM execucoes "
            + _JUNCAO_TRAVA_VIVA + "WHERE execucoes.id = ?",
            (agora_utc(), execucao_id),
        ).fetchone()
    if linha is None:
        raise NaoEncontrado(f"execução não encontrada: {execucao_id!r}")
    return _consulta_da_linha(linha)


def consultar_execucao_do_upload(settings, upload_id, *, timeout=None):
    """A execução de um upload (no máximo uma, pelo UNIQUE), num único SELECT.

    Upload inexistente ou id fora do formato → `NaoEncontrado`; upload sem execução →
    None; senão, `ConsultaExecucao`. O upload e a execução vêm do mesmo snapshot.
    """
    with conectar(settings.banco_meta, **({} if timeout is None else {"timeout": timeout})) as conn:
        linha = conn.execute(
            "SELECT uploads.id AS upload_encontrado, execucoes.*, "
            "  trava.referencia IS NOT NULL AS trava_viva "
            "FROM uploads LEFT JOIN execucoes ON execucoes.upload_id = uploads.id "
            + _JUNCAO_TRAVA_VIVA + "WHERE uploads.id = ?",
            (agora_utc(), upload_id),
        ).fetchone()
    if linha is None:
        raise NaoEncontrado(f"upload não encontrado: {upload_id!r}")
    if linha["id"] is None:
        return None
    valores = dict(linha)
    del valores["upload_encontrado"]
    return _consulta_da_linha(valores)


# --- criação e atualização (dono da trava) ---------------------------------------------------

def criar_execucao(trava, upload_id):
    """Cria a execução `trava.referencia` para um upload `pre_validada`.

    Upload inexistente → `NaoEncontrado`; fora de `pre_validada` ou já executado →
    `TransicaoInvalida`. Trava de outra operação/referência e outra execução ativa são
    barradas pelo T8 e pelo índice único (`sqlite3.IntegrityError`).
    """
    with trava.transacao_do_dono() as conn:
        upload = conn.execute("SELECT estado FROM uploads WHERE id = ?", (upload_id,)).fetchone()
        if upload is None:
            raise NaoEncontrado(f"upload não encontrado: {upload_id!r}")
        if upload["estado"] != "pre_validada":
            raise TransicaoInvalida(f"o upload {upload_id} está '{upload['estado']}'; é preciso 'pre_validada'")
        if conn.execute("SELECT 1 FROM execucoes WHERE upload_id = ?", (upload_id,)).fetchone():
            raise TransicaoInvalida(f"o upload {upload_id} já tem execução")
        agora = agora_utc()
        conn.execute(
            "INSERT INTO execucoes (id, upload_id, estado, etapa, iniciado_em, atualizado_em) "
            "VALUES (?, ?, 'processando', 'limpeza', ?, ?)",
            (trava.referencia, upload_id, agora, agora),
        )
        return ler_execucao(conn, trava.referencia)


def avancar_etapa(trava, nova_etapa):
    """Avança para a etapa IMEDIATAMENTE seguinte (CAS na etapa anterior).

    `promocao` só por `registrar_backup_verificado` (CHECK 5). Saltos, retrocessos e
    repetições → `TransicaoInvalida`; o T9 continua sendo a barreira no banco.
    """
    if nova_etapa not in ETAPAS[1:-1]:
        raise ValueError(f"etapa inválida para avançar: {nova_etapa!r}; use uma de {ETAPAS[1:-1]} "
                         "(a promoção é por registrar_backup_verificado)")
    anterior = ETAPAS[ETAPAS.index(nova_etapa) - 1]
    with trava.transacao_do_dono() as conn:
        _atualizar_em_andamento(conn, trava.referencia, "etapa = ?, atualizado_em = ?",
                                (nova_etapa, agora_utc()), "AND etapa = ?", (anterior,))
        return ler_execucao(conn, trava.referencia)


def registrar_contagens(trava, **contagens):
    """Atualiza contagens na etapa atual (sem mudar de etapa). Coerência é dos CHECKs."""
    desconhecidas = set(contagens) - set(CONTAGENS)
    if not contagens or desconhecidas:
        raise ValueError(f"informe contagens entre {CONTAGENS}; desconhecidas: {sorted(desconhecidas)}")
    colunas = [c for c in CONTAGENS if c in contagens]  # nomes vêm da lista fixa, nunca do chamador
    atribuicoes = ", ".join(f"{c} = ?" for c in colunas) + ", atualizado_em = ?"
    with trava.transacao_do_dono() as conn:
        _atualizar_em_andamento(conn, trava.referencia, atribuicoes,
                                (*(contagens[c] for c in colunas), agora_utc()))
        return ler_execucao(conn, trava.referencia)


def registrar_backup_verificado(trava, *, backup_sha256):
    """backup → promocao gravando `backup_verificado_em` e `backup_sha256`, no mesmo UPDATE.

    Chamar só depois que o backup do operacional foi feito E verificado (P4.5).
    `backup_sha256` é o SHA-256 (hex minúsculo) do arquivo de backup: a referência que a
    restauração confere antes de usá-lo. O banco é a regra: fora do formato, o CHECK
    recusa; ausente, o T11 recusa (`sqlite3.IntegrityError`, nada muda).
    """
    with trava.transacao_do_dono() as conn:
        agora = agora_utc()
        _atualizar_em_andamento(conn, trava.referencia,
                                "etapa = 'promocao', backup_verificado_em = ?, backup_sha256 = ?, "
                                "atualizado_em = ?",
                                (agora, backup_sha256, agora), "AND etapa = 'backup'")
        return ler_execucao(conn, trava.referencia)


def registrar_ausencia_verificada(trava, *, ausencia_reserva):
    """backup → promocao registrando o "backup de ausência" (v3, P4.5.7), no mesmo UPDATE.

    Para a primeira execução: o operacional NÃO existia antes dela. `ausencia_reserva` é a
    identidade (`volume:índice`) do arquivo que a tentativa reservou para a promoção; a
    restauração só remove um operacional com essa identidade. Nunca junto com o hash do
    backup: o banco é a regra (CHECK e T11 recusam com `sqlite3.IntegrityError`, nada muda).
    """
    with trava.transacao_do_dono() as conn:
        agora = agora_utc()
        _atualizar_em_andamento(conn, trava.referencia,
                                "etapa = 'promocao', backup_verificado_em = ?, ausencia_reserva = ?, "
                                "atualizado_em = ?",
                                (agora, ausencia_reserva, agora), "AND etapa = 'backup'")
        return ler_execucao(conn, trava.referencia)


# --- finalização ---------------------------------------------------------------------------

def concluir_na_transacao(conn, execucao_id):
    """processando → concluida, numa transação do dono (ex.: dentro da seção crítica).

    Exige no banco: etapa `promocao`, backup verificado, todas as contagens e a trava (T9).
    """
    agora = agora_utc()
    _atualizar_em_andamento(conn, execucao_id, "estado = 'concluida', finalizado_em = ?, atualizado_em = ?",
                            (agora, agora))


def falhar_na_transacao(conn, execucao_id, *, tipo_erro, mensagem, banco_restaurado=None):
    """processando → falhou, preservando a etapa. `banco_restaurado`: None (não foi preciso
    restaurar) ou 1 (restaurado). O esquema aceita 0, mas este pacote não o grava mais:
    restauração necessária que falhou deixa a execução pendente (R1)."""
    agora = agora_utc()
    _atualizar_em_andamento(
        conn, execucao_id,
        "estado = 'falhou', finalizado_em = ?, atualizado_em = ?, tipo_erro = ?, mensagem_erro = ?, "
        "banco_restaurado = ?",
        (agora, agora, tipo_erro, mensagem, banco_restaurado),
    )


def concluir_execucao(trava):
    """Conclui a execução da trava e libera a trava na MESMA transação (I11)."""
    trava.liberar(ao_liberar=lambda conn: concluir_na_transacao(conn, trava.referencia))


def falhar_execucao(trava, *, tipo_erro, mensagem, banco_restaurado=None):
    """Marca a execução da trava como `falhou` e libera a trava na MESMA transação."""
    trava.liberar(ao_liberar=lambda conn: falhar_na_transacao(
        conn, trava.referencia, tipo_erro=tipo_erro, mensagem=mensagem, banco_restaurado=banco_restaurado))


# --- recuperação ---------------------------------------------------------------------------

def recuperar_abandonadas(conn, restaurador=None):
    """Recupera as execuções órfãs. `conn` precisa estar num BEGIN IMMEDIATE.

    Devolve a lista de `ExecucaoRecuperada`. Em `promocao` sem restaurador, gera
    `RecuperacaoPendente`; com restauração não concluída, `RestauracaoFalhou`. Nos dois
    casos quem chamou desfaz a transação: nada fica marcado e a execução continua pendente.
    """
    agora = agora_utc()
    orfas = conn.execute(
        "SELECT * FROM execucoes WHERE estado = 'processando' AND NOT EXISTS ("
        "  SELECT 1 FROM trava WHERE id = 1 AND operacao = 'execucao' "
        "  AND referencia = execucoes.id AND expira_em > ?)",
        (agora,),
    ).fetchall()

    recuperadas = []
    for linha in orfas:
        execucao = _execucao_da_linha(linha)
        if execucao.etapa != "promocao":
            restaurado = None
            mensagem = (f"execução interrompida na etapa '{execucao.etapa}': abandonada pela instância "
                        "anterior; o banco operacional não chegou a ser alterado")
        else:
            if restaurador is None:
                raise RecuperacaoPendente(execucao.id)
            restaurado, mensagem = restaurar_com_verificacao(restaurador, execucao)
            if restaurado != 1:
                raise RestauracaoFalhou(execucao.id, mensagem)
        falhar_na_transacao(conn, execucao.id, tipo_erro="tecnico", mensagem=mensagem,
                            banco_restaurado=restaurado)
        recuperadas.append(ExecucaoRecuperada(execucao.id, execucao.etapa, restaurado, mensagem))
    return recuperadas


def restaurar_com_verificacao(restaurador, execucao, prefixo="execução interrompida na promoção"):
    """I6: verifica o backup imediatamente antes de usá-lo; nunca restaura com backup reprovado.

    Devolve `(banco_restaurado, mensagem)`: 1 se restaurou; 0 se o backup foi reprovado
    ou a restauração falhou (intervenção manual). Exceções do restaurador contam como falha.
    """
    try:
        backup_ok = restaurador.verificar_backup(execucao) is True
        detalhe = "o backup foi reprovado na verificação de integridade"
    except Exception as erro:
        backup_ok, detalhe = False, f"a verificação do backup falhou: {erro!r}"
    if not backup_ok:
        return 0, f"{prefixo}; {detalhe}; banco NÃO restaurado: intervenção manual necessária"

    try:
        restaurado = restaurador.restaurar(execucao) is True
        detalhe = "a restauração não foi confirmada"
    except Exception as erro:
        restaurado, detalhe = False, f"a restauração falhou: {erro!r}"
    if not restaurado:
        return 0, f"{prefixo}; {detalhe}: intervenção manual necessária"
    return 1, f"{prefixo}; o banco operacional foi restaurado a partir do backup verificado"


def adquirir_com_recuperacao(settings, operacao, referencia, *, instancia, config=None,
                             restaurador=None, ao_adquirir=None):
    """`trava.adquirir` com a recuperação na MESMA transação, antes de entregar a posse.

    É a forma de adquirir usada pela aplicação: a nova posse só é confirmada depois que
    as órfãs foram tratadas. `RecuperacaoPendente` desfaz a aquisição inteira.
    """
    def recuperar_e_continuar(conn):
        # uma trava de execução sempre referencia uma execução NOVA: reaproveitar o id de
        # uma existente faria a nova posse "adotar" uma órfã em vez de recuperá-la
        if operacao == "execucao" and conn.execute(
                "SELECT 1 FROM execucoes WHERE id = ?", (referencia,)).fetchone():
            raise TransicaoInvalida(f"a referência {referencia} já é uma execução existente")
        recuperar_abandonadas(conn, restaurador)
        if ao_adquirir is not None:
            ao_adquirir(conn)

    return adquirir(settings, operacao, referencia, instancia=instancia, config=config,
                    ao_adquirir=recuperar_e_continuar)


def recuperar(settings, restaurador=None, *, timeout=None):
    """Recuperação isolada (ex.: na subida da aplicação), sem adquirir a trava.

    Num único BEGIN IMMEDIATE (G3):
    1. execução `processando` em `promocao` com trava VÁLIDA → `PromocaoComTravaViva`,
       sem alterar nada (G2);
    2. trata as órfãs (`RecuperacaoPendente`/`RestauracaoFalhou` desfazem tudo);
    3. apaga a trava se estiver expirada (uma trava viva nunca é tocada).
    Devolve a lista de `ExecucaoRecuperada`.
    """
    with conectar(settings.banco_meta, **({} if timeout is None else {"timeout": timeout})) as conn:
        with transacao(conn):
            viva = conn.execute(
                "SELECT execucoes.id, trava.expira_em FROM execucoes JOIN trava ON trava.id = 1 "
                "  AND trava.operacao = 'execucao' AND trava.referencia = execucoes.id "
                "WHERE execucoes.estado = 'processando' AND execucoes.etapa = 'promocao' "
                "  AND trava.expira_em > ?",
                (agora_utc(),),
            ).fetchone()
            if viva is not None:
                raise PromocaoComTravaViva(viva["id"], viva["expira_em"])
            recuperadas = recuperar_abandonadas(conn, restaurador)
            conn.execute("DELETE FROM trava WHERE id = 1 AND expira_em <= ?", (agora_utc(),))
        return recuperadas


# --- resolução manual (R2) -------------------------------------------------------------------

def declarar_restauracao_manual(settings, execucao_id, *, responsavel, descricao, timeout=None):
    """Resolve, por declaração HUMANA, uma execução abandonada na promoção (R2).

    Para quando a restauração automática não é possível (ex.: backup irrecuperável) e o
    banco operacional foi recuperado por outro meio. A aplicação não restaura nem verifica
    nada: `banco_restaurado = 1` registra a declaração, e a mensagem diz isso explicitamente.

    Exige, numa única transação: `responsavel` e `descricao` não vazios; a execução
    `processando` em `promocao`; nenhuma trava válida (ninguém operando). Apaga a trava
    expirada que sobrou. Repetir a declaração gera `TransicaoInvalida` (a execução já está
    finalizada) sem alterar nada. Devolve a `Execucao` como ficou gravada.
    """
    for nome, valor in (("responsavel", responsavel), ("descricao", descricao)):
        if not isinstance(valor, str) or not valor.strip():
            raise ValueError(f"{nome} é obrigatório e não pode ser vazio")
    responsavel, descricao = responsavel.strip(), descricao.strip()

    with conectar(settings.banco_meta, **({} if timeout is None else {"timeout": timeout})) as conn:
        with transacao(conn):
            agora = agora_utc()
            execucao = ler_execucao(conn, execucao_id)
            if (execucao.estado, execucao.etapa) != ("processando", "promocao"):
                raise TransicaoInvalida(
                    f"a declaração manual só vale para execução pendente em processando/promocao; "
                    f"a execução {execucao_id} está {execucao.estado}/{execucao.etapa}")
            viva = conn.execute(
                "SELECT operacao, referencia, expira_em FROM trava WHERE id = 1 AND expira_em > ?", (agora,)
            ).fetchone()
            if viva is not None:
                raise TravaOcupada(
                    f"há uma trava válida ('{viva['operacao']}') até {viva['expira_em']}: a declaração "
                    "manual exige que nenhuma operação esteja em andamento",
                    {"operacao": viva["operacao"], "referencia": viva["referencia"], "expira_em": viva["expira_em"]},
                )
            mensagem = (
                f"RESOLUÇÃO MANUAL declarada por {responsavel} em {agora}: {descricao}. A execução foi "
                "abandonada na promoção e a restauração automática não foi concluída; a aplicação NÃO "
                "restaurou nem verificou o banco operacional: banco_restaurado = 1 registra apenas a "
                "declaração humana de que ele foi recuperado por outro meio"
            )
            falhar_na_transacao(conn, execucao_id, tipo_erro="tecnico", mensagem=mensagem, banco_restaurado=1)
            conn.execute("DELETE FROM trava WHERE id = 1 AND expira_em <= ?", (agora,))
            resolvida = ler_execucao(conn, execucao_id)
        return resolvida
