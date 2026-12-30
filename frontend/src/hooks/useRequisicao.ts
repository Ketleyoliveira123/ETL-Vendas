import { useCallback, useEffect, useRef, useState } from 'react'

import { ErroApi, foiCancelada } from '../api/client'

export type EstadoRequisicao<T> =
  | { fase: 'ocioso' }
  | { fase: 'carregando' }
  | { fase: 'sucesso'; dados: T; obtidoEm: number }
  | {
      fase: 'erro'
      erro: unknown
      /** Segundos até a nova tentativa automática já agendada; `null` = nenhuma. */
      novaTentativaEmS: number | null
    }

/** A última resposta de sucesso da mesma chave, mantida enquanto uma nova busca acontece. */
export interface Anterior<T> {
  dados: T
  obtidoEm: number
}

export type DesfechoBusca<T> = { fase: 'sucesso'; dados: T } | { fase: 'erro'; erro: unknown }

export interface OpcoesRequisicao<T> {
  /**
   * Quantas novas tentativas automáticas fazer, seguidas, quando a API responde com
   * `Retry-After` (ex.: 503 `promocao_em_andamento`). Cada uma espera o tempo pedido.
   * Padrão 0: nenhuma. Sem `Retry-After`, nunca repete sozinho.
   */
  maxTentativasAuto?: number
  /**
   * Acompanhamento: depois de cada resposta, em quantos ms buscar de novo (`null` = não
   * buscar). A próxima busca só é agendada depois que a anterior responde, então nunca há
   * duas ao mesmo tempo. Erros com `Retry-After` seguem `maxTentativasAuto`, não esta função.
   */
  proximaBuscaEmMs?: (desfecho: DesfechoBusca<T>) => number | null
}

type Resultado<T> = { id: string; chave: string } & (
  | { fase: 'sucesso'; dados: T; obtidoEm: number }
  | { fase: 'erro'; erro: unknown; novaTentativaEmS: number | null; tentativaEm: number | null }
)

/**
 * Busca dados da API com estados explícitos (ocioso, carregando, sucesso, erro).
 *
 * - `chave`: identifica o que buscar; muda → nova busca, e a anterior é cancelada.
 *   `null` → não busca (`ocioso`).
 * - `buscar`: recebe o `AbortSignal`; pode mudar a cada render sem disparar nova busca.
 * - `recarregar()`: repete a busca da mesma chave (zera a contagem de tentativas automáticas).
 * - `anterior`: o último sucesso da mesma chave, para não esvaziar a tela durante uma
 *   nova busca ou depois de uma falha dela.
 * - `erroAnterior`: durante uma nova busca, o erro da busca anterior da mesma chave (o aviso
 *   continua na tela enquanto a nova tentativa corre, sem sumir e reaparecer).
 * - `tentativaEm`: no erro, o instante (ms) da nova tentativa automática agendada, para a
 *   contagem regressiva; `null` = nenhuma.
 *
 * Resposta de uma busca já substituída ou cancelada é descartada.
 *
 * Buscas agendadas (acompanhamento e novas tentativas automáticas) não acontecem com a aba
 * oculta: na hora marcada, se a aba estiver em segundo plano, a busca espera a pessoa
 * voltar e acontece assim que a aba fica visível. `recarregar()` busca sempre.
 */
export function useRequisicao<T>(
  chave: string | null,
  buscar: (sinal: AbortSignal) => Promise<T>,
  { maxTentativasAuto = 0, proximaBuscaEmMs }: OpcoesRequisicao<T> = {},
) {
  const buscarAtual = useRef(buscar)
  const proximaAtual = useRef(proximaBuscaEmMs)
  useEffect(() => {
    buscarAtual.current = buscar
    proximaAtual.current = proximaBuscaEmMs
  })

  const [versao, setVersao] = useState(0)
  const [resultado, setResultado] = useState<Resultado<T> | null>(null)
  const [ultimo, setUltimo] = useState<({ chave: string } & Anterior<T>) | null>(null)
  const tentativas = useRef({ chave: null as string | null, feitas: 0 })
  const id = chave === null ? null : `${chave}#${versao}`

  useEffect(() => {
    if (id === null || chave === null) return
    if (tentativas.current.chave !== chave) tentativas.current = { chave, feitas: 0 }
    const controle = new AbortController()
    let agendada: ReturnType<typeof setTimeout> | undefined
    let aoFicarVisivel: (() => void) | undefined
    const buscarDeNovo = () => setVersao((v) => v + 1)
    const agendar = (ms: number) => {
      agendada = setTimeout(() => {
        if (!document.hidden) return buscarDeNovo()
        aoFicarVisivel = () => {
          if (document.hidden) return
          document.removeEventListener('visibilitychange', aoFicarVisivel!)
          buscarDeNovo()
        }
        document.addEventListener('visibilitychange', aoFicarVisivel)
      }, ms)
    }

    buscarAtual.current(controle.signal).then(
      (dados) => {
        if (controle.signal.aborted) return
        const obtidoEm = Date.now()
        setResultado({ id, chave, fase: 'sucesso', dados, obtidoEm })
        setUltimo({ chave, dados, obtidoEm })
        const proxima = proximaAtual.current?.({ fase: 'sucesso', dados }) ?? null
        if (proxima !== null) agendar(proxima)
      },
      (erro: unknown) => {
        if (controle.signal.aborted || foiCancelada(erro)) return
        let novaTentativaEmS: number | null = null
        let tentativaEm: number | null = null
        const pedida = erro instanceof ErroApi ? erro.retryAfterS : null
        if (pedida !== null && tentativas.current.feitas < maxTentativasAuto) {
          tentativas.current.feitas += 1
          novaTentativaEmS = Math.max(1, pedida)
          tentativaEm = Date.now() + novaTentativaEmS * 1000
          agendar(novaTentativaEmS * 1000)
        } else if (pedida === null) {
          const proxima = proximaAtual.current?.({ fase: 'erro', erro }) ?? null
          if (proxima !== null) {
            novaTentativaEmS = Math.max(1, Math.ceil(proxima / 1000))
            tentativaEm = Date.now() + proxima
            agendar(proxima)
          }
        }
        setResultado({ id, chave, fase: 'erro', erro, novaTentativaEmS, tentativaEm })
      },
    )
    return () => {
      controle.abort()
      clearTimeout(agendada)
      if (aoFicarVisivel) document.removeEventListener('visibilitychange', aoFicarVisivel)
    }
  }, [id, chave, maxTentativasAuto])

  const recarregar = useCallback(() => {
    tentativas.current.feitas = 0
    setVersao((v) => v + 1)
  }, [])

  let estado: EstadoRequisicao<T>
  if (id === null) estado = { fase: 'ocioso' }
  else if (resultado?.id !== id) estado = { fase: 'carregando' }
  else if (resultado.fase === 'sucesso')
    estado = { fase: 'sucesso', dados: resultado.dados, obtidoEm: resultado.obtidoEm }
  else estado = { fase: 'erro', erro: resultado.erro, novaTentativaEmS: resultado.novaTentativaEmS }

  const anterior: Anterior<T> | null =
    ultimo !== null && ultimo.chave === chave ? { dados: ultimo.dados, obtidoEm: ultimo.obtidoEm } : null

  const erroAnterior =
    estado.fase === 'carregando' && resultado?.chave === chave && resultado.fase === 'erro' ? resultado.erro : null
  const tentativaEm = estado.fase === 'erro' && resultado?.fase === 'erro' ? resultado.tentativaEm : null

  return { estado, anterior, erroAnterior, tentativaEm, recarregar }
}
