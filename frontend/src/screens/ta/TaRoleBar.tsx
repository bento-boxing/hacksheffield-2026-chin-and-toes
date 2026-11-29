// The "TA view" strip at the top of every TA screen, so the audience sees the switch of role.
import type { ReactNode } from 'react'
import type { EscalationStatus } from '../../api/types.ts'
import { TA_STATUS_CHIP } from './labels.ts'

export function TaRoleBar({ children }: { children?: ReactNode }) {
  return (
    <div className="ta-rolebar" role="note">
      <span className="ta-role-pill">TA view</span>
      <span className="ta-rolebar-text">
        You are looking at margin as a teaching assistant. Students never see this page.
      </span>
      {children && <span className="ta-rolebar-actions">{children}</span>}
    </div>
  )
}

export function TaStatusChip({ status }: { status: EscalationStatus }) {
  const chip = TA_STATUS_CHIP[status]
  return <span className={`ta-chip ${chip.className}`}>{chip.label}</span>
}
