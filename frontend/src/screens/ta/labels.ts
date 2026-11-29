// Words for the TA side: why the student asked, and where an escalation stands.
import type { EscalationStatus, EscalationTrigger } from '../../api/types.ts'

export const TRIGGER_LABEL: Record<EscalationTrigger, string> = {
  hints_exhausted: 'Stuck after all 3 hints',
  student_dispute: 'Student thinks the line is right',
  not_justified_after_retries: 'Still unjustified after retries',
}

export interface TaStatusChip {
  label: string
  className: string // `ta-chip-<key>` in styles/ta.css
}

export const TA_STATUS_CHIP: Record<EscalationStatus, TaStatusChip> = {
  offered: { label: 'Not sent', className: 'ta-chip-muted' },
  opened: { label: 'Not sent', className: 'ta-chip-muted' },
  sent: { label: 'Needs a reply', className: 'ta-chip-sent' },
  resolved: { label: 'Approved', className: 'ta-chip-resolved' },
  denied: { label: 'Answered', className: 'ta-chip-denied' },
  stale: { label: 'Changed by student', className: 'ta-chip-stale' },
}

/** A dispute is approved or rejected; a stuck student (or a line margin could not settle) gets a reply. */
export function isDispute(trigger: EscalationTrigger): boolean {
  return trigger === 'student_dispute'
}

/** The chip for an escalation: a `denied` one reads "Dispute rejected" or "Replied", depending on why it was sent. */
export function taStatusChip(status: EscalationStatus, trigger?: EscalationTrigger): TaStatusChip {
  if (status === 'denied' && trigger) {
    return { ...TA_STATUS_CHIP.denied, label: isDispute(trigger) ? 'Dispute rejected' : 'Replied' }
  }
  if (status === 'resolved' && trigger && !isDispute(trigger)) {
    return { ...TA_STATUS_CHIP.resolved, label: 'Marked correct' }
  }
  return TA_STATUS_CHIP[status]
}

export interface DecisionWords {
  heading: string // "... on line N"
  accept: string // panel title for override
  acceptButton: string
  keep: string // panel title for deny
  keepButton: string
  keepField: string // label of the required text
  keepIcon: string
  keepFirst: boolean // show the "keep" panel first (a reply is the main action for a stuck student)
  decidedAccept: [string, string] // [just now, earlier]
  decidedKeep: [string, string]
}

/** The TA form's words for this kind of question. */
export function decisionWords(trigger: EscalationTrigger): DecisionWords {
  if (isDispute(trigger)) {
    return {
      heading: 'Your decision',
      accept: 'Approve',
      acceptButton: 'Approve',
      keep: 'Reject dispute',
      keepButton: 'Reject dispute',
      keepField: 'Reason',
      keepIcon: '!',
      keepFirst: false,
      decidedAccept: ['You approved this line', 'This line was approved'],
      decidedKeep: ['You rejected this dispute', 'Dispute rejected'],
    }
  }
  return {
    heading: 'Your reply',
    accept: 'Mark as correct',
    acceptButton: 'Mark as correct',
    keep: 'Reply',
    keepButton: 'Send reply',
    keepField: 'Message',
    keepIcon: '↩',
    keepFirst: true,
    decidedAccept: ['You marked this line as correct', 'This line was marked as correct'],
    decidedKeep: ['You replied', 'Replied'],
  }
}

/** Inbox tabs: Open = waiting for the TA; Closed = decided (approved / denied) or overtaken (stale). */
export type InboxTab = 'open' | 'closed'
export function inboxTab(status: EscalationStatus): InboxTab {
  return status === 'sent' ? 'open' : 'closed'
}

export const STALE_EXPLANATION = 'The student changed the proof after asking'
