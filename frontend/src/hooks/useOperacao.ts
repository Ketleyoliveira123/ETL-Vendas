import { useCallback, useEffect, useRef, useState } from 'react'

export type ResultadoOperacao<T> = { ok: true; valor: T } | { ok: false; erro: unknown }

/**
 * Uma ação de escrita por vez (envio, pré-validação, execução).
 *
 * - `executar(nome, acao)`: roda a ação; se outra estiver em curso, NÃO roda e devolve
 *   `null`. A trava é síncrona (ref), então dois cliques no mesmo instante não geram
 *   duas requisições.
 * - `emCurso`: o nome da ação em andamento (para desabilitar botões e dar retorno).
 * - `ocupada()`: há ação em andamento AGORA (lê a trava, não o estado do último render;
 *   serve a quem decide no meio de um evento, como o bloqueio de navegação).
 * - Ao desmontar, o sinal entregue à ação é cancelado.
 */
export function useOperacao() {
  const travada = useRef(false)
  const controle = useRef<AbortController | null>(null)
  const [emCurso, setEmCurso] = useState<string | null>(null)

  useEffect(() => () => controle.current?.abort(), [])

  const executar = useCallback(
    async <T,>(nome: string, acao: (sinal: AbortSignal) => Promise<T>): Promise<ResultadoOperacao<T> | null> => {
      if (travada.current) return null
      travada.current = true
      const atual = new AbortController()
      controle.current = atual
      setEmCurso(nome)
      try {
        return { ok: true, valor: await acao(atual.signal) }
      } catch (erro) {
        return { ok: false, erro }
      } finally {
        travada.current = false
        if (controle.current === atual) controle.current = null
        setEmCurso(null)
      }
    },
    [],
  )

  const ocupada = useCallback(() => travada.current, [])

  return { emCurso, executar, ocupada }
}
