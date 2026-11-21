// Small pure formatters. No clock is read except `Date.now()` for a relative age, and nothing ticks.
export const short = (sha?: string | null): string => (sha ? sha.slice(0, 7) : '')
export const hash4 = (h?: string | null): string => (h ? `${h.slice(0, 4)}…` : '')

export function ago(iso?: string | null, now: number = Date.now()): string {
  if (!iso) return ''
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return ''
  const s = Math.max(0, Math.round((now - t) / 1000))
  if (s < 60) return 'now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}

export function localTime(iso?: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

export function month(iso?: string | null): string {
  const d = iso ? new Date(iso) : null
  if (!d || Number.isNaN(d.getTime())) return 'Undated'
  return d.toLocaleString(undefined, { month: 'long', year: 'numeric' })
}
