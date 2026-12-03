// Types and calls for the in-gateway routes of backend/routes.py. These are the only endpoints the screens use:
//   GET  /claims            the Docket list and the review count (state, scope_paths, limit, repo)
//   GET  /repos             the repository list the two screens pick from
//   GET  /claims/{id}       the Inspector
//   POST /recheck           Re-check
//   GET  /graveyard         the Graveyard
//   POST /sweep             Run sweep now
//   GET  /pending-filter    the file menu item's path, read once
//   GET  /obituary          the Graveyard's "Died overnight" section, the last 24 hours
// plus the host's GET /api/status for the auto-approve badge.
import type { AppApi } from '@kirocrew/app-sdk'
import { API } from './copy'
import { NEEDS_REVIEW } from './states'

export interface ClaimRow {
  claim_id: string
  recorded_text: string
  subject: string
  predicate: string
  object: string
  state: string
  since: string | null
  check_id: string | null
  commit_sha: string
  written_at: string
  scope_paths: string[]
  supersedes: string | null
  author_agent: string
  paths: string[]
}
export interface ClaimsResponse {
  claims: ClaimRow[]
  total: number
}

export interface FirstChange {
  commit: string | null
  committed_at: string | null
  subject: string | null
  unavailable: string | null
}
export interface Finding {
  anchor_id: string | null
  kind: string
  verdict: string
  reason: string | null
  path: string | null
  symbol: string | null
  test_node: string | null
  recorded: string | null
  current: string | null
  first_change: FirstChange | null
}
export interface CheckDetail {
  head: string
  recorded_commit: string
  findings: Finding[]
  decisive: string[]
}
export interface CheckRow {
  check_id: string
  checked_at: string
  head_at_check: string | null
  outcome: string
  reran_tests: boolean
  detail: CheckDetail | null
}
export interface AnchorRow {
  anchor_id: string
  kind: string
  path: string | null
  symbol: string | null
  blob_sha: string | null
  span_sha: string | null
  test_node: string | null
  value: string | null
}
export interface ClaimDetail extends ClaimRow {
  anchors: AnchorRow[]
  checks: CheckRow[]
  drift: Finding[]
  superseded_by: { claim_id: string; recorded_text: string }[]
}

export interface GraveRow {
  claim_id: string
  recorded_text: string
  state: string
  replaced_by: { claim_id: string; recorded_text: string; predicate: string; object: string } | null
  settled_commit: string | null
  settled_at: string | null
}

// One row of GET /obituary: the same deaths, for the same window, that memory/OBITUARY.md lists.
export interface DeathRow {
  claim_id: string
  recorded_text: string
  state: string
  killed_by: string | null
  reason: string
  first_seen: string
}

export const MAX_CLAIMS = 200

const qs = (o: Record<string, string | number | undefined>) =>
  Object.entries(o)
    .filter(([, v]) => v !== undefined && v !== '')
    .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`)
    .join('&')

// One row of GET /repos: a repository the ledger holds claims about, and the configured one while it is empty.
export interface RepoRow {
  repo_id: string
  claims: number
  last_written_at: string | null
}

// One install serves any repository a session works in, so every read names one. No `repo` means the repoPath setting.
export const getRepos = (api: AppApi) => api.get<{ repos: RepoRow[]; configured: string | null }>(`${API}/repos`)

export const listClaims = (api: AppApi, o: { scope?: string; repo?: string } = {}) =>
  api.get<ClaimsResponse>(`${API}/claims?${qs({ limit: MAX_CLAIMS, scope_paths: o.scope, repo: o.repo })}`)

// `total` counts every match before the limit, so limit=1 is enough to count.
export const countReview = async (api: AppApi, repo?: string): Promise<number> =>
  (await api.get<ClaimsResponse>(`${API}/claims?${qs({ state: NEEDS_REVIEW.join(','), limit: 1, repo })}`)).total

// The cited test a REFUTED claim failed on: the REFUTED finding of the check the docket points at, else of the
// newest check. `GET /graveyard` carries no test node, so the Graveyard reads it here.
export function failingTest(d: ClaimDetail): string | null {
  const checks = [...d.checks].sort((a, b) => b.check_id.localeCompare(a.check_id))
  const speaking = checks.find((c) => c.check_id === d.check_id) ?? checks[0]
  return speaking?.detail?.findings.find((f) => f.verdict === 'REFUTED' && f.test_node)?.test_node ?? null
}

export const getClaim = (api: AppApi, id: string) => api.get<ClaimDetail>(`${API}/claims/${encodeURIComponent(id)}`)
export const recheck = (api: AppApi, id: string) =>
  api.post<{ job_id?: string; state?: string }>(`${API}/recheck`, { claim_id: id })
// The index run behind the Docket's own button and its first-empty-open: what the repository asserts about itself.
export interface IndexResult {
  head: string
  files: number
  recorded: number
  existing: number
  ambiguous: number
  contained: number
}
export const indexRepo = (api: AppApi, repo?: string) => api.post<IndexResult>(`${API}/index`, repo ? { repo } : {})
export const getObituary = (api: AppApi, repo?: string) =>
  api.get<DeathRow[]>(`${API}/obituary${repo ? `?${qs({ repo })}` : ''}`)
export const getGraveyard = (api: AppApi, repo?: string) =>
  api.get<{ claims: GraveRow[] }>(`${API}/graveyard${repo ? `?${qs({ repo })}` : ''}`)
export const startSweep = (api: AppApi) => api.post<{ started: boolean; job_id: string }>(`${API}/sweep`, {})
export const pendingFilter = (api: AppApi) => api.get<{ path: string | null }>(`${API}/pending-filter`)
export const hostStatus = (api: AppApi) => api.get<{ yolo?: boolean }>('/api/status')

// The route's error body is {"error": "...", "at": "..."}; an AppApiError carries it as text.
export function reason(e: unknown): { status: number; text: string } {
  const err = e as { status?: number; body?: string; message?: string }
  let text = err?.message ?? 'request failed'
  try {
    const parsed = JSON.parse(err?.body ?? '')
    if (typeof parsed?.error === 'string') text = parsed.error
  } catch {
    /* the body was not JSON; the message stands */
  }
  return { status: err?.status ?? 0, text }
}
