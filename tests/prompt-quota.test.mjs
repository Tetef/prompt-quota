// node --test tests/prompt-quota.test.mjs
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, beforeEach, test } from "node:test";
import { Quota, address, setup } from "../prompt-quota.mjs";

const A = "8.8.4.4";
const B = "9.9.9.9";
let server, base, down, n, open, vouchers, seen;
const newVoucher = () => (vouchers.add(`pwpv_${++n}`), `pwpv_${n}`);

// A stand-in for Pay With Prompt: the routes the module uses. The right answer to its task is 4.
before(async () => {
  server = createServer(async (req, res) => {
    let raw = "";
    for await (const part of req) raw += part;
    const body = raw ? JSON.parse(raw) : {};
    const reply = (status, out) => (res.writeHead(status, { "content-type": "application/json" }), res.end(JSON.stringify(out)));
    if (raw) seen.push([req.url, body, req.headers["x-merchant-key"]]);
    if (down) return reply(502, { code: "DOWN" });
    const prompt = { id: "p", brief: "2 + 2, digits only." };
    if (req.method === "GET") return reply(200, { payment_required: { ok: false, code: "PAYMENT_REQUIRED", pay: { merchant: "shop" } } });
    if (req.url === "/api/v1/merchants") return reply(201, { merchant: { slug: "shop" }, merchant_key: "pwpm_test", account: { api_key: "pwp_test" } });
    if (req.url === "/api/v1/checkout") return open.add(`pwpc_${++n}`), reply(200, { checkout: `pwpc_${n}`, expires_in: 3600, prompt });
    if (req.url === "/api/v1/checkout/answer") {
      if (!open.has(body.checkout)) return reply(410, { code: "EXPIRED" });
      if (body.answer !== "4") return reply(200, { code: "FAIL", prompt });
      open.delete(body.checkout);
      return reply(200, { code: "PAID", voucher: newVoucher() });
    }
    return vouchers.delete(body.token) ? reply(200, { code: "VALID" }) : reply(409, { code: "ALREADY_SPENT" });
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  base = `http://127.0.0.1:${server.address().port}`;
});
after(() => server.close());
beforeEach(() => ([down, n, open, vouchers, seen] = [false, 0, new Set(), new Set(), []]));

const quota = (options = {}) => new Quota({ free: 2, per: 100, calls: 3, merchant: "shop", key: "pwpm_test", base, ...options });
const status = async (q, headers = {}, peer = A) => (await q.check(headers, peer)).status;
const times = async (count, work) => {
  const out = [];
  for (let i = 0; i < count; i++) out.push(await work());
  return out;
};
const call = async (q, name = "lake", args = {}, session, tools = null) => {
  const message = { jsonrpc: "2.0", id: 7, method: "tools/call", params: { name, arguments: args } };
  const out = await q.rpc(message, session ? { "mcp-session-id": session } : {}, A, tools);
  return out && out.result.content[0].text;
};
const paymentIn = (text) => /payment: (\S+)/.exec(text)[1];

test("the caller cannot choose its address", () => {
  assert.equal(address({ "x-forwarded-for": "1.1.1.1" }, A), A);
  assert.equal(address({ "x-forwarded-for": `1.1.1.1, ${A}` }, "127.0.0.1"), A);
  assert.equal(address({ "x-forwarded-for": `${A}, 10.0.0.7` }, "::ffff:10.0.0.2"), A);
  assert.equal(address({ "x-real-ip": A }, "::1"), A);
  assert.equal(address({}, "127.0.0.1"), "127.0.0.1");
  assert.equal(address({}, undefined), "unknown");
  assert.equal(address({}, "2a01:e0a:1:2::5"), address({}, "2a01:e0a:1:2:ffff::9"));
  assert.notEqual(address({}, "2a01:e0a:1:2::5"), address({}, "2a01:e0a:1:3::5"));
});

test("free calls, then a voucher spent only when it is needed", async () => {
  const q = quota();
  const head = { "x-pwp-voucher": newVoucher() };
  assert.deepEqual(await times(2, () => status(q, head)), [0, 0]);
  assert.equal(vouchers.size, 1);
  assert.deepEqual(await times(4, () => status(q, head)), [0, 0, 0, 402]);
  assert.equal(await status(q, {}, B), 0);
});

test("ten requests at once do not get more than the quota", async () => {
  const q = quota();
  const got = await Promise.all(Array.from({ length: 10 }, () => q.take(A)));
  assert.equal(got.filter((g) => g.ok).length, 2);
});

test("the 402 says how to wait and how to pay", async () => {
  const { status: code, body, headers } = await quota({ free: 0 }).check({}, A);
  assert.deepEqual([code, body.code, body.quota.calls_per_payment, headers["ratelimit-remaining"]], [402, "PAYMENT_REQUIRED", 3, "0"]);
  assert.match(body.message, /0 per 2 min/);
  assert.deepEqual([body.task, body.answer_with.path], ["2 + 2, digits only.", "/answer_prompt"]);
  assert.match(body.ask_your_user, /Shall I/);
  assert.doesNotMatch(JSON.stringify(body), /permission/); // whether to ask is for the agent and its user to say
});

test("the visitor answers here, and ten refusals open one payment", async () => {
  const q = quota({ free: 0 });
  const bodies = await Promise.all(Array.from({ length: 10 }, async () => (await q.check({}, A)).body));
  assert.equal(new Set(bodies.map((b) => b.answer_with.json.payment)).size, 1);
  const { payment } = bodies[0].answer_with.json;
  assert.equal((await q.answered({}, A, { payment, answer: "5" })).status, 400);
  assert.equal((await q.answered({}, A, null)).status, 400);
  assert.equal((await q.answered({}, A, { payment, answer: "4" })).status, 200);
  assert.deepEqual(await times(4, () => status(q)), [0, 0, 0, 402]);
  assert.equal(await status(q, {}, B), 402);
});

test("when Pay With Prompt is down the free calls still work", async () => {
  down = true;
  const q = quota();
  assert.deepEqual(await times(3, () => status(q)), [0, 0, 429]);
  assert.equal(await status(q, { "x-pwp-voucher": "pwpv_1" }), 503);
});

test("express: headers, 402, preflight left alone", async () => {
  const wrapped = quota().express();
  const app = createServer((req, res) => wrapped(req, res, () => res.end("ok")));
  await new Promise((done) => app.listen(0, "127.0.0.1", done));
  const url = `http://127.0.0.1:${app.address().port}/api`;
  const first = await fetch(url);
  assert.deepEqual([first.status, first.headers.get("ratelimit-remaining")], [200, "1"]);
  assert.deepEqual([(await fetch(url)).status, (await fetch(url)).status, (await fetch(url, { method: "OPTIONS" })).status], [200, 402, 200]);
  const ask = (await (await fetch(url)).json()).answer_with;
  const sent = JSON.stringify({ ...ask.json, answer: "4" });
  assert.equal((await fetch(new URL(ask.path, url), { method: "POST", body: sent })).status, 200);
  assert.equal((await fetch(url)).status, 200);
  app.close();
});

test("fetch: only the given paths, and the response keeps its own headers", async () => {
  const handler = quota({ free: 1 }).fetch(() => new Response("ok", { headers: { "x-mine": "1" } }), { paths: ["/api"] });
  const get = (path) => handler(new Request(`https://example.org${path}`, { headers: { "x-forwarded-for": A } }));
  const first = await get("/api/x");
  assert.deepEqual([first.status, first.headers.get("x-mine"), first.headers.get("ratelimit-limit")], [200, "1", "1"]);
  const refused = await get("/api/x");
  assert.deepEqual([refused.status, (await get("/apixel")).status], [402, 200]);
  const ask = (await refused.json()).answer_with;
  assert.equal(ask.path, "/api/answer_prompt");
  const [body, head] = [JSON.stringify({ ...ask.json, answer: "4" }), { "x-forwarded-for": A }];
  assert.equal((await handler(new Request(`https://example.org${ask.path}`, { method: "POST", body, headers: head }))).status, 200);
  assert.equal((await get("/api/x")).status, 200);
});

test("mcp: the whole exchange", async () => {
  const q = quota();
  assert.deepEqual(await times(2, () => call(q)), [null, null]); // null: the server answers
  const text = await call(q);
  assert.match(text, /payment: pwpc_1\ntask:\n---\n2 \+ 2, digits only\.\n---/);
  assert.equal(await call(q), text);
  assert.match(await call(q, "answer_prompt", { payment: "pwpc_1", answer: "5" }), /not the expected answer/);
  assert.match(await call(q, "answer_prompt", { payment: "pwpc_1", answer: "4" }), /3 more calls/);
  assert.deepEqual(await times(3, () => call(q)), [null, null, null]);
  assert.match(await call(q), /pwpc_/);
  const [, body, key] = seen.find(([path]) => path === "/api/v1/checkout");
  assert.deepEqual([key, body.payer.length, JSON.stringify(body).includes(A)], ["pwpm_test", 32, false]);
});

test("mcp: a new session has no new free calls, paid calls stay in theirs", async () => {
  const q = quota();
  await call(q, "lake", {}, "one"), await call(q, "lake", {}, "one");
  await call(q, "answer_prompt", { payment: paymentIn(await call(q, "lake", {}, "two")), answer: "4" }, "two");
  assert.notEqual(await call(q, "lake", {}, "one"), null);
  assert.equal(await call(q, "lake", {}, "two"), null);
});

test("mcp: named tools only, no call hidden in a batch", async () => {
  const q = quota({ free: 0 });
  assert.equal(await call(q, "help", {}, undefined, ["lake"]), null);
  assert.ok((await q.rpc([{ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "lake" } }], {}, A)).error);
  assert.equal(await q.rpc({ jsonrpc: "2.0", id: 1, method: "tools/list" }, {}, A), null);
});

test("setup keeps the keys in the file, once", async () => {
  const env = join(mkdtempSync(join(tmpdir(), "quota-")), ".env");
  assert.equal(await setup("My API", { env, base }), "shop");
  assert.equal(readFileSync(env, "utf8"), "PWP_MERCHANT=shop\nPWP_MERCHANT_KEY=pwpm_test\nPWP_API_KEY=pwp_test\n");
  await assert.rejects(setup("My API", { env, base }), /already has/);
  assert.ok(existsSync(env));
});

test("no keys is an error at start", () => {
  delete process.env.PWP_MERCHANT;
  const here = process.cwd();
  process.chdir(mkdtempSync(join(tmpdir(), "quota-")));
  try {
    assert.throws(() => new Quota({ key: "pwpm_test" }), /setup/);
    writeFileSync(".env", "OTHER=1\nPWP_MERCHANT=shop\nPWP_MERCHANT_KEY='pwpm_test'\n");
    delete process.env.PWP_MERCHANT_KEY;
    process.env.PROMPT_QUOTA_FREE = "2";
    const q = new Quota({ free: 20 });
    assert.deepEqual([q.merchant, q.key, q.free], ["shop", "pwpm_test", 2]);
  } finally {
    delete process.env.PROMPT_QUOTA_FREE;
    process.chdir(here);
  }
});
