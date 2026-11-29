// The header's connection pill: "● Online" / "○ Offline · N waiting to send" / "○ Offline". Clicking it toggles
// the demo switch "Simulate offline" (the demo runs on one laptop). Shape and words carry the state, not only colour.
import { useConnectivity } from '../hooks/useConnectivity.ts'
import { setForcedOffline } from '../lib/connectivity.ts'

const EXPLAIN = 'Demo: simulate losing the connection. Checking still works offline.'

export default function ConnectivityPill() {
  const { online, forcedOffline, queue } = useConnectivity()
  const waiting = queue.length
  const text = online ? 'Online' : waiting > 0 ? `Offline · ${waiting} waiting to send` : 'Offline'
  const tone = online ? 'online' : waiting > 0 ? 'waiting' : 'offline'
  const hint = forcedOffline ? 'Demo: the connection is simulated as lost. Click to reconnect.' : EXPLAIN
  return (
    <button
      type="button"
      className={`conn-pill conn-pill-${tone}`}
      aria-pressed={forcedOffline}
      aria-label={`${text}. ${hint}`}
      title={hint}
      onClick={() => setForcedOffline(!forcedOffline)}
    >
      <span className="conn-pill-dot" aria-hidden="true">
        {online ? '●' : '○'}
      </span>
      {text}
    </button>
  )
}
