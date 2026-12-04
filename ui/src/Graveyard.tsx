import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import * as sdk from '@kirocrew/app-sdk'
import { useAppApi, useAppInfo, useNavBadge } from '@kirocrew/app-sdk'
import { Btn, EmptyState, PageHeader, Skeleton } from '@kirocrew/app-sdk/ui'
import { countReview, failingTest, getClaim, getGraveyard, getObituary, reason, startSweep, type DeathRow, type GraveRow } from './api'
import { Chip } from './Chip'
import { RepoPicker, rememberedRepo } from './RepoPicker'
import { Banner, Styles, useRootClass } from './Surface'
import { AUDIT_PROMPT, AUDITOR_AGENT, BANNER, EMPTY_DOCKET_HINT, EMPTY_GRAVEYARD, EMPTY_GRAVEYARD_TIP } from './copy'
import { month, short } from './format'

// The line under a dead belief: what replaced it, or what settled it, and the commit.
// At most this many REFUTED rows are read for their failing test; the rest keep the fallback line.
const NODE_READS = 25

function settled(r: GraveRow, node?: string): string {
  const c = short(r.settled_commit)
  if (r.state === 'SUPERSEDED' && r.replaced_by) return `→ ${r.replaced_by.predicate} ${r.replaced_by.object}${c ? ` · ${c}` : ''}`
  if (r.state === 'GONE') return `anchor missing${c ? ` at ${c}` : ''}`
  if (r.state === 'REFUTED') return `${node ? `failed ${node}` : 'test failed'}${c ? ` · ${c}` : ''}`
  if (r.state === 'CONTRADICTED') return `disagrees with a live claim${c ? ` · ${c}` : ''}`
  if (r.state === 'STALE') return `drifted${c ? ` at ${c}` : ''}`
  if (r.state === 'UNVERIFIABLE') return `cannot be resolved${c ? ` at ${c}` : ''}`
  return c
}

function flatIds(groups: { rows: GraveRow[] }[]): [string, number][] {
  const out: [string, number][] = []
  for (const g of groups) for (const r of g.rows) out.push([r.claim_id, out.length])
  return out
}

// Custom because the SDK has no launcher button: it draws only when the host provides `useChatLauncher`. The hook is
// called inside this component, which exists only when the launcher does, so hook order never changes.
function AuditButton({ row }: { row: GraveRow | null }) {
  const { openChat } = (sdk.useChatLauncher as NonNullable<typeof sdk.useChatLauncher>)()
  return (
    <Btn
      disabled={!row}
      onClick={() => row && openChat({ message: AUDIT_PROMPT(row.recorded_text), autoSend: false, agent: AUDITOR_AGENT })}
    >
      Audit a claim
    </Btn>
  )
}

