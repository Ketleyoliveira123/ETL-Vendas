/**
 * Cena 3D interativa do fluxo (Three.js + React Three Fiber). Carregada sob demanda por
 * AreaFluxo: nada aqui entra no pacote principal.
 *
 * Interação (regras em interacao.ts, testadas sem WebGL):
 *  - cursor sobre os CSVs, uma etapa, o cofre do backup ou o painel: o elemento acende e
 *    cresce um pouco, o rótulo se destaca e um cartão mostra o que ele faz;
 *  - clique ou toque: a câmera se aproxima do elemento; clicar de novo, clicar no vazio ou
 *    Esc volta para a cena inteira;
 *  - a câmera acompanha o cursor de leve (paralaxe): desliza alguns pixels e muda um pouco
 *    o ângulo, o que revela a profundidade entre trilhos, portais e blocos;
 *  - no toque não há "passar por cima": o toque seleciona e mostra o cartão.
 * Controles vindos de fora (para a narrativa da página): `foco` e `progresso`.
 *
 * Versão imersiva: com `palco`, o canvas cobre a abertura inteira e o fluxo é composto dentro
 * do palco (centro de projeção deslocado com setViewOffset). Uma poeira de dados em
 * profundidade ocupa o resto do espaço.
 *
 * Custo controlado:
 *  - DPR limitado a 1,5;
 *  - blocos, partículas do backup e poeira desenhados por instancing (uma chamada de desenho cada);
 *  - áreas de toque invisíveis (não são desenhadas, só testadas pelo raio do cursor);
 *  - sem pós-processamento: o brilho vem de materiais emissivos e de halos aditivos;
 *  - o laço de quadros para (frameloop "never") fora da tela ou com a aba oculta;
 *  - um monitor de quadros troca a cena pelo diagrama estático se o aparelho não aguentar.
 *
 * O canvas é decorativo: todo o conteúdo está em HTML na seção "Fluxo".
 */
import { Canvas, useFrame, type ThreeEvent } from '@react-three/fiber'
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type RefObject } from 'react'
import {
  AdditiveBlending,
  BoxGeometry,
  CatmullRomCurve3,
  EdgesGeometry,
  type Group,
  type Fog,
  type InstancedMesh,
  type LineBasicMaterial,
  type MeshBasicMaterial,
  type MeshStandardMaterial,
  Object3D,
  type PerspectiveCamera,
  Quaternion,
  TubeGeometry,
  Vector3,
} from 'three'

import type { Topico } from '../conteudo/tipos.ts'
import { useIdioma } from '../idioma/useIdioma.ts'
import { ORDEM_ALVOS, type IdAlvo } from './alvos.ts'
import { MonitorQuadros } from './capacidade.ts'
import estilos from './CenaFluxo.module.css'
import {
  afastar,
  calcularPalco,
  CAMPO_DE_VISAO,
  DESLOCAMENTO_X,
  enquadrar,
  enquadrarProgresso,
  FOLGA_ROTULO,
  FOLGA_ROTULO_IMERSIVA,
  novoEnquadramento,
  suavizar,
  type Retangulo,
} from './enquadramento.ts'
import {
  alvoDoCartao,
  alvoEnquadrado,
  aproximar,
  deslocamentoParalaxe,
  escalaDaLuz,
  faixa,
  INTERACAO_INICIAL,
  ladoDoCartao,
  LUZ,
  ponteiroNormalizado,
  realceDe,
  reduzirInteracao,
  type AcaoInteracao,
  type EstadoInteracao,
  type Realce,
} from './interacao.ts'
import {
  aleatorioComSemente,
  avancar,
  BARRAS,
  blocosNoPortal,
  calcularVisual,
  criarBlocos,
  CURVA_BACKUP,
  CURVA_PRINCIPAL,
  CURVAS_FAIXAS,
  FAIXAS_X,
  faseDoBloco,
  novoEstadoVisual,
  PORTAIS,
  POSICAO_COFRE,
  quantidadeDeBlocos,
  VELOCIDADE,
  Y_BASE_BARRAS,
  Y_CSV,
  type Bloco,
} from './simulacao.ts'

export interface PropsCena {
  /** false: o laço de quadros para (fora da tela ou aba oculta) */
  ativa: boolean
  /** elemento em foco vindo de fora: a câmera se aproxima dele; null mostra a cena inteira */
  foco: IdAlvo | null
  /** progresso da narrativa (0 nos CSVs, 1 no painel); null: sem narrativa */
  progresso: number | null
  /** true: não troca a cena pelo diagrama quando os quadros ficam lentos (?cena=3d) */
  ignorarDesempenho: boolean
  /** avisa quando a pessoa seleciona (ou desfaz a seleção de) um elemento na cena */
  aoSelecionar?: (alvo: IdAlvo | null) => void
  /**
   * 'aproximar' (padrão): o clique seleciona e a câmera se aproxima.
   * 'avisar': o clique só chama aoSelecionar (a narrativa leva ao passo do elemento).
   */
  modoSelecao?: 'aproximar' | 'avisar'
  /** versão imersiva: elemento onde o fluxo é composto (o canvas ocupa o contêiner inteiro) */
  palco?: RefObject<HTMLElement | null>
  /** chamado quando o canvas está pronto para desenhar */
  aoFicarPronta?: () => void
  aoFicarLenta: () => void
  aoPerderContexto: () => void
}

