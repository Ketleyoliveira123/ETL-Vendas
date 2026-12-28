import { useEffect, useState } from 'react'

const restante = (ate: number, agora: number) => Math.max(0, Math.ceil((ate - agora) / 1000))

/**
 * "Nova tentativa automática em N s", com N diminuindo a cada segundo.
 *
 * O número que muda fica escondido do leitor de tela (`aria-hidden`): dentro de um aviso
 * (região viva), cada segundo seria anunciado. O leitor recebe uma frase fixa, com o tempo
 * de quando a tentativa foi agendada. Para uma nova contagem, troque a `key` (ou o `ate`).
 */
export function ContagemRegressiva({ ate }: { ate: number }) {
  const [inicial] = useState(() => restante(ate, Date.now()))
  const [segundos, setSegundos] = useState(inicial)

  useEffect(() => {
    const relogio = setInterval(() => setSegundos(restante(ate, Date.now())), 1000)
    return () => clearInterval(relogio)
  }, [ate])

  return (
    <>
      <span aria-hidden="true">
        {segundos > 0 ? `Nova tentativa automática em ${segundos} s.` : 'Tentando novamente…'}
      </span>
      <span className="somente-leitor-de-tela">Nova tentativa automática em {inicial} segundos.</span>
    </>
  )
}
