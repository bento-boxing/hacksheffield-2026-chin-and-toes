// Shown while state is reading / formalising / checking. SessionRoute subscribes and switches screens;
// this only renders the session and the events of the current run.
import { useEffect, useRef, useState } from 'react'
import type { AgentName, ProgressEvent, Session, SessionState } from '../api/types.ts'
import { clockSeconds, reanchorClock, startClock } from '../lib/budget.ts'
import { formatSeconds } from '../lib/format.ts'
import '../styles/progress.css'

export interface ProgressScreenProps {
  /** The session (state reading | formalising | checking); `progress` and `budget` are live. */
  session: Session
  /** Events of the current run seen so far, oldest first (from useSession). */
  events: ProgressEvent[]
}

// ---------------------------------------------------------------- live clock

/** Re-renders every second; `start` is when this component mounted. */
function useClock(): { start: number; now: number } {
  const [start] = useState(() => Date.now())
  const [now, setNow] = useState(start)
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [])
  return { start, now }
}

/** `base` seconds plus the time since this element mounted. Key it by the event it counts from. */
function LiveSeconds({ base }: { base: number }) {
  const { start, now } = useClock()
  return <>{formatSeconds(Math.floor(base + (now - start) / 1000))}</>
}

// ---------------------------------------------------------------- labels

const AGENT_LABEL: Record<AgentName, string> = {
  supervisor: 'Supervisor',
  vision: 'Handwriting reader',
  lean: 'Lean translator',
  checker: 'Lean checker',
  tutor: 'Tutor',
  escalation: 'TA helper',
  memory: 'Pattern memory',
}

const AGENT_ICON: Record<AgentName, string> = {
  supervisor: '◆',
  vision: '◉',
  lean: '⇄',
  checker: '✓',
  tutor: '?',
  escalation: '✉',
  memory: '≡',
}

const TITLE: Partial<Record<SessionState, string>> = {
  reading: 'Reading your handwriting',
  formalising: 'Turning your lines into Lean',
  checking: 'Checking every line',
}

const EXPECT: Partial<Record<SessionState, string>> = {
  reading: 'About 45 s a page.',
  formalising: 'This can take a few minutes for a proof we haven’t seen before.',
  checking: 'This usually takes about 20 s.',
}

// ---------------------------------------------------------------- stages

interface Stage {
  key: string
  label: string
}

function stagesFor(source: Session['source']): Stage[] {
  return [
    { key: 'input', label: source === 'photo' ? 'Reading' : 'Typed' },
    { key: 'confirm', label: 'Confirm' },
    { key: 'formalising', label: 'Turning into Lean' },
    { key: 'checking', label: 'Checking' },
    { key: 'done', label: 'Done' },
  ]
}

function stageIndex(state: SessionState): number {
  switch (state) {
    case 'reading':
      return 0
    case 'awaiting_confirmation':
      return 1
    case 'formalising':
      return 2
    case 'checking':
      return 3
    default:
      return 4
  }
}

function Stepper({ session }: { session: Session }) {
  const stages = stagesFor(session.source)
  const current = stageIndex(session.state)
  return (
    <ol className="stepper" aria-label="Stages">
      {stages.map((s, i) => {
        const where = i < current ? 'done' : i === current ? 'current' : 'todo'
        return (
          <li key={s.key} className={`stepper-item stepper-${where}`} aria-current={where === 'current' ? 'step' : undefined}>
            <span className="stepper-dot" aria-hidden="true">
              {where === 'done' ? '✓' : i + 1}
            </span>
            <span className="stepper-label">{s.label}</span>
            <span className="visually-hidden">
              {where === 'done' ? ' (done)' : where === 'current' ? ' (now)' : ''}
            </span>
          </li>
        )
      })}
    </ol>
  )
}

// ---------------------------------------------------------------- timeline

