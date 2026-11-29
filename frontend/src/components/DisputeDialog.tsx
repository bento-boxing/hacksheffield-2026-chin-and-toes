// "I think this line is right" + the student's reason → POST .../dispute, which creates a question for the TA
// (an offer the student reviews before anything is sent). A modal <dialog>: the browser traps focus and Esc closes.
import { useEffect, useId, useRef, useState } from 'react'
import { api } from '../api/client.ts'
import type { Session, Step } from '../api/types.ts'
import { useAsyncAction } from '../hooks/useAsyncAction.ts'
import { prettyMath } from '../lib/format.ts'
import { scrollToEscalation } from '../lib/status.ts'
import { pendingEscalationFor } from './escalation/anchor.ts'
import ErrorBanner from './ErrorBanner.tsx'
import Spinner from './Spinner.tsx'
import { useToast } from './Toast.tsx'
import '../styles/escalation.css'

export interface DisputeDialogProps {
  /** The session (for its id). */
  session: Session
  /** The line being disputed. */
  step: Step
  /** Replace the session with the dispute response (it has a new offer). */
  onSession: (session: Session) => void
  /** Close the dialog (cancel, or after a successful dispute). */
  onClose: () => void
}

export default function DisputeDialog({ session, step, onSession, onClose }: DisputeDialogProps) {
  const [message, setMessage] = useState('')
  const action = useAsyncAction()
  const toast = useToast()
  const ref = useRef<HTMLDialogElement>(null)
  const textRef = useRef<HTMLTextAreaElement>(null)
  const titleId = useId()
  const descId = useId()
  const returnFocus = useRef<Element | null>(null)

  useEffect(() => {
    const d = ref.current
    returnFocus.current = document.activeElement
    if (d && !d.open) {
      if (typeof d.showModal === 'function') d.showModal()
      else d.setAttribute('open', '')
    }
    textRef.current?.focus()
    return () => {
      if (d?.open) d.close()
      const back = returnFocus.current
      if (back instanceof HTMLElement && back.isConnected) back.focus()
    }
  }, [])

  const close = () => {
    if (!action.busy) onClose()
  }

  const trimmed = message.trim()
  const send = () => {
    if (!trimmed) return
    void action.run(async () => {
      const s = await api.dispute(session.session_id, step.step, trimmed)
      // useSession.replace drops `notice`: show it here first.
      if (s.notice) toast.show(s.notice, { timeout: 12000 })
      onSession(s)
      onClose()
      const offer = pendingEscalationFor(s, step.step)
      if (offer) setTimeout(() => scrollToEscalation(offer.id), 150)
    })
  }

  return (
    <dialog
      ref={ref}
      className="dispute-dialog"
      aria-labelledby={titleId}
      aria-describedby={descId}
      onCancel={(e) => {
        // Esc: close through React state so the parent unmounts us.
        e.preventDefault()
        close()
      }}
      onClick={(e) => {
        // A click on the backdrop (the dialog element itself, outside the panel) closes it.
        if (e.target === e.currentTarget) close()
      }}
    >
      <form
        className="dispute-panel stack-tight"
        onSubmit={(e) => {
          e.preventDefault()
          send()
        }}
      >
        <h2 id={titleId} className="dispute-title">
          I think line {step.step} is right
        </h2>
        <blockquote className="dispute-line">
          <span className="dispute-line-num">{step.step}</span>
          <span className="line-text">{prettyMath(step.student_line)}</span>
        </blockquote>
        <p id={descId} className="small muted">
          margin can be wrong. Tell us why you think this line holds: this becomes a question for your TA. You will
          see the email draft and decide whether to send it from your own mail app. Nothing is sent from here.
        </p>
        <label className="field">
          Why do you think it's right?
          <textarea
            ref={textRef}
            className="input"
            rows={4}
            value={message}
            placeholder="e.g. k = 1 only happens when n = 2, and I checked that case separately."
            onChange={(e) => setMessage(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                e.preventDefault()
                send()
              }
            }}
          />
        </label>
        <ErrorBanner error={action.error} />
        <div className="row dispute-actions">
          <button type="submit" className="btn btn-primary" disabled={action.busy || !trimmed}>
            {action.busy ? <Spinner size="small" /> : null}
            Ask my TA about this line
          </button>
          <button type="button" className="btn btn-ghost" onClick={close} disabled={action.busy}>
            Cancel
          </button>
        </div>
      </form>
    </dialog>
  )
}
