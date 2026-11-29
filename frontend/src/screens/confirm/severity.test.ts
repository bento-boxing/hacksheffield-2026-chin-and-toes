import { describe, expect, it } from 'vitest'
import { blocksCheck, lineSeverity, type SeverityLine } from './severity.ts'

const line = (patch: Partial<SeverityLine> = {}): SeverityLine => ({
  text: 'Put k = ⌈(n+1)/3⌉. Then k ≤ n.',
  flag: null,
  unreadable: false,
  ...patch,
})

describe('lineSeverity', () => {
  it('is ok for a plain line, edited or not', () => {
    expect(lineSeverity(line(), { edited: false })).toBe('ok')
    expect(lineSeverity(line(), { edited: true })).toBe('ok')
  })

  it('is red when the reader marked the line unreadable, until the student edits it', () => {
    const l = line({ text: 'Pu+ k = [(n+1)/3]. Thn k ≤ n', unreadable: true })
    expect(lineSeverity(l, { edited: false })).toBe('red')
    expect(lineSeverity(l, { edited: false, acknowledged: true })).toBe('red')
    expect(lineSeverity(l, { edited: true })).toBe('checked')
  })

  it('is red for an empty reader line (a failed page) and for the reader’s [?] placeholder', () => {
    expect(lineSeverity(line({ text: '  ', flag: 'could not read this image' }), { edited: false })).toBe('red')
    expect(lineSeverity(line({ text: 'T(n) = [?] + 1', flag: 'x' }), { edited: false })).toBe('red')
    expect(lineSeverity(line({ text: 'T(n) = T(1) + 1', flag: 'x' }), { edited: true })).toBe('checked')
  })

  it('an edited line that is still blank stays blocking, as empty rather than red', () => {
    expect(lineSeverity(line({ text: '', unreadable: true }), { edited: true })).toBe('empty')
    expect(lineSeverity(line({ text: '' }), { edited: true })).toBe('empty')
  })

  it('is amber for a flagged line until edited or accepted', () => {
    const l = line({ flag: 'This says T(n), but the lines around it use T(n+1).' })
    expect(lineSeverity(l, { edited: false })).toBe('amber')
    expect(lineSeverity(l, { edited: false, acknowledged: true })).toBe('checked')
    expect(lineSeverity(l, { edited: true })).toBe('checked')
  })

  it('only red and empty block the check', () => {
    expect(['red', 'empty', 'amber', 'checked', 'ok'].map((s) => blocksCheck(s as never))).toEqual([
      true,
      true,
      false,
      false,
      false,
    ])
  })
})
