// The supervisor's step budget: actions and wall-clock seconds, as bars with the numbers in words.
import type { Budget } from '../../api/types.ts'
import { formatSeconds } from '../../lib/format.ts'

function Bar({ label, used, max, text }: { label: string; used: number; max: number; text: string }) {
  const pct = max > 0 ? Math.min(100, Math.max(0, (used / max) * 100)) : 0
  const level = pct >= 90 ? 'high' : pct >= 66 ? 'mid' : 'low'
  return (
    <div className="obs-budget-item">
      <div className="obs-budget-head">
        <span className="obs-budget-label">{label}</span>
        <span className="obs-budget-text">{text}</span>
      </div>
      <div
        className={`obs-bar obs-bar-${level}`}
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={used}
        aria-valuetext={text}
      >
        <span className="obs-bar-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  )
}

export default function BudgetBars({ budget }: { budget: Budget }) {
  return (
    <section className="obs-budget" aria-labelledby="obs-budget-title">
      <h3 id="obs-budget-title" className="obs-section-title">
        Step budget <span className="obs-section-sub">enforced in code by the supervisor</span>
      </h3>
      <div className="obs-budget-grid">
        <Bar
          label="Agent actions"
          used={budget.actions_used}
          max={budget.actions_max}
          text={`${budget.actions_used} of ${budget.actions_max} used`}
        />
        <Bar
          label="Time"
          used={budget.seconds_used}
          max={budget.seconds_max}
          text={`${formatSeconds(budget.seconds_used)} of ${formatSeconds(budget.seconds_max)}`}
        />
      </div>
    </section>
  )
}
