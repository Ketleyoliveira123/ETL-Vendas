/** Formatação por idioma. A moeda é sempre o real: os dados de exemplo estão em reais. */

export function formatarNumero(valor: number, locale: string): string {
  return new Intl.NumberFormat(locale).format(valor)
}

export function formatarMoeda(valor: number, locale: string): string {
  return new Intl.NumberFormat(locale, {
    style: 'currency',
    currency: 'BRL',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(valor)
}
