/**
 * Formatação de números e horários para exibição (pt-BR).
 *
 * Moeda: a API devolve só números. A unidade vem da documentação do projeto: o
 * README.md apresenta o faturamento em reais ("Faturamento total: R$ 18.884,70" e a
 * tabela por cidade em R$). Se essa premissa mudar, ajuste só `MOEDA`.
 */
export const MOEDA = 'BRL'

const inteiro = new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 0 })
const moeda = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: MOEDA })
const hora = new Intl.DateTimeFormat('pt-BR', { hour: '2-digit', minute: '2-digit', second: '2-digit' })

export function formatarInteiro(valor: number): string {
  return inteiro.format(valor)
}

export function formatarMoeda(valor: number): string {
  return moeda.format(valor)
}

/** Hora local de um instante em milissegundos (ex.: quando a consulta foi feita). */
export function formatarHora(instante: number): string {
  return hora.format(instante)
}

const MIB = 1024 * 1024
const decimal = new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 1 })
const dataHora = new Intl.DateTimeFormat('pt-BR', { dateStyle: 'short', timeStyle: 'medium' })

/** Tamanho em bytes, KiB ou MiB (base 1024, como os limites da API). */
export function formatarTamanho(bytes: number): string {
  if (bytes < 1024) return `${formatarInteiro(bytes)} B`
  if (bytes < MIB) return `${decimal.format(bytes / 1024)} KiB`
  return `${decimal.format(bytes / MIB)} MiB`
}

/** Data da API (UTC, `AAAA-MM-DDTHH:MM:SS.mmmZ`) no fuso local. Data inválida → "—". */
export function formatarDataHora(iso: string): string {
  const instante = Date.parse(iso)
  return Number.isNaN(instante) ? '—' : dataHora.format(instante)
}
