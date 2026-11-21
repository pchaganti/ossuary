// The eight docket states, as words. The chip shows the word first and the tint second
// (docs/ui-spec.md section 2), so every state exists here as text and not only as a colour.
export const STATES = [
  'VALID',
  'UNVERIFIABLE',
  'STALE',
  'REFUTED',
  'CONTRADICTED',
  'SUPERSEDED',
  'GONE',
  'QUARANTINED',
] as const

export type State = (typeof STATES)[number]

// A claim awaits review in these states. VALID, SUPERSEDED and QUARANTINED do not
// (docs/ui-acceptance-checks.md D1).
export const NEEDS_REVIEW: readonly State[] = ['STALE', 'REFUTED', 'GONE', 'UNVERIFIABLE', 'CONTRADICTED']

export const isState = (s: unknown): s is State => typeof s === 'string' && (STATES as readonly string[]).includes(s)

export const needsReview = (s: string): boolean => (NEEDS_REVIEW as readonly string[]).includes(s)
