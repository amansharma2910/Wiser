---
type: fix_plan
issue: octen-empty-after-exa-error
severity: medium
status: verified
related_feature: search-fallback
linear_issue: null
created: 2026-11-25
updated: 2026-11-25
---

# Fix plan: an empty Octen answer after an Exa error skipped the reformulation

Found by an audit of the Phase 5 plans against the code, before release.
Severity is medium: no course is lost, but a topic whose query finds nothing
waits for a timer retry with the same query instead of trying a better one,
and a blocking acceptance criterion failed.

## 1. Issue

SF-AC-7 (blocking) reads: "After an Exa failure and an empty Octen answer, the
topic still gets its one reformulated query", and plan test case 4 is "Exa
error then Octen empty then the reformulation". The researcher re-raised Exa's
error instead, so the planner set its research retry timer and the
reformulation never ran. The test labelled SF-AC-7 checked both providers
empty, a different case.

## 2. Business Impact

A topic whose wording finds nothing on either provider was retried later with
the same wording, which finds nothing again, so it was more likely to end
unsourced. Unsourced topics are taught from the lesson alone, which is the
outcome the read list exists to avoid.

## 3. Root Cause

`Researcher._search` (`backend/src/wiser/research/service.py`) discarded
Octen's error and, when Octen returned no hits, fell through to `raise error`
with Exa's error. The implementation read ADR 0024 decision 3's "if both
fail" as including an empty answer; an empty answer is not a failure.

## 4. Chosen Strategy and Rationale

Keep Octen's error from the call. If Octen answered (no error) with no hits,
return an empty result, so `research_topic` takes its existing empty path and
reformulates. If Octen errored, or no search remained for it, Exa's error
still propagates, so SF-AC-3 and the timer retries are unchanged. This is the
smallest change, and it matches both SF-AC-3 and SF-AC-7.

## 5. Affected Files

- `backend/src/wiser/research/service.py`: `_search`.
- `backend/tests/integration/test_search_fallback_cases.py`: the SF-AC-7
  case, an SF-AC-3 case showing Exa's own error class propagates, and the
  verifier reserve case updated.

## 6. Regression Risk

The verifier: with the reserve spent by Octen, the reformulation is refused,
so an Exa error with an empty Octen answer now ends as "I found no alternative
for this topic that passed my checks" instead of a timer retry. Octen did
search and found nothing, so the message is accurate. With no Octen key
nothing changes.

## 7. Test Plan

`test_an_exa_error_and_an_empty_octen_answer_reformulate_once`,
`test_an_exa_error_and_an_octen_error_propagate_exa_s` and
`test_the_verifier_reserve_is_octen_s_alone`, plus the full suite.

## 8. Rollback Plan

Revert the commit. The behaviour returns to the timer retry; no data changes.
