// The TA's decision on a sent line, as two side-by-side panels so the two choices cannot be mixed up:
// Approve ("this step is fine") → POST /ta/escalations/{eid}/override. The note is optional, so Approve is one
//   click; an empty note goes out as DEFAULT_APPROVE_NOTE (the current backend rejects an empty one).
// Deny ("the verdict stands") → POST /ta/escalations/{eid}/deny (PROPOSED in docs/api.md). The reason is required
//   (Deny stays disabled while it is empty); "something to think about" is an optional hint for the student.
import { useId, useState, type FormEvent } from 'react'
import { api } from '../../api/client.ts'
import type { TaEscalationDetail } from '../../api/types.ts'
import ErrorBanner from '../../components/ErrorBanner.tsx'
import Spinner from '../../components/Spinner.tsx'
import { useAsyncAction } from '../../hooks/useAsyncAction.ts'
import { refreshLastSession, refreshTaInbox } from '../../lib/badges.ts'
import { getLastSessionId } from '../../router.ts'

export type TaDecision = 'approve' | 'deny'

export interface TaDecisionFormProps {
  eid: string
  step: number
  onDecided: (detail: TaEscalationDetail, decision: TaDecision) => void
  /** Reload the escalation (after a 409: it may be stale, decided, or being re-checked). */
  onReload: () => void
}

export default function TaDecisionForm({ eid, step, onDecided, onReload }: TaDecisionFormProps) {
  const [approveNote, setApproveNote] = useState('')
  const [reason, setReason] = useState('')
  const [hint, setHint] = useState('')
  const [pending, setPending] = useState<TaDecision | null>(null)
  const action = useAsyncAction()
  const ids = {
    heading: useId(),
    approveNote: useId(),
    approveTitle: useId(),
    reason: useId(),
    reasonHelp: useId(),
    hint: useId(),
    hintHelp: useId(),
    denyTitle: useId(),
  }
  const reasonEmpty = reason.trim() === ''

  const decide = async (decision: TaDecision) => {
    if (decision === 'deny' && reasonEmpty) return
    setPending(decision)
    const detail = await action.run(() =>
      decision === 'approve' ? api.taOverride(eid, approveNote.trim()) : api.taDeny(eid, reason.trim(), hint.trim()),
    )
    setPending(null)
    if (detail) {
      void refreshTaInbox() // the header's open count
      const last = getLastSessionId()
      if (last) void refreshLastSession(last) // and the student's "N new" (one laptop in the demo)
      onDecided(detail, decision)
    }
  }

  const submit = (decision: TaDecision) => (e: FormEvent) => {
    e.preventDefault()
    void decide(decision)
  }

  return (
    <section className="card ta-override stack" aria-labelledby={ids.heading}>
      <div className="stack-tight">
        <h2 className="ta-section-title" id={ids.heading}>
          Your decision on line {step}
        </h2>
        <p className="muted small">Pick one. The student sees what you write.</p>
      </div>

      <div className="ta-decide-grid">
        <form className="ta-decide-panel ta-decide-approve" onSubmit={submit('approve')} aria-labelledby={ids.approveTitle}>
          <div className="ta-decide-head">
            <span className="ta-decide-icon" aria-hidden="true">
              ✓
            </span>
            <div>
              <h3 className="ta-decide-title" id={ids.approveTitle}>
                Approve: this step is fine
              </h3>
              <p className="muted small">The line becomes verified and its hints are cleared.</p>
            </div>
          </div>
          <label className="field" htmlFor={ids.approveNote}>
            <span>
              Note to the student <span className="ta-optional">(optional)</span>
            </span>
          </label>
          <textarea
            id={ids.approveNote}
            className="input"
            value={approveNote}
            onChange={(e) => setApproveNote(e.target.value)}
            rows={3}
            placeholder="e.g. Fine, but say in the proof why k = 1 only happens for n = 2."
            disabled={action.busy}
          />
          <div className="ta-decide-actions">
            <button type="submit" className="btn btn-primary ta-btn" disabled={action.busy}>
              {pending === 'approve' && <Spinner size="small" />}
              Approve
            </button>
          </div>
        </form>

        <form className="ta-decide-panel ta-decide-deny" onSubmit={submit('deny')} aria-labelledby={ids.denyTitle}>
          <div className="ta-decide-head">
            <span className="ta-decide-icon" aria-hidden="true">
              !
            </span>
            <div>
              <h3 className="ta-decide-title" id={ids.denyTitle}>
                Deny: the verdict stands
              </h3>
              <p className="muted small">The line keeps margin's verdict and its hints.</p>
            </div>
          </div>
          <label className="field" htmlFor={ids.reason}>
            <span>
              Why the verdict stands <span className="ta-required">(required)</span>
            </span>
            <span className="field-hint" id={ids.reasonHelp}>
              Where the step goes wrong, without giving the fix.
            </span>
          </label>
          <textarea
            id={ids.reason}
            className="input"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            aria-describedby={ids.reasonHelp}
            aria-required="true"
            required
            rows={3}
            placeholder="e.g. Line 5 uses the hypothesis at k = 1 when n = 2, where it does not hold."
            disabled={action.busy}
          />
          <label className="field" htmlFor={ids.hint}>
            <span>
              Something to think about <span className="ta-optional">(optional)</span>
            </span>
            <span className="field-hint" id={ids.hintHelp}>
              A nudge for the student, shown like a hint.
            </span>
          </label>
          <textarea
            id={ids.hint}
            className="input"
            value={hint}
            onChange={(e) => setHint(e.target.value)}
            aria-describedby={ids.hintHelp}
            rows={2}
            placeholder="e.g. What is k when n = 2?"
            disabled={action.busy}
          />
          <div className="ta-decide-actions">
            <button type="submit" className="btn ta-btn-deny" disabled={action.busy || reasonEmpty}>
              {pending === 'deny' && <Spinner size="small" />}
              Deny
            </button>
            {reasonEmpty && !action.busy && <span className="muted small">Say why to enable Deny.</span>}
          </div>
        </form>
      </div>

      {action.error && (
        <ErrorBanner
          error={action.error}
          tone={action.status === 409 ? 'warning' : 'error'}
          onRetry={action.status === 409 || action.status === 404 ? onReload : undefined}
          onDismiss={action.clearError}
        />
      )}
    </section>
  )
}
