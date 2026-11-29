// Route #/s/:id: loads the session and picks the screen from its state.
//   reading / formalising / checking → Progress; awaiting_confirmation / failed → Confirm; done → Results.
import ConfirmScreen from './ConfirmScreen.tsx'
import ProgressScreen from './ProgressScreen.tsx'
import ResultsScreen from './ResultsScreen.tsx'
import ErrorBanner from '../components/ErrorBanner.tsx'
import Spinner from '../components/Spinner.tsx'
import { useSession } from '../hooks/useSession.ts'
import { href, paths } from '../router.ts'

export interface SessionRouteProps {
  /** The session id from the route. */
  id: string
}

export default function SessionRoute({ id }: SessionRouteProps) {
  const { session, loading, error, events, replace, mergeEscalation, refresh } = useSession(id)

  if (!session) {
    if (loading) {
      return (
        <section className="screen center">
          <Spinner size="large" label="Loading your proof…" />
        </section>
      )
    }
    return (
      <section className="screen stack">
        <ErrorBanner error={error} onRetry={() => void refresh()} />
        <div className="row">
          <a className="btn" href={href(paths.start())}>
            Start a new proof
          </a>
        </div>
      </section>
    )
  }

  const banner = error ? <ErrorBanner error={error} onRetry={() => void refresh()} /> : null

  switch (session.state) {
    case 'reading':
    case 'formalising':
    case 'checking':
      return (
        <>
          {banner}
          <ProgressScreen session={session} events={events} />
        </>
      )
    case 'awaiting_confirmation':
    case 'failed':
      return (
        <>
          {banner}
          {/* keyed so a new run's lines (e.g. after reading) reset the editor */}
          <ConfirmScreen
            key={`${session.session_id}:${session.state}:${session.updated_at}`}
            session={session}
            onSession={replace}
          />
        </>
      )
    case 'done':
      return (
        <>
          {banner}
          <ResultsScreen session={session} onSession={replace} onEscalation={mergeEscalation} refresh={refresh} />
        </>
      )
  }
}
