const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function harness(responses) {
  const source = fs.readFileSync(path.join(__dirname, "../../../src/spec2code/gui/runner.js"), "utf8");
  const start = source.indexOf('const pendingRunKey = ');
  const end = source.indexOf('el("runBtn").onclick', start);
  const calls = [], messages = [], removed = [];
  const nodes = {
    executionLog: {},
    logBox: { textContent: "Previous log" },
    reportLink: { classList: { remove() {} } },
  };
  const context = vm.createContext({
    api: { json: async (url) => {
      calls.push(url);
      const response = responses.shift();
      if (response instanceof Error) throw response;
      return response;
    } },
    el: (id) => nodes[id],
    status: (message) => messages.push(message),
    setRunnerTab: () => {},
    sessionStorage: { removeItem: (key) => removed.push(key) },
    setTimeout: (resolve) => resolve(),
    encodeURIComponent,
  });
  vm.runInContext(source.slice(start, end), context);
  return { context, calls, messages, removed, nodes };
}

test("temporary status failure reconnects to the same job without starting a run", async () => {
  const h = harness([new TypeError("Failed to fetch"),
    { stdout: "Repair in progress", done: false },
    { stdout: "Completed", done: true, returncode: 0 }]);
  await vm.runInContext('monitorRun({run_id: "same-job"})', h.context);
  assert.equal(h.calls.length, 3);
  assert.ok(h.calls.every((url) => url === "/api/run-status?run_id=same-job"));
  assert.ok(h.messages.some((s) => s.includes("Reconnecting")));
  assert.equal(h.nodes.logBox.textContent, "Completed");
  assert.deepEqual(h.removed, ["spec2code.pendingRun"]);
});

test("persistent connection loss retains the pending job and last logs", async () => {
  const h = harness(Array.from({ length: 8 }, () => new TypeError("Failed to fetch")));
  await assert.rejects(vm.runInContext('monitorRun({run_id: "pending"})', h.context), /pipeline may still be running/);
  assert.equal(h.calls.length, 8);
  assert.equal(h.nodes.logBox.textContent, "Previous log");
  assert.equal(h.removed.length, 0);
});

test("an unknown job is not retried or restarted", async () => {
  const error = Object.assign(new Error("Unknown run"), { status: 404, data: { ok: false } });
  const h = harness([error]);
  await assert.rejects(vm.runInContext('monitorRun({run_id: "lost"})', h.context), /server may have restarted/);
  assert.equal(h.calls.length, 1);
  assert.deepEqual(h.removed, ["spec2code.pendingRun"]);
});
