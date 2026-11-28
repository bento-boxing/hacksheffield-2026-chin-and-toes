# API contract

The backend runs at `http://localhost:8000`. The frontend types in `frontend/src/api.ts` mirror this file.
Any change to the JSON format goes into this file and `frontend/mocks/` first, then the code.

**Agreed so far:** only the per-step result format below. **Not designed yet:** the request for `POST /check`,
and the other calls the app needs (read the photo into lines, the student confirming lines, hints on demand,
escalation to the TA, streaming progress). Whether all 3 hints come back with the check, as below, or are
fetched one at a time, is also open.

## POST /check

Checks one proof, line by line.

**Request:** not decided yet. Until then the frontend sends an empty POST.

**Response:** `200` with one result per line of the proof, in order.

```json
{
  "steps": [
    {
      "step": 5,
      "student_line": "By the induction hypothesis, T(k) ≤ 2 log₂ k.",
      "readback": "For n ≥ 2 and k = ⌈(n+1)/3⌉: T(k) ≤ 2 log₂ k, by the induction hypothesis",
      "status": "missing_condition",
      "reason": "The induction hypothesis only covers 2 ≤ k ≤ n, but k = ⌈(n+1)/3⌉ is 1 when n = 2.",
      "counterexample": "n = 2: k = 1, and T(1) = 1 > 0 = 2 log₂ 1",
      "passes_with": "n >= 3",
      "hints": ["...", "...", "..."]
    }
  ]
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `step` | integer | Line number in the proof, starting at 1. |
| `student_line` | string | The line as the student wrote it (transcribed from the handwriting). |
| `readback` | string | The statement we actually checked, so the student can see how their line was read. |
| `status` | string | One of the values below. |
| `reason` | string | Why the line got this status, in words for the student. Always present. On a `verified` line it names the kind of reasoning that proved it (e.g. "Integer arithmetic."). Never a raw Lean error. |
| `counterexample` | string or null | Concrete values that break the line, when we found some. |
| `passes_with` | string or null | An extra condition under which the line does check. |
| `hints` | array of strings | Exactly 3 hints, from gentle to explicit, when the line needs fixing. `[]` otherwise. A hint never contains the corrected line. |

Each line is checked assuming the lines before it hold, so one mistake does not fail everything after it.

### status

| Value | Meaning |
| --- | --- |
| `verified` | Lean proved the line. |
| `false` | The line is wrong; see `counterexample`. |
| `missing_condition` | The line holds only under an extra condition; see `passes_with`. |
| `not_justified` | Not shown to be wrong, but Lean could not prove it from the earlier lines ("add a step"). |
| `unreadable` | The handwriting could not be read. |
| `translation_failed` | We could not turn the line into a Lean statement. Our failure, not the student's. |
| `assumption` | The line is the student's own hypothesis (e.g. "let n ≥ 2", an induction hypothesis), so there is nothing to prove. |

A full sample response is in `frontend/mocks/week3_proof.json`.

## GET /health

Returns `{"ok": true, "model_url": "..."}`. Not part of the product; it is there to check the backend is up.
