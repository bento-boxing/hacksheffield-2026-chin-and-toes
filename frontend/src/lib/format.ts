// Display helpers. Pure functions: no React.

/** ASCII comparison operators → maths symbols: "n >= 3" → "n ≥ 3", "x != 0" → "x ≠ 0". */
export function prettyMath(text: string): string {
  return text.replace(/>=/g, '≥').replace(/<=/g, '≤').replace(/!=/g, '≠')
}

/** A list of conditions for prose: ["n >= 3", "x != 0"] → "n ≥ 3 and x ≠ 0". */
export function joinConditions(conds: string[]): string {
  const pretty = conds.map(prettyMath)
  if (pretty.length <= 1) return pretty.join('')
  return `${pretty.slice(0, -1).join(', ')} and ${pretty[pretty.length - 1]}`
}

/** Seconds → "0.3 s", "42 s", "1 min 20 s", "2 min", "1 h 5 min". */
export function formatSeconds(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '0 s'
  if (seconds < 10 && !Number.isInteger(seconds)) {
    const r = Math.round(seconds * 10) / 10
    return `${r} s`
  }
  const total = Math.round(seconds)
  if (total < 60) return `${total} s`
  if (total < 3600) {
    const m = Math.floor(total / 60)
    const s = total % 60
    return s === 0 ? `${m} min` : `${m} min ${s} s`
  }
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  return m === 0 ? `${h} h` : `${h} h ${m} min`
}

/** An ISO time relative to now: "just now", "5 min ago", "3 h ago", "yesterday", "4 days ago". */
export function relativeTime(iso: string, now: number = Date.now()): string {
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return ''
  const diff = Math.round((now - t) / 1000)
  if (diff < 45) return 'just now'
  if (diff < 90) return '1 min ago'
  if (diff < 3600) return `${Math.round(diff / 60)} min ago`
  if (diff < 86400) return `${Math.round(diff / 3600)} h ago`
  const days = Math.round(diff / 86400)
  if (days === 1) return 'yesterday'
  if (days < 30) return `${days} days ago`
  return new Date(t).toLocaleDateString()
}

/** "2nd", "3rd", "11th". */
export function ordinal(n: number): string {
  const mod100 = n % 100
  if (mod100 >= 11 && mod100 <= 13) return `${n}th`
  return `${n}${['th', 'st', 'nd', 'rd'][n % 10] ?? 'th'}`
}

/** "1 line" / "3 lines". */
export function plural(n: number, word: string, many = `${word}s`): string {
  return `${n} ${n === 1 ? word : many}`
}
