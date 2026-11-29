// The shell: header (with the connection pill and the unread badges), route switch, toasts, the send queue
// runner, and the dev scenario bar (mocks only).
import { useState } from 'react'
import { USE_MOCKS } from './api/client.ts'
import ConnectivityPill from './components/ConnectivityPill.tsx'
import ScenarioBar from './components/ScenarioBar.tsx'
import SendQueueRunner from './components/SendQueueRunner.tsx'
import { ToastProvider } from './components/Toast.tsx'
import { useBadges, useHeaderBadgePolling } from './hooks/useHeaderBadges.ts'
import { unseenReplies } from './lib/badges.ts'
import { getLastSessionId, href, paths, useRoute, type Route } from './router.ts'
import LogScreen from './screens/LogScreen.tsx'
import SessionRoute from './screens/SessionRoute.tsx'
import StartScreen from './screens/StartScreen.tsx'
import TaEscalationScreen from './screens/TaEscalationScreen.tsx'
import TaInboxScreen from './screens/TaInboxScreen.tsx'

function RouteView({ route }: { route: Route }) {
  switch (route.name) {
    case 'start':
      return <StartScreen />
    case 'session':
      return <SessionRoute id={route.id} />
    case 'log':
      return <LogScreen sessionId={route.id} />
    case 'ta':
      return <TaInboxScreen />
    case 'taEscalation':
      return <TaEscalationScreen eid={route.eid} />
  }
}

function routeKey(route: Route): string {
  switch (route.name) {
    case 'session':
    case 'log':
      return `${route.name}:${route.id}`
    case 'taEscalation':
      return `${route.name}:${route.eid}`
    default:
      return route.name
  }
}

export default function App() {
  return (
    <ToastProvider>
      <Shell />
    </ToastProvider>
  )
}

function Shell() {
  const route = useRoute()
  const [jumps, setJumps] = useState(0)
  const isTa = route.name === 'ta' || route.name === 'taEscalation'
  const routeSession = route.name === 'session' || route.name === 'log' ? route.id : null
  const lastSessionId = routeSession ?? getLastSessionId()
  const onLastSessionPage = route.name === 'session' && route.id === lastSessionId
  useHeaderBadgePolling(lastSessionId, onLastSessionPage)
  const badges = useBadges()
  const unseen = unseenReplies(badges, lastSessionId)
  const taOpen = badges.taOpen ?? 0

  return (
    <>
      <SendQueueRunner />
      <div className="app">
        <header className="app-header">
          <a className="logo" href={href(paths.start())} aria-label="Proofread: start">
            Proofread
          </a>
          <nav className="app-nav">
            {lastSessionId && (
              <a
                className={`nav-link${onLastSessionPage ? ' active' : ''}`}
                href={href(paths.session(lastSessionId))}
                aria-label={unseen > 0 ? `Your proof, ${unseen} new ${unseen === 1 ? 'reply' : 'replies'}` : undefined}
              >
                Your proof
                {unseen > 0 && (
                  <span className="nav-badge" aria-hidden="true">
                    {unseen} new
                  </span>
                )}
              </a>
            )}
            <a className={`nav-link${route.name === 'start' ? ' active' : ''}`} href={href(paths.start())}>
              New proof
            </a>
            <a
              className={`nav-link${isTa ? ' active' : ''}`}
              href={href(paths.ta())}
              aria-label={taOpen > 0 ? `TA inbox, ${taOpen} open` : undefined}
            >
              TA inbox
              {taOpen > 0 && (
                <span className="nav-badge" aria-hidden="true">
                  {taOpen}
                </span>
              )}
            </a>
            <ConnectivityPill />
          </nav>
        </header>
        {USE_MOCKS && <ScenarioBar onJump={() => setJumps((n) => n + 1)} />}
        <main className="app-main">
          <RouteView key={`${routeKey(route)}#${jumps}`} route={route} />
        </main>
      </div>
    </>
  )
}
