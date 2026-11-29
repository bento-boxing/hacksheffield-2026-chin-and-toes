// One line of the result: status badge, student line, readback, reason, counterexample, passes_with,
// "rests on line K" links, the line's TA question, and the actions (hints / stuck via HintLadder, dispute).
import { useState } from 'react'
import type { Escalation, Session, Step } from '../api/types.ts'
import { prettyMath } from '../lib/format.ts'
import {
  ESCALATION_LABEL,
  hasHints,
  isProblem,
  lineAnchor,
  restsOn,
  scrollToEscalation,
  scrollToLine,
  statusInfo,
} from '../lib/status.ts'
import { useResultsActions } from '../screens/results/ResultsContext.ts'
import DisputeDialog from './DisputeDialog.tsx'
import HintLadder from './HintLadder.tsx'
import StatusBadge from './StatusBadge.tsx'
import '../styles/results.css'

export interface StepRowProps {
  /** The line's result. */
  step: Step
  /** The whole session (for its id, the line's escalations, other lines). */
  session: Session
  /** Replace the session with an action's response (hint, stuck, dispute). */
  onSession: (session: Session) => void
  /** Merge an Escalation response into the session. */
  onEscalation: (escalation: Escalation) => void
}

/** Lines where "I think this line is right" makes sense: checked, and not already plainly accepted. */
function canDispute(step: Step): boolean {
  if (step.status === 'verified') return restsOn(step).length > 0
  return step.status !== 'note' && step.status !== 'unreadable' && step.status !== 'assumption'
}

const ACTIVE: Escalation['status'][] = ['offered', 'opened', 'sent']

export default function StepRow({ step, session, onSession, onEscalation }: StepRowProps) {
  void onEscalation // escalation cards live in the Results screen's escalations section
  const [disputing, setDisputing] = useState(false)
  const rests = restsOn(step)
  const [showRestingHints, setShowRestingHints] = useState(rests.length > 0 && step.hints.length > 0)
  const results = useResultsActions()
  const info = statusInfo(step)

  const escalations = session.escalations.filter((e) => e.step === step.step && e.status !== 'stale')
  const active = escalations.find((e) => ACTIVE.includes(e.status))
  const linked = active ?? escalations.find((e) => e.status === 'resolved')

  const kind = rests.length > 0 ? 'rests' : step.status
  const isNote = step.status === 'note'
  const showReadback =
    step.readback.trim() !== '' && step.status !== 'note' && step.status !== 'unreadable'
  const showEvidence = (step.status === 'false' || step.status === 'missing_condition') &&
    (step.counterexample || step.passes_with)

  return (
    <article
      id={lineAnchor(step.step)}
      className={`card step-row ${info.className} step-kind-${kind}`}
      aria-label={`Line ${step.step}: ${info.label}`}
    >
      <div className="step-head">
        <span className="step-number" aria-hidden="true">
          {step.step}
        </span>
        <p className="line-text step-line">{step.student_line || <span className="faint">(empty line)</span>}</p>
        <StatusBadge status={step.status} dependsOn={step.depends_on} passesWith={step.passes_with} compact={isNote} />
      </div>

      {!isNote && (
        <div className="step-body stack-tight">
          {showReadback && (
            <p className="readback step-readback">
              <span className="step-readback-label">Read as:</span> <span className="line-text">{step.readback}</span>
            </p>
          )}

          <p className="step-reason">{step.reason}</p>

          {showEvidence && (
            <dl className="step-evidence">
              {step.counterexample && (
                <div className="step-evidence-item step-evidence-fails">
                  <dt>
                    <span aria-hidden="true">✗ </span>Fails at
                  </dt>
                  <dd className="counterexample">{step.counterexample}</dd>
                </div>
              )}
              {step.passes_with && (
                <div className="step-evidence-item step-evidence-holds">
                  <dt>
                    <span aria-hidden="true">✓ </span>Holds when
                  </dt>
                  <dd className="line-text">{prettyMath(step.passes_with)}</dd>
                </div>
              )}
            </dl>
          )}

          {step.status === 'not_justified' && (
            <p className="step-tip">Add a step explaining why this follows from the lines above.</p>
          )}

          {rests.length > 0 && (
            <p className="step-rests">
              <span aria-hidden="true">↳ </span>
              Only as good as{' '}
              {rests.map((k, i) => (
                <span key={k}>
                  {i > 0 && (i === rests.length - 1 ? ' and ' : ', ')}
                  {/* A button, not <a href="#line-5">: the hash is the router's. */}
                  <button type="button" className="link-button" onClick={() => scrollToLine(k)}>
                    line {k}
                  </button>
                </span>
              ))}
              . Work on {rests.length === 1 ? 'that line' : 'those lines'} first.
            </p>
          )}

          {step.status === 'translation_failed' && (
            <p className="step-ours">
              <strong>Not your mistake.</strong> We couldn’t turn this line into something we can check. You can write
              it more plainly and check again, or ask your TA with “I think this line is right”.
            </p>
          )}

          {step.status === 'unreadable' && (
            <p className="step-ours">
              We couldn’t read this line, so it wasn’t checked.{' '}
              {results && (
                <button type="button" className="link-button" onClick={results.startEdit}>
                  Retype it and check again
                </button>
              )}
            </p>
          )}

          {linked && (
            <p className="step-escalation">
              <span aria-hidden="true">→ </span>
              <button type="button" className="link-button" onClick={() => scrollToEscalation(linked.id)}>
                {linked.status === 'offered' ? 'Ask your TA about this line' : ESCALATION_LABEL[linked.status]}
              </button>
            </p>
          )}

          {hasHints(step) &&
            (isProblem(step) || showRestingHints ? (
              <div className="step-hints">
                <HintLadder session={session} step={step} onSession={onSession} />
              </div>
            ) : (
              <div className="row">
                <button type="button" className="btn btn-small btn-ghost" onClick={() => setShowRestingHints(true)}>
                  Hints for this line
                </button>
              </div>
            ))}

          {canDispute(step) && !active && !disputing && (
            <div className="step-actions">
              <button type="button" className="btn btn-small btn-ghost" onClick={() => setDisputing(true)}>
                I think this line is right
              </button>
            </div>
          )}
          {disputing && (
            <DisputeDialog session={session} step={step} onSession={onSession} onClose={() => setDisputing(false)} />
          )}
        </div>
      )}
    </article>
  )
}
