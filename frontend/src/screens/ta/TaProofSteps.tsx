// The student's whole proof, compact, with the escalated line highlighted.
import type { Step } from '../../api/types.ts'
import StatusBadge from '../../components/StatusBadge.tsx'

export interface TaProofStepsProps {
  steps: Step[]
  /** The line the student asked about. */
  highlight: number
}

export default function TaProofSteps({ steps, highlight }: TaProofStepsProps) {
  if (steps.length === 0) return <p className="muted">No checked lines to show.</p>
  return (
    <ol className="ta-proof plain-list" aria-label="The student's proof">
      {steps.map((s) => {
        const asked = s.step === highlight
        return (
          <li
            key={s.step}
            className={`ta-proof-row${asked ? ' ta-proof-row-asked' : ''}`}
            aria-current={asked ? 'true' : undefined}
          >
            <span className="ta-proof-num">{s.step}</span>
            <span className="ta-proof-text line-text">{s.student_line}</span>
            <span className="ta-proof-badge">
              {asked && <span className="ta-asked-marker">Asked about</span>}
              <StatusBadge status={s.status} dependsOn={s.depends_on} passesWith={s.passes_with} compact />
            </span>
          </li>
        )
      })}
    </ol>
  )
}
