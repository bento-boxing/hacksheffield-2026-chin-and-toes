// Helpers shared by the learning-loop components: which escalation is a line's, and why it exists.
// (Where a card lives in the DOM, escalationAnchor / scrollToEscalation, is in lib/status.ts.)
import type { Escalation, EscalationTrigger, Session } from '../../api/types.ts'

/** The line's escalation still in the student's hands (offered or opened), if any. At most one per line. */
export function pendingEscalationFor(session: Session, step: number): Escalation | undefined {
  return session.escalations.find((e) => e.step === step && (e.status === 'offered' || e.status === 'opened'))
}

/** The line's latest escalation that is not stale, if any. */
export function liveEscalationFor(session: Session, step: number): Escalation | undefined {
  const list = session.escalations.filter((e) => e.step === step && e.status !== 'stale')
  return list[list.length - 1]
}

/** Why this question to the TA exists, in the student's words. */
export const TRIGGER_TEXT: Record<EscalationTrigger, string> = {
  hints_exhausted: "You were still stuck after all three hints.",
  student_dispute: 'You think this line is right.',
  not_justified_after_retries: "margin couldn't settle this line on its own.",
}
