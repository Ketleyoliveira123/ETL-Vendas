import { Aviso } from '../componentes/estrutura/Aviso'
import { Botao } from '../componentes/estrutura/Botao'
import { CabecalhoPagina } from '../componentes/estrutura/CabecalhoPagina'
import { Secao } from '../componentes/estrutura/Secao'
import { Selo } from '../componentes/estrutura/Selo'
import { ListaVerificacoes } from '../componentes/saude/ListaVerificacoes'
import saude from '../componentes/saude/saude.module.css'
import { useRequisicao } from '../hooks/useRequisicao'
import { formatarHora } from '../util/formatacao'
import { situacaoDaOperacao } from './carga/situacaoOperacao'
import estilos from './paginas.module.css'
import { buscarSituacao, INTERVALO_SAUDE_MS, proximaConsultaSaude, type SituacaoSaude } from './saude/dadosSaude'
import { resumoDaProntidao, seloDoPing } from './saude/situacaoSaude'

function Conteudo({ situacao }: { situacao: SituacaoSaude }) {
  const resumo = resumoDaProntidao(situacao.prontidao)
  const { ping, prontidao } = situacao
  return (
    <>
      {/* key pelo tom: uma mudança de estado entra como aviso novo e é anunciada */}
      <Aviso key={resumo.aviso.tom} tom={resumo.aviso.tom} titulo={resumo.aviso.titulo}>
        <p>{resumo.aviso.texto}</p>
        {resumo.aviso.orientacao && <p>{resumo.aviso.orientacao}</p>}
      </Aviso>

      <Secao titulo="Disponibilidade">
        <dl className={saude.disponibilidade}>
          <div className={saude.itemDisponibilidade}>
            <dt>Processo da API</dt>
            <dd>
              <Selo {...seloDoPing(ping)} />
              {!ping.ok && <span>{situacaoDaOperacao(ping.erro).titulo}</span>}
            </dd>
          </div>
          <div className={saude.itemDisponibilidade}>
            <dt>Versão</dt>
            <dd>{ping.ok ? <code className={saude.versao}>{ping.dados.versao}</code> : 'Não informada'}</dd>
          </div>
          <div className={saude.itemDisponibilidade}>
            <dt>Prontidão para consultas</dt>
            <dd>
              <Selo {...resumo.selo} />
            </dd>
          </div>
        </dl>
      </Secao>

      <Secao titulo="Verificações">
        {prontidao.ok ? (
          <ListaVerificacoes verificacoes={prontidao.dados.verificacoes} />
        ) : (
          <p className={estilos.nota}>
            As verificações não puderam ser consultadas nesta rodada; nenhuma é dada como aprovada.
          </p>
        )}
      </Secao>
    </>
  )
}

export function Saude() {
  const { estado, anterior, recarregar } = useRequisicao('saude', buscarSituacao, {
    proximaBuscaEmMs: proximaConsultaSaude,
  })
  const carregando = estado.fase === 'carregando'
  const atual = estado.fase === 'sucesso' ? { dados: estado.dados, obtidoEm: estado.obtidoEm } : anterior

  return (
    <>
      <CabecalhoPagina
        titulo="Saúde"
        descricao="Prontidão do serviço para atender consultas agora. Não indica que o processo deve ser reiniciado."
        acoes={
          <div className={estilos.acoesPainel}>
            {/* sem região viva: a atualização a cada 10 s não deve ser anunciada */}
            <span className={estilos.consultadoEm}>
              {carregando && atual ? 'Atualizando…' : atual ? `Consultado às ${formatarHora(atual.obtidoEm)}` : ''}
            </span>
            <Botao onClick={recarregar} disabled={carregando}>
              Atualizar
            </Botao>
          </div>
        }
      />

      <div className={estilos.corpoPainel}>
        {carregando && !atual && (
          <p className={estilos.carregando} role="status" aria-busy="true">
            Consultando a saúde…
          </p>
        )}

        {estado.fase === 'erro' && (
          <Aviso tom="erro" titulo="Não foi possível consultar a saúde" acoes={<Botao onClick={recarregar}>Tentar novamente</Botao>}>
            <p>{situacaoDaOperacao(estado.erro).texto}</p>
          </Aviso>
        )}

        {atual && <Conteudo situacao={atual.dados} />}

        {atual && (
          <p className={estilos.nota}>
            Atualiza sozinha a cada {INTERVALO_SAUDE_MS / 1000} segundos enquanto esta página está aberta.
          </p>
        )}
      </div>
    </>
  )
}
