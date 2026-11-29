// Results: summary banner + one StepRow per line + questions for the TA + pattern card.
// "Edit and re-check" swaps in the line editor; "Refresh" (and window focus) picks up a TA override.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { Escalation, EscalationStatus, Session } from '../api/types.ts'
import EscalationCard from '../components/EscalationCard.tsx'
import ErrorBanner from '../components/ErrorBanner.tsx'
import PatternCard from '../components/PatternCard.tsx'
import Spinner from '../components/Spinner.tsx'
import StepRow from '../components/StepRow.tsx'
import SummaryBanner from '../components/SummaryBanner.tsx'
import { useToast } from '../components/Toast.tsx'
import { reportSession } from '../lib/badges.ts'
import { scrollToEscalation } from '../lib/status.ts'
import { href, paths } from '../router.ts'
import ConfirmScreen from './ConfirmScreen.tsx'
import { ResultsContext, type ResultsActions } from './results/ResultsContext.ts'
import '../styles/results.css'

export interface ResultsScreenProps {
  /** The session in state done (`result` is set). */
  session: Session
  /** Replace the session with an action's response (hint, stuck, dispute, confirmLines for a re-check). */
  onSession: (session: Session) => void
  /** Merge an Escalation response (open / send) into the session. */
  onEscalation: (escalation: Escalation) => void
  /** GET the session again (e.g. a "Refresh" button to pick up the TA's override). */
  refresh: () => Promise<Session | null>
}

/** Refetch on window focus at most this often. */
const FOCUS_REFRESH_MS = 4000

const ESCALATION_ORDER: Record<EscalationStatus, number> = {
  offered: 0,
  opened: 1,
  sent: 2,
  resolved: 3,
  denied: 3,
  stale: 4,
}

export default function ResultsScreen({ session, onSession, onEscalation, refresh }: ResultsScreenProps) {
  const [editing, setEditing] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const toast = useToast()
  const lastRefresh = useRef(0)
  const result = session.result

  const startEdit = useCallback(() => {
    setEditing(true)
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }, [])
  const actions = useMemo<ResultsActions>(() => ({ startEdit, refresh: () => void refresh() }), [startEdit, refresh])

  // Refresh on window focus: the student comes back from another window (e.g. the TA view in the demo).
  useEffect(() => {
    const onFocus = () => {
      if (editing) return
      const now = Date.now()
      if (now - lastRefresh.current < FOCUS_REFRESH_MS) return
      lastRefresh.current = now
      void refresh()
    }
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [refresh, editing])

  // The header's "Your proof · N new": TA replies on screen here count as seen (the cards render unless editing).
  useEffect(() => {
    reportSession(session, !editing)
  }, [session, editing])

  // Announce new offers and TA answers (from stuck, dispute, or a refresh after the TA's override).
  const seen = useRef<Map<string, EscalationStatus> | null>(null)
  useEffect(() => {
    const before = seen.current
    seen.current = new Map(session.escalations.map((e) => [e.id, e.status]))
    if (!before) return // first render: nothing is new
    for (const e of session.escalations) {
      const was = before.get(e.id)
      if (was === e.status) continue
      if (!was && e.status === 'offered') {
        toast.show(`You can ask your TA about line ${e.step}.`, {
          action: { label: 'Show me', onClick: () => scrollToEscalation(e.id) },
        })
      } else if ((e.status === 'resolved' || e.status === 'denied') && was !== e.status) {
        toast.show(`Your TA answered your question about line ${e.step}.`, {
          kind: e.status === 'resolved' ? 'success' : undefined,
          action: { label: 'Read it', onClick: () => scrollToEscalation(e.id) },
        })
      }
    }
  }, [session.escalations, toast])

  const doRefresh = async () => {
    if (refreshing) return
    setRefreshing(true)
    lastRefresh.current = Date.now()
    const before = session.updated_at
    const s = await refresh()
    setRefreshing(false)
    if (!s) return // the route shows the error banner
    if (s.updated_at !== before) toast.show('Updated with the latest from margin.', { kind: 'success' })
    else if (s.escalations.some((e) => e.status === 'sent')) toast.show('No answer from your TA yet.')
    else toast.show('Already up to date.')
  }

  if (editing) {
    return (
      <div className="stack">
        <div className="results-edit-bar">
          <button type="button" className="btn btn-small btn-ghost" onClick={() => setEditing(false)}>
            ← Back to the results
          </button>
          <span className="muted small">Your current results stay until you check again.</span>
        </div>
        <ConfirmScreen session={session} onSession={onSession} />
      </div>
    )
  }

  const escalations = [...session.escalations].sort(
    (a, b) => ESCALATION_ORDER[a.status] - ESCALATION_ORDER[b.status] || a.step - b.step,
  )

  return (
    <ResultsContext.Provider value={actions}>
      <section className="screen stack results-screen" aria-labelledby="results-title">
        <header className="stack-tight">
          <p className="results-kicker">Your proof, checked line by line</p>
          <h1 id="results-title" className="screen-title line-text results-title">
            {session.title || session.claim || 'Your proof'}
          </h1>
          <dl className="results-question">
            {session.claim && session.claim !== session.title && (
              <div>
                <dt>Claim</dt>
                <dd className="line-text">{session.claim}</dd>
              </div>
            )}
            {session.context && (
              <div>
                <dt>Where</dt>
                <dd className="line-text">{session.context}</dd>
              </div>
            )}
            {result?.goal_readback && (
              <div>
                <dt>Goal read as</dt>
                <dd className="line-text">{result.goal_readback}</dd>
              </div>
            )}
          </dl>
        </header>

        <ErrorBanner error={session.message || null} tone="warning" />

        {result ? (
          <SummaryBanner result={result} />
        ) : (
          <ErrorBanner error="There is no result for this proof yet. Edit your lines and check again." tone="warning" />
        )}

        <div className="results-toolbar">
          <button type="button" className="btn btn-small" onClick={startEdit}>
            ✎ Edit and re-check
          </button>
          <button
            type="button"
            className="btn btn-small"
            onClick={() => void doRefresh()}
            disabled={refreshing}
            title="Pick up an answer from your TA"
          >
            ↻ Refresh
          </button>
          {refreshing && <Spinner size="small" />}
          <span className="spacer" />
          <a className="btn btn-small btn-ghost" href={href(paths.log(session.session_id))}>
            How margin checked this →
          </a>
        </div>

        {result && (
          <ol className="results-steps" aria-label="Your lines">
            {result.steps.map((step) => (
              <li key={step.step}>
                <StepRow step={step} session={session} onSession={onSession} onEscalation={onEscalation} />
              </li>
            ))}
          </ol>
        )}

        {escalations.length > 0 && (
          <section className="stack-tight results-escalations" aria-labelledby="results-escalations-title">
            <h2 id="results-escalations-title" className="results-section-title">
              Questions for your TA
            </h2>
            <p className="muted small">
              Nothing reaches your TA until you press Confirm send. Their answer appears here.
            </p>
            {escalations.map((e) => (
              <div key={e.id} className="results-escalation">
                <EscalationCard session={session} escalation={e} onEscalation={onEscalation} />
              </div>
            ))}
          </section>
        )}

        <PatternCard studentId={session.student_id} />
      </section>
    </ResultsContext.Provider>
  )
}
