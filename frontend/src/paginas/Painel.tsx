import { Link } from 'react-router'

import { api } from '../api/client'
import type { FaturamentoCidade, ProdutoVendido } from '../api/tipos'
import { Aviso } from '../componentes/estrutura/Aviso'
import { Botao } from '../componentes/estrutura/Botao'
import { CabecalhoPagina } from '../componentes/estrutura/CabecalhoPagina'
import { ContagemRegressiva } from '../componentes/estrutura/ContagemRegressiva'
import { Secao } from '../componentes/estrutura/Secao'
import { BarrasHorizontais, type ItemBarra } from '../componentes/painel/BarrasHorizontais'
import { Indicador } from '../componentes/painel/Indicador'
import { useRequisicao } from '../hooks/useRequisicao'
import { formatarHora, formatarInteiro, formatarMoeda } from '../util/formatacao'
import { lerPainel, ordenarParaExibicao, type DadosPainel } from './painel/dadosPainel'
import { situacaoDoErro, type Situacao } from './painel/situacaoPainel'
import estilos from './paginas.module.css'

/**
 * Tentativas automáticas seguidas quando a API pede espera (`Retry-After`), por exemplo
 * durante uma promoção. Com o `Retry-After: 5` da API, cobre cerca de 1 minuto; depois,
 * só pelo botão.
 */
export const MAX_TENTATIVAS_AUTO = 12

const buscarPainel = (sinal: AbortSignal) => api.painel(sinal).then(lerPainel)

function itensCidades(itens: FaturamentoCidade[]): ItemBarra[] {
  return ordenarParaExibicao(itens, (c) => c.faturamento_total, (c) => c.cidade).map(({ item }) => ({
    chave: item.cidade,
    rotulo: item.cidade,
    valor: item.faturamento_total,
    valorFormatado: formatarMoeda(item.faturamento_total),
  }))
}

function itensProdutos(itens: ProdutoVendido[]): ItemBarra[] {
  return ordenarParaExibicao(itens, (p) => p.total_vendido, (p) => p.nome_produto).map(({ item, posicao }) => ({
    chave: item.nome_produto,
    rotulo: item.nome_produto,
    valor: item.total_vendido,
    valorFormatado: `${formatarInteiro(item.total_vendido)} un.`,
    posicao,
  }))
}

function ConteudoPainel({ dados, atualizando }: { dados: DadosPainel; atualizando: boolean }) {
  return (
    <div className={estilos.painel} aria-busy={atualizando}>
      <dl className={estilos.indicadores}>
        <Indicador titulo={dados.totalVendas.titulo} valor={formatarInteiro(dados.totalVendas.valor)} />
        <Indicador titulo={dados.faturamentoTotal.titulo} valor={formatarMoeda(dados.faturamentoTotal.valor)} />
      </dl>
      <div className={estilos.graficos}>
        <Secao titulo={dados.faturamentoPorCidade.titulo}>
          <BarrasHorizontais
            rotulo={dados.faturamentoPorCidade.titulo}
            itens={itensCidades(dados.faturamentoPorCidade.itens)}
            vazio="Nenhuma venda registrada no banco operacional."
          />
        </Secao>
        <Secao titulo={dados.produtosMaisVendidos.titulo}>
          <BarrasHorizontais
            rotulo={dados.produtosMaisVendidos.titulo}
            itens={itensProdutos(dados.produtosMaisVendidos.itens)}
            ranking
            vazio="Nenhuma venda registrada no banco operacional."
          />
        </Secao>
      </div>
    </div>
  )
}

const TOM = { sem_dados: 'info', temporaria: 'alerta', erro: 'erro' } as const

function AvisoDoPainel({
  situacao,
  tentativaEm,
  consultando,
  exibindoDe,
  aoTentar,
}: {
  situacao: Situacao
  /** Instante da nova tentativa automática agendada; `null` = nenhuma. */
  tentativaEm: number | null
  /** Uma nova consulta está em curso: o aviso fica, sem sumir e reaparecer. */
  consultando: boolean
  exibindoDe: number | null
  aoTentar: () => void
}) {
  const acoes =
    situacao.tipo === 'sem_dados' ? (
      <>
        <Link to="/carga" className={estilos.linkAcao}>
          Ir para Carga de dados
        </Link>
        <Botao onClick={aoTentar} disabled={consultando}>
          Verificar novamente
        </Botao>
      </>
    ) : (
      <Botao onClick={aoTentar} disabled={consultando}>
        {tentativaEm !== null ? 'Tentar agora' : 'Tentar novamente'}
      </Botao>
    )

  return (
    <Aviso tom={TOM[situacao.tipo]} titulo={situacao.titulo} acoes={acoes}>
      <p>{situacao.texto}</p>
      {consultando ? (
        <p>Consultando novamente…</p>
      ) : (
        situacao.tipo === 'temporaria' && (
          <p>
            {tentativaEm !== null ? (
              <ContagemRegressiva key={tentativaEm} ate={tentativaEm} />
            ) : (
              'As tentativas automáticas se esgotaram.'
            )}
          </p>
        )
      )}
      {exibindoDe !== null && <p>Exibindo a consulta das {formatarHora(exibindoDe)}, anterior a esta falha.</p>}
    </Aviso>
  )
}

export function Painel() {
  const { estado, anterior, erroAnterior, tentativaEm, recarregar } = useRequisicao('painel', buscarPainel, {
    maxTentativasAuto: MAX_TENTATIVAS_AUTO,
  })

  const carregando = estado.fase === 'carregando'
  // durante uma nova consulta depois de uma falha, o aviso da falha continua na tela
  const erro = estado.fase === 'erro' ? estado.erro : erroAnterior
  const situacao = erro !== null ? situacaoDoErro(erro) : null
  const atual = estado.fase === 'sucesso' ? { dados: estado.dados, obtidoEm: estado.obtidoEm } : anterior
  // sem banco operacional, dados antigos não representam o estado atual: não exibir
  const exibido = situacao?.tipo === 'sem_dados' ? null : atual

  return (
    <>
      <CabecalhoPagina
        titulo="Painel"
        descricao="Indicadores de vendas calculados pelas consultas analíticas sobre o banco operacional."
        acoes={
          <div className={estilos.acoesPainel}>
            <span className={estilos.consultadoEm} role="status">
              {carregando && exibido ? 'Atualizando…' : exibido ? `Consultado às ${formatarHora(exibido.obtidoEm)}` : ''}
            </span>
            <Botao onClick={recarregar} disabled={carregando}>
              Atualizar
            </Botao>
          </div>
        }
      />

      <div className={estilos.corpoPainel}>
        {carregando && !exibido && !situacao && (
          <p className={estilos.carregando} role="status" aria-busy="true">
            Carregando painel…
          </p>
        )}

        {situacao && (
          <AvisoDoPainel
            situacao={situacao}
            tentativaEm={tentativaEm}
            consultando={carregando}
            exibindoDe={exibido ? exibido.obtidoEm : null}
            aoTentar={recarregar}
          />
        )}

        {exibido && <ConteudoPainel dados={exibido.dados} atualizando={carregando} />}
      </div>
    </>
  )
}
