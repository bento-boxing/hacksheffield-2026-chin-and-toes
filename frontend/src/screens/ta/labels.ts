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
  resolved: { label: 'Resolved', className: 'ta-chip-resolved' },
  stale: { label: 'Stale', className: 'ta-chip-stale' },
}

export const STALE_EXPLANATION = 'The student changed the proof after asking'
