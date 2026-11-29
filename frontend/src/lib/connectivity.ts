// Connectivity and the send queue ("Off The Grid"). Reading, checking and hints run on this laptop and never need
// a network; the only thing that does is handing a line to the TA. So "Confirm send" while offline puts the question
// in a queue saved on this laptop (localStorage), and it is sent (open + send, the same calls as always) as soon as
// the connection comes back. Only the line and the student's reason ever leave the device.
//
// Online = navigator.onLine AND not forced offline by the demo switch (the header pill; persisted). In the demo
// everything runs on one laptop, so losing the connection is simulated with that switch.
import { api, type MarginApi } from '../api/client.ts'
import { ApiError } from '../api/http.ts'
import type { Escalation } from '../api/types.ts'

export interface QueuedSend {
  sessionId: string
  eid: string
  /** The line the question is about (for the toast). */
  step: number
  queuedAt: string
  /** The escalation was still `offered` when queued: open it before sending. */
  needsOpen: boolean
}

export interface ConnectivityState {
  /** navigator.onLine and not forced offline: the TA hand-off can go out now. */
  online: boolean
  /** What the browser says. */
  browserOnline: boolean
  /** The demo switch "Simulate offline". */
  forcedOffline: boolean
  /** Questions waiting to be sent, oldest first. */
  queue: QueuedSend[]
  /** A flush is running. */
  flushing: boolean
}

/** What happened to a send: `fromQueue` is true when it was replayed from the queue. */
export type QueueEvent =
  | { type: 'sent'; item: QueuedSend; escalation: Escalation; fromQueue: boolean }
  | { type: 'dropped'; item: QueuedSend; detail: string }

type SendClient = Pick<MarginApi, 'openEscalation' | 'sendEscalation'>

const FORCED_KEY = 'margin.demo.offline'
const QUEUE_KEY = 'margin.sendQueue.v1'

// ---------------------------------------------------------------- storage (best effort; the store is in memory)

function readJson<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key)
    return raw === null ? fallback : (JSON.parse(raw) as T)
  } catch {
    return fallback
  }
}

function writeJson(key: string, value: unknown): void {
  try {
    if (value === null) localStorage.removeItem(key)
    else localStorage.setItem(key, JSON.stringify(value))
  } catch {
    // no storage (private window, tests): the in-memory state still works
  }
}

function isQueuedSend(x: unknown): x is QueuedSend {
  const q = x as QueuedSend | null
  return !!q && typeof q.sessionId === 'string' && typeof q.eid === 'string' && typeof q.step === 'number'
}

function readQueue(): QueuedSend[] {
  const raw = readJson<unknown>(QUEUE_KEY, [])
  return Array.isArray(raw) ? raw.filter(isQueuedSend).map((q) => ({ ...q, needsOpen: q.needsOpen !== false })) : []
}

function browserOnlineNow(): boolean {
  return typeof navigator === 'undefined' || navigator.onLine !== false
}

// ---------------------------------------------------------------- the store

function build(browserOnline: boolean, forcedOffline: boolean, queue: QueuedSend[], flushing: boolean) {
  return { online: browserOnline && !forcedOffline, browserOnline, forcedOffline, queue, flushing }
}

let state: ConnectivityState = build(browserOnlineNow(), readJson<boolean>(FORCED_KEY, false) === true, readQueue(), false)
const listeners = new Set<() => void>()
const eventListeners = new Set<(ev: QueueEvent) => void>()

function set(patch: Partial<Omit<ConnectivityState, 'online'>>): void {
  const next = { ...state, ...patch }
  state = build(next.browserOnline, next.forcedOffline, next.queue, next.flushing)
  for (const l of listeners) l()
}

function setQueue(queue: QueuedSend[]): void {
  writeJson(QUEUE_KEY, queue.length > 0 ? queue : null)
  set({ queue })
}

function emitEvent(ev: QueueEvent): void {
  for (const l of eventListeners) l(ev)
}

if (typeof window !== 'undefined') {
  window.addEventListener('online', () => set({ browserOnline: true }))
  window.addEventListener('offline', () => set({ browserOnline: false }))
  // Another tab changed the switch or the queue.
  window.addEventListener('storage', (ev) => {
    if (ev.key === FORCED_KEY) set({ forcedOffline: readJson<boolean>(FORCED_KEY, false) === true })
    if (ev.key === QUEUE_KEY) set({ queue: readQueue() })
  })
}

