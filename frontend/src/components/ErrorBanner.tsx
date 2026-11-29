// A calm error banner. Takes an ApiError, a string, or null (renders nothing).
import { ApiError } from '../api/http.ts'

export interface ErrorBannerProps {
  error: ApiError | string | null | undefined
  /** Shows a "Try again" button. */
  onRetry?: () => void
  /** Shows a close button. */
  onDismiss?: () => void
  /** 'error' (default) or 'warning' (e.g. session.message on a failed session). */
  tone?: 'error' | 'warning'
}

export default function ErrorBanner({ error, onRetry, onDismiss, tone = 'error' }: ErrorBannerProps) {
  if (!error) return null
  const message = typeof error === 'string' ? error : error.detail
  const offline = error instanceof ApiError && error.status === 0
  return (
    <div className={`banner banner-${tone}`} role="alert">
      <span className="banner-icon" aria-hidden="true">
        {tone === 'warning' ? '!' : '✗'}
      </span>
      <div className="banner-body">
        <p className="banner-message">{message}</p>
        {offline && <p className="banner-sub">Check that the margin backend is running, then try again.</p>}
      </div>
      {onRetry && (
        <button type="button" className="btn btn-small" onClick={onRetry}>
          Try again
        </button>
      )}
      {onDismiss && (
        <button type="button" className="banner-close" aria-label="Dismiss" onClick={onDismiss}>
          ×
        </button>
      )}
    </div>
  )
}
