// A tiny hash router: a refresh or a shared link works with no server config.
import { useEffect, useSyncExternalStore } from 'react'

export type Route =
  | { name: 'start' }
  | { name: 'session'; id: string }
  | { name: 'log'; id: string }
  | { name: 'ta' }
  | { name: 'taEscalation'; eid: string }

export function parseRoute(hash: string): Route {
  const path = hash.replace(/^#/, '').replace(/\/+$/, '')
  const parts = path.split('/').filter(Boolean).map(decodeURIComponent)
  if (parts[0] === 's' && parts[1]) {
    if (parts[2] === 'log') return { name: 'log', id: parts[1] }
    return { name: 'session', id: parts[1] }
  }
  if (parts[0] === 'ta') return parts[1] ? { name: 'taEscalation', eid: parts[1] } : { name: 'ta' }
  return { name: 'start' }
}

/** Paths for links: `<a href={href(paths.session(id))}>`. */
export const paths = {
  start: () => '/',
  session: (id: string) => `/s/${encodeURIComponent(id)}`,
  log: (id: string) => `/s/${encodeURIComponent(id)}/log`,
  ta: () => '/ta',
  taEscalation: (eid: string) => `/ta/${encodeURIComponent(eid)}`,
}

/** A path → an href for `<a>`: "/s/abc" → "#/s/abc". */
export function href(path: string): string {
  return path.startsWith('#') ? path : `#${path.startsWith('/') ? path : `/${path}`}`
}

/** Go to a path ("/s/abc" or "#/s/abc"). */
export function navigate(path: string): void {
  const target = href(path)
  if (window.location.hash !== target) window.location.hash = target
}

function subscribe(cb: () => void) {
  window.addEventListener('hashchange', cb)
  return () => window.removeEventListener('hashchange', cb)
}

const LAST_SESSION_KEY = 'margin.lastSessionId'

export function getLastSessionId(): string | null {
  try {
    return localStorage.getItem(LAST_SESSION_KEY)
  } catch {
    return null
  }
}

export function rememberSession(id: string): void {
  try {
    localStorage.setItem(LAST_SESSION_KEY, id)
  } catch {
    // ignore
  }
}

/** The current route; re-renders on hash change. Remembers the last session id for "continue". */
export function useRoute(): Route {
  const hash = useSyncExternalStore(subscribe, () => window.location.hash, () => '')
  const route = parseRoute(hash)
  const sessionId = route.name === 'session' || route.name === 'log' ? route.id : null
  useEffect(() => {
    if (sessionId) rememberSession(sessionId)
  }, [sessionId])
  return route
}
