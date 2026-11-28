import { useEffect, useState } from 'react'
import { checkProof, type CheckResponse } from './api.ts'

// Placeholder: shows the raw result of one check, to prove the mock/backend wiring works.
export default function App() {
  const [result, setResult] = useState<CheckResponse | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    checkProof().then(setResult, (e: unknown) => setError(String(e)))
  }, [])

  return (
    <main>
      <h1>margin</h1>
      {error && <p>{error}</p>}
      {result && (
        <ol>
          {result.steps.map((s) => (
            <li key={s.step}>
              {s.student_line} <strong>[{s.status}]</strong>
              {s.reason && <div>{s.reason}</div>}
            </li>
          ))}
        </ol>
      )}
    </main>
  )
}
