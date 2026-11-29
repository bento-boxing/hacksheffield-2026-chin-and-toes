// A scripted fake backend over frontend/mocks/api/* (real backend output; never edit those files).
// One in-memory "current session" moves through the demo story. State survives a page reload
// (localStorage); the dev scenario bar can jump to any state or reset.
import eventsRaw from '../../mocks/api/events_example.txt?raw'
import type { MarginApi } from './client.ts'
import { ApiError } from './http.ts'
import type {
  ConfirmedLine,
  Escalation,
  Health,
  Patterns,
  ProgressEvent,
  RunLog,
  Session,
  SessionState,
  Step,
  TaEscalationDetail,
  TaInbox,
  TaInboxItem,
} from './types.ts'

// ---------------------------------------------------------------- mock files

const files = import.meta.glob('../../mocks/api/*.json', { eager: true, import: 'default' }) as Record<
  string,
  unknown
>

function load<T>(name: string): T {
  const data = files[`../../mocks/api/${name}.json`]
  if (data === undefined) throw new Error(`mock ${name}.json is missing`)
  return structuredClone(data) as T
}

/** Parse a text/event-stream dump (events_example.txt) into events. */
export function parseEventStream(text: string): ProgressEvent[] {
  return text
    .split(/\r?\n/)
    .filter((l) => l.startsWith('data:'))
    .map((l) => JSON.parse(l.slice(5).trim()) as ProgressEvent)
}

const CHECK_EVENTS = parseEventStream(eventsRaw)
const DEMO = load<Session>('get_session_done')
const DEMO_ID = DEMO.session_id
const DEMO_STEP5 = DEMO.result!.steps[4].student_line
const FIXED_LINES = load<Session>('get_session_fixed').lines.map((l) => l.text)
const STATIC_TA = load<TaEscalationDetail>('get_ta_escalation')

// ---------------------------------------------------------------- state

interface MockRun {
  startedAt: number
  events: { at: number; ev: ProgressEvent }[]
  target: Session
}

interface MockState {
  session: Session | null
  run: MockRun | null
  /** The TA accepted the static inbox item (TA flow without a student session). */
  staticOverride: string | null
  /** The TA denied the static inbox item (proposed deny endpoint), with this note. */
  staticDeny?: string | null
  /** ...and this optional hint. */
  staticDenyHint?: string | null
}

const STORE_KEY = 'margin.mock.v1'

function readState(): MockState {
  try {
    const raw = localStorage.getItem(STORE_KEY)
    if (raw) return JSON.parse(raw) as MockState
  } catch {
    // no storage: start fresh
  }
  return { session: null, run: null, staticOverride: null }
}

let state: MockState = readState()

function save() {
  try {
    localStorage.setItem(STORE_KEY, JSON.stringify(state))
  } catch {
    // ignore
  }
}

// ---------------------------------------------------------------- helpers

const clone = <T>(x: T): T => structuredClone(x)
const nowIso = () => new Date().toISOString().replace(/\.\d+Z$/, 'Z')
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms))
const latency = () => wait(200 + Math.random() * 400)
const newId = (prefix: string) => `${prefix}-${Math.random().toString(16).slice(2, 10).padEnd(8, '0')}`
const norm = (s: string) => s.replace(/\s+/g, ' ').trim()

const RUNNING: SessionState[] = ['reading', 'formalising', 'checking']
const OPEN_STATUSES = ['offered', 'opened', 'sent']
/** Statuses the TA inbox lists (denied is the PROPOSED deny endpoint's outcome). */
const INBOX_STATUSES = ['sent', 'resolved', 'denied', 'stale']

/** Identity fields carried from the current session into a mock file's session. */
function carry(target: Session, from: Session): Session {
  const out = clone(target)
  out.session_id = from.session_id
  out.student_id = from.student_id
  out.source = from.source
  out.title = from.title
  out.context = from.context
  out.claim = from.claim
  out.created_at = from.created_at
  out.escalations = out.escalations.map((e) => ({ ...e, session_id: from.session_id }))
  return out
}

function isDemo(s: Session): boolean {
  return s.result?.steps[4]?.student_line === DEMO_STEP5
}

