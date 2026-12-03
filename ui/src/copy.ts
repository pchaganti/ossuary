// Every user-facing string that is a sentence, in one place. Each comes from docs/ui-spec.md or names a real
// state; nothing here is placeholder text.
export const BANNER = 'Cannot reach the Ossuary routes. Last known states are shown with their timestamps.'
export const EMPTY_DOCKET = 'No claims yet. Ossuary reads this repository and writes down every definition it finds.'
export const EMPTY_DOCKET_HINT = 'Just enabled? Restart the gateway so the two hooks load. Until they do, writes are not gated.'
export const INDEX_REPO = 'Index repository'
export const INDEXING = 'Indexing…'
export const INDEX_DONE = (files: number, recorded: number) =>
  `Indexed ${recorded} ${recorded === 1 ? 'definition' : 'definitions'} in ${files} ${files === 1 ? 'file' : 'files'}.`
export const INDEX_EMPTY = 'Nothing to index here. Every definition already has a claim, or none is in a language Ossuary reads.'
export const INDEX_FAILED =
  'Could not read the repository. Set repoPath in data/config.json, then try again.'
export const EMPTY_GRAVEYARD = 'Nothing has died here yet.'
export const EMPTY_GRAVEYARD_TIP = 'Open the Docket in the side panel of a chat and choose Index repository. This page fills as the claims it writes are retired.'
export const YOLO_LABEL = 'Auto-approve on'
export const YOLO_TIP = 'Auto-approve is on; the Hooks-page recall gate still runs.'
export const NEVER_CHECKED = (sha: string) => `Recorded at ${sha}, no check yet. The next read checks it.`
export const UNRESOLVABLE = (sha: string) => `Anchor missing at ${sha}. UNVERIFIABLE, not valid.`
export const FILTERS = { all: 'All', review: 'Needs review', valid: 'Valid' } as const
export const REPO_LABEL = 'Repository'
export const REPO_DEFAULT = 'Configured repository'
// Full gateway paths: the host SDK sends these verbatim and admits only what the manifest's
// permissions.api declares, so app.json lists this prefix (dev-fleet does the same for its gateway calls).
export const API = '/api/apps/ossuary'
export const AUDIT_PROMPT = (claim: string) =>
  `Use recall_claims for ${claim} and show me the docket state before we rely on it.`
// The name the manifest and the agent file declare. The host enumerates agents by their declared `name`
// (kiro_crew/apps/bridges_agents.py, "dispatchable.add(agent_name)"), not by the namespaced file name.
export const AUDITOR_AGENT = 'auditor'
export const SWEEP_JOB_NAME = 'nightly-revalidation'
