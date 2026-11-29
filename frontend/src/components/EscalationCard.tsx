// One question for the TA about one line: offered → Open (writes the draft) → draft editor (to, subject, body;
// saved on blur) → Send (mailto + .eml, sent from the student's own mail app) → sent; resolved shows the TA's note;
// stale ("You changed this proof after asking") is greyed out.
import { useState } from 'react'
import { api } from '../api/client.ts'
import type { Escalation, EscalationStatus, Session } from '../api/types.ts'
import { useAsyncAction } from '../hooks/useAsyncAction.ts'
import { useResultsActions } from '../screens/results/ResultsContext.ts'
import { saveEml } from '../lib/download.ts'
import { prettyMath, relativeTime } from '../lib/format.ts'
import { ESCALATION_LABEL, escalationAnchor, scrollToLine } from '../lib/status.ts'
import DraftEditor from './escalation/DraftEditor.tsx'
import { TRIGGER_TEXT } from './escalation/anchor.ts'
import ErrorBanner from './ErrorBanner.tsx'
import Spinner from './Spinner.tsx'
import '../styles/escalation.css'

export interface EscalationCardProps {
  /** The session (for its id and the line the escalation is about). */
  session: Session
  /** The escalation to show. */
  escalation: Escalation
  /** Merge the Escalation returned by open / update / send into the session. */
  onEscalation: (escalation: Escalation) => void
}

const STATUS_ICON: Record<EscalationStatus, string> = {
  offered: '?',
  opened: '✎',
  sent: '✉',
  resolved: '✓',
  stale: '⊘',
}

const STEPS: EscalationStatus[] = ['offered', 'opened', 'sent', 'resolved']
const STEP_WORD: Record<string, string> = { offered: 'Ask', opened: 'Review', sent: 'Sent', resolved: 'Answered' }

export default function EscalationCard({ session, escalation, onEscalation }: EscalationCardProps) {
  const results = useResultsActions()
  // A 409 means the escalation moved on (e.g. the proof is being re-checked): pick up the session as it is now.
  const openAction = useAsyncAction({ onConflict: () => results?.refresh() })
  const [justSent, setJustSent] = useState(false)
  const e = escalation
  const id = session.session_id
  const step = session.result?.steps.find((s) => s.step === e.step)
  const lineText = step?.student_line ?? session.lines.find((l) => l.n === e.step)?.text ?? ''
  const stale = e.status === 'stale'

  const open = () => void openAction.run(async () => onEscalation(await api.openEscalation(id, e.id)))

  const heading = e.status === 'offered' ? `Ask your TA about line ${e.step}?` : `Line ${e.step}: ${ESCALATION_LABEL[e.status]}`

  return (
    <article
      id={escalationAnchor(e.id)}
      className={`card escalation-card escalation-${e.status}`}
      aria-label={`Question to your TA about line ${e.step}`}
    >
      <header className="escalation-head">
        <span className="escalation-icon" aria-hidden="true">
          {STATUS_ICON[e.status]}
        </span>
        <div className="escalation-head-text">
          <h3 className="escalation-title">{heading}</h3>
          <p className="small muted">
            {TRIGGER_TEXT[e.trigger]} · {relativeTime(e.updated_at)}
          </p>
        </div>
        {!stale && (
          <ol className="escalation-progress" aria-label="Progress">
            {STEPS.map((s) => {
              const here = STEPS.indexOf(e.status)
              const i = STEPS.indexOf(s)
              const state = i < here ? 'done' : i === here ? 'current' : 'todo'
              return (
                <li key={s} className={`escalation-pip escalation-pip-${state}`} aria-current={state === 'current' ? 'step' : undefined}>
                  {STEP_WORD[s]}
                </li>
              )
            })}
          </ol>
        )}
      </header>

      {lineText && (
        <button
          type="button"
          className="escalation-line"
          onClick={() => scrollToLine(e.step)}
          title={`Go to line ${e.step}`}
        >
          <span className="escalation-line-num">{e.step}</span>
          <span className="line-text">{prettyMath(lineText)}</span>
        </button>
      )}

      {e.student_message && (
        <div className="escalation-message">
          <span className="escalation-message-label">Why you think it's right</span>
          <p>{e.student_message}</p>
        </div>
      )}

      {e.status === 'offered' && (
        <div className="stack-tight">
          <p>
            margin will write an email to your TA with this line, what margin said about it
            {e.trigger === 'hints_exhausted' ? ' and the hints you saw' : ''}. You read and edit it first, and you send
            it yourself, from your own mail app.
          </p>
          <ErrorBanner error={openAction.error} onRetry={open} />
          <div className="row">
            <button type="button" className="btn btn-primary" disabled={openAction.busy} onClick={open}>
              {openAction.busy && <Spinner size="small" />}
              Open the draft
            </button>
            {openAction.busy && <span className="small muted">Writing the draft…</span>}
          </div>
        </div>
      )}

      {e.status === 'opened' && (
        <DraftEditor
          key={e.id}
          sessionId={id}
          escalation={e}
          onEscalation={onEscalation}
          onSent={() => setJustSent(true)}
        />
      )}

      {e.status === 'sent' && (
        <div className="stack-tight">
          <p className="escalation-sent-note">
            {justSent
              ? 'Your mail app should have opened with the email ready. Check it, then press send there.'
              : 'Handed to your mail app. Your TA can now look at this line.'}{' '}
            If your mail app didn't open, download the email and open it instead.
          </p>
          {e.to && <p className="small muted">To: {e.to}</p>}
          <div className="row">
            {e.mailto && (
              <a className="btn" href={e.mailto}>
                Open in my mail app again
              </a>
            )}
            {e.eml && (
              <button type="button" className="btn btn-ghost" onClick={() => saveEml(e.eml!)}>
                Download as .eml
              </button>
            )}
          </div>
          <p className="small muted">When your TA answers here, press Refresh to see it.</p>
        </div>
      )}

      {e.status === 'resolved' && (
        <div className="escalation-resolved">
          <p>
            <strong>Your TA accepted this line</strong>
            {e.ta_note ? ': ' : '.'}
            {e.ta_note && <q className="escalation-ta-note">{e.ta_note}</q>}
          </p>
        </div>
      )}

      {stale && (
        <p className="escalation-stale-note">
          You changed this proof after asking, so line {e.step} may now be a different line. Your TA can no longer
          act on this question. If you still need help, ask again from the line.
        </p>
      )}
    </article>
  )
}
