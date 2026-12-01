import { useCallback, useEffect, useRef, useState } from 'react'
import { useAppApi } from '@kirocrew/app-sdk'
import { Btn, Skeleton } from '@kirocrew/app-sdk/ui'
import { getClaim, recheck, reason, type AnchorRow, type CheckRow, type ClaimDetail, type Finding } from './api'
import { Chip } from './Chip'
import { Banner } from './Surface'
import { ago, hash4, localTime, short } from './format'
import { BANNER, NEVER_CHECKED, UNRESOLVABLE } from './copy'

const NEUTRAL = ['MATCH', 'RESOLVED', 'PASSED']
const MISSING = ['FILE_ABSENT', 'RECORDED_OBJECT_MISSING', 'SYMBOL_NOT_FOUND', 'TEST_NOT_FOUND']
const SCHEMA_ONLY = ['config_key', 'external']
// The five anchor kinds, in the order of docs/ui-spec.md section 4. Each is listed with one mark.
const KINDS = ['path_blob', 'symbol_span', 'test_node', 'config_key', 'external'] as const
const RANK = ['✗', '–', '✓', '·', '']

// One mark per anchor (docs/ui-spec.md section 4). The words are what a screen reader gets.
function mark(a: AnchorRow, f: Finding | undefined, decisive: Set<string | null>): [string, string] {
  if (SCHEMA_ONLY.includes(a.kind)) return ['·', 'schema-only in v1']
  if (!f) return ['', 'not checked']
  if (NEUTRAL.includes(f.verdict)) return ['✓', 'resolves and matches']
  if (f.verdict === 'CONTEXT') return ['–', 'moved, context only']
  return decisive.has(a.anchor_id) ? ['✗', 'moved or failing, deciding the state'] : ['–', 'moved, context only']
}

// One mark for a kind. A claim can hold several anchors of one kind, and the worst mark speaks. A kind the claim
// does not record has no mark and says so; the two schema-only kinds read `·` whether recorded or not.
function kindMark(kind: string, anchors: AnchorRow[], findings: Finding[], decisive: Set<string | null>): [string, string] {
  if (SCHEMA_ONLY.includes(kind)) return ['·', 'schema-only in v1']
  const own = anchors.filter((a) => a.kind === kind)
  if (!own.length) return ['', 'not recorded']
  return own
    .map((a) => mark(a, findings.find((f) => f.anchor_id === a.anchor_id), decisive))
    .sort((x, y) => RANK.indexOf(x[0]) - RANK.indexOf(y[0]))[0]
}

// What a check changed, in one phrase. A record-time check reads "anchors resolved", never "test passed":
// a shallow check proves the test node resolves and does not run it.
function what(c: CheckRow): string {
  const f = c.detail?.findings ?? []
  const drift = f.find((x) => x.verdict === 'DRIFT')
  if (c.outcome === 'STALE' && drift)
    return `${drift.kind === 'symbol_span' ? 'span' : 'blob'} ${hash4(drift.recorded)} → ${hash4(drift.current)}`
  if (c.outcome === 'VALID') return c.reran_tests ? 'anchors resolved, tests passed' : 'anchors resolved'
  if (c.outcome === 'GONE') return `${f.find((x) => x.verdict === 'GONE')?.path ?? 'anchor'} absent`
  if (c.outcome === 'REFUTED') return `${f.find((x) => x.verdict === 'REFUTED')?.test_node ?? 'test'} failed`
  return f.find((x) => x.verdict === 'UNRESOLVED')?.reason ?? ''
}

function evidenceText(d: ClaimDetail, speaking: CheckRow | null): string {
  const lines = [`${d.state} ${d.claim_id}`, d.recorded_text, `recorded at ${short(d.commit_sha)}`]
  if (speaking) lines.push(`checked at ${short(speaking.head_at_check)} on ${speaking.checked_at}`)
  for (const f of d.drift) {
    lines.push(`${f.kind} ${f.symbol ?? f.path ?? ''}: ${f.recorded ?? ''} -> ${f.current ?? ''}`)
    if (f.first_change?.commit) lines.push(`first change ${f.first_change.commit} ${f.first_change.committed_at ?? ''}`)
  }
  for (const c of d.checks) lines.push(`${short(c.head_at_check)} ${c.outcome} ${what(c)}`)
  return lines.join('\n')
}

