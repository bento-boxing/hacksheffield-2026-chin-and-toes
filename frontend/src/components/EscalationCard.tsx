// One question for the TA about one line, all inside margin (no email). offered → the card shows what will go to
// the TA (the line, margin's verdict in words, the student's reason) and "Confirm send" → open + send in sequence
// (the backend needs open before send; nothing reaches the TA before the student presses it) → sent.
// An `opened` escalation (left by an older session) only needs send. Offline, Confirm send saves the question on
// this laptop instead ("Waiting to send", with "Don't send"); it goes out when the connection is back
// (lib/connectivity.ts). resolved shows the TA's note (approved), unless
// it is the default note sent for an approval without one; denied shows the TA's reason with the verdict standing
// (the line keeps its status and hints) and, if given, the TA's hint styled like a hint rung; stale is greyed out.
import { useEffect, useState } from 'react'
import { DEFAULT_APPROVE_NOTE } from '../api/client.ts'
import type { Escalation, EscalationStatus, Session } from '../api/types.ts'
import { useAsyncAction } from '../hooks/useAsyncAction.ts'
import { useConnectivity } from '../hooks/useConnectivity.ts'
import { confirmSend as sendOrQueue, onQueueEvent, removeFromQueue } from '../lib/connectivity.ts'
import { useResultsActions } from '../screens/results/ResultsContext.ts'
import { prettyMath, relativeTime } from '../lib/format.ts'
import { ESCALATION_LABEL, escalationAnchor, scrollToLine, statusInfo } from '../lib/status.ts'
import { TRIGGER_TEXT } from './escalation/anchor.ts'
import ErrorBanner from './ErrorBanner.tsx'
import Spinner from './Spinner.tsx'
import '../styles/hints.css'
import '../styles/escalation.css'

export interface EscalationCardProps {
  /** The session (for its id and the line the escalation is about). */
  session: Session
  /** The escalation to show. */
  escalation: Escalation
  /** Merge the Escalation returned by open / send into the session. */
  onEscalation: (escalation: Escalation) => void
}

const STATUS_ICON: Record<EscalationStatus, string> = {
  offered: '?',
  opened: '?',
  sent: '→',
  resolved: '✓',
  denied: '!',
  stale: '⊘',
}

type Pip = 'ask' | 'sent' | 'answered'
const PIPS: Pip[] = ['ask', 'sent', 'answered']
const PIP_WORD: Record<Pip, string> = { ask: 'Ask', sent: 'Sent', answered: 'Answered' }
const PIP_OF: Record<EscalationStatus, Pip> = {
  offered: 'ask',
  opened: 'ask',
  sent: 'sent',
  resolved: 'answered',
  denied: 'answered',
  stale: 'sent',
}

