// "This step is fine" + a required note → POST /ta/escalations/{eid}/override.
import { useId, useState, type FormEvent } from 'react'
import { api } from '../../api/client.ts'
import type { TaEscalationDetail } from '../../api/types.ts'
import ErrorBanner from '../../components/ErrorBanner.tsx'
import Spinner from '../../components/Spinner.tsx'
import { useAsyncAction } from '../../hooks/useAsyncAction.ts'

export interface TaOverrideFormProps {
  eid: string
  step: number
  onResolved: (detail: TaEscalationDetail) => void
  /** Reload the escalation (after a 409: it may be stale, resolved, or being re-checked). */
  onReload: () => void
}

export default function TaOverrideForm({ eid, step, onResolved, onReload }: TaOverrideFormProps) {
  const [note, setNote] = useState('')
  const action = useAsyncAction()
  const noteId = useId()
  const hintId = useId()
  const empty = note.trim() === ''

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (empty) return
    const detail = await action.run(() => api.taOverride(eid, note.trim()))
    if (detail) onResolved(detail)
  }

  return (
    <form className="card ta-override stack" onSubmit={submit}>
      <div className="stack-tight">
        <h2 className="ta-section-title">Accept line {step}</h2>
        <p className="muted small">
          If the line is fine as written, accept it. margin marks it as holding, with your note as the reason, and
          clears the hints. The student sees your note, so write it for them.
        </p>
      </div>
      <label className="field" htmlFor={noteId}>
        Note to the student <span className="ta-required">(required)</span>
        <span className="field-hint" id={hintId}>
          Say why the step is fine, and what (if anything) they should add.
        </span>
      </label>
      <textarea
        id={noteId}
        className="input"
        value={note}
        onChange={(e) => setNote(e.target.value)}
        aria-describedby={hintId}
        aria-required="true"
        required
        rows={4}
        placeholder="e.g. k = 1 only happens for n = 2, and T(3) = 2 ≤ 2 log₂ 3 holds. Fine, but say so in the proof."
        disabled={action.busy}
      />
      {action.error && (
        <ErrorBanner
          error={action.error}
          tone={action.status === 409 ? 'warning' : 'error'}
          onRetry={action.status === 409 || action.status === 404 ? onReload : undefined}
          onDismiss={action.clearError}
        />
      )}
      <div className="row">
        <button type="submit" className="btn btn-primary ta-btn" disabled={action.busy || empty}>
          This step is fine
        </button>
        {action.busy && <Spinner size="small" label="Saving…" />}
        {empty && !action.busy && <span className="muted small">Write a note to enable this.</span>}
      </div>
    </form>
  )
}
