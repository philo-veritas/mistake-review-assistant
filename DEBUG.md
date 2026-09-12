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

# Batch Provider Failures (2026-09-12)

## Observations

The saved eight-image job has a persisted nine-question template. Image 1 and
images 6-8 failed with the incomplete-result message; images 2-5 failed with the
service-unavailable message. No originals or raw model responses were retained.
The first message requires a ProviderResponseError after template creation;
per-submission validation failures use a different message. The second message
merges HTTP errors, timeouts and unexpected application exceptions. Existing
Uvicorn access logs only show HTTP 200 for these saved failure states.

## Hypotheses

1. ROOT HYPOTHESIS: grading returned malformed JSON or the wrong root structure.
   Supports: only JSON/envelope errors or a non-array results field produce the
   observed incomplete-result message. Conflicts: raw response is unavailable.
   Test: mock these cases independently and compare the persisted messages.
2. Later requests failed at the upstream HTTP or timeout boundary.
   Supports: they share one four-image batch and generic exception handling.
   Conflicts: no HTTP status or duration was recorded. Test: inject an HTTP error
   and timeout independently; make a bounded synthetic live provider probe.
3. Unexpected application exceptions interrupted grading.
   Supports: the broad exception handler also hides local failures.
   Conflicts: template persistence and other batches advanced normally.
   Test: inspect result mapping, inject an internal exception and compare it with
   provider failures in diagnostic logs.
4. Compression alone explains all failures.
   Supports: uploaded images may lose detail. Conflicts: the template succeeded
   and unreadable pages should be structured needs_review results, not service
   exceptions. Test: use a small legible synthetic image without compression.

## Experiments

A read-only MockTransport experiment reproduced the first error using a bare
submission root instead of results, truncated JSON with finish_reason=length,
and reasoning-only content. HTTP 429 reproduces the second error. These confirm
the error boundaries, but do not establish which occurred in the original run.
Per-item schema issues are ruled out as the source of the first exact message.
The logging gap is confirmed: all these distinct causes were silently collapsed.
Metadata-only diagnostics are being added before a synthetic live probe.

Two live requests used a small, legible synthetic two-question image with the
unchanged configured model and grading prompt. Both returned HTTP 200,
finish_reason=stop, in 3-4 seconds, but no results array. The second probe
inspected only known root field types: id=str, status=str, reason=str,
questions=list. It confirms that the model followed the individual submission
schema printed in the prompt and omitted the required outer results wrapper.
No image compression, truncation or HTTP failure was involved in this case.

## Root Cause

The grading prompt provides a single-submission schema while the parser expects
a batch envelope. This mismatch reproducibly produces the first reported error
with the configured live API. The original later service exception is not
recoverable from existing access logs and still requires a retry with diagnostics.

## Fix

Use the complete batch response schema in the grading prompt, retaining strict
per-submission validation and independent failure handling. Add console and
rotating-file diagnostics with request/job/stage correlation and bounded,
content-free metadata; distinguish timeout, authentication, rate limiting and
truncation in saved failure messages. No speculative retry or model switch.

## Verification

With the fixed schema, the same live synthetic single-image request returned a
valid results array in 5.4 seconds, correctly classifying one correct answer and
one wrong answer. A four-image request also passed, with four distinct IDs and
the expected verdicts, in 7.5 seconds. These small synthetic probes confirm the
response-contract fix, not recognition quality or latency for real dense pages.
All 77 Python tests pass, including diagnostics redaction, batch error messages,
response-schema regression, strict per-image validation and cancellation safety.
The owned local server was restarted; health check, X-Request-ID response header
and actual logs/app.log output were verified. No frontend changes were needed.

# Transient Upstream Failures (2026-09-12)

## Observations

After the schema fix, real requests logged HTTP 503 in 0.75-1.05 seconds and
RemoteProtocolError after 67-79 seconds. One template completed successfully in
98.8 seconds with nine questions. The errors occur during HTTP transport,
before response validation. No retries currently exist in the OpenAI provider.
The inherited environment routes HTTPS through a local proxy on port 6152.

## Hypotheses

1. ROOT HYPOTHESIS: transient upstream/gateway failures immediately fail batches.
   Supports: explicit 503 responses and remote protocol disconnects, with a
   successful template between them. Conflicts: response body is intentionally
   not retained, so the exact responsible gateway is unknown. Test: inject the
   observed transport errors followed by success and count outgoing requests.
2. The local proxy causes or contributes to connection failures.
   Supports: httpx honors the inherited HTTPS proxy. Conflicts: the same path
   completed the long template request. Test: compare safe public endpoint
   connectivity with and without the proxy; do not disable it without evidence.
3. The configured 120-second application timeout is too short.
   Supports: real images take substantially longer than synthetic fixtures.
   Conflicts: observed errors are RemoteProtocolError, not ReadTimeout, and
   occur below 120 seconds. Test: compare exception types and logged durations.

## Experiments

Safe unauthenticated GETs to the provider both returned the expected 401, through
the inherited proxy and without an explicit proxy. This does not isolate the
source of the earlier disconnect, so network routing was not changed. Logged
exception types and durations rule out the 120-second client timeout for the
reported failures. A regression injecting 503 then success failed on the first
response; the provider sent only one request, confirming absent recovery.

## Root Cause And Fix

The new logs establish transport/upstream failures, not invalid model JSON.
Their exact gateway source is unknown. Retry only the failing analysis request
once after 1.5 seconds for network interruption, timeout or HTTP 500/502/503/504.
Keep call IDs and attempt numbers in diagnostics. Cancellation still propagates;
credentials, rate-limit and malformed-response errors do not auto-retry.

The user requested official DeepSeek access and supplied a local API key. Current
official model and vision documentation confirm deepseek-flash maps to
DeepSeek-V4.1-Flash and accepts the existing image_url/JSON format. Add
AI_PROVIDER=deepseek for the official endpoint and DEEPSEEK_API_KEY; keep TuZi
image generation and credentials separate. Existing TuZi model/endpoint settings
must not override the official route or receive the official credential.

## Verification

All 85 Python tests pass, including transient recovery, a two-attempt bound,
no retries for permanent failures, cancellation during backoff, distinct user
messages and routing/credential isolation. Official live API grading of four
synthetic submissions passed with all IDs and verdicts correct in 2.6 seconds.
The official live template-to-report pipeline also passed: two template
questions, one correct/one wrong answer, computed accuracy 0.5, and three valid
questions in each A/B/C tier. No user case was created or overwritten by probes.
Local .env now selects deepseek; both keys remain local and distinct. After
confirming no task was processing, the owned server on port 8767 was restarted
and its health check passed. The frontend did not change.
