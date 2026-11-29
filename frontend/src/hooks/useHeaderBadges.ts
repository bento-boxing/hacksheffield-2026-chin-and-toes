// The header badges as React state, plus the polling behind them: every 10 s while the tab is visible, on window
// focus, and when the tab comes back. Polling stops while the document is hidden. The last session is polled only
// when the student is not on its page (there the results page reports the session it already has).
import { useEffect, useSyncExternalStore } from 'react'
import { getBadges, refreshLastSession, refreshTaInbox, subscribeBadges, type BadgeState } from '../lib/badges.ts'

const POLL_MS = 10_000

export function useBadges(): BadgeState {
  return useSyncExternalStore(subscribeBadges, getBadges, getBadges)
}

export function useHeaderBadgePolling(lastSessionId: string | null, onLastSessionPage: boolean): void {
  useEffect(() => {
    const visible = () => document.visibilityState === 'visible'
    const poll = () => {
      if (!visible()) return
      void refreshTaInbox()
      if (lastSessionId && !onLastSessionPage) void refreshLastSession(lastSessionId)
    }
    let timer: ReturnType<typeof setInterval> | null = null
    const start = () => {
      if (timer === null) timer = setInterval(poll, POLL_MS)
    }
    const stop = () => {
      if (timer !== null) clearInterval(timer)
      timer = null
    }
    const onVisibility = () => {
      if (visible()) {
        poll()
        start()
      } else stop()
    }
    poll()
    if (visible()) start()
    window.addEventListener('focus', poll)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      stop()
      window.removeEventListener('focus', poll)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [lastSessionId, onLastSessionPage])
}
