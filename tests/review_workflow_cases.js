"use strict";
const assert = require("node:assert/strict");
const {
  assessNote,
  latestNotes,
  validNote,
} = require("../src/ai_value_scanner/reporting/assets/review-workflow.js");
const cik = "0000000001",
  days = ["2026-11-25", "2026-11-27", "2026-11-30", "2026-12-01"];
const hashes = days.map((_, i) => String(i + 1).repeat(64));
const base = {
  symbol: "X",
  cik,
  hard: false,
  unavailable: false,
  filing: "a",
  cashGrowth: 0.1,
  cashBasis: "positive_base",
  entry: "WATCH_BREAKOUT",
  action: "HOLD_MONITOR",
  coverageGaps: [],
  change: { comparable: true },
};
function snapshot(i, changes = {}, prev = hashes[i - 1]) {
  return {
    day: days[i],
    digest: hashes[i],
    previousDay: days[i - 1],
    previousDigest: prev,
    bySymbol: new Map([["X", { ...base, ...changes }]]),
  };
}
const note = {
  version: 1,
  id: "test-1234",
  symbol: "X",
  cik,
  at: "2026-11-26T11:00:00Z",
  day: days[0],
  digest: hashes[0],
  choice: "wait",
  trigger: "filing",
  conclusion: "review",
  source: "10-Q",
  support: "operating margin",
  invalidate: "decline",
};
async function run() {
  assert(validNote(note));
  assert(!validNote({ ...note, day: "invalid" }));
  assert(!validNote({ ...note, day: "2026-02-30" }));
  assert(!validNote({ ...note, choice: "anything" }));
  assert(!validNote({ ...note, cik: "0000000000" }));
  const chain = [
    snapshot(0),
    snapshot(1, { filing: "b", cashGrowth: 0.4, entry: "ENTRY_READY", action: "PRIORITY_REVIEW" }),
    snapshot(2, { hard: true, filing: "b" }),
    snapshot(3, { filing: "b" }),
  ];
  const load = async (day) => chain.find((d) => d.day === day);
  assert.equal((await assessNote(note, chain[0], load)).notices.size, 0);
  const later = await assessNote(note, chain[3], load);
  assert.equal(later.notices.get("新定期申报"), days[1]);
  assert.equal(later.notices.get("严重降级或留存条件失效"), days[2]);
  assert.equal(later.issue.length, 0);
  assert((await assessNote({ ...note, trigger: "entry" }, chain[3], load)).notices.has("入场条件已确认"));
  assert(
    (await assessNote({ ...note, trigger: "cash" }, chain[3], load)).notices.has(
      "同口径经营现金流同比增速提高"
    )
  );
  const ack = { ...note, id: "ack-12345", choice: "ack", day: days[2], digest: hashes[2] };
  assert.deepEqual(latestNotes([note, ack], days[1]), [note]);
  assert.deepEqual(latestNotes([ack, note], days[3]), [ack]);
  assert.equal((await assessNote(ack, chain[3], load)).notices.size, 0);
  for (const result of [
    await assessNote(note, chain[3], async (day) => (day === days[1] ? null : load(day))),
    await assessNote(note, snapshot(3, { cik: "0000000002" }), load),
    await assessNote({ ...note, digest: "f".repeat(64) }, chain[3], load),
  ]) {
    assert(result.issue.length);
    assert.equal(result.notices.size, 0);
  }
  const missing = await assessNote(
    { ...note, trigger: "cash" },
    snapshot(1, { filing: "b", cashBasis: null }),
    load
  );
  assert(missing.issue.length);
  assert.equal(missing.notices.size, 0);
  const revision = await assessNote(
    { ...note, trigger: "cash" },
    snapshot(1, { cashGrowth: 0.5, change: { comparable: true, financialEvidence: true } }),
    load
  );
  assert(revision.notices.has("同口径经营现金流同比增速提高"));
  for (const [changes, triggered, unknown] of [
    [{ cashGrowth: 0.5 }, true, false],
    [{ cashGrowth: 0.5, cashBasis: "both_negative" }, false, true],
    [{ cashGrowth: null }, false, true],
    [{ cashGrowth: 0.09 }, false, false],
  ]) {
    const result = await assessNote({ ...note, trigger: "cash" }, snapshot(1, changes), load);
    assert.equal(result.notices.has("同口径经营现金流同比增速提高"), triggered);
    assert.equal(result.issue.length > 0, unknown);
  }
  const off = await assessNote(
    note,
    snapshot(1, { hard: true, unavailable: true, coverageGaps: ["stale"] }),
    load
  );
  assert(off.notices.has("严重降级或留存条件失效") && off.notices.has("关键数据不可用"));
}
run().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