/** For useSyncExternalStore. */
export function subscribeConnectivity(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** For useSyncExternalStore: the same object until something changes. */
export function getConnectivity(): ConnectivityState {
  return state
}

/** Sent / dropped notifications (toasts, merging the sent escalation into a card, refreshing the TA badge). */
export function onQueueEvent(listener: (ev: QueueEvent) => void): () => void {
  eventListeners.add(listener)
  return () => eventListeners.delete(listener)
}

/** The demo switch: simulate losing the connection. Checking still works; only sending to the TA waits. */
export function setForcedOffline(forced: boolean): void {
  writeJson(FORCED_KEY, forced ? true : null)
  set({ forcedOffline: forced })
}

export function isQueued(eid: string): boolean {
  return state.queue.some((q) => q.eid === eid)
}

/** "Don't send": take a waiting question out of the queue (the card goes back to Confirm send). */
export function removeFromQueue(eid: string): void {
  if (isQueued(eid)) setQueue(state.queue.filter((q) => q.eid !== eid))
}

/** Forget every waiting question (dev scenario jumps and Reset). */
export function clearSendQueue(): void {
  setQueue([])
}

// ---------------------------------------------------------------- sending

export type ConfirmSendResult = { queued: true } | { queued: false; escalation: Escalation }

export interface ConfirmSendOptions {
  client?: SendClient
  /** Called with the `opened` escalation between open and send. */
  onOpened?: (escalation: Escalation) => void
}

/**
 * The student pressed "Confirm send". Online: open (if still offered) then send, as always; errors throw.
 * Offline: save the question in the queue and return without calling the API; it is sent when back online.
 */
export async function confirmSend(
  sessionId: string,
  escalation: Escalation,
  { client = api, onOpened }: ConfirmSendOptions = {},
): Promise<ConfirmSendResult> {
  const item: QueuedSend = {
    sessionId,
    eid: escalation.id,
    step: escalation.step,
    queuedAt: new Date().toISOString(),
    needsOpen: escalation.status === 'offered',
  }
  if (!state.online) {
    if (!isQueued(item.eid)) setQueue([...state.queue, item])
    return { queued: true }
  }
  removeFromQueue(item.eid)
  if (item.needsOpen) {
    const opened = await client.openEscalation(sessionId, item.eid)
    onOpened?.(opened)
  }
  const sent = await client.sendEscalation(sessionId, item.eid)
  emitEvent({ type: 'sent', item, escalation: sent, fromQueue: false })
  return { queued: false, escalation: sent }
}

/**
 * Send the waiting questions in order (open + send each), while online. Sent → removed ('sent' event).
 * 409 / 404 → dropped, the question can no longer be sent ('dropped' event with the detail). Any other error
 * (the network, a 5xx) → kept, and the flush stops until the next try.
 */
export async function flushQueue(client: SendClient = api): Promise<void> {
  if (state.flushing || !state.online || state.queue.length === 0) return
  set({ flushing: true })
  try {
    while (state.online) {
      const item = state.queue[0]
      if (!item) break
      try {
        if (item.needsOpen) {
          await client.openEscalation(item.sessionId, item.eid)
          if (isQueued(item.eid)) {
            setQueue(state.queue.map((q) => (q.eid === item.eid ? { ...q, needsOpen: false } : q)))
          }
        }
        const sent = await client.sendEscalation(item.sessionId, item.eid)
        removeFromQueue(item.eid)
        emitEvent({ type: 'sent', item, escalation: sent, fromQueue: true })
      } catch (e) {
        if (e instanceof ApiError && (e.status === 409 || e.status === 404)) {
          removeFromQueue(item.eid)
          emitEvent({ type: 'dropped', item, detail: e.detail })
          continue
        }
        break
      }
    }
  } finally {
    set({ flushing: false })
  }
}

/** Tests only: start from a clean state. */
export function resetConnectivityForTests(browserOnline = true): void {
  writeJson(FORCED_KEY, null)
  writeJson(QUEUE_KEY, null)
  eventListeners.clear()
  state = build(browserOnline, false, [], false)
}
