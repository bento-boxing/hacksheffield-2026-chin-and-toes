// Internal Lean detail. TA ONLY: raw Lean must never appear on a student screen.
import type { TaStepView } from '../../api/types.ts'

export default function TaLeanDetail({ view }: { view: TaStepView }) {
  return (
    <details className="ta-lean card card-sunken">
      <summary className="ta-lean-summary">
        Lean detail <span className="ta-lean-tag">TA only</span>
      </summary>
      <div className="stack-tight ta-lean-body">
        <div>
          <h4 className="ta-label">Lean statement</h4>
          {view.lean ? <pre className="ta-pre">{view.lean}</pre> : <p className="muted small">None: the line was not turned into Lean.</p>}
        </div>
        <div>
          <h4 className="ta-label">Lean's message</h4>
          {view.lean_message ? (
            <pre className="ta-pre">{view.lean_message}</pre>
          ) : (
            <p className="muted small">No message.</p>
          )}
        </div>
        <div>
          <h4 className="ta-label">Tactic</h4>
          {view.tactic ? <code className="ta-code">{view.tactic}</code> : <p className="muted small">None.</p>}
        </div>
      </div>
    </details>
  )
}
