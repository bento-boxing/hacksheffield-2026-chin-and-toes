// Confirm lines (the human checkpoint): every line editable, add / delete / move, "Check my proof".
// Lines the reader could not make sense of are red and block the check until the student types them (or deletes
// them); flagged lines are amber and only ask for a look (see confirm/severity.ts). Also the failed / no-model
// state (session.message, lines kept) and the "Edit and re-check" editor shown inline from Results (prefilled
// from session.lines).
import { useEffect, useRef, useState, type ClipboardEvent, type KeyboardEvent } from 'react'
import { api } from '../api/client.ts'
import type { Line, Session } from '../api/types.ts'
import ErrorBanner from '../components/ErrorBanner.tsx'
import Spinner from '../components/Spinner.tsx'
import { useToast } from '../components/Toast.tsx'
import { useAsyncAction } from '../hooks/useAsyncAction.ts'
import { plural } from '../lib/format.ts'
import { blocksCheck, lineSeverity, type Severity } from './confirm/severity.ts'
import '../styles/confirm.css'

export interface ConfirmScreenProps {
  /** The session in state awaiting_confirmation or failed (also usable from done for "Edit and re-check"). */
  session: Session
  /** Call with the Session returned by api.confirmLines (state formalising): the route switches to Progress. */
  onSession: (session: Session) => void
}

interface EditLine {
  key: number
  text: string
  /** The text as the reader gave it; null for a line the student added. Edited = the text differs from this. */
  original: string | null
  /** The reader's `unreadable` for the line this came from. Never sent: every confirmed line is readable. */
  unreadable: boolean
  /** The reader's flag for the line this came from (kept with it when moved). */
  flag: string | null
  /** The student pressed "Looks right" on the flag. */
  acknowledged: boolean
  /** The page it was read from (photo only). */
  page: number | null
}

/** Stable React keys for lines (they move). */
let nextKey = 0
function newLine(text = ''): EditLine {
  return { key: nextKey++, text, original: null, unreadable: false, flag: null, acknowledged: false, page: null }
}
function fromReader(l: Line): EditLine {
  return { ...newLine(l.text), original: l.text, unreadable: l.unreadable, flag: l.flag, page: l.page }
}
function severityOf(l: EditLine): Severity {
  return lineSeverity(l, { edited: l.original === null || l.text !== l.original, acknowledged: l.acknowledged })
}