/** Onde cada rótulo se prende na cena (à direita do elemento). */
const ANCORAS: Record<IdAlvo, Vector3> = {
  ...(Object.fromEntries(
    PORTAIS.map((p) => [p.etapa, p.posicao.clone().add(new Vector3(p.raio[0] + 0.14, 0, 0))]),
  ) as Record<Exclude<IdAlvo, 'entrada' | 'painel'>, Vector3>),
  entrada: new Vector3(FAIXAS_X[2] + 0.42, Y_CSV + 0.35, 0),
  painel: new Vector3(BARRAS[BARRAS.length - 1]!.x + 0.24, Y_BASE_BARRAS + 0.25, 0),
}

type Ponteiro = { x: number; y: number }

/** Fração do deslocamento da paralaxe aplicada também ao ponto de mira da câmera. */
const PARALAXE_NO_ALVO = 0.6
type Interagir = (acao: AcaoInteracao) => void
type Luzes = Record<IdAlvo, number>
type RefLuzes = RefObject<Luzes>

export default function CenaFluxo({
  ativa,
  foco,
  progresso,
  ignorarDesempenho,
  aoSelecionar,
  modoSelecao = 'aproximar',
  palco,
  aoFicarPronta,
  aoFicarLenta,
  aoPerderContexto,
}: PropsCena) {
  const { textos } = useIdioma()
  const rotulos = useRef<Partial<Record<IdAlvo, HTMLSpanElement | null>>>({})
  const ponteiro = useRef<Ponteiro>({ x: 0, y: 0 })
  const [larguraInicial] = useState(() => window.innerWidth)
  const [interacao, setInteracao] = useState<EstadoInteracao>(INTERACAO_INICIAL)
  const raiz = useRef<HTMLDivElement>(null)
  // posição do palco dentro do canvas (versão imersiva); null: o palco é o canvas inteiro
  const [caixaPalco, setCaixaPalco] = useState<Retangulo | null>(null)

  useEffect(() => {
    const elementoPalco = palco?.current
    const elementoRaiz = raiz.current
    if (!elementoPalco || !elementoRaiz || typeof ResizeObserver === 'undefined') return
    const medir = () => {
      const r = elementoRaiz.getBoundingClientRect()
      const p = elementoPalco.getBoundingClientRect()
      const nova = { x: p.left - r.left, y: p.top - r.top, largura: p.width, altura: p.height }
      setCaixaPalco((atual) =>
        atual && (['x', 'y', 'largura', 'altura'] as const).every((k) => Math.abs(atual[k] - nova[k]) < 0.5) ? atual : nova,
      )
    }
    // o ResizeObserver já avisa uma vez ao começar a observar: é a primeira medida
    const observador = new ResizeObserver(medir)
    observador.observe(elementoRaiz)
    observador.observe(elementoPalco)
    window.addEventListener('resize', medir)
    return () => {
      observador.disconnect()
      window.removeEventListener('resize', medir)
    }
  }, [palco])

  // paralaxe: o cursor em qualquer ponto da janela move a câmera de leve (só mouse: no toque
  // o dedo está rolando a página)
  useEffect(() => {
    const aoMover = (evento: PointerEvent) => {
      if (evento.pointerType !== 'mouse' || !raiz.current) return
      ponteiro.current = ponteiroNormalizado(evento.clientX, evento.clientY, raiz.current.getBoundingClientRect())
    }
    const aoSair = () => {
      ponteiro.current = { x: 0, y: 0 }
    }
    window.addEventListener('pointermove', aoMover, { passive: true })
    document.documentElement.addEventListener('pointerleave', aoSair)
    return () => {
      window.removeEventListener('pointermove', aoMover)
      document.documentElement.removeEventListener('pointerleave', aoSair)
    }
  }, [])

  // ao desmontar, a própria Fiber libera o contexto e o navegador dispara webglcontextlost
  // (de forma assíncrona): essa perda é esperada e não pode virar "erro na cena"
  const montada = useRef(true)
  useEffect(() => {
    montada.current = true
    return () => {
      montada.current = false
    }
  }, [])

  // as ações de cursor chegam em sequência no mesmo evento: o redutor sempre parte do estado atual
  const interagir: Interagir = (acao) => {
    if (acao.tipo === 'escolher' && modoSelecao === 'avisar') {
      aoSelecionar?.(acao.alvo)
      // a cena vai se mover até o passo: o cartão do elemento clicado não deve ficar preso na tela
      setInteracao((atual) => reduzirInteracao(atual, { tipo: 'limpar' }))
      return
    }
    if (acao.tipo === 'escolher') aoSelecionar?.(interacao.selecionado === acao.alvo ? null : acao.alvo)
    if (acao.tipo === 'limpar' && interacao.selecionado !== null) aoSelecionar?.(null)
    setInteracao((atual) => reduzirInteracao(atual, acao))
  }

  // Esc volta para a cena inteira (só enquanto há seleção)
  const temSelecao = interacao.selecionado !== null
  useEffect(() => {
    if (!temSelecao) return
    const aoTeclar = (evento: KeyboardEvent) => {
      if (evento.key !== 'Escape') return
      aoSelecionar?.(null)
      setInteracao((atual) => reduzirInteracao(atual, { tipo: 'limpar' }))
    }
    window.addEventListener('keydown', aoTeclar)
    return () => window.removeEventListener('keydown', aoTeclar)
  }, [temSelecao, aoSelecionar])

  /** Chamado a cada quadro pela cena com a posição projetada (px) de cada rótulo. */
  function posicionarRotulo(id: IdAlvo, x: number, y: number, estado: Realce) {
    const rotulo = rotulos.current[id]
    if (!rotulo) return
    rotulo.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translateY(-50%)`
    rotulo.style.opacity = estado === 'apagado' ? '0.35' : '1'
    if (rotulo.dataset.estado !== estado) rotulo.dataset.estado = estado
  }

  const textoRotulo: Record<IdAlvo, string> = {
    ...textos.diagrama.etapas,
    entrada: textos.diagrama.entrada,
    painel: textos.diagrama.painel,
  }

  const topicoDe = (alvo: IdAlvo): Topico =>
    alvo === 'entrada' ? textos.fluxo.fases.upload : alvo === 'painel' ? textos.fluxo.fases.painel : textos.fluxo.etapas[alvo]

  const cartao = alvoDoCartao(interacao)
  const lado = cartao ? ladoDoCartao(cartao) : 'base'
  // na versão imersiva o cartão fica dentro do palco, sem cobrir o texto da abertura
  const estiloCartao: CSSProperties | undefined = caixaPalco
    ? {
        left: caixaPalco.x + 12,
        right: 'auto',
        width: Math.max(caixaPalco.largura - 24, 0),
        ...(lado === 'base'
          ? { top: 'auto', bottom: `calc(100% - ${(caixaPalco.y + caixaPalco.altura - 12).toFixed(1)}px)` }
          : { top: caixaPalco.y + 12, bottom: 'auto' }),
      }
    : undefined

  return (
    <div
      ref={raiz}
      className={estilos.cena}
      aria-hidden="true"
      data-imersiva={palco ? '' : undefined}
      data-testid="cena-3d"
      data-ativa={ativa}
      data-foco={foco ?? ''}
      data-sobre={interacao.sobre ?? ''}
      data-selecionado={interacao.selecionado ?? ''}
      data-apontando={interacao.sobre !== null || undefined}
    >
      <Canvas
        className={estilos.canvas}
        frameloop={ativa ? 'always' : 'never'}
        dpr={[1, 1.5]}
        camera={{ fov: CAMPO_DE_VISAO, near: 0.1, far: 40, position: [0, 0.9, 14] }}
        gl={{ antialias: true, alpha: true, powerPreference: 'default' }}
        onPointerMissed={() => interagir({ tipo: 'limpar' })}
        onCreated={({ gl }) => {
          aoFicarPronta?.()
          gl.domElement.addEventListener('webglcontextlost', (evento) => {
            evento.preventDefault()
            if (montada.current) aoPerderContexto()
          })
        }}
      >
        <Conteudo
          interacao={interacao}
          foco={foco}
          progresso={progresso}
          ponteiro={ponteiro}
          palco={caixaPalco}
          interagir={interagir}
          posicionarRotulo={posicionarRotulo}
          quantidade={quantidadeDeBlocos(larguraInicial)}
          ignorarDesempenho={ignorarDesempenho}
          aoFicarLenta={aoFicarLenta}
        />
      </Canvas>
      <div className={estilos.rotulos}>
        {ORDEM_ALVOS.map((id) => (
          <span
            key={id}
            ref={(elemento) => {
              rotulos.current[id] = elemento
            }}
            className={id === 'entrada' || id === 'painel' ? `${estilos.rotulo} ${estilos.rotuloForte}` : estilos.rotulo}
          >
            {textoRotulo[id]}
          </span>
        ))}
      </div>
      {cartao && (
        <div key={cartao} className={estilos.cartao} data-lado={lado} style={estiloCartao} data-testid="cartao-cena">
          <strong className={estilos.tituloCartao}>{topicoDe(cartao).titulo}</strong>
          <p className={estilos.textoCartao}>{topicoDe(cartao).descricao}</p>
          <span className={estilos.dicaCartao}>
            {modoSelecao === 'avisar'
              ? textos.diagrama.dica.irPara
              : interacao.selecionado === cartao
                ? textos.diagrama.dica.voltar
                : textos.diagrama.dica.aproximar}
          </span>
        </div>
      )}
    </div>
  )
}

interface PropsConteudo {
  interacao: EstadoInteracao
  foco: IdAlvo | null
  progresso: number | null
  ponteiro: RefObject<Ponteiro>
  palco: Retangulo | null
  interagir: Interagir
  posicionarRotulo: (id: IdAlvo, x: number, y: number, estado: Realce) => void
  quantidade: number
  ignorarDesempenho: boolean
  aoFicarLenta: () => void
}

function Conteudo({
  interacao,
  foco,
  progresso,
  ponteiro,
  palco,
  interagir,
  posicionarRotulo,
  quantidade,
  ignorarDesempenho,
  aoFicarLenta,
}: PropsConteudo) {
  const grupo = useRef<Group>(null)
  const [blocos] = useState(() => criarBlocos(quantidade, aleatorioComSemente(20261228)))
  const [aleatorio] = useState(() => aleatorioComSemente(7))
  const [monitor] = useState(() => new MonitorQuadros())
  const [projecao] = useState(() => new Vector3())
  // valores mutáveis do laço de quadros (não participam do render)
  const camera = useRef({
    atual: novoEnquadramento(),
    desejado: novoEnquadramento(),
    iniciada: false,
    paralaxe: { x: 0, y: 0 },
    deslocamento: new Vector3(),
    olhar: new Vector3(),
  })
  const balanco = useRef(0.2)
  // luz de cada elemento (0 a 1), que segue o realce aos poucos; lida pelos componentes abaixo
  const luzes = useRef<Luzes>(Object.fromEntries(ORDEM_ALVOS.map((alvo) => [alvo, LUZ.normal])) as Luzes)

  const contexto = { interacao, focoExterno: foco, progresso }
  const realces = Object.fromEntries(ORDEM_ALVOS.map((alvo) => [alvo, realceDe(alvo, contexto)])) as Record<IdAlvo, Realce>
  const enquadrado = alvoEnquadrado(interacao, foco)

  // câmera, paralaxe, balanço suave, luzes, rótulos e monitor de desempenho
  useFrame((estado, delta) => {
    if (!ignorarDesempenho && monitor.registrar(delta) === 'lento') aoFicarLenta()

    const luz = luzes.current
    for (const alvo of ORDEM_ALVOS) luz[alvo] = aproximar(luz[alvo], LUZ[realces[alvo]], delta, 6)

    const { size, clock } = estado
    // centro de projeção no palco; só recalcula a projeção quando algo mudou
    const p = calcularPalco(size.width, size.height, palco)
    const lente = estado.camera as PerspectiveCamera
    const v = lente.view
    const aspectoTotal = p.larguraTotal / p.alturaTotal
    if (
      !v?.enabled ||
      lente.aspect !== aspectoTotal ||
      v.fullWidth !== p.larguraTotal ||
      v.fullHeight !== p.alturaTotal ||
      v.offsetX !== p.x ||
      v.offsetY !== p.y ||
      v.width !== size.width ||
      v.height !== size.height
    ) {
      lente.aspect = aspectoTotal
      lente.setViewOffset(p.larguraTotal, p.alturaTotal, p.x, p.y, size.width, size.height)
    }

    const cam = camera.current
    const folga = palco ? FOLGA_ROTULO_IMERSIVA : FOLGA_ROTULO
    if (enquadrado !== null || progresso === null) enquadrar(enquadrado, p.aspecto, cam.desejado, folga)
    else enquadrarProgresso(progresso, p.aspecto, cam.desejado, folga)
    afastar(cam.desejado, p.escala)
    if (cam.iniciada) {
      suavizar(cam.atual, cam.desejado, delta)
    } else {
      cam.atual.posicao.copy(cam.desejado.posicao)
      cam.atual.alvo.copy(cam.desejado.alvo)
      cam.iniciada = true
    }
    cam.paralaxe.x = aproximar(cam.paralaxe.x, ponteiro.current.x, delta, 2.5)
    cam.paralaxe.y = aproximar(cam.paralaxe.y, ponteiro.current.y, delta, 2.5)
    const distancia = cam.atual.posicao.distanceTo(cam.atual.alvo)
    deslocamentoParalaxe(cam.paralaxe, distancia, cam.deslocamento)
    // a névoa acompanha a câmera: com ela mais longe (versão imersiva) o fluxo não some no escuro
    const nevoa = estado.scene.fog as Fog | null
    if (nevoa) {
      nevoa.near = distancia - 2
      nevoa.far = distancia + 7
    }
    estado.camera.position.copy(cam.atual.posicao).add(cam.deslocamento)
    // o ponto de mira acompanha só em parte: a vista desliza e gira um pouco ao mesmo tempo
    estado.camera.lookAt(cam.olhar.copy(cam.atual.alvo).addScaledVector(cam.deslocamento, PARALAXE_NO_ALVO))

    const g = grupo.current
    if (!g) return
    // com um elemento enquadrado o balanço quase para, para ele ficar no lugar
    balanco.current += ((enquadrado ? 0.05 : 0.2) - balanco.current) * Math.min(1, delta * 2)
    g.rotation.y = Math.sin(clock.elapsedTime * 0.2) * balanco.current
    g.updateMatrixWorld()

    for (const alvo of ORDEM_ALVOS) {
      projecao.copy(ANCORAS[alvo]).applyMatrix4(g.matrixWorld).project(estado.camera)
      posicionarRotulo(alvo, (projecao.x * 0.5 + 0.5) * size.width, (-projecao.y * 0.5 + 0.5) * size.height, realces[alvo])
    }
  })

  return (
    <>
      <fog attach="fog" args={['#120c1f', 13, 22]} />
      <ambientLight intensity={0.5} />
      <directionalLight position={[3, 5, 5]} intensity={1.4} />
      <pointLight position={[0, 2.6, 1.5]} color="#c4b5fd" intensity={4} distance={5} decay={2} />
      <pointLight position={[0, -3.3, 1.2]} color="#8b5cf6" intensity={8} distance={5} decay={2} />
      <Poeira />
      <group ref={grupo} position={[DESLOCAMENTO_X, 0, 0]}>
        <Csvs luzes={luzes} interagir={interagir} />
        <Trilhos />
        <Portais blocos={blocos} luzes={luzes} interagir={interagir} />
        <Blocos blocos={blocos} aleatorio={aleatorio} />
        <Backup luzes={luzes} interagir={interagir} />
        <Barras blocos={blocos} luzes={luzes} interagir={interagir} />
      </group>
    </>
  )
}

// ---------------------------------------------------------------------------------------

/**
 * Volume invisível que recebe o cursor e o toque por um elemento. Não é desenhado (o raio do
 * cursor testa a geometria mesmo assim) e é mais generoso que o elemento, para ser fácil de
 * acertar também com o dedo.
 */
function AreaDeToque({
  alvo,
  tamanho,
  posicao = [0, 0, 0],
  interagir,
}: {
  alvo: IdAlvo
  tamanho: [number, number, number]
  posicao?: [number, number, number]
  interagir: Interagir
}) {
  return (
    <mesh
      position={posicao}
      visible={false}
      onPointerOver={(evento: ThreeEvent<PointerEvent>) => {
        evento.stopPropagation()
        // no toque não existe "passar por cima": o toque vira clique e seleciona
        if (evento.pointerType === 'mouse') interagir({ tipo: 'entrar', alvo })
      }}
      onPointerOut={(evento: ThreeEvent<PointerEvent>) => {
        evento.stopPropagation()
        interagir({ tipo: 'sair', alvo })
      }}
      onClick={(evento: ThreeEvent<MouseEvent>) => {
        evento.stopPropagation()
        interagir({ tipo: 'escolher', alvo })
      }}
    >
      <boxGeometry args={tamanho} />
    </mesh>
  )
}

/** Os três CSVs: placas com bordas e linhas de planilha, flutuando de leve. */
function Csvs({ luzes, interagir }: { luzes: RefLuzes; interagir: Interagir }) {
  const placas = useRef<(Group | null)[]>([])
  const materiais = useRef<(MeshStandardMaterial | null)[]>([])
  const contornos = useRef<(LineBasicMaterial | null)[]>([])
  const bordas = useMemo(() => new EdgesGeometry(new BoxGeometry(0.62, 0.78, 0.05)), [])

  useFrame(({ clock }) => {
    const luz = luzes.current.entrada
    placas.current.forEach((placa, i) => {
      if (!placa) return
      placa.position.y = Y_CSV + 0.38 + Math.sin(clock.elapsedTime * 0.8 + i * 1.7) * 0.04
      placa.scale.setScalar(escalaDaLuz(luz))
      const material = materiais.current[i]
      if (material) material.emissiveIntensity = faixa(luz, 0.15, 0.45, 1)
      const contorno = contornos.current[i]
      if (contorno) contorno.opacity = faixa(luz, 0.35, 0.75, 1)
    })
  })

  return (
    <>
      {FAIXAS_X.map((x, i) => (
        <group
          key={x}
          ref={(placa) => {
            placas.current[i] = placa
          }}
          position={[x, Y_CSV + 0.38, 0]}
          rotation={[-0.12, (i - 1) * -0.18, 0]}
        >
          <mesh>
            <boxGeometry args={[0.62, 0.78, 0.05]} />
            <meshStandardMaterial
              ref={(material) => {
                materiais.current[i] = material
              }}
              color="#1d1233"
              emissive="#3b1d78"
              emissiveIntensity={0.45}
              roughness={0.5}
            />
          </mesh>
          <lineSegments geometry={bordas}>
            <lineBasicMaterial
              ref={(material) => {
                contornos.current[i] = material
              }}
              color="#c4b5fd"
              transparent
              opacity={0.75}
            />
          </lineSegments>
          {[0.22, 0.08, -0.06, -0.2].map((y) => (
            <mesh key={y} position={[0, y, 0.03]}>
              <boxGeometry args={[0.44, 0.022, 0.005]} />
              <meshBasicMaterial color="#a78bfa" transparent opacity={0.55} />
            </mesh>
          ))}
        </group>
      ))}
      <AreaDeToque
        alvo="entrada"
        posicao={[0, Y_CSV + 0.38, 0]}
        tamanho={[FAIXAS_X[2] - FAIXAS_X[0] + 0.8, 1.05, 0.4]}
        interagir={interagir}
      />
    </>
  )
}

/** Conexões: as três faixas, o fluxo único e o ramal do backup. */
function Trilhos() {
  const tubos = useMemo(
    () => [
      ...CURVAS_FAIXAS.map((curva) => new TubeGeometry(curva, 48, 0.011, 6, false)),
      new TubeGeometry(CURVA_PRINCIPAL, 120, 0.013, 6, false),
    ],
    [],
  )
  const ramal = useMemo(() => new TubeGeometry(CURVA_BACKUP, 32, 0.008, 6, false), [])

  return (
    <>
      {tubos.map((geometria, i) => (
        <mesh key={i} geometry={geometria}>
          <meshBasicMaterial color="#7c3aed" transparent opacity={0.4} depthWrite={false} />
        </mesh>
      ))}
      <mesh geometry={ramal}>
        <meshBasicMaterial color="#7c3aed" transparent opacity={0.22} depthWrite={false} />
      </mesh>
    </>
  )
}

/** Anel fechado (círculo ou elipse) no plano XY local; a orientação vem do portal. */
function anel(raioX: number, raioY: number, espessura: number) {
  const pontos = Array.from({ length: 48 }, (_, i) => {
    const angulo = (i / 48) * Math.PI * 2
    return new Vector3(Math.cos(angulo) * raioX, Math.sin(angulo) * raioY, 0)
  })
  return new TubeGeometry(new CatmullRomCurve3(pontos, true), 144, espessura, 8, true)
}

const EIXO_Z = new Vector3(0, 0, 1)

/** Os seis portais das etapas. Acendem quando os blocos passam por eles e com o realce. */
function Portais({ blocos, luzes, interagir }: { blocos: readonly Bloco[]; luzes: RefLuzes; interagir: Interagir }) {
  const grupos = useRef<(Group | null)[]>([])
  const materiais = useRef<(MeshStandardMaterial | null)[]>([])
  const halos = useRef<(MeshBasicMaterial | null)[]>([])
  const formas = useMemo(
    () =>
      PORTAIS.map((portal) => ({
        etapa: portal.etapa,
        posicao: portal.posicao,
        raio: portal.raio,
        orientacao: new Quaternion().setFromUnitVectors(EIXO_Z, portal.tangente),
        anel: anel(portal.raio[0], portal.raio[1], 0.018),
        halo: anel(portal.raio[0], portal.raio[1], 0.06),
      })),
    [],
  )
  const [intensidades] = useState(() => PORTAIS.map(() => 0))

  useFrame((_, delta) => {
    PORTAIS.forEach((portal, i) => {
      const alvo = Math.min(blocosNoPortal(blocos, portal.etapa), 3) / 3
      const atual = intensidades[i] ?? 0
      const passagem = atual + (alvo - atual) * Math.min(1, delta * 6)
      intensidades[i] = passagem
      const luz = luzes.current[portal.etapa]
      const material = materiais.current[i]
      if (material) material.emissiveIntensity = faixa(luz, 0.12, 0.35, 1) + passagem * 0.9
      const halo = halos.current[i]
      if (halo) halo.opacity = faixa(luz, 0.025, 0.05, 0.24) + passagem * 0.16 * faixa(luz, 0.5, 1, 1)
      grupos.current[i]?.scale.setScalar(escalaDaLuz(luz))
    })
  })

  return (
    <>
      {formas.map((forma, i) => (
        <group
          key={forma.etapa}
          ref={(grupo) => {
            grupos.current[i] = grupo
          }}
          position={forma.posicao}
          quaternion={forma.orientacao}
        >
          <mesh geometry={forma.anel}>
            <meshStandardMaterial
              ref={(material) => {
                materiais.current[i] = material
              }}
              color="#2e1065"
              emissive="#8b5cf6"
              emissiveIntensity={0.35}
              roughness={0.3}
              metalness={0.2}
            />
          </mesh>
          <mesh geometry={forma.halo}>
            <meshBasicMaterial
              ref={(material) => {
                halos.current[i] = material
              }}
              color="#a78bfa"
              transparent
              opacity={0.05}
              blending={AdditiveBlending}
              depthWrite={false}
            />
          </mesh>
          <AreaDeToque
            alvo={forma.etapa}
            tamanho={[forma.raio[0] * 2.3, forma.raio[1] * 2.3, 0.5]}
            interagir={interagir}
          />
        </group>
      ))}
    </>
  )
}

const QUANTIDADE_POEIRA = 220

/**
 * Poeira de dados: pontos pequenos espalhados em profundidade em volta do fluxo, subindo
 * devagar. Ocupam o espaço da versão imersiva e, com a paralaxe, mostram a profundidade.
 * Uma única malha instanciada.
 */
function Poeira() {
  const malha = useRef<InstancedMesh>(null)
  const [particulas] = useState(() => {
    const aleatorio = aleatorioComSemente(31)
    return Array.from({ length: QUANTIDADE_POEIRA }, () => ({
      x: (aleatorio() - 0.5) * 26,
      y: (aleatorio() - 0.5) * 14,
      z: -9 + aleatorio() * 11,
      tamanho: 0.012 + aleatorio() * 0.03,
      velocidade: 0.04 + aleatorio() * 0.1,
      fase: aleatorio() * Math.PI * 2,
    }))
  })
  const [objeto] = useState(() => new Object3D())

  useFrame(({ clock }) => {
    const m = malha.current
    if (!m) return
    const t = clock.elapsedTime
    particulas.forEach((p, i) => {
      // sobe devagar e volta por baixo; balança de leve para os lados
      const y = ((((p.y + t * p.velocidade + 7) % 14) + 14) % 14) - 7
      objeto.position.set(p.x + Math.sin(t * 0.3 + p.fase) * 0.15, y, p.z)
      objeto.scale.setScalar(p.tamanho)
      objeto.updateMatrix()
      m.setMatrixAt(i, objeto.matrix)
    })
    m.instanceMatrix.needsUpdate = true
  })

  return (
    <instancedMesh ref={malha} args={[undefined, undefined, QUANTIDADE_POEIRA]} frustumCulled={false}>
      <octahedronGeometry args={[1, 0]} />
      <meshBasicMaterial color="#a78bfa" transparent opacity={0.55} blending={AdditiveBlending} depthWrite={false} />
    </instancedMesh>
  )
}

/** Os blocos de dados: uma única malha instanciada. */
function Blocos({ blocos, aleatorio }: { blocos: Bloco[]; aleatorio: () => number }) {
  const malha = useRef<InstancedMesh>(null)
  const [auxiliar] = useState(() => ({ objeto: new Object3D(), visual: novoEstadoVisual() }))

  function desenhar(tempo: number) {
    const m = malha.current
    if (!m) return
    blocos.forEach((bloco, i) => {
      const { posicao, rotacao, escala, cor } = calcularVisual(bloco, tempo, auxiliar.visual)
      auxiliar.objeto.position.copy(posicao)
      auxiliar.objeto.rotation.copy(rotacao)
      auxiliar.objeto.scale.copy(escala)
      auxiliar.objeto.updateMatrix()
      m.setMatrixAt(i, auxiliar.objeto.matrix)
      m.setColorAt(i, cor)
    })
    m.instanceMatrix.needsUpdate = true
    if (m.instanceColor) m.instanceColor.needsUpdate = true
  }

  // cores e posições já no primeiro quadro (o material compila com as cores por instância)
  useLayoutEffect(() => desenhar(0))

  useFrame(({ clock }, delta) => {
    const passo = Math.min(delta, 1 / 20) * VELOCIDADE
    for (const bloco of blocos) avancar(bloco, passo, aleatorio)
    desenhar(clock.elapsedTime)
  })

  return (
    <instancedMesh ref={malha} args={[undefined, undefined, blocos.length]} frustumCulled={false}>
      <boxGeometry args={[1, 1, 1]} />
      <meshStandardMaterial roughness={0.35} metalness={0.15} emissive="#4c1d95" emissiveIntensity={0.4} />
    </instancedMesh>
  )
}

const QUANTIDADE_BACKUP = 8

/** O backup: o cofre e cópias tênues dos dados seguindo até ele pelo ramal. */
function Backup({ luzes, interagir }: { luzes: RefLuzes; interagir: Interagir }) {
  const malha = useRef<InstancedMesh>(null)
  const cofre = useRef<Group>(null)
  const material = useRef<MeshStandardMaterial>(null)
  const contorno = useRef<LineBasicMaterial>(null)
  const bordas = useMemo(() => new EdgesGeometry(new BoxGeometry(0.36, 0.36, 0.36)), [])
  const [auxiliar] = useState(() => ({ objeto: new Object3D(), ponto: new Vector3() }))

  useFrame(({ clock }) => {
    const luz = luzes.current.backup
    cofre.current?.scale.setScalar(escalaDaLuz(luz))
    if (material.current) material.current.emissiveIntensity = faixa(luz, 0.12, 0.35, 0.9)
    if (contorno.current) contorno.current.opacity = faixa(luz, 0.3, 0.7, 1)

    const m = malha.current
    if (!m) return
    for (let i = 0; i < QUANTIDADE_BACKUP; i += 1) {
      const u = (clock.elapsedTime * 0.22 + i / QUANTIDADE_BACKUP) % 1
      CURVA_BACKUP.getPoint(u, auxiliar.ponto)
      auxiliar.objeto.position.copy(auxiliar.ponto)
      auxiliar.objeto.scale.setScalar(0.045 * (1 - u * u))
      auxiliar.objeto.updateMatrix()
      m.setMatrixAt(i, auxiliar.objeto.matrix)
    }
    m.instanceMatrix.needsUpdate = true
  })

  return (
    <>
      <instancedMesh ref={malha} args={[undefined, undefined, QUANTIDADE_BACKUP]} frustumCulled={false}>
        <boxGeometry args={[1, 1, 1]} />
        <meshBasicMaterial color="#8b5cf6" transparent opacity={0.65} depthWrite={false} />
      </instancedMesh>
      <group ref={cofre} position={POSICAO_COFRE}>
        <lineSegments geometry={bordas}>
          <lineBasicMaterial ref={contorno} color="#a78bfa" transparent opacity={0.7} />
        </lineSegments>
        <mesh>
          <boxGeometry args={[0.34, 0.34, 0.34]} />
          <meshStandardMaterial
            ref={material}
            color="#1d1233"
            emissive="#3b1d78"
            emissiveIntensity={0.35}
            transparent
            opacity={0.6}
          />
        </mesh>
        <AreaDeToque alvo="backup" tamanho={[0.62, 0.62, 0.62]} interagir={interagir} />
      </group>
    </>
  )
}

const CENTRO_BARRAS_X = (BARRAS[0]!.x + BARRAS[BARRAS.length - 1]!.x) / 2
const LARGURA_BARRAS = BARRAS[BARRAS.length - 1]!.x - BARRAS[0]!.x + 0.5

/** Resultado organizado: barras alinhadas que acendem quando os blocos chegam. */
function Barras({ blocos, luzes, interagir }: { blocos: readonly Bloco[]; luzes: RefLuzes; interagir: Interagir }) {
  const materiais = useRef<(MeshStandardMaterial | null)[]>([])
  const [brilho] = useState(() => BARRAS.map(() => 0))

  useFrame((_, delta) => {
    const chegando = BARRAS.map(() => 0)
    for (const bloco of blocos) {
      if (faseDoBloco(bloco) === 'chegada') chegando[bloco.barra] = (chegando[bloco.barra] ?? 0) + 1
    }
    const base = faixa(luzes.current.painel, 0.15, 0.45, 0.95)
    BARRAS.forEach((_, i) => {
      const alvo = Math.min(chegando[i] ?? 0, 2) / 2
      const atual = brilho[i] ?? 0
      const proximo = atual + (alvo - atual) * Math.min(1, delta * 4)
      brilho[i] = proximo
      const material = materiais.current[i]
      if (material) material.emissiveIntensity = base + proximo * 1.2
    })
  })

  return (
    <>
      <mesh position={[0, Y_BASE_BARRAS - 0.02, 0]}>
        <boxGeometry args={[2.1, 0.04, 0.55]} />
        <meshStandardMaterial color="#13131b" roughness={0.8} />
      </mesh>
      {BARRAS.map((barra, i) => (
        <mesh key={barra.x} position={[barra.x, Y_BASE_BARRAS + barra.altura / 2, 0]}>
          <boxGeometry args={[0.2, barra.altura, 0.2]} />
          <meshStandardMaterial
            ref={(material) => {
              materiais.current[i] = material
            }}
            color="#2e1065"
            emissive="#7c3aed"
            emissiveIntensity={0.45}
            roughness={0.35}
            metalness={0.2}
          />
        </mesh>
      ))}
      <AreaDeToque
        alvo="painel"
        posicao={[CENTRO_BARRAS_X, Y_BASE_BARRAS + 0.42, 0]}
        tamanho={[LARGURA_BARRAS, 1, 0.6]}
        interagir={interagir}
      />
    </>
  )
}
