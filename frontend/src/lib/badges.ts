// Header badges: the TA's open items (status `sent`) and the TA replies the student has not seen yet (a `resolved`
// or `denied` escalation of the last session). A tiny store for useSyncExternalStore; useHeaderBadges polls it.
import { api, type MarginApi } from '../api/client.ts'
import type { Escalation, Session, TaInboxItem } from '../api/types.ts'

export interface BadgeState {
  /** Open items in the TA inbox (status `sent`); null until the first load. */
  taOpen: number | null
  /** Reply keys (see replyKey) per session id: the session's resolved / denied escalations. */
  replies: Record<string, string[]>
  /** Reply keys the student has seen on the results page. */
  seen: string[]
}

const SEEN_KEY = 'margin.seenReplies.v1'

function readSeen(): string[] {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(SEEN_KEY) ?? '[]')
    return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === 'string') : []
  } catch {
    return []
  }
}

function writeSeen(seen: string[]): void {
  try {
    if (seen.length === 0) localStorage.removeItem(SEEN_KEY)
    else localStorage.setItem(SEEN_KEY, JSON.stringify(seen.slice(-200)))
  } catch {
    // ignore
  }
}

let state: BadgeState = { taOpen: null, replies: {}, seen: readSeen() }
const listeners = new Set<() => void>()

function set(patch: Partial<BadgeState>): void {
  state = { ...state, ...patch }
  for (const l of listeners) l()
}

export function subscribeBadges(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function getBadges(): BadgeState {
  return state
}

/** A reply is "new" per answer: the id plus when it was answered (mock ids repeat across demo runs). */
function replyKey(e: Escalation): string {
  return `${e.id}@${e.updated_at}`
}

function repliesOf(session: Session): string[] {
  return session.escalations.filter((e) => e.status === 'resolved' || e.status === 'denied').map(replyKey)
}

function sameList(a: string[] | undefined, b: string[]): boolean {
  return !!a && a.length === b.length && a.every((x, i) => x === b[i])
}

/** Replies of `sessionId` the student has not seen yet. */
export function unseenReplies(s: BadgeState, sessionId: string | null): number {
  if (!sessionId) return 0
  return (s.replies[sessionId] ?? []).filter((k) => !s.seen.includes(k)).length
}

// ---------------------------------------------------------------- TA inbox

let taSeq = 0

/** Count open items from an inbox the TA screen already loaded. */
export function reportTaInbox(items: TaInboxItem[]): void {
  taSeq += 1 // a poll started earlier must not overwrite this
  const taOpen = items.filter((i) => i.status === 'sent').length
  if (taOpen !== state.taOpen) set({ taOpen })
}

/** GET the TA inbox and update the count (after a send, a flush or a TA decision, and on each poll). */
export async function refreshTaInbox(client: Pick<MarginApi, 'taInbox'> = api): Promise<void> {
  const seq = ++taSeq
  try {
    const inbox = await client.taInbox()
    if (seq !== taSeq) return
    const taOpen = inbox.escalations.filter((i) => i.status === 'sent').length
    if (taOpen !== state.taOpen) set({ taOpen })
  } catch {
    // keep the last count: the badge is a hint, not a source of truth
  }
}

// ---------------------------------------------------------------- student replies

/** A session the page already has (the results page): record its replies; `markSeen` = they are on screen. */
export function reportSession(session: Session, markSeen: boolean): void {
  const keys = repliesOf(session)
  const patch: Partial<BadgeState> = {}
  if (!sameList(state.replies[session.session_id], keys)) patch.replies = { ...state.replies, [session.session_id]: keys }
  if (markSeen) {
    const fresh = keys.filter((k) => !state.seen.includes(k))
    if (fresh.length > 0) {
      const seen = [...state.seen, ...fresh]
      writeSeen(seen)
      patch.seen = seen
    }
  }
  if (Object.keys(patch).length > 0) set(patch)
}

/** GET the last session (when the student is elsewhere) to see whether the TA has answered. */
export async function refreshLastSession(sessionId: string, client: Pick<MarginApi, 'getSession'> = api): Promise<void> {
  try {
    reportSession(await client.getSession(sessionId), false)
  } catch {
    // gone or unreachable: no badge
  }
}

/** Forget the seen replies and recount the inbox (dev scenario jumps and Reset). */
export function resetBadges(): void {
  writeSeen([])
  set({ replies: {}, seen: [] })
  void refreshTaInbox()
}
