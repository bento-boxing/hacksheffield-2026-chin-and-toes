// Keeping the supervisor's budget fresh while a run goes. The progress events carry no budget, so the session is
// fetched again when an event shows a new step, and only its `budget` is taken (no API change; docs/api.md).
import { RUNNING_STATES, type ProgressEvent, type Session } from '../api/types.ts'

/** How long a burst of events (decision, start, end... arrive within milliseconds) waits before one GET. */
export const BUDGET_REFETCH_MS = 300

/** The events that can mean a new agent action. Heartbeats never do; `finished` is followed by a full refresh. */
export function budgetMayHaveChanged(ev: ProgressEvent): boolean {
  return ev.phase !== 'heartbeat' && ev.phase !== 'finished'
}

/** `current` with the budget of a newer GET of the same session, while it is still running. */
export function mergeBudget(current: Session | null, fetched: Session): Session | null {
  if (!current || current.session_id !== fetched.session_id) return current
  if (!RUNNING_STATES.includes(current.state)) return current
  const a = current.budget
  const b = fetched.budget
  if (
    a.actions_used === b.actions_used &&
    a.actions_max === b.actions_max &&
    a.seconds_used === b.seconds_used &&
    a.seconds_max === b.seconds_max
  ) {
    return current
  }
  return { ...current, budget: { ...b } }
}

export interface BudgetRefresher {
  /** Give it each progress event; it schedules a GET when the event may mean a new action. */
  onEvent: (ev: ProgressEvent) => void
  /** Cancel a pending GET and ignore the reply of one in flight. */
  stop: () => void
}

/**
 * One GET per burst of events, never two at once (the backend is a CPU-bound laptop): events that arrive while
 * a GET is in flight lead to exactly one more GET after it. `apply` gets each reply; a failed GET is dropped
 * (the next event, or the refresh at the end of the run, tries again).
 */
export function createBudgetRefresher(
  fetchSession: () => Promise<Session>,
  apply: (s: Session) => void,
  delayMs = BUDGET_REFETCH_MS,
): BudgetRefresher {
  let stopped = false
  let timer: ReturnType<typeof setTimeout> | null = null
  let inFlight = false
  let again = false

  const run = async () => {
    timer = null
    if (stopped) return
    inFlight = true
    try {
      const s = await fetchSession()
      if (!stopped) apply(s)
    } catch {
      // dropped: see above
    } finally {
      inFlight = false
      if (again && !stopped) {
        again = false
        schedule()
      }
    }
  }

  const schedule = () => {
    if (stopped || timer !== null) return
    if (inFlight) {
      again = true
      return
    }
    timer = setTimeout(() => void run(), delayMs)
  }

  return {
    onEvent(ev) {
      if (budgetMayHaveChanged(ev)) schedule()
    },
    stop() {
      stopped = true
      if (timer !== null) clearTimeout(timer)
      timer = null
    },
  }
}

// ---------------------------------------------------------------- the time meter

/** The run's clock as shown: the server's `seconds_used` as of `at` (ms), and a value never to show less than. */
export interface RunClock {
  used: number
  at: number
  floor: number
}

/** A newer GET may lag what is shown by its own latency; a bigger gap is a real correction and is shown. */
export const SNAP_BACK_SECONDS = 2

export function startClock(used: number, at: number): RunClock {
  return { used, at, floor: used }
}

/** Seconds to show at `now`: counted on from the last GET, never below the floor, capped at `max`. */
export function clockSeconds(c: RunClock, now: number, max: number): number {
  return Math.min(max, Math.max(c.floor, c.used + Math.max(0, now - c.at) / 1000))
}

/**
 * Re-anchor on a newer `seconds_used` received at `at`. The count restarts from the server's value (so time is
 * never counted twice); what was on screen at `shownAt` stays the floor unless the server is far behind it.
 */
export function reanchorClock(c: RunClock, used: number, at: number, shownAt: number, max: number): RunClock {
  const shown = clockSeconds(c, shownAt, max)
  const floor = shown - used < SNAP_BACK_SECONDS ? Math.max(shown, used) : used
  return { used, at, floor }
}