export function Inspector({
  id,
  reloadKey,
  onBack,
  onChanged,
}: {
  id: string
  reloadKey: number
  onBack: () => void
  onChanged: () => void
}) {
  const api = useAppApi()
  const apiRef = useRef(api)
  apiRef.current = api
  const [data, setData] = useState<ClaimDetail | null>(null)
  const [failed, setFailed] = useState(false)
  const [loading, setLoading] = useState(true)
  const [skeleton, setSkeleton] = useState(false)
  const [running, setRunning] = useState<{ before: string | null; job?: string } | null>(null)
  const sectionRef = useRef<HTMLElement>(null)
  const alive = useRef(true)
  useEffect(() => {
    // The list unmounts under the Inspector, so the row that had focus is gone: land inside instead.
    sectionRef.current?.querySelector('button')?.focus()
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [id])
  const [copied, setCopied] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const runningRef = useRef(running)
  runningRef.current = running

  const read = useCallback(async () => {
    // Loading shows a band skeleton only if the answer is slower than 120ms; a faster answer skips it.
    const timer = setTimeout(() => setSkeleton(true), 120)
    try {
      const got = await getClaim(apiRef.current, id)
      setData(got)
      setFailed(false)
      const latest = [...got.checks].sort((a, b) => b.check_id.localeCompare(a.check_id))[0]?.check_id ?? null
      const r = runningRef.current
      if (r && latest !== r.before) {
        setRunning(null)
        onChanged()
      }
    } catch {
      setFailed(true)
    } finally {
      clearTimeout(timer)
      setSkeleton(false)
      setLoading(false)
    }
  }, [id, onChanged])

  useEffect(() => {
    setData(null)
    setLoading(true)
    void read()
  }, [id]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (reloadKey > 0) void read()
  }, [reloadKey]) // eslint-disable-line react-hooks/exhaustive-deps

  const checks = data ? [...data.checks].sort((a, b) => b.check_id.localeCompare(a.check_id)) : []
  const speaking = data ? (checks.find((c) => c.check_id === data.check_id) ?? checks[0] ?? null) : null
  const findings = speaking?.detail?.findings ?? []
  const decisive = new Set<string | null>(speaking?.detail?.decisive ?? [])

  const startRecheck = async () => {
    if (!data) return
    setNote(null)
    setRunning({ before: checks[0]?.check_id ?? null })
    try {
      const got = await recheck(apiRef.current, id)
      if (!got.job_id) {
        setRunning(null)
        await read()
        return
      }
      // The host runs the check as a job: poll until a new check lands, so the button cannot stick.
      setRunning({ before: checks[0]?.check_id ?? null, job: got.job_id })
      for (let i = 0; i < 30; i++) {
        await new Promise((r) => setTimeout(r, 2000))
        if (!alive.current) return
        await read()
        if (!runningRef.current) return
      }
      if (alive.current && runningRef.current) {
        setRunning(null)
        setNote('The re-check is still running; refresh to see it.')
      }
    } catch (e) {
      setRunning(null)
      setNote(reason(e).text)
    }
  }

  const copy = async () => {
    if (!data) return
    try {
      await navigator.clipboard.writeText(evidenceText(data, speaking))
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      setNote('The clipboard refused the copy.')
    }
  }

  return (
    <section className="oss-inspector" data-ossuary="inspector" aria-label="Evidence" ref={sectionRef}>
      <div className="oss-ihead">
        <Btn onClick={onBack}>Docket</Btn>
        <span className="oss-label oss-grow">Evidence</span>
        {data ? <Chip state={data.state} /> : null}
      </div>

      {failed ? (
        <Banner onRetry={() => void read()}>{BANNER}</Banner>
      ) : null}
      {failed && data ? (
        <div className="oss-meta">
          Last computed {data.state}
          {speaking ? ` at ${speaking.checked_at}` : ` since ${data.since ?? data.written_at}`}.
        </div>
      ) : null}

      {loading && !data && skeleton ? (
        <Skeleton className="oss-skel" />
      ) : null}

      {data ? (
        <>
          <div className="oss-claim">{data.recorded_text}</div>
          <Band data={data} speaking={speaking} findings={findings} decisive={decisive} never={checks.length === 0} />

          <section aria-label="Checks">
            <div className="oss-label">Checks</div>
            {checks.map((c) => (
              <div className="oss-check" key={c.check_id} title={c.checked_at}>
                <span className="oss-mono">{short(c.head_at_check)}</span>
                <Chip state={c.outcome} />
                <span className="oss-meta">
                  {what(c)} · {ago(c.checked_at)}
                </span>
              </div>
            ))}
          </section>

          <section aria-label="Anchors">
            <div className="oss-label">Anchors</div>
            <div className="oss-anchors">
              {KINDS.map((kind) => {
                const [glyph, words] = kindMark(kind, data.anchors, findings, decisive)
                return (
                  <span className={`oss-mono${words === 'not recorded' ? ' oss-absent' : ''}`} key={kind}>
                    {kind} <span aria-label={words} title={words}>{glyph}</span>
                  </span>
                )
              })}
            </div>
          </section>

          <div className="oss-actions">
            <span className="oss-inline">
              <Btn primary onClick={() => void startRecheck()} disabled={running !== null}>
                {running ? 'Checking…' : 'Re-check'}
              </Btn>
              {running?.job ? <span className="oss-mono" title="job id">{running.job}</span> : null}
            </span>
            <Btn onClick={() => void copy()}>{copied ? 'Copied' : 'Copy evidence'}</Btn>
            {/* No Ossuary route returns a repository URL, so there is nothing to open. Reported, not built. */}
            <Btn disabled title="No Ossuary route returns a repository URL.">Open at commit</Btn>
          </div>
          {note ? <div className="oss-meta" role="status">{note}</div> : null}
        </>
      ) : null}
    </section>
  )
}

