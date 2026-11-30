import { useCallback, useEffect, useRef, useState } from 'react'
import { useAppApi, useAppInfo } from '@kirocrew/app-sdk'
import { Badge, Btn, PageHeader, SegmentedControl, Skeleton } from '@kirocrew/app-sdk/ui'
import { countReview, hostStatus, indexRepo, listClaims, pendingFilter, type ClaimRow } from './api'
import { ClaimList } from './ClaimList'
import { Inspector } from './Inspector'
import { Banner, Styles, useRootClass } from './Surface'
import {
  BANNER,
  EMPTY_DOCKET,
  FILTERS,
  INDEX_DONE,
  INDEX_EMPTY,
  INDEX_FAILED,
  INDEX_REPO,
  INDEXING,
  YOLO_LABEL,
  YOLO_TIP,
} from './copy'
import { needsReview } from './states'

type Filter = keyof typeof FILTERS

const SEGMENTS = (Object.keys(FILTERS) as Filter[]).map((key) => ({ key, label: FILTERS[key] }))

// Newest check first. `since` is the time of the docket's latest check, or of the write when none exists.
const newest = (a: ClaimRow, b: ClaimRow) =>
  (b.since ?? b.written_at).localeCompare(a.since ?? a.written_at) || b.claim_id.localeCompare(a.claim_id)

export default function Docket() {
  const api = useAppApi()
  const info = useAppInfo()
  const apiRef = useRef(api)
  apiRef.current = api
  // A panel tab stays mounted while hidden. `active` is absent on hosts that predate the flag; absent means visible.
  const active = info.active !== false
  const rootClass = useRootClass()

  const [claims, setClaims] = useState<ClaimRow[]>([])
  const [loaded, setLoaded] = useState(false)
  const [failed, setFailed] = useState(false)
  const [review, setReview] = useState<number | null>(null)
  const [filter, setFilter] = useState<Filter>('all')
  const [selected, setSelected] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [reloadKey, setReloadKey] = useState(0)
  const [yolo, setYolo] = useState(false)
  const [scope, setScope] = useState<string | null>(null)
  const [announce, setAnnounce] = useState('')
  const [indexing, setIndexing] = useState(false)
  const [note, setNote] = useState('')
  const scopeRef = useRef<string | null>(null)
  const seen = useRef(new Map<string, string>())
  const started = useRef(false)
  const statusRead = useRef(false)

  const load = useCallback(async (path: string | null) => {
    try {
      const [list, n] = await Promise.all([listClaims(apiRef.current, { scope: path ?? undefined }), countReview(apiRef.current)])
      const rows = [...list.claims].sort(newest)
      // A state change is announced once, when a read shows a claim in a state it was not in before.
      const changed = rows.filter((c) => seen.current.has(c.claim_id) && seen.current.get(c.claim_id) !== c.state)
      if (changed.length) setAnnounce(changed.map((c) => `${c.state}: ${c.recorded_text}`).join('. '))
      seen.current = new Map(rows.map((c) => [c.claim_id, c.state]))
      setClaims(rows)
      setReview(n)
      setFailed(false)
      setReloadKey((k) => k + 1)
      return rows
    } catch {
      setFailed(true) // the last known claims stay on screen
      return null
    } finally {
      setLoaded(true)
    }
  }, [])

  // An empty ledger on the first open is indexed right here, so the Docket has content before anyone has asked an
  // agent for anything. It runs once per mount and only without a file filter; the button is the retry.
  const index = useCallback(async () => {
    setIndexing(true)
    try {
      const r = await indexRepo(apiRef.current)
      setNote(r.recorded ? INDEX_DONE(r.files, r.recorded) : INDEX_EMPTY)
    } catch {
      setNote(INDEX_FAILED)
    } finally {
      setIndexing(false)
    }
    await load(scopeRef.current)
  }, [load])

  // Read on mount, and again whenever the tab turns visible: there is no job-completion event in 0.13.0 and
  // no timer here. The pending filter from the file menu is read once, before the first list read, and kept
  // in component state, so a refresh does not apply it a second time.
  useEffect(() => {
    if (!active) return
    if (started.current) {
      void load(scopeRef.current)
      return
    }
    started.current = true
    void (async () => {
      let path: string | null = null
      try {
        path = (await pendingFilter(apiRef.current)).path
      } catch {
        path = null
      }
      scopeRef.current = path
      setScope(path)
      const rows = await load(path)
      if (!rows?.length && !path) await index()
    })()
  }, [active, load, index])

  // The badge: one read of the host's /api/status on mount. Any error or absent field draws nothing.
  useEffect(() => {
    if (statusRead.current) return
    statusRead.current = true
    hostStatus(apiRef.current)
      .then((s) => setYolo(s?.yolo === true))
      .catch(() => setYolo(false))
  }, [])

  // `info.session` is the chat this tab belongs to, but no Ossuary route accepts a session key, so the
  // Docket is repo-wide. Reported in the hand-back.

  const rows = claims.filter((c) => (filter === 'review' ? needsReview(c.state) : filter === 'valid' ? c.state === 'VALID' : true))

  const clearScope = () => {
    scopeRef.current = null
    setScope(null)
    void load(null)
  }

  return (
    <div className={rootClass} data-ossuary="docket">
      <Styles />
      <div className="oss-sr" role="status" aria-live="polite">{announce}</div>
      {open ? (
        <Inspector id={open} reloadKey={reloadKey} onBack={() => setOpen(null)} onChanged={() => void load(scopeRef.current)} />
      ) : (
        <>
          <PageHeader title="Ossuary" actions={claims.length ? <span className="oss-meta">{review ?? 0} need review</span> : undefined} />
          <div className="oss-bar">
            <SegmentedControl segments={SEGMENTS} value={filter} onChange={(k) => setFilter(k as Filter)} ariaLabel="Filter claims" />
            <span className="oss-grow" />
            <Btn onClick={() => void load(scopeRef.current)}>Refresh</Btn>
          </div>
          {yolo ? (
            <div className="oss-filterline">
              <Badge variant="warn" title={YOLO_TIP}>{YOLO_LABEL}</Badge>
            </div>
          ) : null}
          {scope ? (
            <div className="oss-filterline">
              <span className="oss-mono">{scope}</span>
              <Btn onClick={clearScope}>Show all</Btn>
            </div>
          ) : null}
          {note ? (
            <div className="oss-filterline">
              <span className="oss-meta">{note}</span>
            </div>
          ) : null}
          {failed ? <Banner onRetry={() => void load(scopeRef.current)}>{BANNER}</Banner> : null}
          {!loaded && !claims.length ? (
            <div aria-label="Loading">
              <Skeleton className="oss-skel" />
              <Skeleton className="oss-skel" />
              <Skeleton className="oss-skel" />
            </div>
          ) : loaded && !failed && !claims.length ? (
            <div className="oss-bar">
              <span className="oss-grow oss-meta">{EMPTY_DOCKET}</span>
              <Btn onClick={() => void index()} disabled={indexing}>{indexing ? INDEXING : INDEX_REPO}</Btn>
            </div>
          ) : (
            <ClaimList rows={rows} selectedId={selected} onSelect={setSelected} onOpen={setOpen} />
          )}
        </>
      )}
    </div>
  )
}
