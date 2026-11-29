// Toasts: short messages at the bottom of the screen. Wrap the app in <ToastProvider>; call useToast().show().
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'

export type ToastKind = 'info' | 'success' | 'error'

export interface ToastOptions {
  kind?: ToastKind
  /** One action button, e.g. { label: 'Go to line 5', onClick: () => ... }. */
  action?: { label: string; onClick: () => void }
  /** Milliseconds before it hides; 0 = stays until dismissed. Default 6000 (errors 9000). */
  timeout?: number
}

interface ToastItem extends ToastOptions {
  id: number
  message: string
}

export interface ToastApi {
  show: (message: string, options?: ToastOptions) => number
  dismiss: (id: number) => void
}

const noop: ToastApi = { show: () => 0, dismiss: () => {} }
const ToastContext = createContext<ToastApi>(noop)

export function useToast(): ToastApi {
  return useContext(ToastContext)
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([])
  const nextId = useRef(1)

  // A toast belongs to the screen that raised it (its action often scrolls to a line there): clear on navigation.
  useEffect(() => {
    const clear = () => setItems([])
    window.addEventListener('hashchange', clear)
    return () => window.removeEventListener('hashchange', clear)
  }, [])

  const dismiss = useCallback((id: number) => setItems((list) => list.filter((t) => t.id !== id)), [])

  const show = useCallback(
    (message: string, options: ToastOptions = {}) => {
      const id = nextId.current++
      setItems((list) => [...list.slice(-3), { id, message, ...options }])
      const timeout = options.timeout ?? (options.kind === 'error' ? 9000 : 6000)
      if (timeout > 0) setTimeout(() => dismiss(id), timeout)
      return id
    },
    [dismiss],
  )

  const value = useMemo(() => ({ show, dismiss }), [show, dismiss])

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div className="toast-stack" role="status" aria-live="polite">
        {items.map((t) => (
          <div key={t.id} className={`toast toast-${t.kind ?? 'info'}`}>
            <span className="toast-message">{t.message}</span>
            {t.action && (
              <button
                type="button"
                className="btn btn-small btn-ghost"
                onClick={() => {
                  t.action!.onClick()
                  dismiss(t.id)
                }}
              >
                {t.action.label}
              </button>
            )}
            <button type="button" className="toast-close" aria-label="Dismiss" onClick={() => dismiss(t.id)}>
              ×
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  )
}
