#!/usr/bin/env node
"use strict";

const assert = require("assert");
const path = require("path");

const hostUpdate = require(path.join(
  __dirname,
  "..",
  "static",
  "portal",
  "host-update.js"
));
const linkStatus = require(path.join(
  __dirname,
  "..",
  "static",
  "portal",
  "link-status.js"
));

assert.strictEqual(hostUpdate.nextPollDelay(1500, false), hostUpdate.POLL_OK_MS);
assert.ok(hostUpdate.nextPollDelay(1000, true) > 1000);
assert.strictEqual(
  hostUpdate.nextPollDelay(hostUpdate.POLL_MAX_MS, true),
  hostUpdate.POLL_MAX_MS
);

assert.strictEqual(hostUpdate.watchTimedOut(1000, 1000 + 1000, 5000), false);
assert.strictEqual(hostUpdate.watchTimedOut(1000, 1000 + 5000, 5000), true);
assert.strictEqual(hostUpdate.parseJsonResponse("{bad"), null);
assert.deepStrictEqual(hostUpdate.parseJsonResponse('{"ok":true}'), {
  ok: true,
});

assert.strictEqual(linkStatus.shouldShowStatusError(1000, 1000 + 10000, 90000), false);
assert.strictEqual(linkStatus.shouldShowStatusError(1000, 1000 + 90000, 90000), true);

// Simulated restart gap: many failed polls stay silent until ERROR_AFTER_MS.
let lastOk = 1_000_000;
const gapStart = lastOk;
for (let t = gapStart; t < gapStart + 60_000; t += 5_000) {
  assert.strictEqual(
    linkStatus.shouldShowStatusError(lastOk, t, linkStatus.ERROR_AFTER_MS),
    false,
    "must stay silent during typical mesh_bot restart window"
  );
}
assert.strictEqual(
  linkStatus.shouldShowStatusError(
    lastOk,
    gapStart + linkStatus.ERROR_AFTER_MS,
    linkStatus.ERROR_AFTER_MS
  ),
  true
);

console.log("ok");
