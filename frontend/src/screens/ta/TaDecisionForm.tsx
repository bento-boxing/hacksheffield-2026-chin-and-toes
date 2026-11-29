// The TA's answer on a sent line, as two side-by-side panels so the two choices cannot be mixed up.
// The words depend on why the student asked (ta/labels.ts, decisionWords):
//   a dispute ("I think this line is right") → Approve / Reject dispute;
//   stuck after the hints, or a line margin could not settle → Reply / Mark as correct (there is no dispute to reject).
// Either way: accept the line → POST /ta/escalations/{eid}/override (note optional);
// keep the verdict → POST /ta/escalations/{eid}/deny (message required, hint optional). Pressing the button with
// the message empty marks the field "Required" instead of sending.
import { useId, useState, type FormEvent } from 'react'
import { api } from '../../api/client.ts'
import type { EscalationTrigger, TaEscalationDetail } from '../../api/types.ts'
import ErrorBanner from '../../components/ErrorBanner.tsx'
import Spinner from '../../components/Spinner.tsx'
import { useAsyncAction } from '../../hooks/useAsyncAction.ts'
import { refreshLastSession, refreshTaInbox } from '../../lib/badges.ts'
import { getLastSessionId } from '../../router.ts'
import { decisionWords } from './labels.ts'

export type TaDecision = 'approve' | 'deny'

export interface TaDecisionFormProps {
  eid: string
  step: number
  /** Why the student asked: decides the wording (reject a dispute, or reply to a stuck student). */
  trigger: EscalationTrigger
  onDecided: (detail: TaEscalationDetail, decision: TaDecision) => void
  /** Reload the escalation (after a 409: it may be stale, decided, or being re-checked). */
  onReload: () => void
}

export default function TaDecisionForm({ eid, step, trigger, onDecided, onReload }: TaDecisionFormProps) {
  const words = decisionWords(trigger)
  const [approveNote, setApproveNote] = useState('')
  const [reason, setReason] = useState('')
  const [hint, setHint] = useState('')
  const [pending, setPending] = useState<TaDecision | null>(null)
  const [reasonMissing, setReasonMissing] = useState(false)
  const action = useAsyncAction()
  const ids = {
    heading: useId(),
    approveNote: useId(),
    approveTitle: useId(),
    reason: useId(),
    reasonError: useId(),
    hint: useId(),
    denyTitle: useId(),
  }
  const reasonEmpty = reason.trim() === ''

  const decide = async (decision: TaDecision) => {
    if (decision === 'deny' && reasonEmpty) {
      setReasonMissing(true)
      document.getElementById(ids.reason)?.focus()
      return
    }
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
      <h2 className="ta-section-title" id={ids.heading}>
        {words.heading} on line {step}
      </h2>

      <div className={`ta-decide-grid${words.keepFirst ? ' ta-decide-keep-first' : ''}`}>
        <form className="ta-decide-panel ta-decide-approve" onSubmit={submit('approve')} aria-labelledby={ids.approveTitle}>
          <div className="ta-decide-head">
            <span className="ta-decide-icon" aria-hidden="true">
              ✓
            </span>
            <h3 className="ta-decide-title" id={ids.approveTitle}>
              {words.accept}
            </h3>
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
              {words.acceptButton}
            </button>
          </div>
        </form>

        <form
          className="ta-decide-panel ta-decide-deny"
          onSubmit={submit('deny')}
          aria-labelledby={ids.denyTitle}
          noValidate
        >
          <div className="ta-decide-head">
            <span className="ta-decide-icon" aria-hidden="true">
              {words.keepIcon}
            </span>
            <h3 className="ta-decide-title" id={ids.denyTitle}>
              {words.keep}
            </h3>
          </div>
          <label className="field" htmlFor={ids.reason}>
            <span>
              {words.keepField} <span className="ta-required">(required)</span>
            </span>
          </label>
          <textarea
            id={ids.reason}
            className={`input${reasonMissing ? ' input-invalid' : ''}`}
            value={reason}
            onChange={(e) => {
              setReason(e.target.value)
              if (e.target.value.trim() !== '') setReasonMissing(false)
            }}
            aria-required="true"
            aria-invalid={reasonMissing}
            aria-describedby={reasonMissing ? ids.reasonError : undefined}
            rows={3}
            placeholder="e.g. Line 5 uses the hypothesis at k = 1 when n = 2, where it does not hold."
            disabled={action.busy}
          />
          {reasonMissing && (
            <span className="field-error" id={ids.reasonError} role="alert">
              Required
            </span>
          )}
          <label className="field" htmlFor={ids.hint}>
            <span>
              Hint <span className="ta-optional">(optional)</span>
            </span>
          </label>
          <textarea
            id={ids.hint}
            className="input"
            value={hint}
            onChange={(e) => setHint(e.target.value)}
            rows={2}
            placeholder="e.g. What is k when n = 2?"
            disabled={action.busy}
          />
          <div className="ta-decide-actions">
            <button type="submit" className="btn ta-btn-deny" disabled={action.busy}>
              {pending === 'deny' && <Spinner size="small" />}
              {words.keepButton}
            </button>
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
