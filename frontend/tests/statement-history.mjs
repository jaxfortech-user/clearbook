import assert from "node:assert/strict";
import { statementHistory } from "../src/lib/statement-history.ts";

const bank = "Harbour Test Bank - MC-TEST-001";
const june = { bank_account: bank, period_start: "2026-06-01", period_end: "2026-06-30" };
const august = { bank_account: bank, period_start: "2026-08-01", period_end: "2026-08-31" };
const other = { ...august, bank_account: "Other bank" };
const period = {from: august.period_start, to: august.period_end};
assert.deepEqual(statementHistory([june], bank, period), []);
assert.deepEqual(statementHistory([june, other, august], bank, period), [august]);
assert.deepEqual(statementHistory([june, august], bank, null), [june, august]);
assert.deepEqual(statementHistory([august], bank, {...period, from: "2026-08-10"}), [august]);
assert.deepEqual(statementHistory([august], bank, {...period, from: ""}), []);