/** Apply the run's clock: replay state/progress, finish the run when its last event has passed. */
function tick() {
  const run = state.run
  if (!run || !state.session) return
  const elapsed = Date.now() - run.startedAt
  const last = run.events[run.events.length - 1]
  if (!last || elapsed >= last.at) {
    finishRun()
    return
  }
  const passed = run.events.filter((e) => e.at <= elapsed)
  const latest = passed[passed.length - 1]
  if (latest) {
    state.session.state = latest.ev.state
    state.session.progress = latest.ev
  }
  state.session.budget = runBudget(state.session.budget, passed, elapsed)
  save()
}

/** Agents whose `start` is one of the supervisor's charged actions: read, formalise / golden / reformalise, check. */
const CHARGED_AGENTS: ProgressEvent['agent'][] = ['vision', 'lean', 'checker']

/** The budget as the backend reports it mid-run: every run starts at 0; one action per charged start so far, and
 *  the run's wall clock. */
function runBudget(budget: Session['budget'], passed: MockRun['events'], elapsedMs: number): Session['budget'] {
  const actions = passed.filter((e) => e.ev.phase === 'start' && CHARGED_AGENTS.includes(e.ev.agent)).length
  return {
    ...budget,
    actions_used: Math.min(budget.actions_max, actions),
    seconds_used: Math.round(Math.min(budget.seconds_max, elapsedMs / 1000) * 10) / 10,
  }
}

function finishRun() {
  if (!state.run || !state.session) return
  const target = clone(state.run.target)
  target.progress = null
  target.notice = null
  target.updated_at = nowIso()
  state.session = target
  state.run = null
  save()
}

function readingRun(startSeq: number): MockRun['events'] {
  const ev = (
    at: number,
    i: number,
    st: SessionState,
    agent: ProgressEvent['agent'],
    phase: ProgressEvent['phase'],
    message: string,
    seconds = 0,
  ) => ({ at, ev: { seq: startSeq + i, state: st, agent, phase, message, seconds } })
  const reading = 'Reading your handwriting...'
  return [
    ev(200, 0, 'reading', 'supervisor', 'decision', 'A photo to read: starting the handwriting reader.'),
    ev(500, 1, 'reading', 'vision', 'start', reading),
    ev(1100, 2, 'reading', 'vision', 'heartbeat', reading, 3),
    ev(1700, 3, 'reading', 'vision', 'heartbeat', reading, 6),
    ev(2300, 4, 'reading', 'vision', 'heartbeat', reading, 9),
    ev(2800, 5, 'reading', 'vision', 'end', 'Read 8 lines; 1 needs your eye.', 45.2),
    ev(3000, 6, 'awaiting_confirmation', 'supervisor', 'decision', 'Lines read: please check them before anything is checked.'),
    ev(3100, 7, 'awaiting_confirmation', 'supervisor', 'finished', 'Waiting for you to confirm the lines.'),
  ]
}

function checkRun(): MockRun['events'] {
  const total = 5000
  const n = CHECK_EVENTS.length
  return CHECK_EVENTS.map((ev, i) => ({ at: Math.round(300 + (i * (total - 300)) / Math.max(1, n - 1)), ev }))
}

function startRun(events: MockRun['events'], target: Session, offsetMs = 0) {
  state.run = { startedAt: Date.now() - offsetMs, events, target }
  save()
}

/** The stored session for `id`, after applying the run clock. */
function current(id: string): Session {
  tick()
  if (!state.session) {
    // A fresh browser opening a session link: show the demo result under that id.
    const s = load<Session>('get_session_done')
    s.session_id = id
    state.session = s
    save()
  }
  if (state.session.session_id !== id) {
    throw new ApiError(404, 'We could not find that proof. Start a new one, or use the dev bar.')
  }
  return state.session
}

function doneSession(id: string): Session {
  const s = current(id)
  if (s.state !== 'done' || !s.result) {
    throw new ApiError(409, 'You can do this once the check is done.')
  }
  return s
}

