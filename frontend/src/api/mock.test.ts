// The mock backend reports the supervisor's budget like the real one while a run replays: GET /sessions/{id}
// gives a rising actions_used and seconds_used, and the progress page's refetch picks them up.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createBudgetRefresher, mergeBudget } from '../lib/budget.ts'
import { mockApi, mockScenarios, mockSubscribe } from './mock.ts'
import { RUNNING_STATES, type Session } from './types.ts'

beforeEach(() => {
  vi.useFakeTimers()
  vi.spyOn(Math, 'random').mockReturnValue(0.5) // mock latency: 400 ms
  mockScenarios.reset()
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

/** GET the session at `ms` after `t0` (the mock's GET takes 150 ms; the session is read at its end). */
async function getAt(id: string, t0: number, ms: number): Promise<Session> {
  await vi.advanceTimersByTimeAsync(Math.max(0, t0 + ms - 150 - Date.now()))
  const p = mockApi.getSession(id)
  await vi.advanceTimersByTimeAsync(150)
  return p
}

async function confirmDemo(): Promise<{ id: string; posted: Session; t0: number }> {
  const id = mockScenarios.go('confirm')
  const s = await (async () => {
    const p = mockApi.getSession(id)
    await vi.advanceTimersByTimeAsync(150)
    return p
  })()
  const p = mockApi.confirmLines(
    id,
    s.lines.map((l) => ({ text: l.text, unreadable: l.unreadable })),
  )
  // confirmLines answers 400 ms after it was called (Math.random is 0.5) and starts the run then
  await vi.advanceTimersByTimeAsync(400)
  const posted = await p
  return { id, posted, t0: Date.now() }
}

describe('mock budget during a run', () => {
  it('a typed check: actions_used rises 0 → 1 (Lean) → 2 (checker) while checking, seconds_used counts', async () => {
    const { id, posted, t0 } = await confirmDemo()
    expect(posted.state).toBe('formalising')
    expect(posted.budget.actions_used).toBe(0)

    const seen: { state: string; actions: number; seconds: number }[] = []
    for (let ms = 200; ms < 4800; ms += 400) {
      const s = await getAt(id, t0, ms)
      seen.push({ state: s.state, actions: s.budget.actions_used, seconds: s.budget.seconds_used })
    }
    const actions = seen.map((x) => x.actions)
    expect(actions[0]).toBe(0)
    expect(actions).toContain(1)
    expect(actions[actions.length - 1]).toBe(2)
    for (let i = 1; i < seen.length; i++) {
      expect(seen[i].actions).toBeGreaterThanOrEqual(seen[i - 1].actions)
      expect(seen[i].seconds).toBeGreaterThan(seen[i - 1].seconds)
    }
    expect(seen.some((x) => x.state === 'checking' && x.actions === 2)).toBe(true)

    // after the run: the stored result's budget
    const done = await getAt(id, t0, 6000)
    expect(done.state).toBe('done')
    expect(done.budget.actions_used).toBe(2)
  })

  it('a photo: the handwriting reader counts as one action', async () => {
    const id = mockScenarios.go('reading')
    const t0 = Date.now()
    expect((await getAt(id, t0, 300)).budget.actions_used).toBe(0)
    const reading = await getAt(id, t0, 1500)
    expect(reading.state).toBe('reading')
    expect(reading.budget.actions_used).toBe(1)
  })

  it('a reload in the middle of a check gets the count so far', async () => {
    const id = mockScenarios.go('checking')
    const s = await getAt(id, Date.now(), 150)
    expect(s.state).toBe('checking')
    expect(s.budget.actions_used).toBe(2)
  })

  it('the progress page (subscribe + refetch, as useSession wires them) follows the count', async () => {
    const { id, posted, t0 } = await confirmDemo()
    let session: Session | null = posted
    const shown: { state: string; actions: number }[] = []
    const refresher = createBudgetRefresher(
      () => mockApi.getSession(id),
      (s) => {
        session = mergeBudget(session, s)
      },
    )
    let finished = false
    const stop = mockSubscribe(
      id,
      (ev) => {
        if (session && RUNNING_STATES.includes(ev.state)) session = { ...session, state: ev.state, progress: ev }
        refresher.onEvent(ev)
      },
      () => {
        finished = true
        refresher.stop()
      },
    )
    for (let ms = 0; ms < 5200 && !finished; ms += 100) {
      await vi.advanceTimersByTimeAsync(Math.max(0, t0 + ms - Date.now()))
      const s = session as Session | null
      if (s) shown.push({ state: s.state, actions: s.budget.actions_used })
    }
    stop()
    // the meter reached 2 of 12 while the page was still on "Checking"
    expect(shown.some((x) => x.state === 'checking' && x.actions === 2)).toBe(true)
    expect(shown.some((x) => x.actions === 1)).toBe(true)
    for (let i = 1; i < shown.length; i++) expect(shown[i].actions).toBeGreaterThanOrEqual(shown[i - 1].actions)
  })
})
