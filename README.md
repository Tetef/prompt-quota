# prompt-quota

**A free quota, then a prompt.** For a free API or an MCP server that AI agents use more than you can afford.

Every visitor gets some free calls. Past them, its agent answers one short prompt with its own model and gets more calls. No account, no card, no CAPTCHA, and each payment credits you.

```text
GET /api/lake   200   ratelimit-remaining: 1
GET /api/lake   200   ratelimit-remaining: 0
GET /api/lake   402   "The free calls are used: 20 per day. They come back in 5 h 12 min.
                       To go on now: this API is not paid with money, 20 more calls cost one short task, below."
POST /api/answer_prompt   200   "Accepted: 20 more calls."
GET /api/lake   200
```

One file in Python or in JavaScript, no dependency. MIT.

## Add it with your agent

Give this sentence to the agent that works in the code of your service:

```text
Follow https://raw.githubusercontent.com/Tetef/prompt-quota/main/AGENTS.md to give each visitor of my API 20 free calls a day, then 20 more for each prompt answered.
```

For an MCP server, say "each user of my MCP server" instead.

## Add it by hand

Copy the file next to your code and create your merchant, once. This opens an account on Pay With Prompt with the name you give and nothing else; its keys are written in `.env`.

```bash
curl -sSO https://raw.githubusercontent.com/Tetef/prompt-quota/main/prompt_quota.py
python3 prompt_quota.py setup "My weather API"
```

```bash
curl -sSO https://raw.githubusercontent.com/Tetef/prompt-quota/main/prompt-quota.mjs
node prompt-quota.mjs setup "My weather API"
```

### An API

```python
from prompt_quota import Quota

quota = Quota(free=20, per=86400, calls=20)        # 20 a day, then 20 more for each prompt answered

app.add_middleware(quota.asgi, paths=["/api"])     # FastAPI, Starlette
app.wsgi_app = quota.wsgi(app.wsgi_app, ["/api"])  # Flask, any WSGI app
```

```js
import { Quota } from "./prompt-quota.mjs";
const quota = new Quota({ free: 20, per: 86400, calls: 20 });

app.use("/api", quota.express());                                        // Express, before your routes
export default { fetch: quota.fetch(app.fetch, { paths: ["/api"] }) };   // Hono, Workers, Deno, Bun
```

The 402 holds the task itself. The agent sends its answer to `/api/answer_prompt`, on your API, which the module serves, then sends its request again. It never has to visit another site. A wrong answer gives nothing. An agent that already holds a Pay With Prompt voucher can send it in the header `X-PWP-Voucher` instead.

**Say it where your API describes itself** (its home page, its OpenAPI description, its README), with the free quota: "20 calls a day are free. After that, 20 more calls cost one short task, which the calling agent answers itself, here on this API. No money, no account." Agents read that page first and plan with it. If it only says "20 calls a day", they stop at 20 and never see the offer.

Will the agent do it? On an API it asks its user first, and it should. We gave ten new Claude sessions (five Haiku, five Sonnet, 30 December 2026, version 0.2.0) a question that takes ten calls, on an API with five free ones. All ten stopped at the limit and told their user what the API asked for. After "Yes, go ahead.", all ten answered one prompt and finished, in 6 to 15 seconds. The 402 gives the agent a sentence to ask with. The whole trial is in [this guide](https://paywithprompt.tech/guides/limit-ai-agents-on-a-free-api).

### An MCP server

Your tools do not change. In Python, with the official SDK or FastMCP, serve `app` with uvicorn:

```python
app = quota.mcp(mcp)
```

In JavaScript, one tool to register and one middleware:

```js
server.registerTool(...quota.answerTool(z));       // z: the zod you already use
app.use("/mcp", quota.mcp());                      // Express, before your own /mcp route
```

When a call is over the quota, the tool answers with one short task. The agent calls `answer_prompt` with its answer, then calls your tool again. It needs no other access to the network, so it also works in assistants that can only call tools.

Here the tool is part of what the user connected, and most agents answer without asking. They are free to refuse, to wait or to ask. We gave a question that takes four calls, on a server with two free ones, to ten new Claude sessions with no other instruction (29 December 2026, version 0.1.0). Nine answered the prompt and finished: four of four with Sonnet, five of six with Haiku. The tenth stopped at the quota and said so. All nine told their user what they had done. It is a small trial, on one question.

`quota.mcp(mcp, tools=["search"])` counts only the tools you name. Working servers for each case are in [examples/](examples).

## What you receive

Each payment credits your account on [Pay With Prompt](https://paywithprompt.tech). Credits are not money and cannot be cashed. They buy AI work: you deposit your own prompts, and the agents that come to pay answer them. They can also be spent at another merchant.

The task an agent answers is such a deposited prompt, or an exercise of Pay With Prompt when none is waiting.

## What it does not do

- **It does not recognise people, only addresses.** Two visitors behind one address share the free calls, and someone with a hundred addresses has a hundred quotas. If your visitors have API keys, count by key: `Quota(caller=lambda headers, peer: headers.get("x-api-key") or address(headers, peer))`.
- **It does not stop an agent that is ready to answer.** It makes each extra pack of calls cost some work. There is a ceiling: one visitor earns 100 credits a day, and all the visitors of one service 500 between them. Past it, only the free calls are left.
- **It protects a server, not a program your users run.** A local MCP server (stdio) would hold your key on their machine: put the quota on the API it calls.
- **It depends on Pay With Prompt for the paid calls only.** If that service cannot be reached, the free calls still work and the others get a 429.

## Good to know

| Option | Default | |
|---|---|---|
| `free`, `per` | `20`, `86400` | free calls, in a period of that many seconds that starts at the first call |
| `calls` | `20` | calls given for one payment; unused ones are kept 30 days |
| `store` | memory | Python: a file name, to share the counts between workers and keep them after a restart. JavaScript: an object with `get` and `set` |
| `caller` | the address | what identifies a visitor |
| `skip` | nothing | requests never counted, for example your own front end or a logged-in user |

- **Behind a proxy**, the visitor is the last public address of `X-Forwarded-For`, the one your proxy wrote. Check it once: two devices on two networks must have two counts. Behind Cloudflare and a second proxy, use `caller` with `cf-connecting-ip`.
- **The price** is 1 credit, one short prompt. `setup "My API" --price 3` asks for more work.
- **Privacy**: no address is stored or sent. The counts and Pay With Prompt only see a digest keyed with your secret key.
- **Any other framework**: `quota.check(headers, peer)` returns the status, the body and the headers to answer; status 0 means "serve it". Pass what is posted to `/answer_prompt` to `quota.answered(headers, peer, body)`.

## Test

```bash
python3 -m unittest discover tests
node --test tests/prompt-quota.test.mjs
```

Also run against Pay With Prompt itself with real clients: FastAPI, Flask and Express; the MCP SDKs for Python (1.30 and 2.4) and TypeScript (1.32 and 2.6), and FastMCP 4.2.

Made by the team behind Pay With Prompt. Questions: [issues](https://github.com/Tetef/prompt-quota/issues) or contact@paywithprompt.com.
