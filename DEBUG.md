# Batch Request Cancellation

## Observations

Python 3.12, FastAPI, SQLite in a single Uvicorn process. Ordinary batch and
finalization tests pass. Review reproduced two cancellation-only failures:
cancel during the first progress write leaves processing items; cancel after
the case transaction commits can overwrite the completed job with ready.

## Hypotheses

1. Cancellation escapes the recovery boundary or races a thread-backed write.
   Supports: both failures occur at awaited SQLite writes. No conflicting
   evidence. Test: inject cancellation at each write boundary independently.
2. The task lock stays acquired after cancellation. Supports: retries return
   409. Conflicts: async context managers release locks. Test: inspect the lock
   after the cancelled task exits.
3. Provider output is malformed. Supports: incomplete results can fail jobs.
   Conflicts: reproductions use valid mocked results. Test: keep the provider
   deterministic and vary only the write cancellation point.

## Experiments

Review injected cancellation immediately after the initial save: persisted
status remained analyzing/processing, although the task lock was released.
Review injected cancellation immediately after complete: an existing case had
a ready job with no case_id. Valid mocked provider output rules out hypothesis 3.
Each injection changes only the cancellation point, not the model or data.

## Root Cause

The initial write lies outside cancellation recovery, and cancellation of an
await on asyncio.to_thread does not stop an already running SQLite transaction.

## Fix

Regression tests reproduced processing instead of failed, and ready instead of
completed. Initial writes now run inside cancellation recovery; shielded writes
finish before cleanup. Finalization reloads persisted state after cancellation
and preserves a committed case and completion marker.

## Browser Regression

Opening batch history and returning to the same report reloaded server data,
discarding an unsaved question edit. The browser regression reproduced the
original question replacing the draft after the dialog closed. The completion
callback now reuses the existing case draft when opening an already loaded case.

## Verification

All 53 Python tests pass, including both cancellation regressions. Browser
checks pass for batch retry/replacement/exclusion, refresh during analysis,
resuming remaining uploads, and preserving drafts after visiting batch history.
Model responses were mocked; no live recognition-quality claim is made.
