// Types mirror docs/api.md. Change both together.

export type StepStatus =
  | 'verified'
  | 'false'
  | 'missing_condition'
  | 'not_justified'
  | 'unreadable'
  | 'translation_failed'
  | 'assumption'

export interface StepResult {
  step: number
  student_line: string
  readback: string
  status: StepStatus
  reason: string
  counterexample: string | null
  passes_with: string | null
  hints: string[]
}

export interface CheckResponse {
  steps: StepResult[]
}

// Set in frontend/.env. Override locally in frontend/.env.local, or per run: VITE_USE_MOCKS=false pnpm dev
const USE_MOCKS = import.meta.env.VITE_USE_MOCKS === 'true'
const BACKEND_URL = 'http://localhost:8000'

export async function checkProof(): Promise<CheckResponse> {
  if (USE_MOCKS) {
    const mock = await import('../mocks/week3_proof.json')
    return mock.default as CheckResponse
  }
  const res = await fetch(`${BACKEND_URL}/check`, { method: 'POST' })
  if (!res.ok) throw new Error(`POST /check failed: ${res.status} ${await res.text()}`)
  return res.json()
}