function stepOf(s: Session, n: number): Step {
  const step = s.result?.steps.find((x) => x.step === n)
  if (!step) throw new ApiError(404, `There is no line ${n} in this proof.`)
  return step
}

function hasHints(step: Step): boolean {
  if (['false', 'missing_condition', 'not_justified'].includes(step.status)) return true
  return step.status === 'verified' && step.depends_on.length > 0
}

function respond(s: Session, notice: string | null = null): Session {
  s.updated_at = nowIso()
  save()
  const out = clone(s)
  out.notice = notice
  return out
}

function findEsc(s: Session, eid: string): Escalation {
  const e = s.escalations.find((x) => x.id === eid)
  if (!e) throw new ApiError(404, 'We could not find that question to your TA.')
  return e
}

function synthHints(step: Step): string[] {
  const n = step.step
  let second = `What would a reader need to see between line ${n - 1} and line ${n} to be convinced?`
  if (step.counterexample) {
    const at = step.counterexample.split(':')[0]
    second = `Try the case ${at}. Work out both sides of line ${n} there: what do you notice?`
  } else if (step.depends_on.length > 0) {
    const k = step.depends_on[0]
    second = `Line ${n} rests on line ${k}. Read line ${k} again: is it true for every case your proof covers?`
  }
  return [
    `Look again at line ${n}. Which earlier lines does it use, and do they say exactly what it needs?`,
    second,
    `Write down, in one sentence, why line ${n} follows from the lines above. If you can't, that is the step to add.`,
  ]
}

function demoHint(k: number): string {
  const s = load<Session>(`post_hint_${k}`)
  return s.result!.steps[4].hints[k - 1]
}

function offer(s: Session, template: Escalation, n: number, patch: Partial<Escalation>): Escalation {
  const at = nowIso()
  const isTemplateLine = isDemo(s) && n === template.step
  return {
    ...clone(template),
    id: isTemplateLine && !s.escalations.some((e) => e.id === template.id) ? template.id : newId('e'),
    session_id: s.session_id,
    step: n,
    status: 'offered',
    draft: null,
    to: '',
    mailto: null,
    eml: null,
    ta_note: null,
    ta_hint: null,
    created_at: at,
    updated_at: at,
    ...patch,
  }
}

function provedUnder(steps: Step[]): string[] {
  const out: string[] = []
  for (const s of steps) if (s.status === 'missing_condition' && s.passes_with && !out.includes(s.passes_with)) out.push(s.passes_with)
  return out
}

/** The accepted line's reason. PROPOSED (docs/api.md): the override note is optional. */
function acceptedReason(note: string): string {
  return note ? `Accepted by your TA: ${note}` : 'Accepted by your TA.'
}

/** The TA accepts line n (what the backend does on override). */
function acceptLine(s: Session, n: number, note: string) {
  if (!s.result) return
  if (isDemo(s) && n === 5) {
    const resumed = load<Session>('get_session_resumed')
    s.result = resumed.result
  } else {
    for (const step of s.result.steps) {
      if (step.step === n) continue
      if (step.depends_on.includes(n)) {
        step.depends_on = step.depends_on.filter((k) => k !== n)
        if (step.status === 'verified' && step.depends_on.length === 0) step.reason = 'Follows from the lines above.'
      }
    }
  }
  const step = stepOf(s, n)
  step.status = 'verified'
  step.reason = acceptedReason(note)
  step.hints = []
  step.counterexample = null
  step.passes_with = null
  step.depends_on = []
  if (s.result) s.result.proved_under = provedUnder(s.result.steps)
}

/** The 409s shared by override and deny: only a sent escalation, on the proof as checked, can be decided. */
function decidable(s: Session, e: Escalation) {
  if (e.status === 'offered' || e.status === 'opened') throw new ApiError(409, 'The student has not sent this yet.')
  if (e.status === 'resolved') throw new ApiError(409, 'This line has already been accepted.')
  if (e.status === 'denied') throw new ApiError(409, 'You have already answered this question.')
  if (e.status === 'stale') throw new ApiError(409, 'The student has changed this proof since asking.')
  if (RUNNING.includes(s.state)) throw new ApiError(409, 'The student is re-checking this proof right now.')
}

