// TA inbox: tabs "Open" (sent: waiting for a decision) and "Closed" (approved, denied, or stale), newest first.
// Stale items stay greyed out and cannot be opened for a decision. No props.
import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { api } from '../api/client.ts'
import type { TaInboxItem } from '../api/types.ts'
import ErrorBanner from '../components/ErrorBanner.tsx'
import Spinner from '../components/Spinner.tsx'
import StatusBadge from '../components/StatusBadge.tsx'
import { useAsyncAction } from '../hooks/useAsyncAction.ts'
import { reportTaInbox } from '../lib/badges.ts'
import { relativeTime } from '../lib/format.ts'
import { navigate, paths } from '../router.ts'
import { STALE_EXPLANATION, TRIGGER_LABEL, inboxTab, type InboxTab } from './ta/labels.ts'
import { TaRoleBar, TaStatusChip } from './ta/TaRoleBar.tsx'
import '../styles/ta.css'

function newestFirst(items: TaInboxItem[]): TaInboxItem[] {
  return [...items].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
}

const TABS: InboxTab[] = ['open', 'closed']
const TAB_LABEL: Record<InboxTab, string> = { open: 'Open', closed: 'Closed' }
const EMPTY: Record<InboxTab, { title: string; text: string }> = {
  open: {
    title: 'Nothing waiting for you',
    text: 'When a student sends you a line from margin, it appears here. Press Refresh to check again.',
  },
  closed: {
    title: 'Nothing closed yet',
    text: 'Lines you approve or deny, and questions a student overtook by changing their proof, appear here.',
  },
}

function InboxRow({ item }: { item: TaInboxItem }) {
  const stale = item.status === 'stale'
  const when = relativeTime(item.updated_at)
  const body = (
    <>
      <div className="ta-inbox-main">
        <div className="ta-inbox-head">
          <span className="ta-inbox-title">{item.title || 'Untitled proof'}</span>
          <span className="ta-inbox-step">line {item.step}</span>
        </div>
        {stale ? (
          <p className="ta-inbox-line muted">{STALE_EXPLANATION}.</p>
        ) : (
          <p className="ta-inbox-line line-text">{item.student_line}</p>
        )}
        <div className="row ta-inbox-meta">
          <StatusBadge status={item.status_of_step} compact />
          <span className="ta-trigger">{TRIGGER_LABEL[item.trigger]}</span>
        </div>
      </div>
      <div className="ta-inbox-side">
        <TaStatusChip status={item.status} />
        {when && (
          <time className="faint small" dateTime={item.updated_at} title={new Date(item.updated_at).toLocaleString()}>
            {when}
          </time>
        )}
      </div>
    </>
  )

  if (stale) {
    return (
      <li className="ta-inbox-item ta-inbox-stale" aria-disabled="true" title={STALE_EXPLANATION}>
        {body}
      </li>
    )
  }
  return (
    <li>
      <button
        type="button"
        className="ta-inbox-item ta-inbox-button"
        onClick={() => navigate(paths.taEscalation(item.id))}
        aria-label={`Open line ${item.step} of ${item.title || 'untitled proof'}`}
      >
        {body}
      </button>
    </li>
  )
}

export default function TaInboxScreen() {
  const [items, setItems] = useState<TaInboxItem[] | null>(null)
  const [tab, setTab] = useState<InboxTab>('open')
  const tabRefs = useRef<Record<InboxTab, HTMLButtonElement | null>>({ open: null, closed: null })
  const action = useAsyncAction()
  const { run } = action

  const refresh = useCallback(() => {
    void run(async () => {
      const inbox = await api.taInbox()
      reportTaInbox(inbox.escalations)
      setItems(newestFirst(inbox.escalations))
    })
  }, [run])

  useEffect(() => {
    refresh()
  }, [refresh])

  const byTab = (t: InboxTab) => items?.filter((i) => inboxTab(i.status) === t) ?? []
  const shown = byTab(tab)
  const waiting = byTab('open').length

  // Arrow keys move between tabs (WAI-ARIA tabs pattern, automatic activation).
  const onTabKey = (ev: KeyboardEvent<HTMLButtonElement>) => {
    if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight' && ev.key !== 'Home' && ev.key !== 'End') return
    ev.preventDefault()
    const i = TABS.indexOf(tab)
    const next =
      ev.key === 'Home' ? TABS[0] : ev.key === 'End' ? TABS[TABS.length - 1] : TABS[(i + (ev.key === 'ArrowRight' ? 1 : TABS.length - 1)) % TABS.length]
    setTab(next)
    tabRefs.current[next]?.focus()
  }

  return (
    <section className="screen stack ta-screen">
      <TaRoleBar />
      <div className="row">
        <div className="stack-tight">
          <h1 className="screen-title">TA inbox</h1>
          <p className="muted">
            Lines students asked you about.{' '}
            {items !== null && (waiting === 0 ? 'Nothing is waiting for you.' : `${waiting} waiting for a reply.`)}
          </p>
        </div>
        <span className="spacer" />
        <button type="button" className="btn btn-small" onClick={refresh} disabled={action.busy}>
          {action.busy && items !== null ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>

      <ErrorBanner error={action.error} onRetry={refresh} />
      {items === null && action.busy && <Spinner label="Loading the inbox…" />}

      {items !== null && (
        <>
          <div className="ta-tabs" role="tablist" aria-label="Inbox">
            {TABS.map((t) => (
              <button
                key={t}
                ref={(el) => {
                  tabRefs.current[t] = el
                }}
                type="button"
                role="tab"
                id={`ta-tab-${t}`}
                aria-selected={tab === t}
                aria-controls={`ta-panel-${t}`}
                tabIndex={tab === t ? 0 : -1}
                className={`ta-tab${tab === t ? ' ta-tab-active' : ''}`}
                onClick={() => setTab(t)}
                onKeyDown={onTabKey}
              >
                {TAB_LABEL[t]} <span className="ta-tab-count">{byTab(t).length}</span>
              </button>
            ))}
          </div>

          <div id={`ta-panel-${tab}`} role="tabpanel" aria-labelledby={`ta-tab-${tab}`}>
            {shown.length === 0 ? (
              <div className="card card-sunken ta-empty">
                <p className="ta-empty-title">{EMPTY[tab].title}</p>
                <p className="muted small">{EMPTY[tab].text}</p>
              </div>
            ) : (
              <ul className="plain-list ta-inbox">
                {shown.map((i) => (
                  <InboxRow key={i.id} item={i} />
                ))}
              </ul>
            )}
          </div>
        </>
      )}
    </section>
  )
}
