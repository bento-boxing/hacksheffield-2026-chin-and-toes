// The run log as a timeline, grouped by run: each supervisor turn reads observed → decision (why) →
// agent.action → outcome; student and TA actions are marked as human-in-the-loop.
import type { LogEntry } from '../../api/types.ts'
import { formatSeconds, plural } from '../../lib/format.ts'
import { BY_LABEL, OUTCOME_LOOK, SOURCE_LABEL } from './labels.ts'

function clock(iso: string): string {
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return ''
  return new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

function Costs({ e }: { e: LogEntry }) {
  const parts: string[] = []
  if (e.model_calls) parts.push(plural(e.model_calls, 'model call'))
  if (e.tokens) parts.push(`${e.tokens} tokens`)
  if (e.lean_runs) parts.push(plural(e.lean_runs, 'Lean run'))
  if (e.retries) parts.push(plural(e.retries, 'retry', 'retries'))
  if (e.critic_rejections) parts.push(plural(e.critic_rejections, 'critic rejection'))
  if (e.cache_hits) parts.push(plural(e.cache_hits, 'cache hit'))
  if (parts.length === 0) return null
  return <span className="obs-costs">{parts.join(' · ')}</span>
}

function Entry({ e }: { e: LogEntry }) {
  const human = e.by !== 'supervisor'
  const outcome = OUTCOME_LOOK[e.outcome] ?? { icon: '?', label: e.outcome }
  return (
    <li className={`obs-entry ${human ? 'obs-entry-human' : 'obs-entry-turn'}`}>
      <div className="obs-entry-marker" aria-hidden="true">
        {human ? (e.by === 'ta' ? 'TA' : 'S') : e.turn}
      </div>
      <div className="obs-entry-body">
        <div className="obs-entry-top">
          {human ? (
            <span className="obs-tag obs-tag-human">
              {BY_LABEL[e.by] ?? e.by} · human in the loop
            </span>
          ) : (
            <span className="obs-turn-label">Supervisor turn {e.turn}</span>
          )}
          <span className="spacer" />
          <span className="obs-time faint small">{clock(e.at)}</span>
        </div>

        {e.observed && (
          <p className="obs-observed">
            <span className="obs-key">{human ? 'Request' : 'Observed'}</span> {e.observed}
          </p>
        )}
        <p className="obs-decision">
          <span className="obs-key">Decision</span> <strong className="obs-decision-name">{e.decision}</strong>
          {e.why && <span className="obs-why"> because {e.why}</span>}
        </p>
        <p className="obs-action">
          <span className="obs-key">Ran</span>{' '}
          {e.agent ? (
            <code className="obs-call">
              {e.agent}
              {e.action ? `.${e.action}` : ''}
            </code>
          ) : (
            <span className="faint">no agent needed</span>
          )}
        </p>

        <div className="obs-result row">
          <span className={`obs-outcome obs-outcome-${e.outcome}`}>
            <span aria-hidden="true">{outcome.icon}</span> {outcome.label}
          </span>
          {e.source && (
            <span className={`obs-tag obs-source obs-source-${e.source}`}>
              from {SOURCE_LABEL[e.source] ?? e.source}
            </span>
          )}
          <span className="obs-seconds">{formatSeconds(e.seconds)}</span>
          <Costs e={e} />
        </div>
        {e.message && <p className="obs-message">{e.message}</p>}
      </div>
    </li>
  )
}

export default function Timeline({ entries }: { entries: LogEntry[] }) {
  const runs = new Map<number, LogEntry[]>()
  for (const e of [...entries].sort((a, b) => a.seq - b.seq)) {
    const list = runs.get(e.run) ?? []
    list.push(e)
    runs.set(e.run, list)
  }
  if (runs.size === 0) return <p className="muted">Nothing in the log matches this filter.</p>
  return (
    <div className="stack">
      {[...runs.entries()]
        .sort(([a], [b]) => a - b)
        .map(([run, list]) => {
          const turns = list.filter((e) => e.by === 'supervisor').length
          const humans = list.length - turns
          return (
            <section key={run} className="obs-run" aria-label={`Run ${run}`}>
              <h4 className="obs-run-title">
                Run {run}
                <span className="obs-section-sub">
                  {plural(turns, 'supervisor turn')}
                  {humans > 0 && `, ${plural(humans, 'human action')}`}
                </span>
              </h4>
              <ol className="obs-entries plain-list">
                {list.map((e) => (
                  <Entry key={e.seq} e={e} />
                ))}
              </ol>
            </section>
          )
        })}
    </div>
  )
}
