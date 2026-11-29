// Route #/s/:id/log: the observability panel on its own page.
import ObservabilityPanel from '../components/ObservabilityPanel.tsx'
import { href, paths } from '../router.ts'

export interface LogScreenProps {
  /** The session id from the route. */
  sessionId: string
}

export default function LogScreen({ sessionId }: LogScreenProps) {
  return (
    <section className="screen stack">
      <a href={href(paths.session(sessionId))}>← Back to the proof</a>
      <ObservabilityPanel sessionId={sessionId} />
    </section>
  )
}
