// One escalated line in full (Lean detail allowed HERE ONLY) + the TA's decision: approve (optional note) or deny
// (a required reason and an optional hint).
import { useCallback, useEffect, useState } from 'react'
import { api } from '../api/client.ts'
import type { TaEscalationDetail, TaStepView } from '../api/types.ts'
import ErrorBanner from '../components/ErrorBanner.tsx'
import Spinner from '../components/Spinner.tsx'
import StatusBadge from '../components/StatusBadge.tsx'
import { useAsyncAction } from '../hooks/useAsyncAction.ts'
import { prettyMath, relativeTime } from '../lib/format.ts'
import { href, paths } from '../router.ts'
import { STALE_EXPLANATION, TRIGGER_LABEL } from './ta/labels.ts'
import TaLeanDetail from './ta/TaLeanDetail.tsx'
import TaDecisionForm, { type TaDecision } from './ta/TaDecisionForm.tsx'
import TaProofSteps from './ta/TaProofSteps.tsx'
import { TaRoleBar, TaStatusChip } from './ta/TaRoleBar.tsx'
import '../styles/ta.css'

export interface TaEscalationScreenProps {
  /** The escalation id from the route #/ta/:eid. */
  eid: string
}

function BackLink() {
  return (
    <a className="ta-back" href={href(paths.ta())}>
      ← Back to the inbox
    </a>
  )
}

/** The escalated line: what the student wrote, how margin read it, and margin's verdict. */
function LineEvidence({ view, label }: { view: TaStepView; label: string }) {
  return (
    <div className="card stack ta-line-card">
      <div className="row">
        <h2 className="ta-section-title">{label}</h2>
        <span className="spacer" />
        <StatusBadge status={view.status} dependsOn={view.depends_on} passesWith={view.passes_with} />
      </div>
      <dl className="ta-facts">
        <dt>The student wrote</dt>
        <dd className="line-text">{view.student_line}</dd>
        <dt>margin read it as</dt>
        <dd className="line-text ta-readback">{view.readback || <span className="muted">No readback.</span>}</dd>
        <dt>Why</dt>
        <dd>{view.reason}</dd>
        {view.counterexample && (
          <>
            <dt>Counterexample</dt>
            <dd className="counterexample">{view.counterexample}</dd>
          </>
        )}
        {view.passes_with && (
          <>
            <dt>Holds when</dt>
            <dd className="line-text">{prettyMath(view.passes_with)}</dd>
          </>
        )}
        {view.depends_on.length > 0 && (
          <>
            <dt>Rests on</dt>
            <dd>
              {view.depends_on.length === 1 ? 'line ' : 'lines '}
              {view.depends_on.join(', ')}, which {view.depends_on.length === 1 ? 'has' : 'have'} a problem
            </dd>
          </>
        )}
      </dl>
    </div>
  )
}