export default function Graveyard() {
  const api = useAppApi()
  const info = useAppInfo()
  const setBadge = useNavBadge()
  const apiRef = useRef(api)
  apiRef.current = api
  const badgeRef = useRef(setBadge)
  badgeRef.current = setBadge
  const rootClass = useRootClass()
  const active = info.active !== false

  const [rows, setRows] = useState<GraveRow[]>([])
  const [loaded, setLoaded] = useState(false)
  const [failed, setFailed] = useState(false)
  const [selected, setSelected] = useState<string | null>(null)
  const [sweep, setSweep] = useState<string | null>(null)
  const [nodes, setNodes] = useState<Record<string, string>>({})
  const [overnight, setOvernight] = useState<DeathRow[]>([])
  const [repo, setRepo] = useState<string | null>(rememberedRepo())
  const repoRef = useRef<string | null>(repo)

  const load = useCallback(async () => {
    try {
      const named = repoRef.current ?? undefined
      const [grave, n] = await Promise.all([getGraveyard(apiRef.current, named), countReview(apiRef.current, named)])
      setRows(grave.claims)
      setFailed(false)
      // The failing test of each REFUTED row comes from GET /claims/{id}. A read that fails or finds no node
      // leaves that row on the fallback line "test failed", and never sets the page's error banner.
      const refuted = grave.claims.filter((r) => r.state === 'REFUTED').slice(0, NODE_READS)
      const found = await Promise.all(
        refuted.map((r) =>
          getClaim(apiRef.current, r.claim_id)
            .then((d) => [r.claim_id, failingTest(d)] as const)
            .catch(() => [r.claim_id, null] as const),
        ),
      )
      setNodes(Object.fromEntries(found.filter((f): f is [string, string] => f[1] !== null)))
      // "Died overnight" reads GET /obituary, the same rows the file lists. A failed read leaves the section absent,
      // as an empty window does; the page's banner stays about the Graveyard list.
      setOvernight(await getObituary(apiRef.current, named).catch(() => [] as DeathRow[]))
      // useNavBadge takes a number; the largest the badge can show is 99 (see the hand-back on "99+").
      badgeRef.current(Math.min(n, 99))
    } catch {
      setFailed(true)
    } finally {
      setLoaded(true)
    }
  }, [])

  // Read on mount and when the surface turns visible. No timer: there is no job event to wait for.
  useEffect(() => {
    if (active) void load()
  }, [active, load])

  const chooseRepo = (next: string | null) => {
    repoRef.current = next
    setRepo(next)
    void load()
  }

  const runSweep = async () => {
    try {
      const got = await startSweep(apiRef.current)
      setSweep(`Sweep started, job ${got.job_id}.`)
    } catch (e) {
      const r = reason(e)
      setSweep(r.status === 409 ? r.text : `Sweep failed: ${r.text}`)
    }
    void load() // the count can change after a run starts, and no job event says when
  }

  const groups = useMemo(() => {
    const out: { month: string; rows: GraveRow[] }[] = []
    for (const r of rows) {
      const m = month(r.settled_at)
      const last = out[out.length - 1]
      if (last && last.month === m) last.rows.push(r)
      else out.push({ month: m, rows: [r] })
    }
    return out
  }, [rows])

  const current = rows.find((r) => r.claim_id === selected) ?? rows[0] ?? null
  const pos = useMemo(() => new Map(flatIds(groups)), [groups])
  const launcher = typeof sdk.useChatLauncher === 'function'

  return (
    <div className={rootClass} data-ossuary="graveyard">
      <Styles />
      <PageHeader title="Graveyard" actions={rows.length ? <span className="oss-meta">{rows.length} dead</span> : undefined} />
      <div className="oss-bar">
        <RepoPicker api={api} value={repo} onChange={chooseRepo} />
        <Btn onClick={() => void runSweep()}>Run sweep now</Btn>
        {launcher ? <AuditButton row={current} /> : null}
        {sweep ? <span className="oss-meta oss-grow" role="status">{sweep}</span> : null}
      </div>
      {failed ? <Banner onRetry={() => void load()}>{BANNER}</Banner> : null}
      {!loaded && !rows.length ? (
        <div role="status" aria-label="Loading">
          <Skeleton className="oss-skel" />
          <Skeleton className="oss-skel" />
          <Skeleton className="oss-skel" />
        </div>
      ) : loaded && !failed && !rows.length ? (
        <>
          <EmptyState icon={null} title={EMPTY_GRAVEYARD} subtitle={EMPTY_GRAVEYARD_TIP} />
          <div className="oss-bar">
            <span className="oss-grow oss-meta">{EMPTY_DOCKET_HINT}</span>
          </div>
        </>
      ) : (
        <div className="oss-page">
          {overnight.length ? (
            <section aria-label="Died overnight">
              <div className="oss-month">Died overnight</div>
              <ul className="oss-ul" role="list" aria-label="Died overnight">
                {overnight.map((d) => (
                  <li key={d.claim_id} className="oss-grave" role="listitem">
                    <Chip state={d.state} />
                    <div className="oss-text">
                      <div>{d.recorded_text}</div>
                      <div className="oss-meta">
                        {d.reason}
                        {d.killed_by ? ` · ${short(d.killed_by)}` : ''}
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
          {groups.map((g) => (
            <section key={g.month} aria-label={g.month}>
              <div className="oss-month">{g.month}</div>
              <ul className="oss-ul" role="listbox" aria-label={g.month}>
                {g.rows.map((r) => {
                  const on = current?.claim_id === r.claim_id
                  const i = pos.get(r.claim_id) ?? 0
                  return (
                    <li
                      key={r.claim_id}
                      id={`grave-${r.claim_id}`}
                      className="oss-grave"
                      role="option"
                      aria-selected={on}
                      aria-setsize={rows.length}
                      aria-posinset={i + 1}
                      tabIndex={on ? 0 : -1}
                      onClick={() => setSelected(r.claim_id)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') (e.preventDefault(), setSelected(r.claim_id))
                        else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                          e.preventDefault()
                          const ids = [...pos.keys()]
                          const j = e.key === 'ArrowDown' ? Math.min(ids.length - 1, i + 1) : Math.max(0, i - 1)
                          setSelected(ids[j])
                          document.getElementById(`grave-${ids[j]}`)?.focus()
                        }
                      }}
                    >
                      <Chip state={r.state} />
                      <div className="oss-text">
                        <div>{r.recorded_text}</div>
                        <div className="oss-meta">{settled(r, nodes[r.claim_id])}</div>
                      </div>
                    </li>
                  )
                })}
              </ul>
            </section>
          ))}
        </div>
      )}
    </div>
  )
}