function staticDecidable() {
  if (state.staticOverride !== null) throw new ApiError(409, 'This line has already been accepted.')
  if (state.staticDeny) throw new ApiError(409, 'You have already answered this question.')
}

function taDetail(s: Session, e: Escalation): TaEscalationDetail {
  const step = stepOf(s, e.step)
  const useStatic = isDemo(s) && e.step === STATIC_TA.view.step
  return {
    escalation: clone(e),
    session_id: s.session_id,
    title: s.title,
    context: s.context,
    claim: s.claim,
    steps: clone(s.result?.steps ?? []),
    view: {
      step: step.step,
      student_line: step.student_line,
      readback: step.readback,
      status: step.status,
      reason: step.reason,
      counterexample: step.counterexample,
      passes_with: step.passes_with,
      depends_on: [...step.depends_on],
      lean: useStatic ? STATIC_TA.view.lean : null,
      lean_message: useStatic ? STATIC_TA.view.lean_message : null,
      tactic: useStatic ? STATIC_TA.view.tactic : null,
      hints_revealed: e.status === 'resolved' ? [] : useStatic && step.hints.length === 0 ? STATIC_TA.view.hints_revealed : [...step.hints],
    },
  }
}

function staticDetail(): TaEscalationDetail {
  if (state.staticDeny) {
    const d = load<TaEscalationDetail>('get_ta_escalation')
    d.escalation.status = 'denied'
    d.escalation.ta_note = state.staticDeny
    d.escalation.ta_hint = state.staticDenyHint ?? null
    return d
  }
  if (state.staticOverride === null) return load<TaEscalationDetail>('get_ta_escalation')
  const d = load<TaEscalationDetail>('post_ta_override')
  d.escalation.ta_note = state.staticOverride || null
  d.view.reason = acceptedReason(state.staticOverride)
  const step = d.steps.find((x) => x.step === d.view.step)
  if (step) step.reason = d.view.reason
  return d
}

/** The demo session after the TA's override, with the TA's own note. */
function resumedWithNote(note: string): Session {
  const s = load<Session>('get_session_resumed')
  for (const e of s.escalations) if (e.status === 'resolved') e.ta_note = note || null
  const step = s.result?.steps.find((x) => x.reason.startsWith('Accepted by your TA'))
  if (step) step.reason = acceptedReason(note)
  return s
}

// ---------------------------------------------------------------- the API

