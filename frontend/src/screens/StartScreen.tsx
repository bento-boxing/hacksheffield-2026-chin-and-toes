// Start a proof: photo pages (≤6 PNG/JPEG, ≤10 MB) or typed lines, plus the question's context, claim, title.
// No props: on success it remembers the session and navigates to #/s/{session_id}.
import { useState, type FormEvent } from 'react'
import { api } from '../api/client.ts'
import ErrorBanner from '../components/ErrorBanner.tsx'
import { useAsyncAction } from '../hooks/useAsyncAction.ts'
import { DEMO_CLAIM, DEMO_CONTEXT, DEMO_LINES } from '../lib/demo.ts'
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
  const [formError, setFormError] = useState<string | null>(null)

  const lines = splitLines(typed)
  const ready = mode === 'photo' ? photos.length > 0 : lines.length > 0

  const useExample = () => {
    setContext(DEMO_CONTEXT)
    setClaim(DEMO_CLAIM)
    setTitle(DEMO_CLAIM)
    if (mode === 'typed') setTyped(DEMO_LINES.join('\n'))
    setFormError(null)
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (action.busy) return
    if (!ready) {
      setFormError(mode === 'photo' ? 'Add at least one photo of your proof first.' : 'Type at least one line first.')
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
          margin reads your working and checks each line with Lean, a proof checker. When a line doesn't hold, it
          tells you where and gives you hints, never the answer.
        </p>
        <ul className="start-promises">
          <li>
            <span aria-hidden="true">⌂</span> Runs offline on this laptop: your coursework never leaves it.
          </li>
          <li>
            <span aria-hidden="true">✓</span> You confirm every line before anything is checked.
          </li>
        </ul>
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
              <span className="field-hint">One line of working per line. Blank lines are ignored.</span>
              <textarea
                className="input line-text start-lines"
                value={typed}
                rows={9}
                spellCheck={false}
                disabled={action.busy}
                placeholder={'Base case n = 2: …\nAssume … for all 2 ≤ k ≤ n.\n…'}
                onChange={(e) => setTyped(e.target.value)}
              />
              <span className="field-hint">{lines.length > 0 ? plural(lines.length, 'line') : 'No lines yet'}</span>
            </label>
          )}
        </div>

        <fieldset className="start-question stack">
          <legend>
            The question <span className="faint small">(optional, but it helps)</span>
          </legend>
          <p className="small muted">
            Don't have it to hand?{' '}
            <button type="button" className="link-button" onClick={useExample} disabled={action.busy}>
              Use the example question
            </button>
            {mode === 'typed' && ' (fills in the example proof too)'}
          </p>
          <label className="field">
            Definitions
            <span className="field-hint">What the question gives you, e.g. a recurrence.</span>
            <textarea
              className="input line-text"
              rows={2}
              value={context}
              disabled={action.busy}
              placeholder="T(1) = 1, T(n) = T(⌈n/3⌉) + 1"
              onChange={(e) => setContext(e.target.value)}
            />
          </label>
          <label className="field">
            What you're proving
            <input
              className="input line-text"
              value={claim}
              disabled={action.busy}
              placeholder="T(n) ≤ 2 log₂ n for all n ≥ 2"
              onChange={(e) => setClaim(e.target.value)}
            />
          </label>
          <label className="field">
            Title
            <span className="field-hint">So you can find it again. Defaults to the claim.</span>
            <input
              className="input"
              value={title}
              disabled={action.busy}
              placeholder="Week 3, Q1 (iii)"
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
        </fieldset>

        <ErrorBanner error={formError ?? uploadError} onDismiss={formError ? () => setFormError(null) : undefined} />

        <div className="row start-submit">
          <button type="submit" className="btn btn-primary btn-large" disabled={action.busy}>
            {action.busy ? (mode === 'photo' ? 'Uploading…' : 'Starting…') : mode === 'photo' ? 'Read my proof' : 'Next: confirm my lines'}
          </button>
          <p className="small muted">
            {mode === 'photo'
              ? 'Reading takes about 45 s a page. You then check what was read before anything is checked.'
              : 'Next you confirm your lines. Nothing is checked until you do.'}
          </p>
        </div>
      </form>
    </section>
  )
}
