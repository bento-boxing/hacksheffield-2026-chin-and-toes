// GET /sessions/{id}/log made readable: the step budget, one card per agent (role + cost), and the supervisor's
// plan → act → observe loop as a timeline, with student / TA actions marked as human-in-the-loop.
// Shows only what the API returns; the role descriptions are the only static text.
import { useCallback, useEffect, useState } from 'react'
import { api } from '../api/client.ts'
import type { AgentName, RunLog } from '../api/types.ts'
import { AGENT_NAMES } from '../api/types.ts'
import { useAsyncAction } from '../hooks/useAsyncAction.ts'
import AgentCards from './observability/AgentCards.tsx'
import BudgetBars from './observability/BudgetBars.tsx'
import Timeline from './observability/Timeline.tsx'
import { agentTitle, matchesFilter, type TimelineFilter } from './observability/labels.ts'
import ErrorBanner from './ErrorBanner.tsx'
import Spinner from './Spinner.tsx'
import '../styles/observability.css'

export interface ObservabilityPanelProps {
  /** The session whose run log to show. */
  sessionId: string
}

export default function ObservabilityPanel({ sessionId }: ObservabilityPanelProps) {
  const [log, setLog] = useState<RunLog | null>(null)
  const [filter, setFilter] = useState<TimelineFilter>('all')
  const action = useAsyncAction()
  const { run } = action

  const load = useCallback(() => {
    void run(async () => setLog(await api.getLog(sessionId)))
  }, [sessionId, run])

  // App keys the route by session id, so a new id is a fresh panel: no state to reset here.
  useEffect(() => {
    load()
  }, [load])

  const header = (
    <div className="obs-header row">
      <div className="stack-tight">
        <h1 className="obs-title">How margin checked this</h1>
        <p className="muted">
          A supervisor runs a plan → act → observe loop under a step budget, calling one agent per turn. Every
          turn and every student or TA action is logged here.
        </p>
      </div>
      <span className="spacer" />
      <button type="button" className="btn btn-small" onClick={load} disabled={action.busy}>
        {action.busy && log ? <Spinner size="small" /> : <span aria-hidden="true">↻</span>} Refresh
      </button>
    </div>
  )

  if (!log) {
    return (
      <div className="obs card stack">
        {header}
        {action.error ? (
          <ErrorBanner error={action.error} onRetry={load} />
        ) : (
          <Spinner label="Loading the run log…" />
        )}
      </div>
    )
  }

  const agentsInLog = AGENT_NAMES.filter((a) => log.entries.some((e) => e.agent === a))
  const hasHuman = log.entries.some((e) => e.by !== 'supervisor')
  const chips: { key: TimelineFilter; label: string }[] = [
    { key: 'all', label: `All (${log.entries.length})` },
    ...(hasHuman
      ? [{ key: 'human' as const, label: `Student & TA (${log.entries.filter((e) => e.by !== 'supervisor').length})` }]
      : []),
    ...agentsInLog.map((a: AgentName) => ({
      key: a,
      label: `${agentTitle(a)} (${log.entries.filter((e) => e.agent === a).length})`,
    })),
  ]
  const shown = log.entries.filter((e) => matchesFilter(e, filter))

  return (
    <div className="obs card stack">
      {header}
      {action.error && <ErrorBanner error={action.error} onDismiss={action.clearError} />}
      <BudgetBars budget={log.budget} />
      <AgentCards log={log} />

      <section className="stack-tight" aria-labelledby="obs-timeline-title">
        <h3 id="obs-timeline-title" className="obs-section-title">
          Timeline <span className="obs-section-sub">observed → decision → agent → outcome</span>
        </h3>
        {log.entries.length === 0 ? (
          <p className="muted">Nothing has run for this session yet.</p>
        ) : (
          <>
            <div className="obs-chips row" role="group" aria-label="Filter the timeline">
              {chips.map((c) => (
                <button
                  key={c.key}
                  type="button"
                  className={`obs-chip${filter === c.key ? ' obs-chip-active' : ''}`}
                  aria-pressed={filter === c.key}
                  onClick={() => setFilter(c.key)}
                >
                  {c.label}
                </button>
              ))}
            </div>
            <Timeline entries={shown} />
          </>
        )}
      </section>
    </div>
  )
}
