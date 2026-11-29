// The supervisor's budget on the progress page: refetched on each new action (one GET per burst), merged only
// while the run goes, and a time meter that re-anchors on each GET without stepping back or counting twice.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ProgressEvent, Session } from '../api/types.ts'
import {
  BUDGET_REFETCH_MS,
  clockSeconds,
  createBudgetRefresher,
  mergeBudget,
  reanchorClock,
  startClock,
  type RunClock,
} from './budget.ts'

const files = import.meta.glob('../../mocks/api/*.json', { eager: true, import: 'default' }) as Record<
  string,
  unknown
>
const session = (name: string) => structuredClone(files[`../../mocks/api/${name}.json`]) as Session

let seq = 100
function ev(phase: ProgressEvent['phase'], agent: ProgressEvent['agent'] = 'checker'): ProgressEvent {
  seq += 1
  return { seq, state: 'checking', agent, phase, message: '', seconds: 0 }
}

describe('mergeBudget', () => {
  it('takes the budget of a newer GET while the run goes', () => {
    const cur = session('get_session_checking')
    cur.budget = { ...cur.budget, actions_used: 0, seconds_used: 0 }
    const fetched = session('get_session_checking')
    const out = mergeBudget(cur, fetched)!
    expect(out.budget).toEqual(fetched.budget)
    expect(out.budget.actions_used).toBe(2)
    // only the budget: state and progress stay as the events set them
    expect(out.progress).toBe(cur.progress)
    expect(out.lines).toBe(cur.lines)
  })

  it('leaves a session at rest, another session, or an unchanged budget alone', () => {
    const done = session('get_session_done')
    expect(mergeBudget(done, session('get_session_checking'))).toBe(done)
    const cur = session('get_session_checking')
    const other = { ...session('get_session_checking'), session_id: 's-other' }
    other.budget = { ...other.budget, actions_used: 7 }
    expect(mergeBudget(cur, other)).toBe(cur)
    expect(mergeBudget(cur, session('get_session_checking'))).toBe(cur)
    expect(mergeBudget(null, cur)).toBeNull()
  })
})

describe('createBudgetRefresher', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  function setup(reply: () => Promise<Session> = async () => session('get_session_checking')) {
    const fetch = vi.fn(reply)
    const applied: Session[] = []
    const r = createBudgetRefresher(fetch, (s) => applied.push(s))
    return { fetch, applied, r }
  }

  it('never fetches for heartbeats or finished', async () => {
    const { fetch, r } = setup()
    for (let i = 0; i < 10; i++) r.onEvent(ev('heartbeat'))
    r.onEvent(ev('finished', 'supervisor'))
    await vi.advanceTimersByTimeAsync(5000)
    expect(fetch).not.toHaveBeenCalled()
  })

  it('makes one GET for a burst of events (decision, start, end, decision, start)', async () => {
    const { fetch, applied, r } = setup()
    r.onEvent(ev('decision', 'supervisor'))
    r.onEvent(ev('start', 'lean'))
    r.onEvent(ev('end', 'lean'))
    r.onEvent(ev('decision', 'supervisor'))
    r.onEvent(ev('start', 'checker'))
    await vi.advanceTimersByTimeAsync(BUDGET_REFETCH_MS - 1)
    expect(fetch).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(applied).toHaveLength(1)
  })

  it('never has two GETs in flight: events during one lead to exactly one more after it', async () => {
    let inFlight = 0
    let most = 0
    const { fetch, r } = setup(async () => {
      inFlight += 1
      most = Math.max(most, inFlight)
      await new Promise((ok) => setTimeout(ok, 1000))
      inFlight -= 1
      return session('get_session_checking')
    })
    r.onEvent(ev('start'))
    await vi.advanceTimersByTimeAsync(BUDGET_REFETCH_MS + 10) // GET 1 in flight
    r.onEvent(ev('end'))
    r.onEvent(ev('decision', 'supervisor'))
    r.onEvent(ev('start', 'memory'))
    await vi.advanceTimersByTimeAsync(5000)
    expect(fetch).toHaveBeenCalledTimes(2)
    expect(most).toBe(1)
  })

  it('stop() cancels a pending GET and ignores the reply of one in flight', async () => {
    const a = setup()
    a.r.onEvent(ev('start'))
    a.r.stop()
    await vi.advanceTimersByTimeAsync(5000)
    expect(a.fetch).not.toHaveBeenCalled()

    const b = setup(() => new Promise((ok) => setTimeout(() => ok(session('get_session_checking')), 1000)))
    b.r.onEvent(ev('start'))
    await vi.advanceTimersByTimeAsync(BUDGET_REFETCH_MS + 10)
    expect(b.fetch).toHaveBeenCalledTimes(1)
    b.r.stop()
    await vi.advanceTimersByTimeAsync(5000)
    expect(b.applied).toHaveLength(0)
  })

  it('drops a failed GET; the next event tries again', async () => {
    let fail = true
    const { fetch, applied, r } = setup(async () => {
      if (fail) throw new Error('backend away')
      return session('get_session_checking')
    })
    r.onEvent(ev('start'))
    await vi.advanceTimersByTimeAsync(1000)
    expect(applied).toHaveLength(0)
    fail = false
    r.onEvent(ev('end'))
    await vi.advanceTimersByTimeAsync(1000)
    expect(fetch).toHaveBeenCalledTimes(2)
    expect(applied).toHaveLength(1)
  })
})

