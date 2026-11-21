// The slice of the host's SDK this app calls, typed from the vendored kirocrew-app-sdk.d.ts
// (KiroCrew 0.13.0, static/dist/vendor). The host resolves these two specifiers at load.
declare module '@kirocrew/app-sdk' {
  export interface AppApiError extends Error {
    readonly status: number
    readonly body: string
  }
  export interface AppApi {
    get<T = unknown>(path: string, init?: RequestInit): Promise<T>
    post<T = unknown>(path: string, body?: unknown, init?: RequestInit): Promise<T>
  }
  export interface AppInfo {
    name: string
    active?: boolean
    session?: { sessionKey: string }
  }
  export function useAppApi(): AppApi
  export function useAppInfo(): AppInfo
  export function useTheme(): { mode: 'dark' | 'light'; accent: string; colorTheme: string }
  export function useNavBadge(): (count: number) => void
  export interface ChatLaunchOptions {
    agent?: string
    message?: string
    autoSend?: boolean
  }
  // Optional on purpose: the Graveyard draws its chat button only when the host provides it.
  export const useChatLauncher: undefined | (() => { openChat: (opts?: ChatLaunchOptions) => void })
}
declare module '@kirocrew/app-sdk/ui' {
  import type { ComponentType, ReactNode, HTMLAttributes, ButtonHTMLAttributes } from 'react'
  export const Badge: ComponentType<{
    variant: 'ok' | 'err' | 'warn' | 'aim' | 'muted'
    children: ReactNode
    title?: string
    className?: string
  }>
  export const Btn: ComponentType<ButtonHTMLAttributes<HTMLButtonElement> & { primary?: boolean; busy?: boolean }>
  export const Card: ComponentType<HTMLAttributes<HTMLDivElement>>
  export const EmptyState: ComponentType<{ icon: ReactNode; title: string; subtitle?: string; action?: ReactNode }>
  export const PageHeader: ComponentType<{ title: ReactNode; subtitle?: string; actions?: ReactNode }>
  export const Skeleton: ComponentType<HTMLAttributes<HTMLDivElement>>
  export interface Segment<T extends string = string> {
    key: T
    label: string
  }
  export const SegmentedControl: ComponentType<{
    segments: Segment<string>[]
    value: string
    onChange: (value: string) => void
    ariaLabel?: string
  }>
}
