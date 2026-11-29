// One session: load by id, hold it, replace it with each response, follow progress while agents run.
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError } from '../api/client.ts'
import { subscribeProgress } from '../api/events.ts'
import { GENERIC_ERROR } from '../api/http.ts'
import { RUNNING_STATES, type Escalation, type ProgressEvent, type Session } from '../api/types.ts'
import { createBudgetRefresher, mergeBudget } from '../lib/budget.ts'

export interface SessionHandle {
  session: Session | null
  /** True until the first load finishes. */
  loading: boolean
  /** The last load/refresh error (404, network...). `detail` is safe to show. */
  error: ApiError | null
  /** Events of the current run seen so far, oldest first (deduped by seq). Reset when a new run starts. */
  events: ProgressEvent[]
  /** The newest event (or the session's `progress` before any event arrives). */
  latest: ProgressEvent | null
  /** Replace the whole session with a response (every student POST/PUT returns one). `notice` is not stored. */
  replace: (session: Session) => void
  /** Merge an Escalation response into `session.escalations` by id. */
  mergeEscalation: (escalation: Escalation) => void
  /** GET the session again. Resolves to the new session, or null on error. */
  refresh: () => Promise<Session | null>
}

function toApiError(e: unknown): ApiError {
  return e instanceof ApiError ? e : new ApiError(0, GENERIC_ERROR)
}

export function useSession(id: string): SessionHandle {
  const [session, setSession] = useState<Session | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ApiError | null>(null)
  const [events, setEvents] = useState<ProgressEvent[]>([])
  const version = useRef(0) // bumped by replace(): an older GET must not overwrite a newer response

  const refresh = useCallback(async () => {
    const v = version.current
    try {
      const s = await api.getSession(id)
      if (v === version.current) {
        setSession({ ...s, notice: null })
        setError(null)
      }
      return s
    } catch (e) {
      if (v === version.current) setError(toApiError(e))
      return null
    } finally {
      setLoading(false)
    }
  }, [id])

  // Load on mount (App keys each route by id, so a new id is a new hook instance).
  useEffect(() => {
    version.current += 1
    const v = version.current
    let live = true
    api.getSession(id).then(
      (s) => {
        if (!live) return
        if (v === version.current) {
          setSession({ ...s, notice: null })
          setError(null)
        }
        setLoading(false)
      },
      (e: unknown) => {
        if (!live) return
        if (v === version.current) setError(toApiError(e))
        setLoading(false)
      },
    )
    return () => {
      live = false
    }
  }, [id])

  const replace = useCallback((s: Session) => {
    version.current += 1
    setSession({ ...s, notice: null })
    setError(null)
  }, [])

  const mergeEscalation = useCallback((esc: Escalation) => {
    version.current += 1
    setSession((s) => {
      if (!s) return s
      const exists = s.escalations.some((e) => e.id === esc.id)
      return {
        ...s,
        escalations: exists ? s.escalations.map((e) => (e.id === esc.id ? esc : e)) : [...s.escalations, esc],
      }
    })
  }, [])

  // Follow progress while an agent run is going. The events carry no budget: when one may mean a new agent
  // action, GET the session again (one GET per burst) and take its `budget` (lib/budget.ts).
  const running = session !== null && RUNNING_STATES.includes(session.state)
  const sessionId = session?.session_id ?? null
  useEffect(() => {
    if (!running || !sessionId) return
    const seen = new Set<number>()
    const budget = createBudgetRefresher(
      async () => {
        const v = version.current
        const s = await api.getSession(sessionId)
        if (v !== version.current) throw new Error('a newer response replaced the session')
        return s
      },
      (s) => setSession((cur) => mergeBudget(cur, s)),
    )
    const unsubscribe = subscribeProgress(
      sessionId,
      (ev) => {
        if (seen.has(ev.seq)) return
        seen.add(ev.seq)
        // The first event of this subscription starts a new list: a new run's events only.
        const first = seen.size === 1
        setEvents((list) => (first ? [ev] : [...list, ev]))
        setSession((s) => (s && RUNNING_STATES.includes(ev.state) ? { ...s, state: ev.state, progress: ev } : s))
        budget.onEvent(ev)
      },
      () => {
        budget.stop()
        void refresh()
      },
    )
    return () => {
      budget.stop()
      unsubscribe()
    }
  }, [running, sessionId, refresh])

  const latest = events.length > 0 ? events[events.length - 1] : (session?.progress ?? null)

  return { session, loading, error, events, latest, replace, mergeEscalation, refresh }
}
