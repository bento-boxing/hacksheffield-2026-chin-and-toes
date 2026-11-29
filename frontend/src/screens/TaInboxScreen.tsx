// TA inbox: sent / resolved / stale escalations, newest first. No props.
import { useCallback, useEffect, useState } from 'react'
import { api } from '../api/client.ts'
import type { TaInboxItem } from '../api/types.ts'
import ErrorBanner from '../components/ErrorBanner.tsx'
import Spinner from '../components/Spinner.tsx'
import StatusBadge from '../components/StatusBadge.tsx'
import { useAsyncAction } from '../hooks/useAsyncAction.ts'
import { relativeTime } from '../lib/format.ts'
import { navigate, paths } from '../router.ts'
import { STALE_EXPLANATION, TRIGGER_LABEL } from './ta/labels.ts'
import { TaRoleBar, TaStatusChip } from './ta/TaRoleBar.tsx'
import '../styles/ta.css'

function newestFirst(items: TaInboxItem[]): TaInboxItem[] {
  return [...items].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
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
  const action = useAsyncAction()
  const { run } = action

  const refresh = useCallback(() => {
    void run(async () => setItems(newestFirst((await api.taInbox()).escalations)))
  }, [run])

  useEffect(() => {
    refresh()
  }, [refresh])

  const waiting = items?.filter((i) => i.status === 'sent').length ?? 0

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

      {items !== null && items.length === 0 && (
        <div className="card card-sunken ta-empty">
          <p className="ta-empty-title">No questions yet</p>
          <p className="muted small">
            When a student sends you a line from margin, it appears here. Press Refresh to check again.
          </p>
        </div>
      )}

      {items !== null && items.length > 0 && (
        <ul className="plain-list ta-inbox">
          {items.map((i) => (
            <InboxRow key={i.id} item={i} />
          ))}
        </ul>
      )}
    </section>
  )
}
