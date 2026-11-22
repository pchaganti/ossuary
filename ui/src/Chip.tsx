import { isState } from './states'

// Custom because the SDK's Badge has five colour variants and no per-state tint: this chip is the state word at
// an 18% tint with a 45% border (docs/ui-spec.md section 2), one class per state.
// A state chip: the word first, the tint second. The word is always rendered, so a screen reader reads the
// state and a low-contrast view still shows it. A state outside the eight is shown as its word with the
// neutral tint, never dropped.
export function Chip({ state }: { state: string }) {
  if (!state) return null // a claim with no docket row renders no chip, never an empty one
  const known = isState(state)
  return <span className={`oss-chip ${known ? `s-${state.toLowerCase()}` : ''}`}>{state}</span>
}
