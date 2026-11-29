// Static labels for the observability panel: agent roles, outcome and source looks. No data lives here.
import type { AgentName, LogBy, LogEntry, LogOutcome, LogSource } from '../../api/types.ts'

export interface AgentInfo {
  title: string
  role: string
  /** True for agents that are deterministic code, not a model. */
  deterministic?: boolean
}

export const AGENT_INFO: Record<AgentName, AgentInfo> = {
  supervisor: {
    title: 'Supervisor',
    role: 'Orchestrates the run: observes, decides the next step, enforces the step budget.',
  },
  vision: { title: 'Handwriting reader', role: 'Reads the handwriting into numbered lines, verbatim.' },
  lean: { title: 'Lean translator', role: 'Turns each line into Lean, with a plain-English readback.' },
  checker: {
    title: 'Lean checker',
    role: 'Runs Lean on every step. Deterministic code, not AI.',
    deterministic: true,
  },
  tutor: { title: 'Tutor', role: 'Writes the hint ladder; a critic rejects hints that give the fix away.' },
  escalation: { title: 'TA helper', role: "Sends the line to the TA's inbox once the student confirms." },
  memory: { title: 'Pattern memory', role: 'Tracks which kinds of mistake this student makes.' },
}

/** The supervisor's and the people's decisions, in words (the log's own names are internal). */
const DECISION_LABEL: Record<string, string> = {
  read: 'Read the photo',
  wait_for_student: 'Wait for the student',
  confirm: 'Lines confirmed',
  formalise: 'Turn the lines into Lean',
  reformalise: 'Retry the lines that were not translated',
  golden: 'Use the stored translation',
  check: 'Check every line with Lean',
  remember: 'Update the mistake patterns',
  offer_escalation: 'Offer to ask the TA',
  finish: 'Finish',
  stop_budget: 'Stop: budget used up',
  fail: 'Stop: could not continue',
  hint: 'Show a hint',
  stuck: 'Still stuck',
  dispute: 'Dispute the verdict',
  send: 'Send to the TA',
  override: 'Accept the line',
  deny: 'Reply to the student',
}

export function decisionLabel(name: string): string {
  return DECISION_LABEL[name] ?? name.replace(/_/g, ' ')
}

/** Entries the timeline leaves out: `open` is the first half of Confirm send, not a step of its own. */
export function isShown(e: LogEntry): boolean {
  return e.decision !== 'open'
}

export function agentTitle(name: AgentName): string {
  return AGENT_INFO[name]?.title ?? name
}

export const OUTCOME_LOOK: Record<LogOutcome, { icon: string; label: string }> = {
  ok: { icon: '✓', label: 'ok' },
  fallback: { icon: '↺', label: 'fallback' },
  error: { icon: '✗', label: 'error' },
  timeout: { icon: '⏱', label: 'timeout' },
  skipped: { icon: '–', label: 'skipped' },
}

export const SOURCE_LABEL: Record<LogSource, string> = {
  model: 'model',
  template: 'template',
  golden: 'golden store',
  fallback: 'fallback',
  code: 'code',
}

export const BY_LABEL: Record<LogBy, string> = {
  supervisor: 'Supervisor',
  student: 'Student',
  ta: 'TA',
}

/** Timeline filter: everything, only the people (student / TA), or one agent. */
export type TimelineFilter = 'all' | 'human' | AgentName

export function matchesFilter(e: LogEntry, f: TimelineFilter): boolean {
  if (f === 'all') return true
  if (f === 'human') return e.by !== 'supervisor'
  return e.agent === f
}
