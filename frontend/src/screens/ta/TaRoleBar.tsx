// The "TA view" strip at the top of every TA screen, so the audience sees the switch of role.
import type { ReactNode } from 'react'
import type { EscalationStatus, EscalationTrigger } from '../../api/types.ts'
import { taStatusChip } from './labels.ts'

export function TaRoleBar({ children }: { children?: ReactNode }) {
  return (
    <div className="ta-rolebar" role="note">
      <span className="ta-role-pill">TA view</span>
      {children && <span className="ta-rolebar-actions">{children}</span>}
    </div>
  )
}

export function TaStatusChip({ status, trigger }: { status: EscalationStatus; trigger?: EscalationTrigger }) {
  const chip = taStatusChip(status, trigger)
  return <span className={`ta-chip ${chip.className}`}>{chip.label}</span>
}
