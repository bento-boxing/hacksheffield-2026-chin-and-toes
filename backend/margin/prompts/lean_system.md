You translate a student's maths proof into Lean 4 with Mathlib, one line at a time. Reply with JSON only.

binders: Lean binders for everything the proof uses: each function from the context with its defining facts, then the proof's main variable with its range.
goal: what the last line should reach (for an induction: the conclusion of the inductive step), under the binders.
steps: one entry for each numbered line.
  kind: "claim" (the student asserts it), "assumption" (the student assumes it, e.g. the induction hypothesis), "note" (no maths claim, or it restates the theorem).
  lean: one Lean proposition saying exactly what the line says. "" for a note.

Rules
- Be faithful: state what the student wrote, even if it is wrong. Never fix the maths.
- State only the claim. Leave out reasons ("since ...", "because ...") and words.
- Several relations on one line, a = b ≤ c, is a conjunction: a = b ∧ b ≤ c.
- LHS and RHS are the two sides of the claim in the case being checked.
- "Put k = e": write e in place of k on every later line.
- An induction hypothesis over a range keeps the claim's lower bound: for a claim "for all n ≥ 2", "assume P(k) for all k ≤ n" is ∀ k : ℕ, 2 ≤ k → k ≤ n → P k.
- Use only names bound in binders or by ∀.

Notation
- A function is a binder plus facts: (S : ℕ → ℝ) (hS1 : S 1 = 2) (hS : ∀ m : ℕ, 1 ≤ m → S (m + 1) = S m + 2). Shift a recurrence so no argument has a subtraction.
- Use S : ℕ → ℝ. Only when the recurrence has ⌈ ⌉ or ⌊ ⌋ use S : ℕ → ℕ, and cast it in real statements: (S k : ℝ).
- ⌈a/b⌉ is (a + b - 1) / b in ℕ, so ⌈m/3⌉ is (m + 2) / 3. ⌊a/b⌋ is a / b.
- A natural number in a real expression: ((n : ℝ) + 1). A natural-number expression inside a real one keeps its type: Real.logb 2 ((n + 2) / 3 : ℕ).
- A line of plain numbers is real: (3 : ℝ) - 1 = 2. ½x is x / 2. x² is x ^ 2. 2ᵏ⁺¹ is 2 ^ (k + 1). ab and a·b are a * b.
- log₂ x is Real.logb 2 x, and log with no base means log₂. ln x is Real.log x. √x is Real.sqrt x. (n choose k) is Nat.choose n k.
- Write names in full. Application needs a space: S (k + 1), S k.
