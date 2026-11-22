// Every user-facing string that is a sentence, in one place. Each comes from docs/ui-spec.md or names a real
// state; nothing here is placeholder text.
export const BANNER = 'Cannot reach the Ossuary routes. Last known states are shown with their timestamps.'
export const EMPTY_DOCKET = 'No claims for this repository yet. Ask an agent to record one, or run record_claim.'
export const EMPTY_GRAVEYARD = 'Nothing has died here yet.'
export const YOLO_LABEL = 'Auto-approve on'
export const YOLO_TIP = 'Auto-approve is on; the Hooks-page recall gate still runs.'
export const NEVER_CHECKED = (sha: string) => `Recorded at ${sha}, no check yet. The next read checks it.`
export const UNRESOLVABLE = (sha: string) => `Anchor missing at ${sha}. UNVERIFIABLE, not valid.`
export const FILTERS = { all: 'All', review: 'Needs review', valid: 'Valid' } as const
// App-relative: the host SDK resolves these against the app namespace, the way the shipped apps call
// `/campaigns` and `/fleet`. A full `/api/apps/ossuary/...` path matches no declared prefix and the call
// fails before any request is sent, which is the banner the Docket shows.
export const API = ''
export const AUDIT_PROMPT = (claim: string) =>
  `Use recall_claims for ${claim} and show me the docket state before we rely on it.`
// The name the manifest and the agent file declare. The host enumerates agents by their declared `name`
// (kiro_crew/apps/bridges_agents.py, "dispatchable.add(agent_name)"), not by the namespaced file name.
export const AUDITOR_AGENT = 'auditor'
export const SWEEP_JOB_NAME = 'nightly-revalidation'
