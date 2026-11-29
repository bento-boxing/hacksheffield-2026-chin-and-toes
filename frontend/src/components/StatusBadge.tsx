// A step's status: icon + word + colour (colour is never the only signal).
import type { StepStatus } from '../api/types.ts'
import { statusInfo } from '../lib/status.ts'

export interface StatusBadgeProps {
  /** The step's status. null = unknown (e.g. a stale TA inbox item): a neutral "Changed" badge. */
  status: StepStatus | null
  /** The step's depends_on: verified + non-empty → "Holds, but rests on line K". */
  dependsOn?: number[]
  /** The step's passes_with: missing_condition → "Only when n ≥ 3". */
  passesWith?: string | null
  /** Smaller badge for lists. */
  compact?: boolean
}

export default function StatusBadge({ status, dependsOn = [], passesWith = null, compact = false }: StatusBadgeProps) {
  const info =
    status === null
      ? { label: 'Changed', icon: '–', className: 'status-note', description: 'The proof has changed since.' }
      : statusInfo({ status, depends_on: dependsOn, passes_with: passesWith })
  return (
    <span className={`badge ${info.className}${compact ? ' badge-compact' : ''}`} title={info.description}>
      <span className="badge-icon" aria-hidden="true">
        {info.icon}
      </span>
      <span className="badge-label">{info.label}</span>
    </span>
  )
}
