import { useEffect, useState } from 'react'
import { Link, useBlocker, useNavigate, useSearchParams } from 'react-router'

import { api, ErroApi } from '../api/client'
import { TIPOS_ARQUIVO, type DetalheErro, type Execucao, type PreValidacao, type TipoArquivo, type Upload } from '../api/tipos'
import { ListaOcorrencias } from '../componentes/carga/ListaOcorrencias'
import { RejeicoesPorMotivo } from '../componentes/carga/RejeicoesPorMotivo'
import { SeletorArquivo } from '../componentes/carga/SeletorArquivo'
import { Aviso } from '../componentes/estrutura/Aviso'
import { Botao } from '../componentes/estrutura/Botao'
import { CabecalhoPagina } from '../componentes/estrutura/CabecalhoPagina'
import { Contagens } from '../componentes/estrutura/Contagens'
import { DialogoConfirmacao } from '../componentes/estrutura/DialogoConfirmacao'
import { Secao } from '../componentes/estrutura/Secao'
import { Selo, type TomSelo } from '../componentes/estrutura/Selo'
import { useOperacao } from '../hooks/useOperacao'
import { useRequisicao } from '../hooks/useRequisicao'
import { formatarDataHora, formatarInteiro, formatarTamanho } from '../util/formatacao'
import { conferirSelecao, ROTULO_ARQUIVO, SELECAO_VAZIA, type Selecao } from './carga/arquivos'
import { situacaoDaOperacao } from './carga/situacaoOperacao'
import { resumoDaExecucao } from './execucao/situacaoExecucao'
import carga from '../componentes/carga/carga.module.css'
import estilos from './paginas.module.css'

type Acao = 'envio' | 'pre_validacao' | 'execucao'

/** Como cada ação aparece no pedido para sair da página durante ela. */
const NOME_ACAO: Record<Acao, string> = {
  envio: 'O envio dos arquivos',
  pre_validacao: 'A pré-validação',
  execucao: 'O início da execução',
}

interface SituacaoUpload {
  upload: Upload
  /** A execução deste upload, se já existe (um upload tem no máximo uma). */
  execucao: Execucao | null
}

/** O upload e, se ele está pré-validado, a execução que ele já tiver. */
async function carregarUpload(uploadId: string, sinal: AbortSignal): Promise<SituacaoUpload> {
  const upload = await api.obterUpload(uploadId, sinal)
  if (upload.estado !== 'pre_validada') return { upload, execucao: null }
  try {
    return { upload, execucao: await api.obterExecucaoDoUpload(uploadId, sinal) }
  } catch (erro) {
    if (erro instanceof ErroApi && erro.codigo === 'execucao_nao_encontrada') return { upload, execucao: null }
    throw erro
  }
}

const SELO_UPLOAD: Record<Upload['estado'], { tom: TomSelo; texto: string }> = {
  recebida: { tom: 'neutro', texto: 'Recebido' },
  pre_validada: { tom: 'sucesso', texto: 'Pré-validado' },
  descartada: { tom: 'erro', texto: 'Descartado' },
}

const TITULO_DESCARTE: Record<string, string> = {
  pre_validacao_falhou: 'Pré-validação reprovada',
  expirada: 'Upload expirado',
  usuario: 'Upload descartado',
}

function AvisoDeErro({ erro }: { erro: unknown }) {
  const situacao = situacaoDaOperacao(erro)
  return (
    <Aviso tom={situacao.tom} titulo={situacao.titulo}>
      <p>{situacao.texto}</p>
      {situacao.orientacao && <p>{situacao.orientacao}</p>}
    </Aviso>
  )
}

