import { useEffect, useState } from 'react'
import type { AppApi } from '@kirocrew/app-sdk'
import { getRepos, type RepoRow } from './api'
import { REPO_DEFAULT, REPO_LABEL } from './copy'

// The chosen repository is remembered per surface. A route cannot see the session's workspace, so the user names
// the repository once here and every read on that surface carries it; no name means the repoPath setting.
const KEY = 'ossuary.repo'

export function rememberedRepo(): string | null {
  try {
    return localStorage.getItem(KEY)
  } catch {
    return null // storage can be unavailable; the setting then lasts for this mount only
  }
}

function remember(repo: string | null) {
  try {
    if (repo) localStorage.setItem(KEY, repo)
    else localStorage.removeItem(KEY)
  } catch {
    /* storage is optional */
  }
}

const shortName = (repo: string) => repo.replace(/[/\\]+$/, '').split(/[/\\]/).pop() || repo

// Drawn only when the ledger holds more than one repository: with one there is nothing to pick, and the bar stays
// as it was for a single-repo install.
export function RepoPicker({ api, value, onChange }: {
  api: AppApi
  value: string | null
  onChange: (repo: string | null) => void
}) {
  const [repos, setRepos] = useState<RepoRow[]>([])
  useEffect(() => {
    getRepos(api)
      .then((r) => setRepos(r.repos))
      .catch(() => setRepos([])) // a failed list leaves the bar alone; the reads still use the repoPath setting
  }, [api])
  if (repos.length < 2) return null
  return (
    <label className="oss-repo">
      <span className="oss-meta">{REPO_LABEL}</span>
      <select
        className="oss-repo-select"
        value={value ?? ''}
        onChange={(e) => {
          const next = e.target.value || null
          remember(next)
          onChange(next)
        }}
      >
        <option value="">{REPO_DEFAULT}</option>
        {repos.map((r) => (
          <option key={r.repo_id} value={r.repo_id} title={r.repo_id}>
            {shortName(r.repo_id)} ({r.claims})
          </option>
        ))}
      </select>
    </label>
  )
}
