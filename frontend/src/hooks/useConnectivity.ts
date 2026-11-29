// Connectivity and the send queue as React state (see lib/connectivity.ts).
import { useSyncExternalStore } from 'react'
import { getConnectivity, subscribeConnectivity, type ConnectivityState } from '../lib/connectivity.ts'

export function useConnectivity(): ConnectivityState {
  return useSyncExternalStore(subscribeConnectivity, getConnectivity, getConnectivity)
}
