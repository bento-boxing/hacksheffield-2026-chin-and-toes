// Live progress for one session: EventSource (real), mock replay, or polling after two stream errors.
import { api, BACKEND_URL, USE_MOCKS } from './client.ts'
import { mockSubscribe } from './mock.ts'
import type { ProgressEvent } from './types.ts'

const POLL_MS = 2000
const AT_REST = ['awaiting_confirmation', 'done', 'failed']

/**
 * Follow a session's agents. `onEvent` gets each event (dedupe by `seq` if needed); `onFinished` is called
 * once, when the session is at rest (`phase: 'finished'`). Returns a function that stops everything.
 */
export function subscribeProgress(
  sessionId: string,
  onEvent: (ev: ProgressEvent) => void,
  onFinished: () => void,
): () => void {
  if (USE_MOCKS) return mockSubscribe(sessionId, onEvent, onFinished)
  if (typeof EventSource === 'undefined') return poll(sessionId, onEvent, onFinished)

  let stopped = false
  let stopPolling: (() => void) | null = null
  let errors = 0
  const source = new EventSource(`${BACKEND_URL}/sessions/${encodeURIComponent(sessionId)}/events`)

  source.onmessage = (msg: MessageEvent<string>) => {
    let ev: ProgressEvent
    try {
      ev = JSON.parse(msg.data) as ProgressEvent
    } catch {
      return
    }
    errors = 0
    onEvent(ev)
    if (ev.phase === 'finished') {
      source.close()
      if (!stopped) {
        stopped = true
        onFinished()
      }
    }
  }
  source.onerror = () => {
    errors += 1
    if (errors >= 2 && !stopped && stopPolling === null) {
      source.close()
      stopPolling = poll(sessionId, onEvent, () => {
        stopped = true
        onFinished()
      })
    }
  }

  return () => {
    stopped = true
    source.close()
    stopPolling?.()
  }
}

/** Poll GET /sessions/{id} every 2 s, reporting `progress` until the session is at rest. */
function poll(sessionId: string, onEvent: (ev: ProgressEvent) => void, onFinished: () => void): () => void {
  let stopped = false
  let lastSeq: number | null = null
  let timer: ReturnType<typeof setTimeout> | null = null

  const step = async () => {
    if (stopped) return
    try {
      const s = await api.getSession(sessionId)
      if (stopped) return
      if (s.progress && s.progress.seq !== lastSeq) {
        lastSeq = s.progress.seq
        onEvent(s.progress)
      }
      if (AT_REST.includes(s.state) && (!s.progress || s.progress.phase === 'finished')) {
        stopped = true
        onFinished()
        return
      }
    } catch {
      // backend away for a moment: keep polling
    }
    timer = setTimeout(step, POLL_MS)
  }
  void step()

  return () => {
    stopped = true
    if (timer) clearTimeout(timer)
  }
}
