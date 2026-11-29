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
  denied: { label: 'Denied', className: 'ta-chip-denied' },
  stale: { label: 'Changed by student', className: 'ta-chip-stale' },
}

/** Inbox tabs: Open = waiting for the TA; Closed = decided (approved / denied) or overtaken (stale). */
export type InboxTab = 'open' | 'closed'
export function inboxTab(status: EscalationStatus): InboxTab {
  return status === 'sent' ? 'open' : 'closed'
}

export const STALE_EXPLANATION = 'The student changed the proof after asking'
