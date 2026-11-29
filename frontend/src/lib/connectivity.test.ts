// The send queue: Confirm send while offline waits on the laptop; back online, the queue is replayed in order.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/http.ts'
import type { Escalation } from '../api/types.ts'
import {
  confirmSend,
  flushQueue,
  getConnectivity,
  onQueueEvent,
  removeFromQueue,
  resetConnectivityForTests,
  setForcedOffline,
  type QueueEvent,
} from './connectivity.ts'

function esc(id: string, step: number, status: Escalation['status'] = 'offered'): Escalation {
  return {
    id,
    session_id: 's-1',
    step,
    trigger: 'hints_exhausted',
    status,
    student_message: '',
    ta_note: null,
    created_at: '2026-11-29T09:00:00Z',
    updated_at: '2026-11-29T09:00:00Z',
  } as Escalation
}

function fakeClient() {
  return {
    openEscalation: vi.fn(async (_id: string, eid: string) => esc(eid, 0, 'opened')),
    sendEscalation: vi.fn(async (_id: string, eid: string) => esc(eid, 0, 'sent')),
  }
}

function collect(): QueueEvent[] {
  const events: QueueEvent[] = []
  onQueueEvent((ev) => events.push(ev))
  return events
}

beforeEach(() => resetConnectivityForTests(true))

describe('confirmSend', () => {
  it('online: opens then sends, and queues nothing', async () => {
    const client = fakeClient()
    const r = await confirmSend('s-1', esc('e-1', 5), { client })
    expect(r).toMatchObject({ queued: false, escalation: { status: 'sent' } })
    expect(client.openEscalation).toHaveBeenCalledWith('s-1', 'e-1')
    expect(client.sendEscalation).toHaveBeenCalledWith('s-1', 'e-1')
    expect(getConnectivity().queue).toEqual([])
  })

  it('online: an already opened escalation is only sent', async () => {
    const client = fakeClient()
    await confirmSend('s-1', esc('e-1', 5, 'opened'), { client })
    expect(client.openEscalation).not.toHaveBeenCalled()
    expect(client.sendEscalation).toHaveBeenCalledOnce()
  })

  it('offline: enqueues once and calls no API', async () => {
    setForcedOffline(true)
    expect(getConnectivity().online).toBe(false)
    const client = fakeClient()
    expect(await confirmSend('s-1', esc('e-1', 5), { client })).toEqual({ queued: true })
    await confirmSend('s-1', esc('e-1', 5), { client })
    expect(client.openEscalation).not.toHaveBeenCalled()
    expect(client.sendEscalation).not.toHaveBeenCalled()
    expect(getConnectivity().queue).toMatchObject([{ sessionId: 's-1', eid: 'e-1', step: 5, needsOpen: true }])
  })

  it("Don't send removes a waiting question", async () => {
    setForcedOffline(true)
    await confirmSend('s-1', esc('e-1', 5), { client: fakeClient() })
    removeFromQueue('e-1')
    expect(getConnectivity().queue).toEqual([])
  })
})

describe('flushQueue', () => {
  async function queueTwo() {
    setForcedOffline(true)
    await confirmSend('s-1', esc('e-1', 5), { client: fakeClient() })
    await confirmSend('s-1', esc('e-2', 7, 'opened'), { client: fakeClient() })
  }

  it('does nothing while offline', async () => {
    await queueTwo()
    const client = fakeClient()
    await flushQueue(client)
    expect(client.sendEscalation).not.toHaveBeenCalled()
    expect(getConnectivity().queue).toHaveLength(2)
  })

  it('back online: sends each in order (open only when needed) and empties the queue', async () => {
    await queueTwo()
    setForcedOffline(false)
    const events = collect()
    const client = fakeClient()
    await flushQueue(client)
    expect(client.openEscalation.mock.calls).toEqual([['s-1', 'e-1']])
    expect(client.sendEscalation.mock.calls).toEqual([
      ['s-1', 'e-1'],
      ['s-1', 'e-2'],
    ])
    expect(events.map((e) => [e.type, e.item.step])).toEqual([
      ['sent', 5],
      ['sent', 7],
    ])
    expect(getConnectivity().queue).toEqual([])
    expect(getConnectivity().flushing).toBe(false)
  })

  it('drops an item on 409 or 404 with its detail, and goes on', async () => {
    await queueTwo()
    setForcedOffline(false)
    const events = collect()
    const client = fakeClient()
    client.sendEscalation.mockImplementationOnce(async () => {
      throw new ApiError(409, 'This proof was re-checked.')
    })
    await flushQueue(client)
    expect(events[0]).toMatchObject({ type: 'dropped', detail: 'This proof was re-checked.', item: { eid: 'e-1' } })
    expect(events[1]).toMatchObject({ type: 'sent', item: { eid: 'e-2' } })
    expect(getConnectivity().queue).toEqual([])
  })

  it('keeps the item (and the rest) on a network error, and does not open twice next time', async () => {
    await queueTwo()
    setForcedOffline(false)
    const events = collect()
    const client = fakeClient()
    client.sendEscalation.mockImplementationOnce(async () => {
      throw new ApiError(0, "Can't reach margin on this laptop.")
    })
    await flushQueue(client)
    expect(events).toEqual([])
    expect(getConnectivity().queue.map((q) => [q.eid, q.needsOpen])).toEqual([
      ['e-1', false],
      ['e-2', false],
    ])

    await flushQueue(client)
    expect(client.openEscalation).toHaveBeenCalledOnce()
    expect(getConnectivity().queue).toEqual([])
  })
})
