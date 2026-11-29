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
  vision: { title: 'Vision', role: 'Reads the handwriting into numbered lines, verbatim.' },
  lean: { title: 'Lean', role: 'Turns each line into Lean, with a plain-English readback.' },
  checker: {
    title: 'Checker',
    role: 'Runs Lean on every step. Deterministic code, not AI.',
    deterministic: true,
  },
  tutor: { title: 'Tutor', role: 'Writes the hint ladder; a critic rejects hints that give the fix away.' },
  escalation: { title: 'Escalation', role: "Sends the line to the TA's inbox in margin once the student confirms." },
  memory: { title: 'Memory', role: 'Tracks which kinds of mistake this student makes.' },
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
