// Every mock in frontend/mocks/api/ must match the shapes in api/types.ts, so a regenerated mock that
// changes shape fails loudly here.
import { describe, expect, it } from 'vitest'
import eventsRaw from '../../mocks/api/events_example.txt?raw'
import { prettyMath, formatSeconds } from '../lib/format.ts'
import { hasHints, restsOn } from '../lib/status.ts'
import { parseEventStream } from './mock.ts'
import {
  AGENT_NAMES,
  ESCALATION_STATUSES,
  ESCALATION_TRIGGERS,
  PROGRESS_PHASES,
  SESSION_STATES,
  STEP_STATUSES,
  type Step,
} from './types.ts'

const files = import.meta.glob('../../mocks/api/*.json', { eager: true, import: 'default' }) as Record<
  string,
  unknown
>
const byName = Object.fromEntries(
  Object.entries(files).map(([path, data]) => [path.split('/').pop()!.replace('.json', ''), data]),
) as Record<string, Record<string, unknown>>

type Obj = Record<string, unknown>

function obj(x: unknown, where: string): Obj {
  expect(x, `${where} is an object`).toBeTypeOf('object')
  expect(x, `${where} is not null`).not.toBeNull()
  return x as Obj
}

function keys(x: unknown, where: string, required: string[]): Obj {
  const o = obj(x, where)
  for (const k of required) expect(o, `${where}.${k}`).toHaveProperty(k)
  return o
}

const str = (x: unknown, where: string) => expect(typeof x, where).toBe('string')
const num = (x: unknown, where: string) => expect(typeof x, where).toBe('number')
const strOrNull = (x: unknown, where: string) => expect(x === null || typeof x === 'string', where).toBe(true)
const oneOf = (x: unknown, values: readonly string[], where: string) => expect(values, where).toContain(x)
const strArr = (x: unknown, where: string) => {
  expect(Array.isArray(x), where).toBe(true)
  for (const v of x as unknown[]) str(v, where)
}

function checkStep(x: unknown, where: string) {
  const s = keys(x, where, [
    'step',
    'student_line',
    'readback',
    'status',
    'reason',
    'counterexample',
    'passes_with',
    'hints',
    'depends_on',
  ])
  num(s.step, `${where}.step`)
  str(s.student_line, `${where}.student_line`)
  str(s.readback, `${where}.readback`)
  oneOf(s.status, STEP_STATUSES, `${where}.status`)
  str(s.reason, `${where}.reason`)
  strOrNull(s.counterexample, `${where}.counterexample`)
  strOrNull(s.passes_with, `${where}.passes_with`)
  strArr(s.hints, `${where}.hints`)
  expect((s.hints as unknown[]).length, `${where}.hints ≤ 3`).toBeLessThanOrEqual(3)
  expect(Array.isArray(s.depends_on), `${where}.depends_on`).toBe(true)
}

function checkProgress(x: unknown, where: string) {
  const p = keys(x, where, ['seq', 'state', 'agent', 'phase', 'message', 'seconds'])
  num(p.seq, `${where}.seq`)
  oneOf(p.state, SESSION_STATES, `${where}.state`)
  oneOf(p.agent, AGENT_NAMES, `${where}.agent`)
  oneOf(p.phase, PROGRESS_PHASES, `${where}.phase`)
  str(p.message, `${where}.message`)
  num(p.seconds, `${where}.seconds`)
}

function checkEscalation(x: unknown, where: string) {
  const e = keys(x, where, [
    'id',
    'session_id',
    'step',
    'trigger',
    'status',
    'student_message',
    'draft',
    'to',
    'mailto',
    'eml',
    'ta_note',
    'created_at',
    'updated_at',
  ])
  str(e.id, `${where}.id`)
  num(e.step, `${where}.step`)
  oneOf(e.trigger, ESCALATION_TRIGGERS, `${where}.trigger`)
  oneOf(e.status, ESCALATION_STATUSES, `${where}.status`)
  if (e.draft !== null) {
    const d = keys(e.draft, `${where}.draft`, ['subject', 'body'])
    str(d.subject, `${where}.draft.subject`)
    str(d.body, `${where}.draft.body`)
  }
  strOrNull(e.mailto, `${where}.mailto`)
  strOrNull(e.eml, `${where}.eml`)
  strOrNull(e.ta_note, `${where}.ta_note`)
}

