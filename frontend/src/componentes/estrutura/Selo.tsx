import estilos from './Selo.module.css'

export type TomSelo = 'neutro' | 'andamento' | 'sucesso' | 'alerta' | 'erro'

const ICONE = { neutro: '•', andamento: '◌', sucesso: '✓', alerta: '!', erro: '×' } as const

/** Estado curto (ex.: "Processando"), com ícone e texto: nunca só a cor. */
export function Selo({ tom, texto }: { tom: TomSelo; texto: string }) {
  return (
    <span className={estilos.selo} data-tom={tom}>
      <span aria-hidden="true">{ICONE[tom]}</span>
      {texto}
    </span>
  )
}
