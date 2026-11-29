// Busy/error state for one button. Errors are ApiError.detail (safe to show as is).
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, errorDetail } from '../api/http.ts'
import { useToast } from '../components/Toast.tsx'

export interface AsyncActionOptions {
  /** Also show the error as a toast (default false: show `error` next to the button instead). */
  toastErrors?: boolean
  /** Called on a 409 ("not allowed right now": the state probably moved on), e.g. to refetch the session. */
  onConflict?: (error: ApiError) => void
}

export interface AsyncAction {
  busy: boolean
  /** The last error's detail, or null. Cleared when run() starts. */
  error: string | null
  /** The last error's HTTP status (0 = backend unreachable), or null. */
  status: number | null
  /** Run fn; resolves to its result, or undefined if it threw (the error is in `error`). Ignored while busy. */
  run: <T>(fn: () => Promise<T>) => Promise<T | undefined>
  clearError: () => void
}

export function useAsyncAction(options: AsyncActionOptions = {}): AsyncAction {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [status, setStatus] = useState<number | null>(null)
  const busyRef = useRef(false)
  const toast = useToast()
  const opts = useRef(options)
  useEffect(() => {
    opts.current = options
  })

  const run = useCallback(
    async <T,>(fn: () => Promise<T>): Promise<T | undefined> => {
      if (busyRef.current) return undefined
      busyRef.current = true
      setBusy(true)
      setError(null)
      setStatus(null)
      try {
        return await fn()
      } catch (e) {
        const detail = errorDetail(e)
        setError(detail)
        setStatus(e instanceof ApiError ? e.status : null)
        if (opts.current.toastErrors) toast.show(detail, { kind: 'error' })
        if (e instanceof ApiError && e.status === 409) opts.current.onConflict?.(e)
        return undefined
      } finally {
        busyRef.current = false
        setBusy(false)
      }
    },
    [toast],
  )

  const clearError = useCallback(() => {
    setError(null)
    setStatus(null)
  }, [])

  return { busy, error, status, run, clearError }
}
