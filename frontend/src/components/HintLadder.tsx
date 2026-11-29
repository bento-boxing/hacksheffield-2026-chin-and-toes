// Revealed hints for one line, as a ladder (gentle → specific), one at a time. Three at most: the 4th request is
// never sent. After three, "I'm still stuck" → POST .../stuck, which may create an offer to ask the TA, or answer
// with a `notice` (a verified line resting on another) that we show here and as a toast before replacing the session.
// A new offer is announced by ResultsScreen (one toast for stuck and dispute alike), not here.
import { useState } from 'react'
import { api } from '../api/client.ts'
import type { Session, Step } from '../api/types.ts'
import { useAsyncAction } from '../hooks/useAsyncAction.ts'
import { MAX_HINTS, hintsLeft, restsOn, scrollToEscalation, scrollToLine } from '../lib/status.ts'
import { liveEscalationFor, pendingEscalationFor } from './escalation/anchor.ts'
import Spinner from './Spinner.tsx'
import { useToast } from './Toast.tsx'
import '../styles/hints.css'

export interface HintLadderProps {
  /** The session (for its id). */
  session: Session
  /** The line; only rendered for lines where hasHints(step). */
  step: Step
  /** Replace the session with the hint / stuck response. Show `notice` from the response yourself first. */
  onSession: (session: Session) => void
}

const RUNG_LABEL = ['A nudge', 'A pointer', 'The evidence']

/** The line a notice points at: the line this one rests on, else the last "line K" in the text. */
function noticeTarget(step: Step, notice: string): number | null {
  const rests = restsOn(step)
  if (rests.length > 0) return rests[0]
  const all = [...notice.matchAll(/line (\d+)/gi)].map((m) => Number(m[1])).filter((k) => k !== step.step)
  return all.length > 0 ? all[0] : null
}

export default function HintLadder({ session, step, onSession }: HintLadderProps) {
  const action = useAsyncAction({ toastErrors: true })
  const toast = useToast()
  const [notice, setNotice] = useState<{ text: string; line: number | null } | null>(null)
  const [pendingKind, setPendingKind] = useState<'hint' | 'stuck' | null>(null)

  const shown = step.hints.length
  const left = hintsLeft(step)
  const done = session.state === 'done'
  const pending = pendingEscalationFor(session, step.step)
  const live = liveEscalationFor(session, step.step)

  const hint = () => {
    if (hintsLeft(step) <= 0) return // never send a 4th request
    setPendingKind('hint')
    void action
      .run(async () => onSession(await api.hint(session.session_id, step.step)))
      .finally(() => setPendingKind(null))
  }

  const stuck = () => {
    setPendingKind('stuck')
    void action
      .run(async () => {
        const s = await api.stuck(session.session_id, step.step)
        // useSession.replace drops `notice`: read it here first.
        if (s.notice) {
          const line = noticeTarget(step, s.notice)
          setNotice({ text: s.notice, line })
          toast.show(s.notice, {
            timeout: 12000,
            action: line !== null ? { label: `Go to line ${line}`, onClick: () => scrollToLine(line) } : undefined,
          })
        }
        onSession(s)
      })
      .finally(() => setPendingKind(null))
  }

  const firstHintLoading = pendingKind === 'hint' && shown === 0

  return (
    <section className="hint-ladder" aria-label={`Hints for line ${step.step}`}>
      <div className="hint-ladder-head">
        <h4 className="hint-ladder-title">Hints</h4>
        <span className="hint-ladder-count small muted">
          {shown} of {MAX_HINTS} shown
        </span>
      </div>
      {shown === 0 && !firstHintLoading && (
        <p className="hint-ladder-intro small muted">
          Hints help you think: each one points a little closer, but none of them gives you the corrected line.
        </p>
      )}

      {shown > 0 && (
        <ol className="hint-rungs">
          {step.hints.map((h, i) => (
            <li key={i} className={`hint-rung hint-rung-${i + 1}`}>
              <span className="hint-rung-num" aria-hidden="true">
                {i + 1}
              </span>
              <div className="hint-rung-body">
                <span className="hint-rung-label">{RUNG_LABEL[i] ?? `Hint ${i + 1}`}</span>
                <p className="hint-rung-text">{h}</p>
              </div>
            </li>
          ))}
          {Array.from({ length: left }, (_, i) => (
            <li key={`locked-${i}`} className="hint-rung hint-rung-locked" aria-hidden="true">
              <span className="hint-rung-num">{shown + i + 1}</span>
              <div className="hint-rung-body">
                <span className="hint-rung-label">{RUNG_LABEL[shown + i]}</span>
              </div>
            </li>
          ))}
        </ol>
      )}

      <div aria-live="polite">
        {firstHintLoading && (
          <div className="hint-loading">
            <Spinner label="Writing hints for this line…" />
            <p className="small muted">This can take a minute or two. You can keep reading the other lines.</p>
          </div>
        )}
        {notice && (
          <div className="hint-notice" role="note">
            <span className="hint-notice-icon" aria-hidden="true">
              ↳
            </span>
            <div>
              <p>{notice.text}</p>
              {notice.line !== null && (
                <button type="button" className="link-button" onClick={() => scrollToLine(notice.line!)}>
                  Go to line {notice.line}
                </button>
              )}
            </div>
          </div>
        )}
      </div>

      <div className="row hint-actions">
        {left > 0 && (
          <button
            type="button"
            className={`btn btn-small ${shown === 0 ? 'btn-primary' : ''}`}
            disabled={action.busy || !done}
            onClick={hint}
          >
            {shown === 0 ? 'Give me a hint' : `Another hint (${left} left)`}
          </button>
        )}
        {left === 0 && !pending && !notice && (!live || live.status === 'resolved') && (
          <button type="button" className="btn btn-small" disabled={action.busy || !done} onClick={stuck}>
            I'm still stuck
          </button>
        )}
        {pending && (
          <button type="button" className="btn btn-small btn-primary" onClick={() => scrollToEscalation(pending.id)}>
            Ask your TA about this line
          </button>
        )}
        {!pending && live && (live.status === 'sent' || live.status === 'denied') && (
          <button type="button" className="link-button small" onClick={() => scrollToEscalation(live.id)}>
            {live.status === 'denied' ? 'Read your TA’s answer' : 'You asked your TA about this line'}
          </button>
        )}
        {action.busy && !firstHintLoading && <Spinner size="small" />}
      </div>
    </section>
  )
}