interface Item {
  key: number // seq of the event that opened it
  agent: AgentName
  kind: 'action' | 'decision' | 'error'
  running: boolean
  message: string
  seconds: number
  lastSeq: number // the event the seconds were last updated from
}

/** Events → one item per agent action (start…heartbeats…end), plus supervisor decisions and errors. */
function buildTimeline(events: ProgressEvent[]): Item[] {
  const items: Item[] = []
  const open = new Map<AgentName, Item>()
  for (const ev of events) {
    switch (ev.phase) {
      case 'start': {
        const item: Item = {
          key: ev.seq,
          agent: ev.agent,
          kind: 'action',
          running: true,
          message: ev.message,
          seconds: ev.seconds,
          lastSeq: ev.seq,
        }
        items.push(item)
        open.set(ev.agent, item)
        break
      }
      case 'heartbeat': {
        let item = open.get(ev.agent)
        if (!item) {
          // joined mid-action: start the item from this heartbeat
          item = { key: ev.seq, agent: ev.agent, kind: 'action', running: true, message: ev.message, seconds: 0, lastSeq: ev.seq }
          items.push(item)
          open.set(ev.agent, item)
        }
        item.seconds = ev.seconds
        item.lastSeq = ev.seq
        item.message = ev.message
        break
      }
      case 'end': {
        const item = open.get(ev.agent)
        if (item) {
          item.running = false
          item.message = ev.message
          item.seconds = ev.seconds
          item.lastSeq = ev.seq
          open.delete(ev.agent)
        } else {
          items.push({ key: ev.seq, agent: ev.agent, kind: 'action', running: false, message: ev.message, seconds: ev.seconds, lastSeq: ev.seq })
        }
        break
      }
      case 'error': {
        const item = open.get(ev.agent)
        if (item) {
          item.running = false
          open.delete(ev.agent)
        }
        items.push({ key: ev.seq, agent: ev.agent, kind: 'error', running: false, message: ev.message, seconds: ev.seconds, lastSeq: ev.seq })
        break
      }
      case 'decision':
        items.push({ key: ev.seq, agent: ev.agent, kind: 'decision', running: false, message: ev.message, seconds: 0, lastSeq: ev.seq })
        break
      case 'finished':
        break
    }
  }
  return items
}

/** Compare sentences loosely: letters and digits only, lower case. */
function plain(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim()
}

