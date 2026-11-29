// The one API object the UI uses. VITE_USE_MOCKS=true (frontend/.env) → scripted mock backend.
import { httpApi } from './http.ts'
import { mockApi } from './mock.ts'
import type {
  ConfirmedLine,
  Escalation,
  EscalationEdit,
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
  /** POST /sessions/{id}/escalations/{eid}/open: writes the draft. */
  openEscalation(id: string, eid: string): Promise<Escalation>
  /** PUT /sessions/{id}/escalations/{eid}: save edits. 409 before open or after send. */
  updateEscalation(id: string, eid: string, edit: EscalationEdit): Promise<Escalation>
  /** POST /sessions/{id}/escalations/{eid}/send: → mailto + eml. 409 before open. */
  sendEscalation(id: string, eid: string, to?: string): Promise<Escalation>
  /** GET /ta/escalations */
  taInbox(): Promise<TaInbox>
  /** GET /ta/escalations/{eid} */
  taEscalation(eid: string): Promise<TaEscalationDetail>
  /** POST /ta/escalations/{eid}/override: empty note → 400. */
  taOverride(eid: string, note: string): Promise<TaEscalationDetail>
  /** GET /sessions/{id}/log */
  getLog(id: string): Promise<RunLog>
  /** GET /students/{student_id}/patterns (student id defaults to "local") */
  getPatterns(studentId?: string): Promise<Patterns>
  /** GET /health */
  health(): Promise<Health>
}

export const USE_MOCKS = import.meta.env.VITE_USE_MOCKS === 'true'

export const api: MarginApi = USE_MOCKS ? mockApi : httpApi

export { ApiError, isApiError, errorDetail, BACKEND_URL } from './http.ts'
