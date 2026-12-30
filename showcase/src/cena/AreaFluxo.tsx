import { Component, lazy, Suspense, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

import { FluxoEstatico } from '../componentes/FluxoEstatico.tsx'
import { alvoNoProgresso, type IdAlvo } from './alvos.ts'
import estilos from './AreaFluxo.module.css'
import { avaliarCapacidade, modoDaUrl, registrarLentidao, type MotivoFallback } from './capacidade.ts'
import { useAbaVisivel, useMovimentoReduzido, useNaTela } from './ganchos.ts'

// import dinâmico: three e React Three Fiber ficam num arquivo à parte, baixado só aqui
const CenaFluxo = lazy(() => import('./CenaFluxo.tsx'))

/**
 * Área visual da abertura. Mostra a cena 3D quando o aparelho permite e o diagrama HTML/CSS
 * da SC.1 em todos os outros casos:
 *  - movimento reduzido (inclusive se a preferência mudar com a página aberta);
 *  - sem WebGL 2, WebGL só em software ou aparelho com poucos recursos;
 *  - quadros lentos medidos com a cena rodando (lembrado durante a sessão);
 *  - erro ao baixar ou montar a cena, ou perda do contexto WebGL;
 *  - enquanto a cena é baixada (o diagrama ocupa o lugar, sem salto de layout).
 * A cena para de desenhar fora da tela e com a aba oculta.
 *
 * A área inteira é decorativa (aria-hidden): o fluxo está completo, em HTML, na seção "Fluxo".
 *
 * Versão imersiva: com `camada` (um elemento que cobre a abertura inteira), o canvas é
 * desenhado lá, de borda a borda, e o fluxo é composto dentro desta área, que vira o "palco".
 * O diagrama estático continua aqui, no palco (enquanto a cena carrega e em todos os fallbacks).
 *
 * Controles para a narrativa da página (a cena também responde ao cursor e ao toque sozinha):
 *  - `foco`: a cena se aproxima do elemento e o diagrama o destaca;
 *  - `progresso` (0 a 1): a câmera percorre o fluxo dos CSVs ao painel, e o que ainda não foi
 *    alcançado fica apagado;
 *  - `aoSelecionar`: avisa quando a pessoa seleciona um elemento na cena;
 *  - `modoSelecao`: 'avisar' faz o clique só avisar (sem aproximar a câmera).
 */
export function AreaFluxo({
  foco = null,
  progresso = null,
  aoSelecionar,
  modoSelecao,
  camada = null,
}: {
  modoSelecao?: 'aproximar' | 'avisar'
  camada?: HTMLElement | null
  foco?: IdAlvo | null
  progresso?: number | null
  aoSelecionar?: (alvo: IdAlvo | null) => void
}) {
  const area = useRef<HTMLDivElement>(null)
  const reduzido = useMovimentoReduzido()
  const abaVisivel = useAbaVisivel()
  const { naTela, jaApareceu } = useNaTela(area, '120px')
  const [modo] = useState(modoDaUrl)
  const [motivoInicial] = useState(() => avaliarCapacidade(modo))
  const [falha, setFalha] = useState<MotivoFallback | null>(null)
  // na versão imersiva, o diagrama ocupa o palco até o primeiro quadro da cena
  const [cenaPronta, setCenaPronta] = useState(false)

  // a primeira falha prevalece: uma consequência dela (ex.: o contexto liberado ao trocar a
  // cena pelo diagrama) não substitui a causa
  const falhar = (novo: MotivoFallback) => setFalha((atual) => atual ?? novo)
  const motivo = falha ?? motivoInicial
  const usar3D = !reduzido && motivo === null
  // no diagrama, a narrativa destaca o elemento atual
  const estatico = <FluxoEstatico foco={foco ?? alvoNoProgresso(progresso)} />

  return (
    <div
      ref={area}
      className={estilos.area}
      aria-hidden="true"
      data-testid="area-fluxo"
      data-modo={usar3D ? '3d' : 'estatico'}
      data-motivo={reduzido ? 'movimento_reduzido' : (motivo ?? '')}
      data-foco={foco ?? ''}
      data-progresso={progresso ?? ''}
      data-camada={camada ? '' : undefined}
    >
      {usar3D && jaApareceu ? (
        camada ? (
          <>
            {!cenaPronta && estatico}
            {createPortal(cena(null), camada)}
          </>
        ) : (
          cena(estatico)
        )
      ) : (
        estatico
      )}
    </div>
  )

  function cena(alternativa: ReactNode) {
    return (
      <LimiteDeErro alternativa={alternativa} aoFalhar={() => falhar('erro_na_cena')}>
        <Suspense fallback={alternativa}>
          <CenaFluxo
            ativa={naTela && abaVisivel}
            palco={camada ? area : undefined}
            aoFicarPronta={() => setCenaPronta(true)}
            foco={foco}
            progresso={progresso}
            aoSelecionar={aoSelecionar}
            modoSelecao={modoSelecao}
            ignorarDesempenho={modo === 'forcar_3d'}
            aoFicarLenta={() => {
              registrarLentidao()
              falhar('desempenho_baixo')
            }}
            aoPerderContexto={() => falhar('erro_na_cena')}
          />
        </Suspense>
      </LimiteDeErro>
    )
  }
}

interface PropsLimite {
  alternativa: ReactNode
  aoFalhar: () => void
  children: ReactNode
}

/** Qualquer erro da cena (download do arquivo, WebGL, three) vira o diagrama estático. */
class LimiteDeErro extends Component<PropsLimite, { falhou: boolean }> {
  state = { falhou: false }

  static getDerivedStateFromError() {
    return { falhou: true }
  }

  componentDidCatch() {
    this.props.aoFalhar()
  }

  render() {
    return this.state.falhou ? this.props.alternativa : this.props.children
  }
}
