// The one API object the UI uses. VITE_USE_MOCKS=true (frontend/.env) → scripted mock backend.
import { httpApi } from './http.ts'
import { mockApi } from './mock.ts'
import type {
  ConfirmedLine,
  Escalation,
  Health,
  Patterns,
  RunLog,
  Session,
  SessionInput,
  TaEscalationDetail,
  TaInbox,
  TypedSessionInput,
} from './types.ts'

export interface MarginApi {
  /** POST /sessions (multipart). → Session in state `reading`. */
  createSessionPhoto(files: File[], input: SessionInput): Promise<Session>
  /** POST /sessions (JSON). → Session in state `awaiting_confirmation`. */
  createSessionTyped(input: TypedSessionInput): Promise<Session>
  /** GET /sessions/{id} */
  getSession(id: string): Promise<Session>
  /** POST /sessions/{id}/lines: the confirm checkpoint, starts the check. → Session `formalising`. */
  confirmLines(id: string, lines: ConfirmedLine[]): Promise<Session>
  /** POST /sessions/{id}/steps/{n}/hint: reveal the next hint. 409 after three. */
  hint(id: string, step: number): Promise<Session>
  /** POST /sessions/{id}/steps/{n}/stuck: may add an offer, or answer with `notice`. */
  stuck(id: string, step: number): Promise<Session>
  /** POST /sessions/{id}/steps/{n}/dispute: "I think this line is right". Adds an offer. */
  dispute(id: string, step: number, message: string): Promise<Session>
  /** POST /sessions/{id}/escalations/{eid}/open: first half of "Confirm send" (the backend needs open before send). */
  openEscalation(id: string, eid: string): Promise<Escalation>
  /** POST /sessions/{id}/escalations/{eid}/send: puts the line in the TA's inbox. 409 before open. */
  sendEscalation(id: string, eid: string): Promise<Escalation>
  /** GET /ta/escalations */
  taInbox(): Promise<TaInbox>
  /** GET /ta/escalations/{eid} */
  taEscalation(eid: string): Promise<TaEscalationDetail>
  /**
   * POST /ta/escalations/{eid}/override. The note is optional for the TA: an empty one is sent as
   * DEFAULT_APPROVE_NOTE, because the current backend answers 400 to an empty note (see docs/api.md).
   */
  taOverride(eid: string, note: string): Promise<TaEscalationDetail>
  /**
   * POST /ta/escalations/{eid}/deny: the verdict stands. PROPOSED in docs/api.md. `note` (why) is required
   * (empty → 400); `hint` (something for the student to think about) is optional and omitted when empty.
   */
  taDeny(eid: string, note: string, hint?: string): Promise<TaEscalationDetail>
  /** GET /sessions/{id}/log */
  getLog(id: string): Promise<RunLog>
  /** GET /students/{student_id}/patterns (student id defaults to "local") */
  getPatterns(studentId?: string): Promise<Patterns>
  /** GET /health */
  health(): Promise<Health>
}

export const USE_MOCKS = import.meta.env.VITE_USE_MOCKS === 'true'

export const api: MarginApi = USE_MOCKS ? mockApi : httpApi

export { ApiError, isApiError, errorDetail, BACKEND_URL, DEFAULT_APPROVE_NOTE } from './http.ts'