export default function EscalationCard({ session, escalation, onEscalation }: EscalationCardProps) {
  const results = useResultsActions()
  // A 409 means the escalation moved on (e.g. the proof is being re-checked): pick up the session as it is now.
  const sendAction = useAsyncAction({ onConflict: () => results?.refresh() })
  const [justSent, setJustSent] = useState(false)
  const connectivity = useConnectivity()
  const e = escalation
  const id = session.session_id
  const step = session.result?.steps.find((s) => s.step === e.step)
  const lineText = step?.student_line ?? session.lines.find((l) => l.n === e.step)?.text ?? ''
  const stale = e.status === 'stale'
  const unsent = e.status === 'offered' || e.status === 'opened'
  const queued = unsent && connectivity.queue.some((q) => q.eid === e.id)

  // A queued question went out (or could no longer be sent) after the connection came back.
  const eid = e.id
  const refreshResults = results?.refresh
  useEffect(
    () =>
      onQueueEvent((ev) => {
        if (ev.item.eid !== eid) return
        if (ev.type === 'sent') {
          onEscalation(ev.escalation)
          setJustSent(true)
        } else refreshResults?.()
      }),
    [eid, onEscalation, refreshResults],
  )

  // Confirm send: open (if still offered) then send; offline, it waits in the queue. Only this press sends anything.
  const confirmSend = () =>
    void sendAction.run(async () => {
      const r = await sendOrQueue(id, e, { onOpened: onEscalation })
      if (r.queued) return
      onEscalation(r.escalation)
      setJustSent(true)
    })

  const heading = queued
    ? `Line ${e.step}: waiting to send`
    : unsent
      ? `Ask your TA about line ${e.step}`
      : `Line ${e.step}: ${ESCALATION_LABEL[e.status]}`
  const verdict = step ? statusInfo(step).label : null
  // An approval without a note arrives with the default note (or none, once the note is optional): no quote then.
  const approveNote = e.ta_note && e.ta_note.trim() !== DEFAULT_APPROVE_NOTE ? e.ta_note : null

  return (
    <article
      id={escalationAnchor(e.id)}
      className={`card escalation-card escalation-${e.status}${queued ? ' escalation-queued' : ''}`}
      aria-label={`Question to your TA about line ${e.step}`}
    >
      <header className="escalation-head">
        <span className="escalation-icon" aria-hidden="true">
          {queued ? '…' : STATUS_ICON[e.status]}
        </span>
        <div className="escalation-head-text">
          <h3 className="escalation-title">{heading}</h3>
          <p className="small muted">
            {TRIGGER_TEXT[e.trigger]} · {relativeTime(e.updated_at)}
          </p>
        </div>
        {!stale && (
          <ol className="escalation-progress" aria-label="Progress">
            {PIPS.map((p) => {
              const here = PIPS.indexOf(PIP_OF[e.status])
              const i = PIPS.indexOf(p)
              const state = i < here ? 'done' : i === here ? 'current' : 'todo'
              return (
                <li key={p} className={`escalation-pip escalation-pip-${state}`} aria-current={state === 'current' ? 'step' : undefined}>
                  {PIP_WORD[p]}
                </li>
              )
            })}
          </ol>
        )}
      </header>

      {unsent && <p className="escalation-preview-label">What your TA will see</p>}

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

      {unsent && step && (
        <dl className="escalation-facts">
          <dt>margin's verdict</dt>
          <dd>
            <strong>{verdict}</strong>. {step.reason}
          </dd>
        </dl>
      )}

      {e.student_message ? (
        <div className="escalation-message">
          <span className="escalation-message-label">Why you think it's right</span>
          <p>{e.student_message}</p>
        </div>
      ) : (
        unsent &&
        e.trigger === 'hints_exhausted' && (
          <p className="small muted">Your TA also sees that you were still stuck after all three hints.</p>
        )
      )}

      {queued && (
        <div className="escalation-waiting" role="status">
          <p>
            <strong>Waiting to send.</strong>{' '}
            {connectivity.online
              ? 'Back online: sending it to your TA now…'
              : "You're offline. This question is saved on this laptop and will be sent to your TA when you're back online."}
          </p>
          {!connectivity.online && (
            <button type="button" className="btn btn-small" onClick={() => removeFromQueue(e.id)}>
              Don't send
            </button>
          )}
        </div>
      )}

      {unsent && !queued && (
        <div className="stack-tight">
          <ErrorBanner error={sendAction.error} onRetry={sendAction.status === 409 ? undefined : confirmSend} />
          <div className="escalation-confirm">
            <button type="button" className="btn btn-primary" disabled={sendAction.busy} onClick={confirmSend}>
              {sendAction.busy && <Spinner size="small" />}
              Confirm send
            </button>
            <span className="small muted">
              {connectivity.online
                ? "Sends this line and your reason to your TA's inbox in margin."
                : "You're offline: it will wait on this laptop and go to your TA when you're back online."}
            </span>
          </div>
        </div>
      )}

      {e.status === 'sent' && (
        <div className="stack-tight">
          <p className="escalation-sent-note" role={justSent ? 'status' : undefined}>
            Sent to your TA. You'll see their answer here.
          </p>
          <p className="small muted">Press Refresh to check for an answer.</p>
        </div>
      )}

      {e.status === 'resolved' && (
        <div className="escalation-resolved">
          <p>
            <strong>Your TA accepted this line</strong>
            {approveNote ? ': ' : '.'}
            {approveNote && <q className="escalation-ta-note">{approveNote}</q>}
          </p>
        </div>
      )}

      {e.status === 'denied' && (
        <div className="escalation-denied">
          <p>
            <strong>Your TA looked at this line and thinks the verdict is right</strong>
            {e.ta_note ? ': ' : '.'}
            {e.ta_note && <q className="escalation-ta-note">{e.ta_note}</q>}
          </p>
          {e.ta_hint && (
            <div className="hint-rung escalation-ta-hint">
              <span className="hint-rung-num" aria-hidden="true">
                ?
              </span>
              <div className="hint-rung-body">
                <span className="hint-rung-label">Something to think about</span>
                <p className="hint-rung-text">{e.ta_hint}</p>
              </div>
            </div>
          )}
          <p className="small muted">The line and its hints are still there for you to work on.</p>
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