export const mockApi: MarginApi = {
  async createSessionPhoto(files, input) {
    await latency()
    if (files.length === 0) throw new ApiError(400, 'Please add a photo of your proof.')
    if (files.length > 6) throw new ApiError(413, 'Please upload at most 6 photos.')
    const s = load<Session>('post_sessions_photo')
    s.context = input.context ?? ''
    s.claim = input.claim ?? ''
    s.title = input.title || s.claim
    s.created_at = s.updated_at = nowIso()
    const target = carry(load<Session>('get_session_awaiting_confirmation'), s)
    state.session = s
    state.staticOverride = null
    startRun(readingRun(10), target)
    return clone(s)
  },

  async createSessionTyped(input) {
    await latency()
    const lines = input.lines.map((l) => l.trim()).filter((l) => l !== '')
    if (lines.length === 0) throw new ApiError(400, 'Please type at least one line.')
    const s = load<Session>('get_session_awaiting_confirmation')
    s.source = 'typed'
    s.context = input.context ?? ''
    s.claim = input.claim ?? ''
    s.title = input.title || s.claim
    s.lines = lines.map((text, i) => ({ n: i + 1, text, flag: null, page: null, unreadable: false }))
    s.created_at = s.updated_at = nowIso()
    state.session = s
    state.run = null
    state.staticOverride = null
    save()
    return clone(s)
  },

  async getSession(id) {
    await wait(150)
    return clone(current(id))
  },

  async confirmLines(id, lines: ConfirmedLine[]) {
    await latency()
    const s = current(id)
    if (RUNNING.includes(s.state)) {
      throw new ApiError(409, 'This proof is being checked right now. Please wait for the result.')
    }
    if (lines.length === 0) throw new ApiError(400, 'Please add at least one line.')
    const empty = lines.findIndex((l) => !l.unreadable && l.text.trim() === '')
    if (empty >= 0) throw new ApiError(400, `Line ${empty + 1} is empty. Type it, or delete it.`)

    const posted = carry(load<Session>('post_lines'), s)
    posted.lines = lines.map((l, i) => ({ n: i + 1, text: l.text, flag: null, page: null, unreadable: l.unreadable }))
    posted.escalations = []
    const isFixed =
      lines.length === FIXED_LINES.length && lines.every((l, i) => norm(l.text) === norm(FIXED_LINES[i]))
    const target = carry(load<Session>(isFixed ? 'get_session_fixed' : 'get_session_done'), s)
    // A re-check: sent escalations go stale, resolved / denied ones stay as history, the rest are dropped.
    const kept = s.escalations
      .filter((e) => INBOX_STATUSES.includes(e.status))
      .map((e) => (e.status === 'sent' ? { ...e, status: 'stale' as const, updated_at: nowIso() } : e))
    target.escalations = kept
    posted.escalations = kept
    state.session = posted
    startRun(checkRun(), target)
    return respond(posted)
  },

  async hint(id, n) {
    const s = doneSession(id)
    const step = stepOf(s, n)
    if (!hasHints(step)) throw new ApiError(409, 'This line has no hints.')
    if (step.hints.length >= 3) throw new ApiError(409, 'All 3 hints for this line are already shown.')
    await wait(step.hints.length === 0 ? 600 : 250)
    const k = step.hints.length + 1
    step.hints.push(isDemo(s) && n === 5 ? demoHint(k) : synthHints(step)[k - 1])
    return respond(s)
  },

  async stuck(id, n) {
    await latency()
    const s = doneSession(id)
    const step = stepOf(s, n)
    if (step.status === 'verified' && step.depends_on.length > 0) {
      const k = step.depends_on[0]
      const resting = load<Session>('post_stuck_resting').notice
      const notice =
        isDemo(s) && n === 6 && resting
          ? resting
          : `Line ${n} is a valid step, but it rests on line ${k}, which has a problem. Work on line ${k} first: its hints, and asking your TA, are there.`
      return respond(s, notice)
    }
    if (step.hints.length < 3) return respond(s)
    if (s.escalations.some((e) => e.step === n && OPEN_STATUSES.includes(e.status))) return respond(s)
    const template = load<Session>('post_stuck').escalations[0]
    s.escalations.push(offer(s, template, n, { trigger: 'hints_exhausted', student_message: '' }))
    return respond(s)
  },

  async dispute(id, n, message) {
    await latency()
    const s = doneSession(id)
    stepOf(s, n)
    if (s.escalations.some((e) => e.step === n && OPEN_STATUSES.includes(e.status))) return respond(s)
    const template = load<Session>('post_dispute').escalations[0]
    s.escalations.push(offer(s, template, n, { trigger: 'student_dispute', student_message: message }))
    return respond(s)
  },

  // No email: open + send just record that the student pressed "Confirm send". The draft fields stay null.
  async openEscalation(id, eid) {
    await latency()
    const s = current(id)
    const e = findEsc(s, eid)
    if (e.status === 'offered') {
      e.status = 'opened'
      e.updated_at = nowIso()
      save()
    }
    return clone(e)
  },

  async sendEscalation(id, eid) {
    await latency()
    const s = current(id)
    const e = findEsc(s, eid)
    if (e.status === 'offered') throw new ApiError(409, 'Please confirm before sending this to your TA.')
    if (e.status !== 'opened') return clone(e)
    e.status = 'sent'
    e.updated_at = nowIso()
    save()
    return clone(e)
  },

  async taInbox(): Promise<TaInbox> {
    await latency()
    tick()
    const s = state.session
    const mine = (s?.escalations ?? []).filter((e) => INBOX_STATUSES.includes(e.status))
    // The static demo item only stands in when there is no student session at all (the TA-only flow), so the
    // inbox (and the header's open count) follows the student's own sends and the TA's decisions.
    if (!s) {
      const inbox = load<TaInbox>('get_ta_escalations')
      if (state.staticOverride !== null) for (const i of inbox.escalations) i.status = 'resolved'
      else if (state.staticDeny) for (const i of inbox.escalations) i.status = 'denied'
      return inbox
    }
    const items: TaInboxItem[] = mine.map((e) => {
      const step = s.result?.steps.find((x) => x.step === e.step)
      const stale = e.status === 'stale'
      return {
        id: e.id,
        session_id: s.session_id,
        student_id: s.student_id,
        title: s.title,
        step: e.step,
        student_line: stale ? '' : (step?.student_line ?? ''),
        status_of_step: stale ? null : (step?.status ?? null),
        trigger: e.trigger,
        status: e.status,
        updated_at: e.updated_at,
      }
    })
    items.sort((a, b) => b.updated_at.localeCompare(a.updated_at))
    return { escalations: items }
  },

  async taEscalation(eid) {
    await latency()
    tick()
    const s = state.session
    const e = s?.escalations.find((x) => x.id === eid)
    if (s && e) {
      if (e.status === 'offered' || e.status === 'opened') {
        throw new ApiError(404, 'We could not find that question.')
      }
      if (e.status === 'stale') {
        throw new ApiError(409, 'The student has changed this proof since asking, so this line can no longer be judged.')
      }
      return taDetail(s, e)
    }
    if (eid === STATIC_TA.escalation.id) return staticDetail()
    throw new ApiError(404, 'We could not find that question.')
  },

  // Mirrors the PROPOSED optional note (docs/api.md): an empty note is accepted (ta_note null). The http path
  // sends DEFAULT_APPROVE_NOTE instead, because the current backend still answers 400.
  async taOverride(eid, note) {
    await latency()
    tick()
    const s = state.session
    const e = s?.escalations.find((x) => x.id === eid)
    if (s && e) {
      if (e.status === 'offered' || e.status === 'opened') throw new ApiError(409, 'The student has not sent this yet.')
      decidable(s, e)
      acceptLine(s, e.step, note.trim())
      e.status = 'resolved'
      e.ta_note = note.trim() || null
      e.updated_at = nowIso()
      s.updated_at = nowIso()
      save()
      return taDetail(s, e)
    }
    if (eid === STATIC_TA.escalation.id) {
      staticDecidable()
      state.staticOverride = note.trim()
      // The student's session picks it up: GET /sessions/{id} → resumed.
      if (!state.session || state.session.session_id === DEMO_ID) {
        state.session = resumedWithNote(note.trim())
        state.run = null
      }
      save()
      return staticDetail()
    }
    throw new ApiError(404, 'We could not find that question.')
  },

  // PROPOSED endpoint (docs/api.md): the verdict stands. The step and its hints are unchanged.
  async taDeny(eid, note, hint) {
    await latency()
    if (note.trim() === '') {
      throw new ApiError(400, 'Please write a note for the student: it is how they learn why the verdict stands.')
    }
    tick()
    const s = state.session
    const e = s?.escalations.find((x) => x.id === eid)
    if (s && e) {
      decidable(s, e)
      e.status = 'denied'
      e.ta_note = note.trim()
      e.ta_hint = hint?.trim() || null
      e.updated_at = nowIso()
      s.updated_at = nowIso()
      save()
      return taDetail(s, e)
    }
    if (eid === STATIC_TA.escalation.id) {
      staticDecidable()
      state.staticDeny = note.trim()
      state.staticDenyHint = hint?.trim() || null
      save()
      return staticDetail()
    }
    throw new ApiError(404, 'We could not find that question.')
  },

  async getLog(id): Promise<RunLog> {
    await latency()
    const log = load<RunLog>('get_session_log')
    log.session_id = id
    return log
  },

  async getPatterns(studentId = 'local'): Promise<Patterns> {
    await latency()
    if (studentId !== 'local') {
      return { student_id: studentId, mistake_counts: {}, patterns: [], hints_used_total: 0, ladders_started: 0 }
    }
    return load<Patterns>('get_student_patterns')
  },

  async health(): Promise<Health> {
    await wait(100)
    return {
      ok: true,
      model_url: 'mock',
      lean: 'ready',
      lean_warm: true,
      warm_up_seconds: 3.4,
      lean_error: null,
      golden: true,
      hints_mode: 'template',
    }
  },
}

