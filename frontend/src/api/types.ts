// Every shape in docs/api.md. docs/api.md and frontend/mocks/api/ are authoritative: change them first.

export type StepStatus =
  | 'verified'
  | 'false'
  | 'missing_condition'
  | 'not_justified'
  | 'unreadable'
  | 'translation_failed'
  | 'assumption'
  | 'note'

export const STEP_STATUSES: readonly StepStatus[] = [
  'verified',
  'false',
  'missing_condition',
  'not_justified',
  'unreadable',
  'translation_failed',
  'assumption',
  'note',
]

export interface Step {
  step: number // line number, from 1
  student_line: string // exactly what the student wrote
  readback: string // how margin read the line: what was actually checked
  status: StepStatus
  reason: string // always present, for the student. Display it; never match on its text.
  counterexample: string | null // e.g. "n = 2: left side is 1, right side is 0"
  passes_with: string | null // e.g. "n >= 3" (show as n ≥ 3)
  hints: string[] // hints REVEALED so far (0 to 3)
  depends_on: number[] // earlier problem lines this line rests on
}

export interface CheckResult {
  steps: Step[]
  reaches_claim: boolean | null // null = not known
  proved_under: string[] // e.g. ["n >= 3"]; [] = none
  goal_readback: string
}

export interface Line {
  n: number
  text: string
  flag: string | null
  page: number | null
  unreadable: boolean
}

/** What the student sends back at the confirm step (POST /sessions/{id}/lines). */
export interface ConfirmedLine {
  text: string
  unreadable: boolean
}

export type SessionState =
  | 'reading'
  | 'awaiting_confirmation'
  | 'formalising'
  | 'checking'
  | 'done'
  | 'failed'

export const SESSION_STATES: readonly SessionState[] = [
  'reading',
  'awaiting_confirmation',
  'formalising',
  'checking',
  'done',
  'failed',
]

/** States in which an agent run is going: follow progress. */
export const RUNNING_STATES: readonly SessionState[] = ['reading', 'formalising', 'checking']

export type AgentName = 'supervisor' | 'vision' | 'lean' | 'checker' | 'tutor' | 'escalation' | 'memory'
export const AGENT_NAMES: readonly AgentName[] = [
  'supervisor',
  'vision',
  'lean',
  'checker',
  'tutor',
  'escalation',
  'memory',
]

export type ProgressPhase = 'start' | 'heartbeat' | 'end' | 'decision' | 'error' | 'finished'
export const PROGRESS_PHASES: readonly ProgressPhase[] = [
  'start',
  'heartbeat',
  'end',
  'decision',
  'error',
  'finished',
]

export interface ProgressEvent {
  seq: number // large and increasing; do not assume it starts at 1
  state: SessionState
  agent: AgentName
  phase: ProgressPhase
  message: string // one sentence for the progress display
  seconds: number
}

export type EscalationTrigger = 'hints_exhausted' | 'student_dispute' | 'not_justified_after_retries'
export const ESCALATION_TRIGGERS: readonly EscalationTrigger[] = [
  'hints_exhausted',
  'student_dispute',
  'not_justified_after_retries',
]

// 'denied' is PROPOSED (docs/api.md, POST /ta/escalations/{eid}/deny): not in the backend or the mocks yet.
export type EscalationStatus = 'offered' | 'opened' | 'sent' | 'resolved' | 'denied' | 'stale'
export const ESCALATION_STATUSES: readonly EscalationStatus[] = [
  'offered',
  'opened',
  'sent',
  'resolved',
  'denied',
  'stale',
]

/** Still returned by the backend; unused by the frontend (no email: everything stays in margin). */
export interface EscalationDraft {
  subject: string
  body: string
}

export interface Escalation {
  id: string
  session_id: string
  step: number
  trigger: EscalationTrigger
  status: EscalationStatus
  student_message: string
  // draft, to, mailto, eml: still returned by the backend, UNUSED by the frontend (no email anywhere).
  draft: EscalationDraft | null
  to: string
  mailto: string | null
  eml: string | null
  ta_note: string | null // the TA's note, once approved (resolved) or denied
  /** PROPOSED (docs/api.md): the TA's optional hint when denying. Absent from current backend responses. */
  ta_hint?: string | null
  created_at: string
  updated_at: string
}

export interface Budget {
  actions_used: number
  actions_max: number
  seconds_used: number
  seconds_max: number
}

export interface Session {
  session_id: string
  student_id: string
  state: SessionState
  message: string // "" or a sentence to show the student
  source: 'photo' | 'typed'
  title: string
  context: string
  claim: string
  lines: Line[]
  result: CheckResult | null // null until the check is done
  escalations: Escalation[]
  progress: ProgressEvent | null
  notice: string | null // only in the response to an action (e.g. stuck); null on a plain GET
  budget: Budget
  created_at: string
  updated_at: string
}

/** What the student enters with a photo or typed lines. All optional on the wire. */
export interface SessionInput {
  context?: string
  claim?: string
  title?: string
}

export interface TypedSessionInput extends SessionInput {
  lines: string[]
}

// ---- TA ----

export interface TaInboxItem {
  id: string
  session_id: string
  student_id: string
  title: string
  step: number
  student_line: string // "" when stale
  status_of_step: StepStatus | null // null when stale
  trigger: EscalationTrigger
  status: EscalationStatus
  updated_at: string
}

export interface TaInbox {
  escalations: TaInboxItem[]
}

/** The TA's view of one line: internal Lean detail allowed here ONLY. */
export interface TaStepView {
  step: number
  student_line: string
  readback: string
  status: StepStatus
  reason: string
  counterexample: string | null
  passes_with: string | null
  depends_on: number[]
  lean: string | null
  lean_message: string | null
  tactic: string | null
  hints_revealed: string[]
}

export interface TaEscalationDetail {
  escalation: Escalation
  session_id: string
  title: string
  context: string
  claim: string
  steps: Step[]
  view: TaStepView
}

// ---- Run log ----

export type LogBy = 'supervisor' | 'student' | 'ta'
export type LogOutcome = 'ok' | 'fallback' | 'error' | 'timeout' | 'skipped'
export type LogSource = 'model' | 'template' | 'golden' | 'fallback' | 'code'

export interface LogEntry {
  seq: number
  at: string
  run: number
  turn: number | null // null for actions the student or TA caused
  by: LogBy
  observed: string
  decision: string
  why: string
  agent: AgentName | null
  action: string | null
  outcome: LogOutcome
  source: LogSource | null
  seconds: number
  model_calls: number
  tokens: number
  retries: number
  critic_rejections: number
  cache_hits: number
  lean_runs: number
  message: string
}

export interface AgentTotals {
  actions: number
  seconds: number
  model_calls: number
  tokens: number
  retries: number
  critic_rejections: number
  cache_hits: number
  lean_runs: number
  fallbacks: number
}

export interface RunLog {
  session_id: string
  entries: LogEntry[]
  totals: Partial<Record<AgentName, AgentTotals>>
  budget: Budget
}

// ---- Memory ----

export interface Pattern {
  mistake_type: string
  label: string
  count: number
  spotted: boolean // show message + practice questions only when true
  message: string
  practice_questions: string[]
}

export interface Patterns {
  student_id: string
  mistake_counts: Record<string, number>
  patterns: Pattern[]
  hints_used_total: number
  ladders_started: number
}

// ---- Health ----

export interface Health {
  ok: boolean
  model_url: string
  lean: 'warming' | 'ready' | 'failed' | 'off'
  lean_warm: boolean
  warm_up_seconds: number | null
  lean_error: string | null
  golden: boolean
  hints_mode: string
}