function Hash({ label, hash, commit }: { label: string; hash: string | null; commit: string }) {
  return (
    <div className="oss-hashcard">
      <div className="oss-label">{label}</div>
      <div className="oss-mono">{hash4(hash)}</div>
      <div className="oss-meta">{commit}</div>
    </div>
  )
}

// The drift band is the hero: two hash cards with a solid band between them. On a symbol claim the cards are
// span hashes and the file blob is one muted context line; on a file-level claim they are blob hashes.
function Band({
  data,
  speaking,
  findings,
  decisive,
  never,
}: {
  data: ClaimDetail
  speaking: CheckRow | null
  findings: Finding[]
  decisive: Set<string | null>
  never: boolean
}) {
  if (never) return <div className="oss-meta">{NEVER_CHECKED(short(data.commit_sha))}</div>
  const head = short(speaking?.head_at_check)
  const drift = findings.find((f) => f.verdict === 'DRIFT' && decisive.has(f.anchor_id)) ?? findings.find((f) => f.verdict === 'DRIFT')
  if (data.state === 'STALE' && drift) {
    const blob = findings.find((f) => f.verdict === 'CONTEXT' && f.kind === 'path_blob' && f.path === drift.path)
    const fc = drift.first_change
    return (
      <section aria-label="Drift">
        <div className="oss-mono">{drift.kind === 'symbol_span' ? `${drift.symbol}, symbol span` : `${drift.path}, file blob`}</div>
        <div className="oss-band">
          <Hash label="Recorded" hash={drift.recorded} commit={`at ${short(data.commit_sha)}`} />
          <div className="oss-drift">drift</div>
          <div className="oss-hashcard oss-cur">
            <div className="oss-label">Current</div>
            <div className="oss-mono">{hash4(drift.current)}</div>
            <div className="oss-meta">at HEAD {head}</div>
          </div>
        </div>
        <div className="oss-kv">
          <span className="oss-label">First change</span>
          <span className="oss-mono">
            {fc?.commit ? `${short(fc.commit)} · ${localTime(fc.committed_at)}` : `unavailable${fc?.unavailable ? ` (${fc.unavailable})` : ''}`}
          </span>
        </div>
        {blob ? <div className="oss-meta">file blob {hash4(blob.recorded)} {hash4(blob.current)}, context only</div> : null}
      </section>
    )
  }
  const bad = findings.find((f) => f.verdict === 'UNRESOLVED' || f.verdict === 'GONE' || f.verdict === 'REFUTED')
  if (bad && ['UNVERIFIABLE', 'GONE', 'REFUTED'].includes(data.state)) {
    const anchor = data.anchors.find((a) => a.anchor_id === bad.anchor_id)
    const recorded = anchor?.span_sha ?? anchor?.blob_sha ?? null
    const line =
      data.state === 'UNVERIFIABLE'
        ? bad.reason && !MISSING.includes(bad.reason)
          ? `Anchor cannot be resolved at ${head} (${bad.reason}). UNVERIFIABLE, not valid.`
          : UNRESOLVABLE(head)
        : data.state === 'GONE'
          ? `${bad.path ?? 'The anchored path'} is absent at ${head}. GONE.`
          : `${bad.test_node ?? 'The cited test'} failed at ${head}. REFUTED.`
    return (
      <section aria-label="Drift">
        <div className="oss-band one">
          <Hash label="Recorded" hash={recorded} commit={`at ${short(data.commit_sha)}`} />
          <div className="oss-drift" aria-hidden="true" />
          <div className="oss-hashcard oss-cur" aria-hidden="true" />
        </div>
        <div className="oss-meta">{line}</div>
      </section>
    )
  }
  if (data.state === 'SUPERSEDED') {
    const by = data.superseded_by.map((s) => s.recorded_text).join('; ')
    return <div className="oss-meta">Replaced by: {by || 'a newer claim'}. SUPERSEDED, history only.</div>
  }
  if (data.state === 'CONTRADICTED')
    return <div className="oss-meta">Another claim records a different object for the same subject and predicate. CONTRADICTED, neither is current.</div>
  if (data.state === 'QUARANTINED')
    return <div className="oss-meta">No anchor of this claim resolves in v1. QUARANTINED.</div>
  return <div className="oss-meta">All anchors resolve at {head}.</div>
}
