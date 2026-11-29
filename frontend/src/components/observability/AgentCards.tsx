// One card per agent that ran: its role and what it cost, from the log's `totals` (plus the supervisor's turns,
// counted from the entries, since the supervisor itself has no totals).
import type { AgentName, AgentTotals, LogEntry, RunLog } from '../../api/types.ts'
import { AGENT_NAMES } from '../../api/types.ts'
import { formatSeconds, plural } from '../../lib/format.ts'
import { AGENT_INFO } from './labels.ts'

interface Stat {
  label: string
  value: string
  zero: boolean
}

function statsFor(t: AgentTotals, golden: number): Stat[] {
  const n = (label: string, v: number): Stat => ({ label, value: String(v), zero: v === 0 })
  return [
    n('actions', t.actions),
    { label: 'time', value: formatSeconds(t.seconds), zero: t.seconds === 0 },
    n('model calls', t.model_calls),
    n('tokens', t.tokens),
    n('Lean runs', t.lean_runs),
    n('retries', t.retries),
    n('critic rejections', t.critic_rejections),
    n('cache hits', t.cache_hits),
    n('golden hits', golden),
    n('fallbacks', t.fallbacks),
  ]
}

function Header({ name }: { name: AgentName }) {
  const info = AGENT_INFO[name]
  return (
    <header className="obs-agent-head">
      <h4 className="obs-agent-name">
        {info.title}
        {info.deterministic && <span className="obs-tag obs-tag-code">not AI</span>}
      </h4>
      <p className="obs-agent-role">{info.role}</p>
    </header>
  )
}

function SupervisorCard({ entries }: { entries: LogEntry[] }) {
  const turns = entries.filter((e) => e.by === 'supervisor')
  const runs = new Set(turns.map((e) => e.run)).size
  return (
    <li className="obs-agent obs-agent-supervisor">
      <Header name="supervisor" />
      <p className="obs-agent-summary">
        {plural(turns.length, 'turn')} of its plan → act → observe loop across {plural(runs, 'run')}
      </p>
    </li>
  )
}

export default function AgentCards({ log }: { log: RunLog }) {
  const ran = AGENT_NAMES.filter((a) => a !== 'supervisor' && log.totals[a])
  const hasSupervisor = log.entries.some((e) => e.by === 'supervisor')
  if (!hasSupervisor && ran.length === 0) return null
  return (
    <section aria-labelledby="obs-agents-title" className="stack-tight">
      <h3 id="obs-agents-title" className="obs-section-title">
        The agents <span className="obs-section-sub">totals for this session</span>
      </h3>
      <ul className="obs-agents plain-list">
        {hasSupervisor && <SupervisorCard entries={log.entries} />}
        {ran.map((name) => {
          const t = log.totals[name] as AgentTotals
          const golden = log.entries.filter((e) => e.agent === name && e.source === 'golden').length
          return (
            <li key={name} className="obs-agent">
              <Header name={name} />
              <dl className="obs-stats">
                {statsFor(t, golden).map((s) => (
                  <div key={s.label} className={`obs-stat${s.zero ? ' obs-stat-zero' : ''}`}>
                    <dt>{s.label}</dt>
                    <dd>{s.value}</dd>
                  </div>
                ))}
              </dl>
            </li>
          )
        })}
      </ul>
    </section>
  )
}