function Timeline({ items, headline }: { items: Item[]; headline: string }) {
  if (items.length === 0) {
    return <p className="muted small">The agents' steps will appear here as they happen.</p>
  }
  return (
    <ol className="timeline">
      {items.map((it) => (
        <li
          key={it.key}
          className={`tl-item tl-${it.kind}${it.running ? ' tl-running' : ''}`}
        >
          <span className="tl-icon" aria-hidden="true">
            {it.kind === 'error' ? '!' : AGENT_ICON[it.agent]}
          </span>
          <div className="tl-body">
            <p className="tl-head">
              <span className="tl-agent">{AGENT_LABEL[it.agent]}</span>
              {it.kind === 'decision' && <span className="tl-tag">decided</span>}
              {it.kind === 'error' && <span className="tl-tag tl-tag-error">didn't work</span>}
              {it.kind === 'action' && (
                <span className="tl-time">
                  {it.running ? (
                    <>
                      <span className="tl-live" aria-hidden="true" />
                      <LiveSeconds key={it.lastSeq} base={it.seconds} />
                    </>
                  ) : (
                    `took ${formatSeconds(it.seconds)}`
                  )}
                </span>
              )}
            </p>
            {/* the running step is already the page's headline: don't say it twice */}
            {!(it.running && headline && plain(it.message).startsWith(plain(headline))) && (
              <p className="tl-message">{it.message}</p>
            )}
          </div>
        </li>
      ))}
    </ol>
  )
}

// ---------------------------------------------------------------- budget

function Meter({ label, value, max, text }: { label: string; value: number; max: number; text: string }) {
  const pct = max > 0 ? Math.min(100, Math.max(0, (value / max) * 100)) : 0
  return (
    <div className="meter">
      <div className="meter-head">
        <span>{label}</span>
        <span className="meter-value">{text}</span>
      </div>
      <div
        className="meter-track"
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={Math.round(value)}
        aria-valuetext={text}
      >
        <div className="meter-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  )
}

/**
 * The run's seconds, ticking every second. `used` is the budget's seconds_used as of the last GET; it counts on
 * locally from when that value arrived (capped at `max`). useSession GETs the session again on each new action:
 * the next tick re-anchors on the newer value, so time is never counted twice and never steps back
 * (lib/budget.ts).
 */
function useRunSeconds(used: number, max: number): number {
  const [tick, setTick] = useState(() => {
    const now = Date.now()
    return { clock: startClock(used, now), now }
  })
  const latest = useRef({ used, at: tick.now })
  useEffect(() => {
    if (latest.current.used !== used) latest.current = { used, at: Date.now() }
  }, [used])
  useEffect(() => {
    const t = setInterval(() => {
      const now = Date.now()
      const l = latest.current
      setTick(({ clock }) => ({
        clock: l.used === clock.used ? clock : reanchorClock(clock, l.used, l.at, now, max),
        now,
      }))
    }, 1000)
    return () => clearInterval(t)
  }, [max])
  return clockSeconds(tick.clock, tick.now, max)
}

function Budget({ session }: { session: Session }) {
  const b = session.budget
  const seconds = useRunSeconds(b.seconds_used, b.seconds_max)
  return (
    <section className="card progress-budget stack-tight" aria-labelledby="budget-title">
      <h2 id="budget-title" className="progress-h2">
        The supervisor's budget
      </h2>
      <p className="small muted">
        The supervisor plans each step and stops before it runs out, so a run never hangs.
      </p>
      <Meter label="Agent actions" value={b.actions_used} max={b.actions_max} text={`${b.actions_used} of ${b.actions_max}`} />
      <Meter
        label="Time"
        value={seconds}
        max={b.seconds_max}
        text={`${formatSeconds(Math.floor(seconds))} of ${formatSeconds(b.seconds_max)}`}
      />
    </section>
  )
}

// ---------------------------------------------------------------- screen

export default function ProgressScreen({ session, events }: ProgressScreenProps) {
  const latest = events.length > 0 ? events[events.length - 1] : session.progress
  const items = buildTimeline(events)
  const isError = latest?.phase === 'error'
  const title = TITLE[session.state] ?? 'Working on your proof'
  // The headline says what is running. A line under it only for an error, or a supervisor decision with no agent
  // running yet (e.g. "Another proof is being checked: yours is next.").
  const message = latest && (isError || latest.phase === 'decision') ? latest.message : ''
  const { start, now } = useClock()
  const elapsed = Math.floor((now - start) / 1000)

  return (
    <section className="screen progress stack" aria-busy="true">
      <Stepper session={session} />

      <div className="card progress-hero">
        <div className="progress-pulse" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <div className="progress-hero-body">
          <h1 className="progress-title">{title}…</h1>
          {message && (
            <p className={`progress-message${isError ? ' progress-message-error' : ''}`} aria-live="polite">
              {message}
            </p>
          )}
          <p className="progress-expect small muted">{EXPECT[session.state]}</p>
          <p className="progress-elapsed small faint">
            Waiting {formatSeconds(elapsed)}. You can leave this page: your proof is saved.
          </p>
        </div>
        <div className="progress-shimmer" aria-hidden="true" />
      </div>

      <div className="progress-grid">
        <section className="card stack-tight" aria-labelledby="timeline-title">
          <h2 id="timeline-title" className="progress-h2">
            What the agents are doing
          </h2>
          <Timeline items={items} headline={title} />
        </section>
        <Budget session={session} />
      </div>
    </section>
  )
}