// ---------------------------------------------------------------- progress replay (used by events.ts)

/** Replay the current run's events on the mock clock. Returns an unsubscribe function. */
export function mockSubscribe(
  sessionId: string,
  onEvent: (ev: ProgressEvent) => void,
  onFinished: () => void,
): () => void {
  const timers: ReturnType<typeof setTimeout>[] = []
  tick()
  const run = state.run
  if (!run || state.session?.session_id !== sessionId) {
    // At rest: exactly one fresh `finished` event, as the backend does.
    timers.push(
      setTimeout(() => {
        const st = state.session?.session_id === sessionId ? state.session.state : 'done'
        onEvent({ seq: Date.now(), state: st, agent: 'supervisor', phase: 'finished', message: 'Done.', seconds: 0 })
        onFinished()
      }, 50),
    )
  } else {
    for (const { at, ev } of run.events) {
      const delay = Math.max(0, run.startedAt + at - Date.now())
      timers.push(
        setTimeout(() => {
          onEvent(ev)
          if (ev.phase === 'finished') {
            if (state.run === run || state.run?.startedAt === run.startedAt) finishRun()
            onFinished()
          }
        }, delay),
      )
    }
  }
  return () => timers.forEach(clearTimeout)
}

// ---------------------------------------------------------------- dev scenario bar

