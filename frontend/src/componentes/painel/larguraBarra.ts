/** Largura da barra em %, proporcional ao maior valor; valores ≤ 0 (ou máximo ≤ 0) não têm barra. */
export function larguraBarra(valor: number, maximo: number): number {
  if (!(maximo > 0) || !(valor > 0)) return 0
  return Math.min(100, (valor / maximo) * 100)
}
