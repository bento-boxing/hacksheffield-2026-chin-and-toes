// The demo question (FC2 Week 3, Q1 iii), for "use the example" on the start screen.
// The same text as frontend/mocks/api/get_session_done.json.

export const DEMO_CONTEXT = 'T(1) = 1, T(n) = T(⌈n/3⌉) + 1'
export const DEMO_CLAIM = 'T(n) ≤ 2 log₂ n for all n ≥ 2'

/** The 8 lines of the demo proof (line 5 uses the hypothesis outside its range). */
export const DEMO_LINES: readonly string[] = [
  'Base case n = 2: T(2) = T(⌈2/3⌉) + 1 = T(1) + 1 = 2 = 2 log₂ 2.',
  'Let n ≥ 2 and assume T(k) ≤ 2 log₂ k for all 2 ≤ k ≤ n.',
  'Then T(n+1) = T(⌈(n+1)/3⌉) + 1.',
  'Put k = ⌈(n+1)/3⌉. Then k ≤ n.',
  'By the induction hypothesis, T(k) ≤ 2 log₂ k.',
  'Since k ≤ (n+3)/3, T(n+1) ≤ 2 log₂((n+3)/3) + 1.',
  '2 log₂((n+3)/3) + 1 = 2 log₂(√2 (n+3)/3) ≤ 2 log₂(n+1), because √2 (n+3) ≤ 3(n+1).',
  'So T(n+1) ≤ 2 log₂(n+1), which completes the induction.',
]

/** The corrected 9-line proof (get_session_fixed.json): every line holds. Typed exactly, it is golden. */
export const FIXED_LINES: readonly string[] = [
  'Base case n = 2: T(2) = T(⌈2/3⌉) + 1 = T(1) + 1 = 2 = 2 log₂ 2.',
  'Base case n = 3: T(3) = T(⌈3/3⌉) + 1 = T(1) + 1 = 2 ≤ 2 log₂ 3.',
  'Let n ≥ 3 and assume T(k) ≤ 2 log₂ k for all 2 ≤ k ≤ n.',
  'Then T(n+1) = T(⌈(n+1)/3⌉) + 1.',
  'Put k = ⌈(n+1)/3⌉. Then 2 ≤ k ≤ n.',
  'By the induction hypothesis, T(k) ≤ 2 log₂ k.',
  'Since k ≤ (n+3)/3, T(n+1) ≤ 2 log₂((n+3)/3) + 1.',
  '2 log₂((n+3)/3) + 1 = 2 log₂(√2 (n+3)/3) ≤ 2 log₂(n+1), because √2 (n+3) ≤ 3(n+1).',
  'So T(n+1) ≤ 2 log₂(n+1), which completes the induction.',
]

// The question for the photographed proof in the demo (the sum of the first n odd numbers): "use the example"
// on the photo tab. Its lines are handwritten, so only the question is filled in.
export const PHOTO_CONTEXT = 'T(1) = 1, T(n+1) = T(n) + 2n + 1'
export const PHOTO_CLAIM = 'T(n) = n² for all n ≥ 1'
export const PHOTO_TITLE = 'Sum of the first n odd numbers'
