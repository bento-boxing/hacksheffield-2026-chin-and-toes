// "Pattern spotted" + practice questions, from GET /students/{id}/patterns. Renders nothing unless a pattern is
// spotted; loads quietly (no spinner) and fails quietly (one small line).
import { useEffect, useState } from 'react'
import { api } from '../api/client.ts'
import type { Patterns } from '../api/types.ts'
import { plural } from '../lib/format.ts'
import '../styles/patterns.css'

export interface PatternCardProps {
  /** The student whose patterns to load (session.student_id; "local" by default on the backend). */
  studentId: string
}

/** The message already starts with "Pattern spotted:" and the card has that as its title. */
function body(message: string): string {
  const rest = message.replace(/^\s*pattern spotted:\s*/i, '')
  return rest.charAt(0).toUpperCase() + rest.slice(1)
}

export default function PatternCard({ studentId }: PatternCardProps) {
  const [data, setData] = useState<Patterns | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    // Mounted once per Results screen (the route is keyed by session id), so no reset is needed here.
    let live = true
    api.getPatterns(studentId).then(
      (p) => live && setData(p),
      () => live && setFailed(true),
    )
    return () => {
      live = false
    }
  }, [studentId])

  if (failed) return <p className="pattern-error faint small">Couldn't load your mistake patterns just now.</p>
  if (!data) return null
  const spotted = data.patterns.filter((p) => p.spotted)
  if (spotted.length === 0) return null

  return (
    <section className="pattern-card card stack-tight" aria-labelledby="pattern-card-title">
      <h3 id="pattern-card-title" className="pattern-title">
        <span className="pattern-icon" aria-hidden="true">
          ◎
        </span>
        Pattern spotted
      </h3>
      {spotted.map((p) => (
        <div key={p.mistake_type} className="pattern-item stack-tight">
          <p className="pattern-message">{body(p.message)}</p>
          <p className="pattern-meta small">
            <span className="pattern-label">{p.label}</span>
            <span className="pattern-count">seen {plural(p.count, 'time')}</span>
          </p>
          {p.practice_questions.length > 0 && (
            <div className="pattern-practice">
              <h4 className="pattern-practice-title">Try these</h4>
              <ol className="pattern-questions">
                {p.practice_questions.map((q, i) => (
                  <li key={i}>{q}</li>
                ))}
              </ol>
            </div>
          )}
        </div>
      ))}
      {data.hints_used_total > 0 && (
        <p className="pattern-hints faint small">
          You have asked for {plural(data.hints_used_total, 'hint')} so far
          {data.ladders_started > 0 && <> across {plural(data.ladders_started, 'line')}</>}.
        </p>
      )}
    </section>
  )
}