export function Carga() {
  const [parametros, setParametros] = useSearchParams()
  const uploadId = parametros.get('upload')
  const navegar = useNavigate()
  const { emCurso, executar, ocupada } = useOperacao()
  const [confirmandoExecucao, setConfirmandoExecucao] = useState(false)

  // Durante uma ação, sair da página cancela a requisição e a tela deixa de acompanhar o
  // resultado: navegação interna pede confirmação; fechar ou recarregar a aba, o aviso do
  // navegador. Sem ação em andamento, nada é bloqueado.
  const bloqueio = useBlocker(() => ocupada())
  useEffect(() => {
    if (emCurso === null) {
      // a ação terminou com o pedido aberto (ex.: navegação na própria página): some o pedido
      if (bloqueio.state === 'blocked') bloqueio.reset()
      return
    }
    const aoSair = (evento: BeforeUnloadEvent) => {
      evento.preventDefault()
      evento.returnValue = '' // navegadores antigos só mostram o aviso com returnValue
    }
    window.addEventListener('beforeunload', aoSair)
    return () => window.removeEventListener('beforeunload', aoSair)
  }, [emCurso, bloqueio])

  const [selecao, setSelecao] = useState<Selecao>(SELECAO_VAZIA)
  const [erroAcao, setErroAcao] = useState<{ acao: Acao; erro: unknown } | null>(null)
  // resultados que a API só devolve na resposta da ação (o GET do upload não os traz)
  const [preValidacao, setPreValidacao] = useState<{ uploadId: string; dados: PreValidacao } | null>(null)
  const [reprovacao, setReprovacao] = useState<{ uploadId: string; detalhe: DetalheErro } | null>(null)

  const { estado, anterior, recarregar } = useRequisicao(uploadId ? `upload:${uploadId}` : null, (sinal) =>
    carregarUpload(uploadId ?? '', sinal),
  )
  const situacao = estado.fase === 'sucesso' ? estado.dados : (anterior?.dados ?? null)
  // durante uma ação ou enquanto o upload é consultado de novo, nenhuma outra ação começa
  const ocupado = emCurso !== null || (uploadId !== null && estado.fase === 'carregando')
  const conferencia = conferirSelecao(selecao)

  function escolher(tipo: TipoArquivo, arquivo: File | null) {
    setSelecao((atual) => ({ ...atual, [tipo]: arquivo }))
  }

  function novaCarga() {
    setSelecao(SELECAO_VAZIA)
    setErroAcao(null)
    setPreValidacao(null)
    setReprovacao(null)
    setParametros({})
  }

  async function enviar() {
    if (!conferencia.podeEnviar) return
    const arquivos = selecao as Record<TipoArquivo, File>
    const resultado = await executar('envio', (sinal) => api.enviarUpload(arquivos, sinal))
    if (!resultado) return
    if (!resultado.ok) return setErroAcao({ acao: 'envio', erro: resultado.erro })
    setErroAcao(null)
    setSelecao(SELECAO_VAZIA)
    setParametros({ upload: resultado.valor.id })
  }

  async function preValidar(id: string) {
    const resultado = await executar('pre_validacao', (sinal) => api.preValidar(id, sinal))
    if (!resultado) return
    if (resultado.ok) {
      setErroAcao(null)
      setPreValidacao({ uploadId: id, dados: resultado.valor })
    } else if (resultado.erro instanceof ErroApi && resultado.erro.codigo === 'pre_validacao_falhou') {
      setErroAcao(null)
      setReprovacao({ uploadId: id, detalhe: resultado.erro.detalhe })
    } else {
      setErroAcao({ acao: 'pre_validacao', erro: resultado.erro })
    }
    recarregar() // o estado do upload mudou (ou pode ter mudado): consultar de novo
  }

  async function iniciarExecucao(id: string) {
    const resultado = await executar('execucao', (sinal) => api.iniciarExecucao(id, sinal))
    if (!resultado) return
    if (resultado.ok) return navegar(`/execucoes/${encodeURIComponent(resultado.valor.id)}`)
    setErroAcao({ acao: 'execucao', erro: resultado.erro })
    recarregar() // ex.: execucao_existente ou execucao_nao_iniciada: a execução já existe
  }

  const erroDe = (acao: Acao) => (erroAcao?.acao === acao ? <AvisoDeErro erro={erroAcao.erro} /> : null)

  return (
    <>
      <CabecalhoPagina
        titulo="Carga de dados"
        descricao="Envio dos arquivos de vendas, clientes e produtos, pré-validação e execução do ETL."
        acoes={
          uploadId ? (
            <Botao onClick={novaCarga} disabled={ocupado}>
              Começar outra carga
            </Botao>
          ) : undefined
        }
      />

      <div className={estilos.corpoPainel}>
        {/* 1. Arquivos */}
        <Secao titulo="1. Arquivos">
          {!uploadId && (
            <form
              className={estilos.formulario}
              onSubmit={(evento) => {
                evento.preventDefault()
                void enviar()
              }}
            >
              <p className={estilos.nota}>
                Escolha os três arquivos .csv. Limites: 50 MiB por arquivo e 160 MiB no total.
              </p>
              <div className={estilos.seletores}>
                {TIPOS_ARQUIVO.map((tipo) => (
                  <SeletorArquivo
                    key={tipo}
                    tipo={tipo}
                    arquivo={selecao[tipo]}
                    problema={conferencia.porArquivo[tipo]}
                    desabilitado={ocupado}
                    aoEscolher={escolher}
                  />
                ))}
              </div>
              <p className={estilos.nota} aria-live="polite">
                Total: {formatarTamanho(conferencia.totalBytes)}
                {conferencia.faltando.length > 0 && ` · faltam ${conferencia.faltando.length} de 3 arquivos`}
              </p>
              {conferencia.doConjunto && <Aviso tom="erro" titulo={conferencia.doConjunto} />}
              {erroDe('envio')}
              <div>
                <Botao type="submit" variante="principal" disabled={!conferencia.podeEnviar || ocupado}>
                  {emCurso === 'envio' ? 'Enviando…' : 'Enviar arquivos'}
                </Botao>
              </div>
            </form>
          )}

          {uploadId && !situacao && estado.fase === 'carregando' && (
            <p className={estilos.carregando} role="status" aria-busy="true">
              Carregando upload…
            </p>
          )}

          {uploadId && estado.fase === 'erro' && (
            <ErroAoCarregar erro={estado.erro} aoTentar={recarregar} aoRecomecar={novaCarga} />
          )}

          {situacao && <ArquivosDoUpload upload={situacao.upload} />}
        </Secao>

        {/* 2. Pré-validação */}
        <Secao titulo="2. Pré-validação">
          {/* uma posição só: o aviso não é remontado quando o estado do upload muda */}
          {erroDe('pre_validacao')}
          {!situacao && <p className={estilos.nota}>Disponível depois do envio dos arquivos.</p>}

          {situacao?.upload.estado === 'recebida' && (
            <>
              <p className={estilos.nota}>
                Confere o conteúdo dos arquivos com as mesmas regras do ETL, sem alterar o banco operacional.
              </p>
              {emCurso === 'pre_validacao' && (
                <Aviso tom="info" titulo="Pré-validação em andamento">
                  <p>Com arquivos grandes, pode levar cerca de 1 minuto.</p>
                </Aviso>
              )}
              <div>
                <Botao variante="principal" disabled={ocupado} onClick={() => void preValidar(situacao.upload.id)}>
                  {emCurso === 'pre_validacao' ? 'Pré-validando…' : 'Pré-validar'}
                </Botao>
              </div>
            </>
          )}

          {situacao?.upload.estado === 'pre_validada' && (
            <PreValidacaoAprovada
              upload={situacao.upload}
              detalhes={preValidacao?.uploadId === situacao.upload.id ? preValidacao.dados : null}
            />
          )}

          {situacao?.upload.estado === 'descartada' && (
            <Aviso
              tom="erro"
              titulo={TITULO_DESCARTE[situacao.upload.motivo_descarte ?? ''] ?? 'Upload descartado'}
              acoes={
                <Botao variante="principal" onClick={novaCarga} disabled={ocupado}>
                  Enviar novos arquivos
                </Botao>
              }
            >
              {situacao.upload.mensagem && <p>{situacao.upload.mensagem}</p>}
              {situacao.upload.descartado_em && <p>Descartado em {formatarDataHora(situacao.upload.descartado_em)}.</p>}
              {reprovacao?.uploadId === situacao.upload.id && (
                <>
                  <ListaOcorrencias titulo="Erros de conteúdo" itens={reprovacao.detalhe.erros ?? []} />
                  <ListaOcorrencias titulo="Avisos" itens={reprovacao.detalhe.avisos ?? []} />
                </>
              )}
            </Aviso>
          )}
        </Secao>

        {/* 3. Execução */}
        <Secao titulo="3. Execução">
          {erroDe('execucao')}
          {situacao?.upload.estado === 'pre_validada' && situacao.execucao && (
            <Aviso
              tom="info"
              titulo="Este upload já tem uma execução"
              acoes={
                <Link to={`/execucoes/${encodeURIComponent(situacao.execucao.id)}`} className={estilos.linkAcao}>
                  Acompanhar a execução
                </Link>
              }
            >
              <p>
                Situação: <Selo {...resumoDaExecucao(situacao.execucao).selo} />
              </p>
              <p>Para executar de novo, envie um novo upload.</p>
            </Aviso>
          )}

          {situacao?.upload.estado === 'pre_validada' && !situacao.execucao && (
            <>
              <p className={estilos.nota}>
                Executa o ETL com estes arquivos e troca o banco operacional ao final, com backup verificado antes.
              </p>
              <div>
                <Botao variante="principal" disabled={ocupado} onClick={() => setConfirmandoExecucao(true)}>
                  {emCurso === 'execucao' ? 'Iniciando…' : 'Executar ETL'}
                </Botao>
              </div>
              {confirmandoExecucao && (
                <DialogoConfirmacao
                  titulo="Executar o ETL com este upload?"
                  rotuloConfirmar="Confirmar e executar"
                  rotuloCancelar="Cancelar"
                  aoCancelar={() => setConfirmandoExecucao(false)}
                  aoConfirmar={() => {
                    setConfirmandoExecucao(false)
                    void iniciarExecucao(situacao.upload.id)
                  }}
                >
                  <p>
                    A execução pode <strong>substituir os dados do banco operacional</strong> pelos dados deste
                    upload
                    {situacao.upload.pre_aprovadas !== undefined &&
                      ` (${formatarInteiro(situacao.upload.pre_aprovadas)} linhas aprovadas na pré-validação)`}
                    .
                  </p>
                  <ul>
                    <li>Antes da promoção (a troca do banco), o sistema prepara um backup do banco atual e o verifica.</li>
                    <li>
                      Se alguma etapa falhar, valem os mecanismos de segurança e recuperação já existentes. O resultado
                      aparece no acompanhamento da execução.
                    </li>
                  </ul>
                </DialogoConfirmacao>
              )}
            </>
          )}

          {situacao?.upload.estado !== 'pre_validada' && (
            <p className={estilos.nota}>
              {situacao?.upload.estado === 'descartada'
                ? 'Não é possível executar: este upload foi descartado.'
                : 'Disponível depois da pré-validação aprovada.'}
            </p>
          )}
        </Secao>
      </div>

      {bloqueio.state === 'blocked' && emCurso !== null && (
        <DialogoConfirmacao
          titulo="Sair durante uma operação?"
          rotuloConfirmar="Sair mesmo assim"
          rotuloCancelar="Continuar nesta página"
          aoCancelar={() => bloqueio.reset()}
          aoConfirmar={() => bloqueio.proceed()}
        >
          <p>
            {NOME_ACAO[emCurso as Acao]} ainda está em andamento. Se sair agora, esta página deixa de acompanhar a
            operação e o resultado dela pode não ser exibido.
          </p>
        </DialogoConfirmacao>
      )}
    </>
  )
}

