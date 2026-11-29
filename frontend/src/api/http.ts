// The real backend over fetch. Errors become ApiError with a detail that is safe to show as is.
import type { MarginApi } from './client.ts'
import type {
  ConfirmedLine,
  Escalation,
  Health,
  Patterns,
  RunLog,
  Session,
  TaEscalationDetail,
  TaInbox,
  TypedSessionInput,
} from './types.ts'

export const BACKEND_URL = 'http://localhost:8000'

export const GENERIC_ERROR = 'Something went wrong sending that. Please try again.'
export const NETWORK_ERROR = "Can't reach the checker on this laptop."
/**
 * Sent as the override note when the TA approves without one. The current backend rejects an empty note (400);
 * docs/api.md ("No email; TA deny (proposed)") proposes making the note optional, and until then this is the note.
 */
export const DEFAULT_APPROVE_NOTE = 'This step is fine.'
export const DENY_UNAVAILABLE = "Deny isn't available on this backend yet. Ask the backend owner to add it."

/** An HTTP error from margin. `status` 0 = the backend could not be reached. `detail` is safe to show. */
export class ApiError extends Error {
  readonly status: number
  readonly detail: string

  constructor(status: number, detail: string) {
    super(detail)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

export function isApiError(e: unknown): e is ApiError {
  return e instanceof ApiError
}

/** A sentence to show for any thrown value. */
export function errorDetail(e: unknown): string {
  if (e instanceof ApiError) return e.detail
  return GENERIC_ERROR
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method, headers: {} }
  if (body instanceof FormData) {
    init.body = body
  } else if (body !== undefined) {
    init.body = JSON.stringify(body)
    ;(init.headers as Record<string, string>)['Content-Type'] = 'application/json'
  }
  let res: Response
  try {
    res = await fetch(`${BACKEND_URL}${path}`, init)
  } catch {
    throw new ApiError(0, NETWORK_ERROR)
  }
  if (!res.ok) {
    let detail = GENERIC_ERROR
    try {
      const data: unknown = await res.json()
      const d = (data as { detail?: unknown } | null)?.detail
      if (typeof d === 'string' && d.trim() !== '') detail = d
    } catch {
      // not JSON: keep the generic message
    }
    if (res.status === 422) detail = GENERIC_ERROR
    throw new ApiError(res.status, detail)
  }
  return (await res.json()) as T
}

const enc = encodeURIComponent

export const httpApi: MarginApi = {
  createSessionPhoto(files, input) {
    const form = new FormData()
    for (const f of files) form.append('images', f)
    for (const key of ['context', 'claim', 'title'] as const) {
      const v = input[key]
      if (v) form.append(key, v)
    }
    return request<Session>('POST', '/sessions', form)
  },
  createSessionTyped(input: TypedSessionInput) {
    return request<Session>('POST', '/sessions', {
      lines: input.lines,
      context: input.context ?? '',
      claim: input.claim ?? '',
      title: input.title ?? '',
    })
  },
  getSession: (id) => request<Session>('GET', `/sessions/${enc(id)}`),
  confirmLines: (id, lines: ConfirmedLine[]) =>
    request<Session>('POST', `/sessions/${enc(id)}/lines`, { lines }),
  hint: (id, n) => request<Session>('POST', `/sessions/${enc(id)}/steps/${n}/hint`),
  stuck: (id, n) => request<Session>('POST', `/sessions/${enc(id)}/steps/${n}/stuck`),
  dispute: (id, n, message) =>
    request<Session>('POST', `/sessions/${enc(id)}/steps/${n}/dispute`, { message }),
  openEscalation: (id, eid) =>
    request<Escalation>('POST', `/sessions/${enc(id)}/escalations/${enc(eid)}/open`),
  sendEscalation: (id, eid) => request<Escalation>('POST', `/sessions/${enc(id)}/escalations/${enc(eid)}/send`),
  taInbox: () => request<TaInbox>('GET', '/ta/escalations'),
  taEscalation: (eid) => request<TaEscalationDetail>('GET', `/ta/escalations/${enc(eid)}`),
  taOverride: (eid, note) =>
    request<TaEscalationDetail>('POST', `/ta/escalations/${enc(eid)}/override`, {
      note: note.trim() || DEFAULT_APPROVE_NOTE,
    }),
  // PROPOSED endpoint (docs/api.md): an older backend answers 404/405 for the route itself.
  async taDeny(eid, note, hint) {
    const h = hint?.trim()
    try {
      return await request<TaEscalationDetail>('POST', `/ta/escalations/${enc(eid)}/deny`, h ? { note, hint: h } : { note })
    } catch (e) {
      if (e instanceof ApiError && (e.status === 405 || (e.status === 404 && e.detail === 'Not Found'))) {
        throw new ApiError(e.status, DENY_UNAVAILABLE)
      }
      throw e
    }
  },
  getLog: (id) => request<RunLog>('GET', `/sessions/${enc(id)}/log`),
  getPatterns: (studentId = 'local') => request<Patterns>('GET', `/students/${enc(studentId)}/patterns`),
  health: () => request<Health>('GET', '/health'),
}

