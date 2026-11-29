// The opened state of an escalation: To / Subject / Body, each saved on blur (PUT), and Send (POST .../send).
// After send the parent shows the "sent" state; here we open the mailto link. margin never sends email itself.
import { useRef, useState } from 'react'
import { api } from '../../api/client.ts'
import type { Escalation, EscalationEdit } from '../../api/types.ts'
import { useAsyncAction } from '../../hooks/useAsyncAction.ts'
import { useResultsActions } from '../../screens/results/ResultsContext.ts'
import ErrorBanner from '../ErrorBanner.tsx'
import Spinner from '../Spinner.tsx'

export interface DraftEditorProps {
  sessionId: string
  escalation: Escalation
  onEscalation: (escalation: Escalation) => void
  /** Called after a successful send (with the sent escalation). */
  onSent: (sent: Escalation) => void
}

type Field = 'to' | 'subject' | 'body'

export default function DraftEditor({ sessionId, escalation, onEscalation, onSent }: DraftEditorProps) {
  const e = escalation
  const [to, setTo] = useState(e.to)
  const [subject, setSubject] = useState(e.draft?.subject ?? '')
  const [body, setBody] = useState(e.draft?.body ?? '')
  const [saved, setSaved] = useState<Field | null>(null)
  const results = useResultsActions()
  // A 409 (already sent, or not opened any more): refetch the session so the card shows where it really is.
  const onConflict = () => results?.refresh()
  const saveAction = useAsyncAction({ onConflict })
  const sendAction = useAsyncAction({ onConflict })
  // What the server has, so we only PUT real changes and know whether a save is still owed before send.
  const server = useRef({ to: e.to, subject: e.draft?.subject ?? '', body: e.draft?.body ?? '' })
  const inFlight = useRef<Promise<unknown> | null>(null)

  const local = { to, subject, body }

  const diff = (): EscalationEdit => {
    const edit: EscalationEdit = {}
    if (to !== server.current.to) edit.to = to
    if (subject !== server.current.subject) edit.subject = subject
    if (body !== server.current.body) edit.body = body
    return edit
  }

  const save = (field: Field): Promise<unknown> => {
    const edit = diff()
    if (Object.keys(edit).length === 0) return Promise.resolve()
    const p = saveAction.run(async () => {
      const res = await api.updateEscalation(sessionId, e.id, edit)
      server.current = { ...server.current, ...(edit as Partial<typeof server.current>) }
      onEscalation(res)
      setSaved(field)
      return res
    })
    inFlight.current = p
    return p
  }

  const send = () =>
    sendAction.run(async () => {
      // Wait for any blur-save, then save what is still unsaved, so the email is what the student sees.
      if (inFlight.current) await inFlight.current
      const edit = diff()
      if (edit.subject !== undefined || edit.body !== undefined) {
        const rest: EscalationEdit = {}
        if (edit.subject !== undefined) rest.subject = edit.subject
        if (edit.body !== undefined) rest.body = edit.body
        const res = await api.updateEscalation(sessionId, e.id, rest)
        server.current = { ...server.current, ...rest }
        onEscalation(res)
      }
      const sent = await api.sendEscalation(sessionId, e.id, to.trim())
      onEscalation(sent)
      onSent(sent)
      if (sent.mailto) window.location.href = sent.mailto
    })

  const badAddress = sendAction.status === 400 ? sendAction.error : null
  const otherSendError = sendAction.status !== 400 ? sendAction.error : null

  const savedTag = (field: Field) =>
    saved === field && !saveAction.busy ? (
      <span className="draft-saved" aria-live="polite">
        Saved
      </span>
    ) : null

  return (
    <form
      className="draft-editor stack-tight"
      onSubmit={(ev) => {
        ev.preventDefault()
        void send()
      }}
    >
      <p className="small muted">
        Read the draft and change anything you like. margin never sends email: Send opens it in your own mail app,
        and you send it from there.
      </p>

      <label className="field">
        <span className="draft-label">
          To {savedTag('to')}
          <span className="field-hint">Your TA's address. You can also leave it empty and fill it in your mail app.</span>
        </span>
        <input
          className={`input ${badAddress ? 'input-invalid' : ''}`}
          type="text"
          inputMode="email"
          autoComplete="email"
          value={local.to}
          placeholder="ta@university.ac.uk"
          aria-invalid={badAddress ? true : undefined}
          aria-describedby={badAddress ? `${e.id}-to-error` : undefined}
          onChange={(ev) => {
            setTo(ev.target.value)
            setSaved(null)
            if (badAddress) sendAction.clearError()
          }}
          onBlur={() => void save('to')}
        />
        {badAddress && (
          <span id={`${e.id}-to-error`} className="draft-field-error" role="alert">
            {badAddress}
          </span>
        )}
      </label>

      <label className="field">
        <span className="draft-label">Subject {savedTag('subject')}</span>
        <input
          className="input"
          type="text"
          value={local.subject}
          onChange={(ev) => {
            setSubject(ev.target.value)
            setSaved(null)
          }}
          onBlur={() => void save('subject')}
        />
      </label>

      <label className="field">
        <span className="draft-label">Message {savedTag('body')}</span>
        <textarea
          className="input draft-body"
          rows={14}
          value={local.body}
          onChange={(ev) => {
            setBody(ev.target.value)
            setSaved(null)
          }}
          onBlur={() => void save('body')}
        />
      </label>

      <ErrorBanner error={saveAction.error} onDismiss={saveAction.clearError} />
      <ErrorBanner error={otherSendError} onDismiss={sendAction.clearError} />

      <div className="row">
        <button type="submit" className="btn btn-primary" disabled={sendAction.busy}>
          {sendAction.busy && <Spinner size="small" />}
          Send from my mail app
        </button>
        {saveAction.busy && <Spinner size="small" label="Saving…" />}
      </div>
    </form>
  )
}
