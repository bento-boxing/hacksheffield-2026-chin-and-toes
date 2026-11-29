// Dev only (VITE_USE_MOCKS=true): jump the mock backend to any state of the demo story in one click.
import { mockScenarios, type MockScenario } from '../api/mock.ts'
import { resetBadges } from '../lib/badges.ts'
import { clearSendQueue } from '../lib/connectivity.ts'
import { navigate, paths } from '../router.ts'

export interface ScenarioBarProps {
  /** Called after a jump, so the app can remount the route (the hash may not change). */
  onJump: () => void
}

const LABELS: Record<MockScenario, string> = {
  reading: 'Reading',
  confirm: 'Confirm',
  confirm_messy: 'Confirm (messy)',
  checking: 'Checking',
  done: 'Done',
  failed: 'Failed',
  no_model: 'No model',
  resumed: 'Resumed',
  fixed: 'Fixed',
}

export default function ScenarioBar({ onJump }: ScenarioBarProps) {
  // A jump starts the story again (mock escalation ids repeat): forget queued sends and seen replies too.
  const go = (name: MockScenario) => {
    clearSendQueue()
    navigate(paths.session(mockScenarios.go(name)))
    resetBadges()
    onJump()
  }
  return (
    <nav className="scenario-bar" aria-label="Mock scenarios (dev only)">
      <span className="scenario-title">Mock</span>
      {mockScenarios.list.map((name) => (
        <button key={name} type="button" className="scenario-btn" onClick={() => go(name)}>
          {LABELS[name]}
        </button>
      ))}
      <button
        type="button"
        className="scenario-btn"
        onClick={() => {
          navigate(paths.ta())
          onJump()
        }}
      >
        TA inbox
      </button>
      <button
        type="button"
        className="scenario-btn scenario-reset"
        onClick={() => {
          mockScenarios.reset()
          clearSendQueue()
          navigate(paths.start())
          resetBadges()
          onJump()
        }}
      >
        Reset
      </button>
    </nav>
  )
}
