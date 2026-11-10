import assert from "node:assert/strict";
import {
  createReportRetry,
  describeUiStateError,
  isUiStateSchemaRejection,
  REPORT_RETRY_BASE_MS,
  REPORT_RETRY_MAX_MS,
} from "./reportRetry.ts";

// Deterministic timer host: timers fire only when the test advances them.
function fakeTimers() {
  let nextId = 1;
  const armed = new Map();
  return {
    host: {
      setTimeout(fn, ms) {
        const id = nextId++;
        armed.set(id, { fn, ms });
        return id;
      },
      clearTimeout(id) {
        armed.delete(id);
      },
    },
    fireAll() {
      const pending = [...armed.values()];
      armed.clear();
      for (const { fn } of pending) fn();
    },
    armedDelays() {
      return [...armed.values()].map((t) => t.ms);
    },
  };
}

// Backoff sequence: 0.5s, then doubling, capped at 5s for as long as the
// failure streak lasts.
{
  const timers = fakeTimers();
  const retry = createReportRetry(timers.host);
  const delays = [];
  for (let attempt = 0; attempt < 7; attempt += 1) {
    delays.push(retry.scheduleRetry(() => {}));
    timers.fireAll();
  }
  assert.deepEqual(delays, [500, 1000, 2000, 4000, 5000, 5000, 5000]);
  assert.equal(delays[0], REPORT_RETRY_BASE_MS);
  assert.equal(delays.at(-1), REPORT_RETRY_MAX_MS);
}

// The armed retry actually runs its callback, exactly once.
{
  const timers = fakeTimers();
  const retry = createReportRetry(timers.host);
  let runs = 0;
  retry.scheduleRetry(() => {
    runs += 1;
  });
  assert.equal(retry.pending(), true);
  timers.fireAll();
  timers.fireAll();
  assert.equal(runs, 1);
  assert.equal(retry.pending(), false);
}

// cancel() disarms the timer (a fresh snapshot supersedes the retry) but the
// backoff streak continues: the next failure escalates instead of restarting.
{
  const timers = fakeTimers();
  const retry = createReportRetry(timers.host);
  let runs = 0;
  retry.scheduleRetry(() => {
    runs += 1;
  });
  retry.cancel();
  timers.fireAll();
  assert.equal(runs, 0, "a cancelled retry must not fire");
  assert.equal(retry.pending(), false);
  assert.equal(retry.scheduleRetry(() => {}), 1000, "backoff continues across cancel");
}

// reset() (a successful post) restarts the sequence at the base delay.
{
  const timers = fakeTimers();
  const retry = createReportRetry(timers.host);
  retry.scheduleRetry(() => {});
  timers.fireAll();
  retry.scheduleRetry(() => {});
  timers.fireAll();
  retry.reset();
  assert.equal(retry.scheduleRetry(() => {}), 500, "success resets backoff to the base");
}

// Re-scheduling while a retry is armed keeps a single timer (no pile-up).
{
  const timers = fakeTimers();
  const retry = createReportRetry(timers.host);
  let runs = 0;
  retry.scheduleRetry(() => {
    runs += 1;
  });
  retry.scheduleRetry(() => {
    runs += 1;
  });
  assert.equal(timers.armedDelays().length, 1, "only one retry may be armed at a time");
  timers.fireAll();
  assert.equal(runs, 1);
}

// A bridge 400 keeps the status, the response text and the request id — the
// exact shape BridgeError gets from the error envelope.
{
  const bridge400 = Object.assign(
    new Error("active_object.handle 53D7A does not match object_id suffix"),
    {
      name: "BridgeError",
      status: 400,
      code: "invalid_argument",
      type: "https://cdm.example/errors/invalid_argument",
      request_id: "req-abc123",
    },
  );
  assert.equal(
    describeUiStateError(bridge400),
    "POST /ui/state 400 invalid_argument: active_object.handle 53D7A does not match " +
      "object_id suffix (request_id=req-abc123)",
  );
}

// Network failures (fetch TypeError: bridge down / restarting) and non-Error
// throwables stay readable too.
assert.equal(
  describeUiStateError(new TypeError("Failed to fetch")),
  "POST /ui/state failed: TypeError: Failed to fetch",
);
assert.equal(describeUiStateError("boom"), "POST /ui/state failed: boom");

// A pre-1.3.0 bridge rejects the finding_overlay block (display.py
// validate_ui_state): those 400s mean "downgrade", not "retry".
{
  const bridgeError = (status, message) =>
    Object.assign(new Error(message), { name: "BridgeError", status, code: "bad_request", request_id: "r" });
  assert.equal(isUiStateSchemaRejection(bridgeError(400, "unknown fields: ['finding_overlay']")), true);
  assert.equal(
    isUiStateSchemaRejection(bridgeError(400, "schema_version must be 1.0.0, 1.1.0, or 1.2.0")),
    true,
  );
  assert.equal(
    isUiStateSchemaRejection(bridgeError(400, "active_object.object_id must be cad-entity:{drawing_id}:{handle|instance_id}")),
    false,
    "other 400s keep the normal retry",
  );
  assert.equal(isUiStateSchemaRejection(bridgeError(500, "unknown fields: ['finding_overlay']")), false);
  assert.equal(isUiStateSchemaRejection(new TypeError("Failed to fetch")), false);
}

console.log("reportRetry.test.mjs passed");
