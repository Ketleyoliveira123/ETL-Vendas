import { Link, useParams } from 'react-router'

import { api } from '../api/client'
import type { Execucao as DadosExecucao } from '../api/tipos'
import { Aviso } from '../componentes/estrutura/Aviso'
import { Botao } from '../componentes/estrutura/Botao'
import { CabecalhoPagina } from '../componentes/estrutura/CabecalhoPagina'
import { ContagemRegressiva } from '../componentes/estrutura/ContagemRegressiva'
import { Contagens } from '../componentes/estrutura/Contagens'
import { Secao } from '../componentes/estrutura/Secao'
import { Selo } from '../componentes/estrutura/Selo'
import { Etapas } from '../componentes/execucao/Etapas'
import { useRequisicao } from '../hooks/useRequisicao'
import { formatarDataHora, formatarHora } from '../util/formatacao'
import { situacaoDaOperacao } from './carga/situacaoOperacao'
import {
  etapasDaExecucao,
  intervaloDeAcompanhamento,
  naoEncontrada,
  resumoDaExecucao,
} from './execucao/situacaoExecucao'
import estilos from './paginas.module.css'

/** Tentativas automáticas seguidas quando a API pede espera (`Retry-After`). */
const MAX_TENTATIVAS_AUTO = 12

/**
 * Depois de uma falha, o próximo passo é um novo upload (um upload tem no máximo uma
 * execução). Exceção: quando a restauração não foi confirmada, a orientação é verificar
 * manualmente antes de qualquer nova carga, então a tela não sugere enviar de novo.
 */
function podeEnviarDeNovo(execucao: DadosExecucao): boolean {
  return execucao.estado === 'falhou' && execucao.codigo_erro !== 'falha_tecnica_intervencao_manual'
}

function DetalhesExecucao({ execucao }: { execucao: DadosExecucao }) {
  const resumo = resumoDaExecucao(execucao)
  return (
    <>
      {/* key pelo tom: ao virar falha, o aviso entra como um alerta novo (é anunciado);
          trocar só o role de um elemento existente não é anunciado com segurança */}
      <Aviso
        key={resumo.aviso.tom}
        tom={resumo.aviso.tom}
        titulo={resumo.aviso.titulo}
        acoes={
          execucao.estado === 'concluida' ? (
            <Link to="/painel" className={estilos.linkAcao}>
              Ver o painel atualizado
            </Link>
          ) : podeEnviarDeNovo(execucao) ? (
            <Link to="/carga" className={estilos.linkAcao}>
              Enviar novos arquivos
            </Link>
          ) : undefined
        }
      >
        <p>{resumo.aviso.texto}</p>
      </Aviso>

      <Secao titulo="Etapas">
        <Etapas etapas={etapasDaExecucao(execucao)} />
      </Secao>

      <Secao titulo="Linhas">
        <Contagens
          rotulo="Contagens da execução"
          itens={[
            { rotulo: 'Lidas', valor: execucao.lidas },
            { rotulo: 'Aprovadas', valor: execucao.aprovadas },
            { rotulo: 'Rejeitadas', valor: execucao.rejeitadas },
            { rotulo: 'Integradas', valor: execucao.integradas },
            { rotulo: 'Carregadas', valor: execucao.carregadas },
          ]}
        />
        {execucao.lidas === undefined && (
          <p className={estilos.nota}>As contagens aparecem quando a execução as registra.</p>
        )}
      </Secao>

      <Secao titulo="Registro">
        <dl className={estilos.registro}>
          <div>
            <dt>Iniciada em</dt>
            <dd>{formatarDataHora(execucao.iniciado_em)}</dd>
          </div>
          <div>
            <dt>Última atualização</dt>
            <dd>{formatarDataHora(execucao.atualizado_em)}</dd>
          </div>
          {execucao.finalizado_em && (
            <div>
              <dt>Finalizada em</dt>
              <dd>{formatarDataHora(execucao.finalizado_em)}</dd>
            </div>
          )}
          <div>
            <dt>Upload</dt>
            <dd>
              <Link to={`/carga?upload=${encodeURIComponent(execucao.upload_id)}`}>
                <code className={estilos.identificador}>{execucao.upload_id}</code>
              </Link>
            </dd>
          </div>
        </dl>
      </Secao>
    </>
  )
}

export function Execucao() {
  const { execucaoId = '' } = useParams()
  const { estado, anterior, erroAnterior, tentativaEm, recarregar } = useRequisicao(
    `execucao:${execucaoId}`,
    (sinal) => api.obterExecucao(execucaoId, sinal),
    { maxTentativasAuto: MAX_TENTATIVAS_AUTO, proximaBuscaEmMs: intervaloDeAcompanhamento },
  )

  const atual = estado.fase === 'sucesso' ? { dados: estado.dados, obtidoEm: estado.obtidoEm } : anterior
  // durante a nova consulta depois de uma falha, o aviso da falha continua na tela
  const erro = estado.fase === 'erro' ? estado.erro : erroAnterior
  const ausente = erro !== null && naoEncontrada(erro)
  const exibida = ausente ? null : atual

  return (
    <>
      <CabecalhoPagina
        titulo="Execução"
        descricao={
          <>
            Identificador: <code className={estilos.identificador}>{execucaoId}</code>
          </>
        }
        acoes={exibida ? <Selo {...resumoDaExecucao(exibida.dados).selo} /> : undefined}
      />

      <div className={estilos.corpoPainel}>
        {estado.fase === 'carregando' && !exibida && erro === null && (
          <p className={estilos.carregando} role="status" aria-busy="true">
            Carregando execução…
          </p>
        )}

        {ausente && (
          <Aviso
            tom="erro"
            titulo="Execução não encontrada"
            acoes={
              <Link to="/carga" className={estilos.linkAcao}>
                Ir para Carga de dados
              </Link>
            }
          >
            <p>Não existe execução com este identificador.</p>
          </Aviso>
        )}

        {erro !== null && !ausente && (
          <AvisoFalhaConsulta
            erro={erro}
            tentativaEm={tentativaEm}
            consultando={estado.fase === 'carregando'}
            exibindoDe={exibida ? exibida.obtidoEm : null}
            aoTentar={recarregar}
          />
        )}

        {exibida && <DetalhesExecucao execucao={exibida.dados} />}
      </div>
    </>
  )
}

function AvisoFalhaConsulta({
  erro,
  tentativaEm,
  consultando,
  exibindoDe,
  aoTentar,
}: {
  erro: unknown
  tentativaEm: number | null
  consultando: boolean
  exibindoDe: number | null
  aoTentar: () => void
}) {
  const situacao = situacaoDaOperacao(erro)
  return (
    <Aviso
      tom={exibindoDe !== null ? 'alerta' : situacao.tom}
      titulo={exibindoDe !== null ? 'Não foi possível atualizar a execução' : situacao.titulo}
      acoes={
        <Botao onClick={aoTentar} disabled={consultando}>
          {tentativaEm !== null ? 'Tentar agora' : 'Tentar novamente'}
        </Botao>
      }
    >
      <p>{situacao.texto}</p>
      {exibindoDe !== null && <p>Exibindo o estado consultado às {formatarHora(exibindoDe)}.</p>}
      {consultando ? (
        <p>Consultando novamente…</p>
      ) : (
        tentativaEm !== null && (
          <p>
            <ContagemRegressiva key={tentativaEm} ate={tentativaEm} />
          </p>
        )
      )}
    </Aviso>
  )
}