function checkResult(x: unknown, where: string) {
  const r = keys(x, where, ['steps', 'reaches_claim', 'proved_under', 'goal_readback'])
  expect(Array.isArray(r.steps), `${where}.steps`).toBe(true)
  ;(r.steps as unknown[]).forEach((s, i) => checkStep(s, `${where}.steps[${i}]`))
  expect(r.reaches_claim === null || typeof r.reaches_claim === 'boolean', `${where}.reaches_claim`).toBe(true)
  strArr(r.proved_under, `${where}.proved_under`)
  str(r.goal_readback, `${where}.goal_readback`)
}

function checkSession(x: unknown, where: string) {
  const s = keys(x, where, [
    'session_id',
    'student_id',
    'state',
    'message',
    'source',
    'title',
    'context',
    'claim',
    'lines',
    'result',
    'escalations',
    'progress',
    'notice',
    'budget',
    'created_at',
    'updated_at',
  ])
  oneOf(s.state, SESSION_STATES, `${where}.state`)
  oneOf(s.source, ['photo', 'typed'], `${where}.source`)
  str(s.message, `${where}.message`)
  ;(s.lines as unknown[]).forEach((l, i) => {
    const line = keys(l, `${where}.lines[${i}]`, ['n', 'text', 'flag', 'page', 'unreadable'])
    num(line.n, `${where}.lines[${i}].n`)
    str(line.text, `${where}.lines[${i}].text`)
    strOrNull(line.flag, `${where}.lines[${i}].flag`)
    expect(typeof line.unreadable, `${where}.lines[${i}].unreadable`).toBe('boolean')
  })
  if (s.result !== null) checkResult(s.result, `${where}.result`)
  ;(s.escalations as unknown[]).forEach((e, i) => checkEscalation(e, `${where}.escalations[${i}]`))
  if (s.progress !== null) checkProgress(s.progress, `${where}.progress`)
  strOrNull(s.notice, `${where}.notice`)
  const b = keys(s.budget, `${where}.budget`, ['actions_used', 'actions_max', 'seconds_used', 'seconds_max'])
  for (const k of ['actions_used', 'actions_max', 'seconds_used', 'seconds_max']) num(b[k], `${where}.budget.${k}`)
}

function checkTaDetail(x: unknown, where: string) {
  const d = keys(x, where, ['escalation', 'session_id', 'title', 'context', 'claim', 'steps', 'view'])
  checkEscalation(d.escalation, `${where}.escalation`)
  ;(d.steps as unknown[]).forEach((s, i) => checkStep(s, `${where}.steps[${i}]`))
  const v = keys(d.view, `${where}.view`, [
    'step',
    'student_line',
    'readback',
    'status',
    'reason',
    'counterexample',
    'passes_with',
    'depends_on',
    'lean',
    'lean_message',
    'tactic',
    'hints_revealed',
  ])
  oneOf(v.status, STEP_STATUSES, `${where}.view.status`)
  strArr(v.hints_revealed, `${where}.view.hints_revealed`)
}

const SESSION_MOCKS = [
  'get_session_awaiting_confirmation',
  'get_session_checking',
  'get_session_done',
  'get_session_failed',
  'get_session_fixed',
  'get_session_no_model',
  'get_session_reading',
  'get_session_resumed',
  'post_dispute',
  'post_hint_1',
  'post_hint_2',
  'post_hint_3',
  'post_lines',
  'post_sessions_photo',
  'post_stuck',
  'post_stuck_resting',
]
const ESCALATION_MOCKS = ['post_escalation_open', 'put_escalation', 'post_escalation_send']
const TA_DETAIL_MOCKS = ['get_ta_escalation', 'post_ta_override']
const OTHER_MOCKS = ['get_ta_escalations', 'get_session_log', 'get_student_patterns']

