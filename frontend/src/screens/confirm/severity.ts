// How urgently the confirm screen asks the student to look at a line. Pure: no React.
//
//   red     the reader could not make sense of the line (it set `unreadable`, left the line empty, or wrote its
//           "[?]" placeholder in it) and the student has not edited it yet. Blocks "Check my proof".
//   empty   a blank line the student made or emptied themselves. Also blocks, but is not the reader's fault.
//   amber   the reader flagged the line (`flag`) and the student has neither edited it nor said it looks right.
//   checked a flagged or red line the student has since edited or accepted.
//   ok      nothing to say.

/** The reader's placeholder for a part of a line it could not read (backend/margin/vision.py, DOUBT). */
export const READER_DOUBT = '[?]'

export type Severity = 'red' | 'empty' | 'amber' | 'checked' | 'ok'

export interface SeverityLine {
  text: string
  /** The reader's flag (why it is unsure), or null. */
  flag: string | null
  /** The reader's own `unreadable` for this line. */
  unreadable: boolean
}

export interface SeverityState {
  /** The student changed the text from what the reader gave (a line the student added counts as edited). */
  edited: boolean
  /** The student pressed "Looks right" on a flagged line. */
  acknowledged?: boolean
}

export function lineSeverity(line: SeverityLine, { edited, acknowledged = false }: SeverityState): Severity {
  const blank = line.text.trim() === ''
  if (!edited && (line.unreadable || blank || line.text.includes(READER_DOUBT))) return 'red'
  if (blank) return 'empty'
  if (line.flag || line.unreadable) {
    return edited || acknowledged ? 'checked' : 'amber'
  }
  return 'ok'
}

/** Red and empty lines must be fixed (or deleted) before the lines can be checked. */
export function blocksCheck(severity: Severity): boolean {
  return severity === 'red' || severity === 'empty'
}
