// What the proof establishes, from reaches_claim + proved_under:
// "Your proof reaches its goal, but only for n ≥ 3." Plus how many lines need work.
import type { CheckResult } from '../api/types.ts'
import { joinConditions, plural } from '../lib/format.ts'
import { isProblem, restsOn } from '../lib/status.ts'
import '../styles/results.css'

export interface SummaryBannerProps {
  /** The session's check result. */
  result: CheckResult
}

type Tone = 'good' | 'partial' | 'bad' | 'unknown'

const ICON: Record<Tone, string> = { good: '✓', partial: '!', bad: '✗', unknown: '?' }

export default function SummaryBanner({ result }: SummaryBannerProps) {
  const problems = result.steps.filter(isProblem).length
  const resting = result.steps.filter((s) => restsOn(s).length > 0).length
  const unchecked = result.steps.filter((s) => s.status === 'unreadable' || s.status === 'translation_failed').length
  const allClear = problems === 0 && resting === 0 && unchecked === 0

  let tone: Tone
  let headline: string
  if (result.reaches_claim === true) {
    if (result.proved_under.length > 0) {
      tone = 'partial'
      headline = `Your proof reaches its goal, but only for ${joinConditions(result.proved_under)}.`
    } else if (allClear) {
      tone = 'good'
      headline = 'Every line holds and the proof reaches its goal.'
    } else {
      tone = 'partial'
      headline = 'Your proof reaches its goal, but some lines need another look.'
    }
  } else if (result.reaches_claim === false) {
    tone = 'bad'
    headline = 'Your proof does not reach its goal yet.'
  } else {
    tone = 'unknown'
    headline = "We couldn't tell whether your proof reaches its goal."
  }

  const details: string[] = []
  if (problems > 0) details.push(`${plural(problems, 'line')} to work on`)
  if (resting > 0) details.push(`${plural(resting, 'line')} resting on ${problems === 1 ? 'it' : 'them'}`)
  if (unchecked > 0) details.push(`${plural(unchecked, 'line')} we couldn't check`)

  return (
    <div className={`card summary summary-${tone}`} role="status">
      <span className="summary-icon" aria-hidden="true">
        {ICON[tone]}
      </span>
      <div className="summary-body">
        <p className="summary-text">{headline}</p>
        {details.length > 0 ? (
          <p className="summary-sub">{capitalise(details.join(', '))}.</p>
        ) : (
          tone === 'good' && <p className="summary-sub">Nothing left to fix.</p>
        )}
      </div>
    </div>
  )
}

function capitalise(s: string): string {
  return s.charAt(0).toUpperCase() + s.slice(1)
}
