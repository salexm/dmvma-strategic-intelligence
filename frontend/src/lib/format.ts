const DATE = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium' })
const DATE_TIME = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' })
const NUMBER = new Intl.NumberFormat('en-US', { maximumFractionDigits: 1 })
const USD = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' })

export const UNKNOWN = 'Not known'

/** A plain date ("2026-01-31") is a calendar day, not midnight in some time zone. */
function parse(value: string): Date {
  return new Date(value.length === 10 ? `${value}T12:00:00` : value)
}
export const formatDate = (value: string | null): string =>
  value ? DATE.format(parse(value)) : UNKNOWN
export const formatDateTime = (value: string | null): string =>
  value ? DATE_TIME.format(parse(value)) : UNKNOWN
export const formatNumber = (value: number | null): string =>
  value === null ? UNKNOWN : NUMBER.format(value)
export const formatUsd = (value: number): string =>
  value > 0 && value < 0.01 ? 'under $0.01' : USD.format(value)
export const formatPercent = (value: number | null): string =>
  value === null ? UNKNOWN : `${Math.round(value * 100)}%`
export const plural = (n: number, one: string, many = `${one}s`): string =>
  `${formatNumber(n)} ${n === 1 ? one : many}`

/** Only ordinary web links become links, whatever the stored text says. */
export function webLink(url: string | null): string | null {
  if (!url) return null
  try {
    const { protocol } = new URL(url)
    return protocol === 'https:' || protocol === 'http:' ? url : null
  } catch {
    return null
  }
}
export function hostName(url: string): string {
  return new URL(url).hostname.replace(/^www\./, '')
}