describe('mock files', () => {
  it('are all known to this test (a new mock needs a guard)', () => {
    const known = [...SESSION_MOCKS, ...ESCALATION_MOCKS, ...TA_DETAIL_MOCKS, ...OTHER_MOCKS].sort()
    expect(Object.keys(byName).sort()).toEqual(known)
  })

  it.each(SESSION_MOCKS)('%s is a Session', (name) => checkSession(byName[name], name))
  it.each(ESCALATION_MOCKS)('%s is an Escalation', (name) => checkEscalation(byName[name], name))
  it.each(TA_DETAIL_MOCKS)('%s is a TaEscalationDetail', (name) => checkTaDetail(byName[name], name))

  it('get_ta_escalations is a TA inbox', () => {
    const inbox = keys(byName.get_ta_escalations, 'inbox', ['escalations'])
    ;(inbox.escalations as unknown[]).forEach((x, i) => {
      const it = keys(x, `inbox[${i}]`, [
        'id',
        'session_id',
        'student_id',
        'title',
        'step',
        'student_line',
        'status_of_step',
        'trigger',
        'status',
        'updated_at',
      ])
      if (it.status_of_step !== null) oneOf(it.status_of_step, STEP_STATUSES, `inbox[${i}].status_of_step`)
      oneOf(it.status, ESCALATION_STATUSES, `inbox[${i}].status`)
      oneOf(it.trigger, ESCALATION_TRIGGERS, `inbox[${i}].trigger`)
    })
  })

  it('get_session_log is a RunLog', () => {
    const log = keys(byName.get_session_log, 'log', ['session_id', 'entries', 'totals', 'budget'])
    ;(log.entries as unknown[]).forEach((x, i) => {
      const e = keys(x, `entries[${i}]`, [
        'seq',
        'at',
        'run',
        'turn',
        'by',
        'observed',
        'decision',
        'why',
        'agent',
        'action',
        'outcome',
        'source',
        'seconds',
        'model_calls',
        'tokens',
        'retries',
        'critic_rejections',
        'cache_hits',
        'lean_runs',
        'message',
      ])
      oneOf(e.by, ['supervisor', 'student', 'ta'], `entries[${i}].by`)
      oneOf(e.outcome, ['ok', 'fallback', 'error', 'timeout', 'skipped'], `entries[${i}].outcome`)
      if (e.agent !== null) oneOf(e.agent, AGENT_NAMES, `entries[${i}].agent`)
    })
    for (const [agent, t] of Object.entries(obj(log.totals, 'totals'))) {
      oneOf(agent, AGENT_NAMES, `totals.${agent}`)
      keys(t, `totals.${agent}`, ['actions', 'seconds', 'model_calls', 'lean_runs', 'retries', 'critic_rejections'])
    }
  })

  it('get_student_patterns is Patterns', () => {
    const p = keys(byName.get_student_patterns, 'patterns', [
      'student_id',
      'mistake_counts',
      'patterns',
      'hints_used_total',
      'ladders_started',
    ])
    ;(p.patterns as unknown[]).forEach((x, i) => {
      const pat = keys(x, `patterns[${i}]`, ['mistake_type', 'label', 'count', 'spotted', 'message', 'practice_questions'])
      strArr(pat.practice_questions, `patterns[${i}].practice_questions`)
    })
  })

  it('events_example.txt is a stream of ProgressEvents ending in finished', () => {
    const events = parseEventStream(eventsRaw)
    expect(events.length).toBeGreaterThan(3)
    events.forEach((e, i) => checkProgress(e, `events[${i}]`))
    for (let i = 1; i < events.length; i++) expect(events[i].seq).toBeGreaterThan(events[i - 1].seq)
    expect(events[events.length - 1].phase).toBe('finished')
  })
})

describe('lib helpers on the demo', () => {
  const done = byName.get_session_done as unknown as { result: { steps: Step[] } }
  const steps = done.result.steps

  it('formats conditions', () => {
    expect(prettyMath('n >= 3')).toBe('n ≥ 3')
    expect(prettyMath('x != 0 and n >= 3')).toBe('x ≠ 0 and n ≥ 3')
    expect(formatSeconds(80)).toBe('1 min 20 s')
    expect(formatSeconds(42)).toBe('42 s')
  })

  it('knows which lines have hints and which rest on another', () => {
    expect(hasHints(steps[4])).toBe(true) // missing_condition
    expect(hasHints(steps[5])).toBe(true) // verified + depends_on
    expect(restsOn(steps[5])).toEqual([5])
    expect(hasHints(steps[0])).toBe(false) // verified
    expect(hasHints(steps[1])).toBe(false) // assumption
  })
})