export type MockScenario =
  | 'reading'
  | 'confirm'
  | 'confirm_messy'
  | 'checking'
  | 'done'
  | 'failed'
  | 'no_model'
  | 'resumed'
  | 'fixed'

export const MOCK_SCENARIOS: readonly MockScenario[] = [
  'reading',
  'confirm',
  'confirm_messy',
  'checking',
  'done',
  'failed',
  'no_model',
  'resumed',
  'fixed',
]

export const mockScenarios = {
  list: MOCK_SCENARIOS,

  /** Make `name` the current mock session; returns its id (navigate to `/s/{id}`). */
  go(name: MockScenario): string {
    state = { session: null, run: null, staticOverride: null }
    const done = load<Session>('get_session_done')
    switch (name) {
      case 'reading': {
        const s = load<Session>('get_session_reading')
        state.session = s
        startRun(readingRun(10), carry(load<Session>('get_session_awaiting_confirmation'), s))
        break
      }
      case 'confirm':
        state.session = load<Session>('get_session_awaiting_confirmation')
        break
      case 'confirm_messy': {
        // In memory only: line 4 is one the reader could not make sense of (red); line 3 keeps its flag (amber).
        const s = load<Session>('get_session_awaiting_confirmation')
        s.lines[3] = { ...s.lines[3], text: 'Pu+ k = [(n+1)/3]. Thn k ≤ n', unreadable: true, flag: null }
        state.session = s
        break
      }
      case 'checking': {
        const s = load<Session>('get_session_checking')
        state.session = s
        const events = checkRun()
        const at = events.find((e) => e.ev.state === 'checking')?.at ?? 0
        startRun(events, carry(done, s), at)
        break
      }
      case 'done':
        state.session = done
        break
      case 'failed':
        state.session = load<Session>('get_session_failed')
        break
      case 'no_model':
        state.session = load<Session>('get_session_no_model')
        break
      case 'resumed':
        state.session = load<Session>('get_session_resumed')
        break
      case 'fixed':
        state.session = carry(load<Session>('get_session_fixed'), done)
        break
    }
    save()
    return state.session!.session_id
  },

  /** Forget the mock session, hints, escalations and TA overrides. */
  reset() {
    state = { session: null, run: null, staticOverride: null }
    try {
      localStorage.removeItem(STORE_KEY)
    } catch {
      // ignore
    }
  },

  /** The corrected 9-line proof that turns into get_session_fixed.json (for a dev "paste" button). */
  fixedLines(): string[] {
    return [...FIXED_LINES]
  },
}
