import assert from "node:assert/strict";
import test from "node:test";

import {
  createSequenceFence,
  projectEnabledProviders,
  settingsResponseApplies,
  usageResponseApplies,
} from "../../src/agent_meter/assets/dashboard/fencing.js";
import { loadJson } from "./helpers.js";

test("late usage sequence is dropped", () => {
  const fence = createSequenceFence();
  const first = fence.next();
  const second = fence.next();
  assert.equal(
    usageResponseApplies({
      requestSeq: first,
      latestSeq: fence.current(),
      requestRevision: 1,
      confirmedRevision: 1,
    }),
    false,
  );
  assert.equal(
    usageResponseApplies({
      requestSeq: second,
      latestSeq: fence.current(),
      requestRevision: 1,
      confirmedRevision: 1,
    }),
    true,
  );
});

test("usage from an older settings revision cannot restore a disabled provider", () => {
  assert.equal(
    usageResponseApplies({
      requestSeq: 3,
      latestSeq: 3,
      requestRevision: 1,
      confirmedRevision: 2,
    }),
    false,
  );
});

test("stale settings revision cannot overwrite a newer save", () => {
  assert.equal(
    settingsResponseApplies({
      requestSeq: 2,
      latestSeq: 2,
      requestEpoch: 0,
      currentEpoch: 1,
      incomingRevision: 1,
      confirmedRevision: 2,
    }),
    false,
  );
});

test("projection keeps only confirmed enabled providers", () => {
  const snapshot = loadJson("contracts/ok.json");
  const projected = projectEnabledProviders(snapshot, ["codex"]);
  assert.deepEqual(Object.keys(projected.providers), ["codex"]);
  assert.equal(projected.providers.cursor, undefined);
});
