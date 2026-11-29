// The shell: header, route switch, toasts, and the dev scenario bar (mocks only).
import { useState } from 'react'
import { USE_MOCKS } from './api/client.ts'
import ScenarioBar from './components/ScenarioBar.tsx'
import { ToastProvider } from './components/Toast.tsx'
import { href, paths, useRoute, type Route } from './router.ts'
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
  const route = useRoute()
  const [jumps, setJumps] = useState(0)
  const isTa = route.name === 'ta' || route.name === 'taEscalation'

  return (
    <ToastProvider>
      <div className="app">
        <header className="app-header">
          <a className="logo" href={href(paths.start())} aria-label="margin: start">
            margin
          </a>
          <nav className="app-nav">
            <a className={`nav-link${route.name === 'start' ? ' active' : ''}`} href={href(paths.start())}>
              New proof
            </a>
            <a className={`nav-link${isTa ? ' active' : ''}`} href={href(paths.ta())}>
              TA inbox
            </a>
          </nav>
        </header>
        {USE_MOCKS && <ScenarioBar onJump={() => setJumps((n) => n + 1)} />}
        <main className="app-main">
          <RouteView key={`${routeKey(route)}#${jumps}`} route={route} />
        </main>
      </div>
    </ToastProvider>
  )
}