function ArquivosDoUpload({ upload }: { upload: Upload }) {
  const arquivos = [...upload.arquivos].sort((a, b) => TIPOS_ARQUIVO.indexOf(a.tipo) - TIPOS_ARQUIVO.indexOf(b.tipo))
  return (
    <div className={estilos.formulario}>
      <p className={estilos.linhaUpload}>
        <Selo {...SELO_UPLOAD[upload.estado]} />
        <span className={estilos.nota}>Enviado em {formatarDataHora(upload.criado_em)}</span>
      </p>
      <table className={carga.tabela}>
        <caption className="somente-leitor-de-tela">Arquivos do upload</caption>
        <thead>
          <tr>
            <th scope="col">Tipo</th>
            <th scope="col">Arquivo</th>
            <th scope="col" className={carga.numero}>
              Tamanho
            </th>
          </tr>
        </thead>
        <tbody>
          {arquivos.map((a) => (
            <tr key={a.tipo}>
              <td>{ROTULO_ARQUIVO[a.tipo]}</td>
              <td className={carga.quebra}>{a.nome_original}</td>
              <td className={carga.numero}>{formatarTamanho(a.tamanho_bytes)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function PreValidacaoAprovada({ upload, detalhes }: { upload: Upload; detalhes: PreValidacao | null }) {
  return (
    <>
      <Aviso tom="sucesso" titulo="Pré-validação aprovada">
        {upload.pre_validado_em && <p>Concluída em {formatarDataHora(upload.pre_validado_em)}.</p>}
      </Aviso>
      <Contagens
        rotulo="Contagens da pré-validação"
        itens={[
          { rotulo: 'Lidas', valor: upload.pre_lidas },
          { rotulo: 'Aprovadas', valor: upload.pre_aprovadas },
          { rotulo: 'Rejeitadas', valor: upload.pre_rejeitadas },
        ]}
      />
      {detalhes ? (
        <>
          <RejeicoesPorMotivo rejeicoes={detalhes.rejeicoes_por_motivo} />
          <ListaOcorrencias titulo="Avisos" itens={detalhes.avisos} />
        </>
      ) : (
        <p className={estilos.nota}>
          As rejeições por motivo e os avisos aparecem só logo depois da pré-validação: a API não os guarda para
          consulta posterior.
        </p>
      )}
    </>
  )
}

function ErroAoCarregar({
  erro,
  aoTentar,
  aoRecomecar,
}: {
  erro: unknown
  aoTentar: () => void
  aoRecomecar: () => void
}) {
  const situacao = situacaoDaOperacao(erro)
  const naoEncontrado = erro instanceof ErroApi && erro.codigo === 'upload_nao_encontrado'
  return (
    <Aviso
      tom="erro"
      titulo={naoEncontrado ? 'Upload não encontrado' : situacao.titulo}
      acoes={
        naoEncontrado ? (
          <Botao variante="principal" onClick={aoRecomecar}>
            Começar nova carga
          </Botao>
        ) : (
          <Botao onClick={aoTentar}>Tentar novamente</Botao>
        )
      }
    >
      <p>{naoEncontrado ? 'Não existe upload com este identificador.' : situacao.texto}</p>
    </Aviso>
  )
}
