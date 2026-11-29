// How each step status looks and behaves. Colour is never the only signal: icon + word + colour.
import type { EscalationStatus, Step, StepStatus } from '../api/types.ts'
import { prettyMath } from './format.ts'

export interface StatusInfo {
  label: string // the word on the badge
  icon: string // a plain text glyph (no icon font: offline)
  className: string // css class: `status-<key>` (see styles/tokens.css + components.css)
  description: string // one line for a legend / tooltip
}

export const STATUS_INFO: Record<StepStatus, StatusInfo> = {
  verified: { label: 'Holds', icon: '✓', className: 'status-verified', description: 'Proved from the lines above.' },
  false: { label: 'Wrong', icon: '✗', className: 'status-false', description: 'This line is wrong: see the counterexample.' },
  missing_condition: {
    label: 'Only under a condition',
    icon: '!',
    className: 'status-missing',
    description: 'Holds only under an extra condition.',
  },
  not_justified: {
    label: 'Needs a step',
    icon: '?',
    className: 'status-unjustified',
    description: 'Not shown wrong, but it does not follow yet: add a step explaining why.',
  },
  assumption: { label: 'Your assumption', icon: '◇', className: 'status-assumption', description: 'Taken as given.' },
  note: { label: 'Note', icon: '¶', className: 'status-note', description: 'A heading or comment: nothing to check.' },
  unreadable: {
    label: "Couldn't read",
    icon: '✎',
    className: 'status-unreadable',
    description: 'The handwriting could not be read: retype this line.',
  },
  translation_failed: {
    label: "We couldn't check this",
    icon: '⊘',
    className: 'status-untranslated',
    description: 'Our limitation, not your mistake.',
  },
}

/** The "verified, but rests on line K" look. */
export const RESTS_ON_INFO: StatusInfo = {
  label: 'Holds, but rests on line',
  icon: '↳',
  className: 'status-rests',
  description: 'A valid step, but it rests on an earlier line that has a problem.',
}

type StatusInput = Pick<Step, 'status'> & Partial<Pick<Step, 'depends_on' | 'passes_with'>>

/** Earlier problem lines a verified line rests on ([] = not the rests-on state). */
export function restsOn(step: StatusInput): number[] {
  return step.status === 'verified' && step.depends_on && step.depends_on.length > 0 ? step.depends_on : []
}

/** Label, icon and class for one step, including the rests-on variant and "Only when n ≥ 3". */
export function statusInfo(step: StatusInput): StatusInfo {
  const rests = restsOn(step)
  if (rests.length > 0) {
    const lines = rests.length === 1 ? `line ${rests[0]}` : `lines ${rests.join(', ')}`
    return { ...RESTS_ON_INFO, label: `Holds, but rests on ${lines}` }
  }
  const base = STATUS_INFO[step.status]
  if (step.status === 'missing_condition' && step.passes_with) {
    return { ...base, label: `Only when ${prettyMath(step.passes_with)}` }
  }
  return base
}

/** Hints exist for false, missing_condition, not_justified, and verified-with-depends_on (docs/api.md "Step"). */
export function hasHints(step: StatusInput): boolean {
  if (step.status === 'false' || step.status === 'missing_condition' || step.status === 'not_justified') return true
  return restsOn(step).length > 0
}

export const MAX_HINTS = 3

/** Hints still to reveal on this line. */
export function hintsLeft(step: Pick<Step, 'hints'>): number {
  return Math.max(0, MAX_HINTS - step.hints.length)
}

/** A line with a problem (counts towards "what to work on"). */
export function isProblem(step: StatusInput): boolean {
  return step.status === 'false' || step.status === 'missing_condition' || step.status === 'not_justified'
}

export const ESCALATION_LABEL: Record<EscalationStatus, string> = {
  offered: 'Ask your TA?',
  opened: 'Not sent yet',
  sent: 'Sent to your TA',
  resolved: 'Accepted by your TA',
  denied: 'Your TA kept the verdict',
  stale: 'You changed this proof after asking',
}

/** DOM id of a line's row in Results, for "rests on line K" jump links: lineAnchor(5) → "line-5". */
export function lineAnchor(n: number): string {
  return `line-${n}`
}

/** Scroll a line's row into view (and focus it for keyboard users). */
export function scrollToLine(n: number): void {
  const el = document.getElementById(lineAnchor(n))
  if (!el) return
  el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  if (!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '-1')
  el.focus({ preventScroll: true })
}

/** DOM id of an escalation card in Results: escalationAnchor('e-1') → "escalation-e-1". */
export function escalationAnchor(eid: string): string {
  return `escalation-${eid}`
}

/** Scroll an escalation card into view and focus it (keyboard users land on it too). */
export function scrollToEscalation(eid: string): void {
  const el = document.getElementById(escalationAnchor(eid))
  if (!el) return
  el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  if (!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '-1')
  el.focus({ preventScroll: true })
}
