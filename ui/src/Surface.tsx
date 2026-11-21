import type { ReactNode } from 'react'
import { useTheme } from '@kirocrew/app-sdk'
import { Btn } from '@kirocrew/app-sdk/ui'
import css from './ossuary.css?inline'

// The stylesheet travels inside the bundle: the host loads the .mjs and nothing beside it.
export const Styles = () => <style>{css}</style>

// The class that carries the token set. The shell's mode picks the light set; the app cannot pin it.
export function useRootClass(): string {
  return `oss-root${useTheme().mode === 'light' ? ' oss-light' : ''}`
}

// Custom because the copy is fixed by docs/ui-spec.md section 3 (a sentence plus a Retry) and the SDK's
// ErrorNotice takes no Retry slot in its documented props.
export function Banner({ children, onRetry }: { children: ReactNode; onRetry?: () => void }) {
  return (
    <div className="oss-banner" role="alert">
      <span className="oss-grow">{children}</span>
      {onRetry ? <Btn onClick={onRetry}>Retry</Btn> : null}
    </div>
  )
}