export default function TaEscalationScreen({ eid }: TaEscalationScreenProps) {
  const [detail, setDetail] = useState<TaEscalationDetail | null>(null)
  /** The detail as loaded before the TA approved it here: keeps the verdict and hints the student saw. */
  const [before, setBefore] = useState<TaEscalationDetail | null>(null)
  const [justDecided, setJustDecided] = useState(false)
  const load = useAsyncAction()
  const { run } = load

  const reload = useCallback(() => {
    void run(async () => {
      const d = await api.taEscalation(eid)
      setDetail(d)
      setBefore(null)
      setJustDecided(false)
    })
  }, [eid, run])

  useEffect(() => {
    reload()
  }, [reload])

  const onDecided = (d: TaEscalationDetail, decision: TaDecision) => {
    setBefore(decision === 'approve' ? detail : null)
    setDetail(d)
    setJustDecided(true)
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  if (!detail) {
    return (
      <section className="screen stack ta-screen">
        <TaRoleBar />
        <BackLink />
        {load.busy && <Spinner label="Loading the question…" />}
        {load.error && load.status === 409 && (
          <div className="card card-sunken stack-tight ta-stale-card">
            <p className="ta-empty-title">{STALE_EXPLANATION}</p>
            <p className="muted small">{load.error}</p>
            <p className="muted small">
              The line number may now mean a different line, so this question can no longer be answered here.
            </p>
          </div>
        )}
        {load.error && load.status === 404 && (
          <div className="card card-sunken stack-tight">
            <p className="ta-empty-title">We could not find that question</p>
            <p className="muted small">{load.error}</p>
          </div>
        )}
        {load.error && load.status !== 409 && load.status !== 404 && (
          <ErrorBanner error={load.error} onRetry={reload} />
        )}
      </section>
    )
  }

  const esc = detail.escalation
  const evidence = before?.view ?? detail.view
  const hintsSeen = before?.view.hints_revealed ?? detail.view.hints_revealed
  const resolved = esc.status === 'resolved'
  const denied = esc.status === 'denied'
  // A failed reload (e.g. 409: the student re-checked) means the loaded copy is out of date: no decision.
  const canDecide = esc.status === 'sent' && !load.error
  const reason = esc.student_message.trim()
  const when = relativeTime(esc.updated_at)

  return (
    <section className="screen stack ta-screen">
      <TaRoleBar />
      <BackLink />

      <header className="stack-tight">
        <div className="row">
          <h1 className="screen-title">Line {detail.view.step}</h1>
          <TaStatusChip status={esc.status} />
          <span className="spacer" />
          {when && <span className="faint small">updated {when}</span>}
        </div>
        <p className="ta-proof-title">{detail.title || 'Untitled proof'}</p>
      </header>

      {load.busy && <Spinner size="small" label="Reloading…" />}
      {load.error && (
        <ErrorBanner error={load.error} tone={load.status === 409 ? 'warning' : 'error'} onRetry={reload} />
      )}

      {resolved && (
        <div className="card ta-resolved stack-tight" role="status">
          <p className="ta-resolved-title">
            <span aria-hidden="true">✓</span> {justDecided ? 'You approved this line' : 'This line was approved'}
          </p>
          {esc.ta_note && <blockquote className="ta-note">{esc.ta_note}</blockquote>}
          <p className="muted small">The student will see this when they refresh.</p>
        </div>
      )}

      {denied && (
        <div className="card ta-denied stack-tight" role="status">
          <p className="ta-denied-title">
            <span aria-hidden="true">!</span>{' '}
            {justDecided ? 'You denied this: the verdict stands' : 'Denied: the verdict stands'}
          </p>
          {esc.ta_note && <blockquote className="ta-note ta-note-denied">{esc.ta_note}</blockquote>}
          {esc.ta_hint && (
            <>
              <p className="ta-label">Something to think about</p>
              <blockquote className="ta-note ta-note-hint">{esc.ta_hint}</blockquote>
            </>
          )}
          <p className="muted small">
            The line keeps margin's verdict and its hints. The student will see your note when they refresh.
          </p>
        </div>
      )}

      {esc.status === 'stale' && (
        <div className="card card-sunken ta-stale-card">
          <p className="ta-empty-title">{STALE_EXPLANATION}</p>
          <p className="muted small">This question can no longer be answered here.</p>
        </div>
      )}

      <div className="card card-sunken stack-tight">
        <h2 className="ta-section-title">The question</h2>
        <dl className="ta-facts">
          {detail.context && (
            <>
              <dt>Where</dt>
              <dd className="line-text">{detail.context}</dd>
            </>
          )}
          <dt>Claim</dt>
          <dd className="line-text">{detail.claim || <span className="muted">Not given.</span>}</dd>
        </dl>
      </div>

      <div className="card stack-tight">
        <div className="row">
          <h2 className="ta-section-title">Why the student asked</h2>
          <span className="spacer" />
          <span className="ta-trigger">{TRIGGER_LABEL[esc.trigger]}</span>
        </div>
        {reason ? (
          <>
            <p className="ta-frame">The student thinks this line is right because:</p>
            <blockquote className="ta-student-message">{reason}</blockquote>
          </>
        ) : esc.trigger === 'hints_exhausted' ? (
          <p className="ta-frame">The student was stuck after all 3 hints.</p>
        ) : (
          <p className="ta-frame">margin could not settle this line on its own.</p>
        )}
      </div>

      <LineEvidence view={evidence} label={before ? 'What margin said (before you approved it)' : 'What margin said'} />

      <div className="card stack-tight">
        <h2 className="ta-section-title">Hints the student saw</h2>
        {hintsSeen.length === 0 ? (
          <p className="muted small">{resolved ? 'None shown now: approving a line clears its hints.' : 'None.'}</p>
        ) : (
          <ol className="ta-hints">
            {hintsSeen.map((h, i) => (
              <li key={i}>{h}</li>
            ))}
          </ol>
        )}
      </div>

      <TaLeanDetail view={detail.view} />

      <div className="card stack-tight">
        <h2 className="ta-section-title">The whole proof</h2>
        <TaProofSteps steps={detail.steps} highlight={detail.view.step} />
      </div>

      {canDecide && <TaDecisionForm eid={eid} step={detail.view.step} onDecided={onDecided} onReload={reload} />}

      <BackLink />
    </section>
  )
}
