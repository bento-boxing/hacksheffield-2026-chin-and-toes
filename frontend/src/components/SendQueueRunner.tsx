// Renders nothing. Sends the questions waiting on this laptop as soon as the connection is back (and retries every
// 10 s while some are left), toasts what happened, and refreshes the TA inbox badge after any send.
import { useEffect } from 'react'
import { useConnectivity } from '../hooks/useConnectivity.ts'
import { refreshTaInbox } from '../lib/badges.ts'
import { flushQueue, onQueueEvent } from '../lib/connectivity.ts'
import { useToast } from './Toast.tsx'

const RETRY_MS = 10_000

export default function SendQueueRunner() {
  const toast = useToast()
  const { online, queue } = useConnectivity()
  const waiting = queue.length

  useEffect(
    () =>
      onQueueEvent((ev) => {
        void refreshTaInbox()
        if (ev.type === 'sent' && ev.fromQueue) {
          toast.show(`Sent your question about line ${ev.item.step} to your TA.`, { kind: 'success' })
        } else if (ev.type === 'dropped') {
          toast.show(`Your question about line ${ev.item.step} was not sent: ${ev.detail}`, { kind: 'error' })
        }
      }),
    [toast],
  )

  useEffect(() => {
    if (!online || waiting === 0) return
    void flushQueue()
    const timer = setInterval(() => void flushQueue(), RETRY_MS)
    return () => clearInterval(timer)
  }, [online, waiting])

  return null
}