describe('the time meter (RunClock)', () => {
  const MAX = 600

  it('counts on from the last GET', () => {
    const c = startClock(10, 0)
    expect(clockSeconds(c, 0, MAX)).toBe(10)
    expect(clockSeconds(c, 5000, MAX)).toBe(15)
  })

  it('does not count twice after a GET in the middle of the run', () => {
    let c = startClock(0, 0)
    expect(clockSeconds(c, 10_000, MAX)).toBe(10)
    c = reanchorClock(c, 10, 10_000, 10_000, MAX) // the server says 10 s at 10 s
    expect(clockSeconds(c, 10_000, MAX)).toBe(10)
    expect(clockSeconds(c, 12_000, MAX)).toBe(12) // not 22
  })

  it('does not step back when a GET lags by its own latency', () => {
    let c = startClock(0, 0)
    const before = clockSeconds(c, 15_000, MAX) // 15 on screen
    c = reanchorClock(c, 14.6, 15_000, 15_000, MAX) // a GET answered at 14.6 s
    expect(clockSeconds(c, 15_000, MAX)).toBe(before)
    expect(clockSeconds(c, 15_200, MAX)).toBe(before) // held until the count catches up
    expect(clockSeconds(c, 16_000, MAX)).toBeCloseTo(15.6)
  })

  it('shows a real correction (a queued run whose clock had not started)', () => {
    let c = startClock(0, 0)
    c = reanchorClock(c, 0.5, 30_000, 30_000, MAX) // 30 s counted locally, the server's run is 0.5 s old
    expect(clockSeconds(c, 30_000, MAX)).toBe(0.5)
  })

  it('jumps forward when the server is ahead, and stops at the maximum', () => {
    let c = startClock(0, 0)
    c = reanchorClock(c, 12, 10_000, 10_000, MAX)
    expect(clockSeconds(c, 10_000, MAX)).toBe(12)
    expect(clockSeconds(startClock(599, 0), 10_000, MAX)).toBe(MAX)
  })

  it('over a whole run with GETs of random latency: never steps back, stays close to the server', () => {
    // The server's run clock is t seconds at t; a GET answers with the time it was handled, `lag` ms earlier.
    let rand = 7
    const random = () => {
      rand = (rand * 16807) % 2147483647
      return rand / 2147483647
    }
    let c: RunClock = startClock(0, 0)
    let shown = 0 // what the last 1 s tick showed (the ProgressScreen clock ticks every second)
    let lastTick = 0
    let previous = 0
    for (let t = 0; t <= 300_000; t += 100) {
      if (t - lastTick >= 1000) {
        lastTick = t
        shown = clockSeconds(c, t, MAX)
        expect(shown).toBeGreaterThanOrEqual(previous)
        expect(Math.abs(shown - t / 1000)).toBeLessThan(0.6)
        previous = shown
      }
      if (random() < 0.05) {
        const lag = Math.floor(random() * 500)
        c = reanchorClock(c, Math.round(((t - lag) / 1000) * 10) / 10, t, lastTick, MAX)
        const now = clockSeconds(c, lastTick, MAX)
        expect(now).toBeGreaterThanOrEqual(previous)
      }
    }
  })
})
