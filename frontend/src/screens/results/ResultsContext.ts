// Lets a StepRow ask the Results screen to open the line editor ("retype this line"), and lets the escalation
// components refetch the session after a 409 (the state moved on), without new props.
import { createContext, useContext } from 'react'

export interface ResultsActions {
  /** Open "Edit and re-check". */
  startEdit: () => void
  /** GET the session again (e.g. after a 409 from an escalation call). */
  refresh: () => void
}

export const ResultsContext = createContext<ResultsActions | null>(null)

export function useResultsActions(): ResultsActions | null {
  return useContext(ResultsContext)
}
