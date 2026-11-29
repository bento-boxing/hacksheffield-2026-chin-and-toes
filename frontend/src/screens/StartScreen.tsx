// Start a proof: photo pages (≤6 PNG/JPEG, ≤10 MB) or typed lines, plus the question's context, claim, title.
// No props: on success it remembers the session and navigates to #/s/{session_id}.
import { useState, type FormEvent } from 'react'
import { api } from '../api/client.ts'
import ErrorBanner from '../components/ErrorBanner.tsx'
import { useAsyncAction } from '../hooks/useAsyncAction.ts'
import { DEMO_CLAIM, DEMO_CONTEXT, DEMO_LINES, PHOTO_CLAIM, PHOTO_CONTEXT, PHOTO_TITLE } from '../lib/demo.ts'
import { plural } from '../lib/format.ts'
import { getLastSessionId, href, navigate, paths, rememberSession } from '../router.ts'
import PhotoPicker, { type Photo } from './start/PhotoPicker.tsx'
import '../styles/start.css'

type Mode = 'photo' | 'typed'

function splitLines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l !== '')
}

export default function StartScreen() {
  const action = useAsyncAction()
  const [last] = useState(() => getLastSessionId())
  const [mode, setMode] = useState<Mode>('photo')
  const [photos, setPhotos] = useState<Photo[]>([])
  const [typed, setTyped] = useState('')
  const [title, setTitle] = useState('')
  const [context, setContext] = useState('')
  const [claim, setClaim] = useState('')
  const [claimMissing, setClaimMissing] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)

  const lines = splitLines(typed)
  const ready = mode === 'photo' ? photos.length > 0 : lines.length > 0

  const useExample = () => {
    // Photo tab: the question for the handwritten odd-sum page. Typed tab: the stored example, proof included.
    if (mode === 'photo') {
      setContext(PHOTO_CONTEXT)
      setClaim(PHOTO_CLAIM)
      setTitle(PHOTO_TITLE)
    } else {
      setContext(DEMO_CONTEXT)
      setClaim(DEMO_CLAIM)
      setTitle(DEMO_CLAIM)
      setTyped(DEMO_LINES.join('\n'))
    }
    setClaimMissing(false)
    setFormError(null)
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (action.busy) return
    if (!ready) {
      setFormError(mode === 'photo' ? 'Add at least one photo of your proof first.' : 'Type at least one line first.')
      return
    }
    if (claim.trim() === '') {
      setClaimMissing(true)
      setFormError(null)
      document.getElementById('start-claim')?.focus()
      return
    }
    setFormError(null)
    const input = { context: context.trim(), claim: claim.trim(), title: title.trim() }
    void action.run(async () => {
      const s =
        mode === 'photo'
          ? await api.createSessionPhoto(
              photos.map((p) => p.file),
              input,
            )
          : await api.createSessionTyped({ ...input, lines })
      rememberSession(s.session_id)
      navigate(paths.session(s.session_id))
      return s
    })
  }

  const switchMode = (m: Mode) => {
    setMode(m)
    setFormError(null)
    action.clearError()
  }

  const uploadError =
    action.status === 413 || action.status === 415
      ? `${action.error ?? ''} Check the photos above and try again.`
      : action.error

  return (
    <section className="screen start">
      <header className="start-intro">
        <h1 className="screen-title">Check a proof, line by line</h1>
        <p className="start-lede">
          We read your working and check each line with Lean, a proof checker. When a line doesn't hold, we tell
          you where and give you hints, never the answer.
        </p>
        {last && (
          <p>
            <a className="start-continue" href={href(paths.session(last))}>
              Continue your last proof →
            </a>
          </p>
        )}
      </header>

      <form className="card start-card stack" onSubmit={submit} noValidate>
        <div className="tabs" role="tablist" aria-label="How to add your proof">
          {(['photo', 'typed'] as const).map((m) => (
            <button
              key={m}
              type="button"
              role="tab"
              id={`start-tab-${m}`}
              aria-selected={mode === m}
              aria-controls={`start-panel-${m}`}
              className={`tab${mode === m ? ' tab-active' : ''}`}
              onClick={() => switchMode(m)}
            >
              {m === 'photo' ? 'Upload a photo' : 'Type your lines'}
            </button>
          ))}
        </div>

        <div id={`start-panel-${mode}`} role="tabpanel" aria-labelledby={`start-tab-${mode}`}>
          {mode === 'photo' ? (
            <PhotoPicker photos={photos} onChange={setPhotos} disabled={action.busy} />
          ) : (
            <label className="field">
              Your proof
              <span className="field-hint">One line of working per line.</span>
              <textarea
                className="input line-text start-lines"
                value={typed}
                rows={9}
                spellCheck={false}
                disabled={action.busy}
                placeholder={'e.g. Base: T(1) = 1 = 1²\nAssume T(k) = k² for some k ≥ 1\n…'}
                onChange={(e) => setTyped(e.target.value)}
              />
              <span className="field-hint">{lines.length > 0 ? plural(lines.length, 'line') : 'No lines yet'}</span>
            </label>
          )}
        </div>

        <fieldset className="start-question stack">
          <legend>
            The question
          </legend>
          <p className="small muted">
            Don't have it to hand?{' '}
            <button type="button" className="link-button" onClick={useExample} disabled={action.busy}>
              Use the example question
            </button>
            {mode === 'typed' && ' (fills in the example proof too)'}
          </p>
          <label className="field">
            <span>
              Definitions <span className="faint small">(if the question gives any)</span>
            </span>
            <textarea
              className="input line-text"
              rows={2}
              value={context}
              disabled={action.busy}
              placeholder="e.g. T(1) = 1, T(n+1) = T(n) + 2n + 1"
              onChange={(e) => setContext(e.target.value)}
            />
          </label>
          <label className="field">
            <span>
              What you're proving <span className="faint small">(required)</span>
            </span>
            <input
              id="start-claim"
              className={`input line-text${claimMissing ? ' input-invalid' : ''}`}
              value={claim}
              disabled={action.busy}
              aria-required="true"
              aria-invalid={claimMissing}
              placeholder="e.g. T(n) = n² for all n ≥ 1"
              onChange={(e) => {
                setClaim(e.target.value)
                if (e.target.value.trim() !== '') setClaimMissing(false)
              }}
            />
            {claimMissing && (
              <span className="field-error" role="alert">
                Required
              </span>
            )}
          </label>
          <label className="field">
            Title
            <input
              className="input"
              value={title}
              disabled={action.busy}
              placeholder="e.g. Sum of the first n odd numbers"
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
        </fieldset>

        <ErrorBanner error={formError ?? uploadError} onDismiss={formError ? () => setFormError(null) : undefined} />

        <div className="row start-submit">
          <button type="submit" className="btn btn-primary btn-large" disabled={action.busy}>
            {action.busy ? (mode === 'photo' ? 'Uploading…' : 'Starting…') : mode === 'photo' ? 'Read my proof' : 'Next: confirm my lines'}
          </button>
          {mode === 'photo' && <p className="small muted">Reading takes about 45 s a page.</p>}
        </div>
      </form>
    </section>
  )
}
