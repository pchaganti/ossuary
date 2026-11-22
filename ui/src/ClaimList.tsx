import { useEffect, useRef, useState } from 'react'
import { Chip } from './Chip'
import { ago } from './format'
import type { ClaimRow } from './api'

export const ROW_HEIGHT = 44
// Virtualised at 25 rows (docs/ui-spec.md section 3): never more than this many are in the document.
export const WINDOW = 25

// Custom because the SDK has no virtualised list and the spec fixes the window at 25 rows of 44px.
export function ClaimList({
  rows,
  selectedId,
  onSelect,
  onOpen,
}: {
  rows: ClaimRow[]
  selectedId: string | null
  onSelect: (id: string) => void
  onOpen: (id: string) => void
}) {
  const box = useRef<HTMLDivElement>(null)
  const items = useRef(new Map<string, HTMLLIElement>())
  const byKeyboard = useRef(false)
  const [top, setTop] = useState(0)

  const maxStart = Math.max(0, rows.length - WINDOW)
  const start = Math.min(maxStart, Math.max(0, Math.floor(top / ROW_HEIGHT)))
  const visible = rows.slice(start, start + WINDOW)
  const index = rows.findIndex((r) => r.claim_id === selectedId)

  useEffect(() => {
    if (byKeyboard.current && selectedId) {
      items.current.get(selectedId)?.focus()
      byKeyboard.current = false
    }
  }, [selectedId, start])

  useEffect(() => {
    // The list remounts when the Inspector closes: put focus back on the selected row.
    if (selectedId) items.current.get(selectedId)?.focus()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const move = (to: number) => {
    const next = Math.min(rows.length - 1, Math.max(0, to))
    const el = box.current
    if (!rows[next] || !el) return
    byKeyboard.current = true
    onSelect(rows[next].claim_id)
    const rowTop = next * ROW_HEIGHT
    if (rowTop < el.scrollTop) el.scrollTop = rowTop
    else if (rowTop + ROW_HEIGHT > el.scrollTop + el.clientHeight) el.scrollTop = rowTop + ROW_HEIGHT - el.clientHeight
  }

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') (e.preventDefault(), move(index < 0 ? 0 : index + 1))
    else if (e.key === 'ArrowUp') (e.preventDefault(), move(index < 0 ? 0 : index - 1))
    else if (e.key === 'Home') (e.preventDefault(), move(0))
    else if (e.key === 'End') (e.preventDefault(), move(rows.length - 1))
    else if ((e.key === 'Enter' || e.key === ' ') && selectedId) (e.preventDefault(), onOpen(selectedId))
  }

  return (
    <div className="oss-list" ref={box} onScroll={(e) => setTop(e.currentTarget.scrollTop)}>
      <ul
        className="oss-ul"
        role="listbox"
        aria-label="Claims"
        style={{ height: rows.length * ROW_HEIGHT, position: 'relative' }}
        onKeyDown={onKey}
      >
        {visible.map((c, i) => {
          // A virtualised selected row may be out of the window, and then nothing in the
          // document holds the Tab stop. The first visible row keeps it in that case.
          const selectedVisible = index >= start && index < start + WINDOW
          const selected = c.claim_id === selectedId
          const path = c.paths?.[0] ?? ''
          const age = ago(c.since)
          return (
            <li
              key={c.claim_id}
              ref={(el) => {
                if (el) items.current.set(c.claim_id, el)
                else items.current.delete(c.claim_id)
              }}
              className="oss-row"
              role="option"
              aria-selected={selected}
              tabIndex={selected || (!selectedVisible && i === 0) ? 0 : -1}
              style={{ position: 'absolute', top: (start + i) * ROW_HEIGHT, left: 0, right: 0 }}
              onClick={() => (onSelect(c.claim_id), onOpen(c.claim_id))}
            >
              <Chip state={c.state} />
              <div className="oss-text">
                <div className="oss-sentence">{c.recorded_text}</div>
                <div className="oss-meta" title={c.since ?? undefined}>
                  <span className="oss-mono">{path}</span>
                  {path && age ? ' · ' : ''}
                  {age}
                </div>
              </div>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
