"""Alvos dos processos-filho dos testes de upload (P4.3.4).

Mesmas regras de tests/auxiliares_concorrencia.py:
- filhos criados com `spawn`; recebem só valores primitivos e objetos de sincronização;
- removem `SALESFLOW_DATA_DIR` do próprio ambiente antes de importar a API;
- cada filho tem a SUA fila; quem termina normalmente envia "fim" no `finally`;
  filhos mortos de propósito (`os._exit`) são verificados pelo `exitcode`;
- toda espera tem timeout.

Este módulo não importa FastAPI e não toca em nenhum diretório real: só no
`data_dir` temporário recebido do pai.
"""
import io
import os
import traceback
from contextlib import contextmanager
from pathlib import Path

ESPERA_MAXIMA = 30.0
CODIGO_MORTE = 77          # exitcode dos filhos mortos de propósito


def _preparar(data_dir):
    os.environ.pop("SALESFLOW_DATA_DIR", None)
    from api.config import Settings

    return Settings.para_diretorio(Path(data_dir))


def conteudos(marca):
    """Três CSVs pequenos e distintos por `marca` (para provar que nada foi trocado)."""
    return {
        "vendas": f"id_venda,id_cliente,id_produto,quantidade,preco_unitario,data_venda\n1,1,1,1,1.0,2026-01-01\n# {marca}\n".encode(),
        "clientes": f"id_cliente,nome,cidade,estado\n1,Ana,Rio,RJ\n# {marca}\n".encode(),
        "produtos": f"id_produto,nome_produto,categoria,preco_referencia\n1,X,Y,1.0\n# {marca}\n".encode(),
    }


def recebidos(marca):
    from api.upload import ArquivoRecebido

    return [ArquivoRecebido(t, f"{t}.csv", io.BytesIO(c)) for t, c in conteudos(marca).items()]


def filho_grava_varios(nome, data_dir, fila, largada, quantidade):
    """Espera a largada (barreira) e grava `quantidade` uploads; envia cada resultado."""
    resultados, erro = [], None
    try:
        settings = _preparar(data_dir)
        from api.upload import gravar_upload

        largada.wait(timeout=ESPERA_MAXIMA)
        for i in range(quantidade):
            marca = f"{nome}-{os.getpid()}-{i}"
            gravado = gravar_upload(settings, recebidos(marca))
            resultados.append({"id": gravado.upload.id, "marca": marca,
                               "sha": {a.tipo: a.sha256 for a in gravado.arquivos}})
    except BaseException as excecao:  # noqa: BLE001 — o pai precisa saber de qualquer erro
        erro = {"tipo": type(excecao).__name__, "mensagem": str(excecao), "traceback": traceback.format_exc()}
    finally:
        fila.put({"processo": nome, "evento": "fim", "resultados": resultados, "erro": erro})


def filho_morre_em(data_dir, ponto, fila):
    """Grava um upload e morre (`os._exit`) no `ponto` indicado. Nunca envia "fim".

    Antes de morrer, envia o id (quando já conhecido) para o pai conferir o que sobrou.
    """
    settings = _preparar(data_dir)
    import api.meta.repositorio as repositorio
    from api import upload

    def morrer(upload_id=None):
        fila.put({"evento": "morrendo", "ponto": ponto, "upload_id": upload_id})
        # put() é assíncrono (thread alimentadora): sem isto, os._exit perde a mensagem
        fila.close()
        fila.join_thread()
        os._exit(CODIGO_MORTE)

    arquivos = recebidos(f"morte-{ponto}")

    if ponto == "copia":
        class LeitorQueMorre:
            def __init__(self):
                self._dados = io.BytesIO(b"id,valor\n" + b"1,2\n" * 1000)

            def read(self, n):
                bloco = self._dados.read(n)
                if self._dados.tell() > 2000:
                    morrer()
                return bloco

        arquivos[1] = upload.ArquivoRecebido("clientes", "clientes.csv", LeitorQueMorre())
        upload.gravar_upload(settings, arquivos, tamanho_bloco=1024)

    elif ponto == "fsync":
        chamadas = []
        original = upload.os.fsync

        def fsync_que_morre(fd):
            chamadas.append(fd)
            if len(chamadas) == 2:
                morrer()
            original(fd)

        upload.os.fsync = fsync_que_morre
        upload.gravar_upload(settings, arquivos)

    elif ponto == "antes_do_registro":
        upload.registrar_upload = lambda s, a, *, upload_id, timeout: morrer(upload_id)
        upload.gravar_upload(settings, arquivos)

    elif ponto == "dentro_da_transacao":
        # Depois dos INSERTs, antes do COMMIT: a transação nunca é confirmada
        transacao_real = repositorio.transacao
        visto = {}
        registrar_real = upload.registrar_upload

        def registrar_observando(s, a, *, upload_id, timeout):
            visto["id"] = upload_id
            return registrar_real(s, a, upload_id=upload_id, timeout=timeout)

        @contextmanager
        def transacao_que_morre(conn):
            with transacao_real(conn):
                yield conn
                morrer(visto.get("id"))

        repositorio.transacao = transacao_que_morre
        upload.registrar_upload = registrar_observando
        upload.gravar_upload(settings, arquivos)

    elif ponto == "depois_do_commit":
        registrar_real = upload.registrar_upload

        def registrar_e_morrer(s, a, *, upload_id, timeout):
            registrar_real(s, a, upload_id=upload_id, timeout=timeout)
            morrer(upload_id)

        upload.registrar_upload = registrar_e_morrer
        upload.gravar_upload(settings, arquivos)

    elif ponto == "na_remocao":
        # Arquivo vazio provoca a limpeza; o processo morre no meio dela
        arquivos[0] = upload.ArquivoRecebido("vendas", "vendas.csv", io.BytesIO(b""))
        upload.shutil.rmtree = lambda caminho: morrer()
        upload.gravar_upload(settings, arquivos)

    else:
        raise ValueError(ponto)

    fila.put({"evento": "nao_morreu", "ponto": ponto})