export default function ConfirmScreen({ session, onSession }: ConfirmScreenProps) {
  const [lines, setLines] = useState<EditLine[]>(() => {
    const ls = session.lines.map(fromReader)
    return ls.length > 0 ? ls : [newLine()]
  })
  // The line to focus after the next render (set by add / delete / move).
  const focusKey = useRef<number | null>(null)
  const setFocusKey = (key: number) => {
    focusKey.current = key
  }
  const inputs = useRef(new Map<number, HTMLTextAreaElement>())
  const action = useAsyncAction()
  const toast = useToast()

  useEffect(() => {
    const key = focusKey.current
    if (key === null) return
    focusKey.current = null
    const el = inputs.current.get(key)
    if (el) {
      el.focus()
      el.setSelectionRange(el.value.length, el.value.length)
    }
  }, [lines])

  const recheck = session.result !== null
  const failed = session.state === 'failed'
  const severities = lines.map(severityOf)
  const redCount = severities.filter((s) => s === 'red').length
  const amberCount = severities.filter((s) => s === 'amber').length
  const blockers = lines.flatMap((line, index) =>
    blocksCheck(severities[index]) ? [{ line, index, severity: severities[index] }] : [],
  )
  const blocked = lines.length === 0 || blockers.length > 0

  const update = (key: number, patch: Partial<EditLine>) =>
    setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)))

  /** Bring a line into view and put the cursor at its end (the blocker buttons). */
  const focusLine = (key: number) => {
    const el = inputs.current.get(key)
    if (!el) return
    el.scrollIntoView({ block: 'center', behavior: 'smooth' })
    el.focus({ preventScroll: true })
    el.setSelectionRange(el.value.length, el.value.length)
  }

  const insertAfter = (index: number, texts: string[] = ['']) => {
    const added = texts.map((t) => newLine(t))
    setLines((ls) => [...ls.slice(0, index + 1), ...added, ...ls.slice(index + 1)])
    setFocusKey(added[added.length - 1].key)
  }

  const remove = (index: number) => {
    setLines((ls) => ls.filter((_, i) => i !== index))
    const neighbour = lines[index - 1] ?? lines[index + 1]
    if (neighbour) setFocusKey(neighbour.key)
  }

  const move = (index: number, delta: -1 | 1) => {
    const target = index + delta
    if (target < 0 || target >= lines.length) return
    setLines((ls) => {
      const copy = [...ls]
      ;[copy[index], copy[target]] = [copy[target], copy[index]]
      return copy
    })
    setFocusKey(lines[index].key)
  }

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>, index: number, line: EditLine) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      // One proof line per box: Enter starts the next line.
      e.preventDefault()
      insertAfter(index)
    } else if (e.key === 'Backspace' && line.text === '' && lines.length > 1) {
      e.preventDefault()
      remove(index)
    } else if (e.altKey && e.key === 'ArrowUp') {
      e.preventDefault()
      move(index, -1)
    } else if (e.altKey && e.key === 'ArrowDown') {
      e.preventDefault()
      move(index, 1)
    }
  }

  const onPaste = (e: ClipboardEvent<HTMLTextAreaElement>, index: number, line: EditLine) => {
    const text = e.clipboardData.getData('text')
    const parts = text.split(/\r?\n/).map((s) => s.trim())
    if (parts.length < 2) return
    // Pasting several lines: the first goes into this box (at the cursor), the rest become new lines.
    e.preventDefault()
    const el = e.currentTarget
    const before = line.text.slice(0, el.selectionStart)
    const after = line.text.slice(el.selectionEnd)
    const rest = parts.slice(1).filter((p, i, a) => p !== '' || i < a.length - 1)
    update(line.key, { text: before + parts[0] })
    if (rest.length > 0) {
      rest[rest.length - 1] += after
      insertAfter(index, rest)
    }
  }

  const check = () =>
    action.run(async () => {
      const s = await api.confirmLines(
        session.session_id,
        // The student has typed or deleted every line the reader could not read, so none is sent as unreadable.
        lines.map((l) => ({ text: l.text.trim(), unreadable: false })),
      )
      if (s.notice) toast.show(s.notice)
      onSession(s)
    })

  const title = recheck ? 'Edit your lines and check again' : failed ? 'Check your lines again' : 'Check the lines'

  return (
    <section className="screen stack confirm-screen" aria-labelledby="confirm-title">
      <header className="stack-tight">
        <h1 id="confirm-title" className="screen-title">
          {title}
        </h1>
        {(session.claim || session.context) && (
          <dl className="card card-sunken confirm-question">
            {session.claim && (
              <div>
                <dt>You are proving</dt>
                <dd className="line-text">{session.claim}</dd>
              </div>
            )}
            {session.context && (
              <div>
                <dt>Where</dt>
                <dd className="line-text">{session.context}</dd>
              </div>
            )}
          </dl>
        )}
      </header>

      <ErrorBanner error={session.message || null} tone="warning" />

      <div className="confirm-explain stack-tight">
        <p>
          <strong>Nothing is checked until you confirm.</strong>{' '}
          {session.source === 'photo' && !recheck
            ? 'This is how we read your photo. The reader can make mistakes, so fix anything that is not what you wrote.'
            : 'Make sure each box holds one line of your proof, exactly as you mean it.'}
        </p>
        <p className="muted small">
          One line per box. <kbd>Enter</kbd> adds a line below. Delete any line that is not part of your proof.
        </p>
        {recheck && (
          <p className="muted small">
            Checking again replaces your current results and hints. A question you already sent to your TA is kept,
            marked as being about an older version.
          </p>
        )}
        {redCount > 0 && (
          <p className="confirm-summary confirm-summary-red" role="note">
            <span aria-hidden="true">✗</span> We couldn’t make sense of {plural(redCount, 'line')}. Please type{' '}
            {redCount === 1 ? 'it' : 'them'} before checking.
          </p>
        )}
        {amberCount > 0 && (
          <p className="confirm-summary confirm-summary-amber" role="note">
            <span aria-hidden="true">⚑</span> {plural(amberCount, 'line')} flagged for you to look at.
          </p>
        )}
      </div>

      <ol className="confirm-lines" aria-label="Your lines">
        {lines.map((line, i) => {
          const id = `confirm-line-${line.key}`
          const sev = severities[i]
          const noteId = sev === 'red' || sev === 'amber' ? `${id}-note` : undefined
          return (
            <li key={line.key} className={`confirm-line is-${sev}`}>
              <label className="confirm-number" htmlFor={id}>
                <span className="visually-hidden">Line </span>
                {i + 1}
              </label>
              <div className="confirm-main stack-tight">
                {sev === 'red' && (
                  <div className="confirm-callout confirm-callout-red" id={noteId}>
                    <strong>
                      <span className="confirm-icon" aria-hidden="true">
                        ✗
                      </span>{' '}
                      We couldn’t make sense of this line
                    </strong>
                    <span>Please type this line as you wrote it. If it is not part of your proof, delete it.</span>
                    {line.flag && <span className="confirm-reader-note">Reader’s note: {line.flag}</span>}
                  </div>
                )}
                <textarea
                  id={id}
                  ref={(el) => {
                    if (el) inputs.current.set(line.key, el)
                    else inputs.current.delete(line.key)
                  }}
                  className={`input line-text confirm-input${line.text.trim() === '' ? ' is-empty' : ''}`}
                  rows={1}
                  value={line.text}
                  placeholder={sev === 'red' ? 'Type this line as you wrote it' : 'Write this line'}
                  aria-describedby={noteId}
                  aria-invalid={blocksCheck(sev) || undefined}
                  spellCheck={false}
                  onChange={(e) => update(line.key, { text: e.target.value.replace(/\r?\n/g, ' ') })}
                  onKeyDown={(e) => onKeyDown(e, i, line)}
                  onPaste={(e) => onPaste(e, i, line)}
                />
                {sev === 'amber' && line.flag && (
                  <div className="confirm-callout confirm-callout-amber" id={noteId}>
                    <strong>
                      <span className="confirm-icon" aria-hidden="true">
                        ⚑
                      </span>{' '}
                      Please check this line
                    </strong>
                    <span>{line.flag}</span>
                    <div>
                      <button
                        type="button"
                        className="btn btn-small"
                        onClick={() => {
                          update(line.key, { acknowledged: true })
                          setFocusKey(line.key)
                        }}
                      >
                        Looks right
                      </button>
                    </div>
                  </div>
                )}
                <div className="confirm-tools">
                  {sev === 'checked' && (
                    <span className="confirm-checked small" title={line.flag ?? undefined}>
                      <span aria-hidden="true">✓</span> Checked by you
                    </span>
                  )}
                  {line.page !== null && session.source === 'photo' && (
                    <span className="faint small">page {line.page}</span>
                  )}
                  <span className="spacer" />
                  <button
                    type="button"
                    className="icon-btn"
                    onClick={() => move(i, -1)}
                    disabled={i === 0}
                    aria-label={`Move line ${i + 1} up`}
                    title="Move up (Alt+↑)"
                  >
                    ↑
                  </button>
                  <button
                    type="button"
                    className="icon-btn"
                    onClick={() => move(i, 1)}
                    disabled={i === lines.length - 1}
                    aria-label={`Move line ${i + 1} down`}
                    title="Move down (Alt+↓)"
                  >
                    ↓
                  </button>
                  <button
                    type="button"
                    className="icon-btn"
                    onClick={() => insertAfter(i)}
                    aria-label={`Add a line below line ${i + 1}`}
                    title="Add a line below"
                  >
                    + <span className="icon-btn-label">Add below</span>
                  </button>
                  <button
                    type="button"
                    className="icon-btn icon-btn-danger"
                    onClick={() => remove(i)}
                    disabled={lines.length === 1}
                    aria-label={`Delete line ${i + 1}`}
                    title="Delete this line"
                  >
                    × <span className="icon-btn-label">Delete</span>
                  </button>
                </div>
              </div>
            </li>
          )
        })}
      </ol>

      <div className="row">
        <button type="button" className="btn btn-small" onClick={() => insertAfter(lines.length - 1)}>
          + Add a line at the end
        </button>
      </div>

      <ErrorBanner error={action.error} onDismiss={action.clearError} />

      <div className="confirm-actions">
        <button
          type="button"
          className="btn btn-primary btn-large"
          disabled={blocked || action.busy}
          aria-describedby="confirm-blocked"
          onClick={() => void check()}
        >
          {failed || recheck ? 'Check my proof again' : 'Check my proof'}
        </button>
        {action.busy && <Spinner size="small" label="Sending your lines…" />}
        <div id="confirm-blocked" className="confirm-blocked small" aria-live="polite">
          {blockers.length > 0 ? (
            <>
              <p className="confirm-blocked-title">
                <span aria-hidden="true">✗ </span>
                Before we can check, type {blockers.length === 1 ? 'this line' : 'these lines'} (or delete{' '}
                {blockers.length === 1 ? 'it' : 'them'}):
              </p>
              <ul className="confirm-blockers">
                {blockers.map(({ line, index, severity }) => (
                  <li key={line.key}>
                    <button type="button" className="btn btn-small btn-danger" onClick={() => focusLine(line.key)}>
                      Line {index + 1}: {severity === 'red' ? 'we couldn’t read it' : 'empty'}
                    </button>
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p className="muted">{plural(lines.length, 'line')} will be checked. This can take a few minutes.</p>
          )}
        </div>
      </div>
    </section>
  )
}
