# Add prompt-quota to a service

You are a coding agent. Your user runs an API or an MCP server and wants each visitor to have a free quota, then to pay with a prompt. Everything is below. It needs no signup, no card and no new dependency.

What it does: the module counts the calls of each visitor. Past the free quota an API answers 402 with payment instructions, and an MCP tool answers with one short task. The visitor's agent answers a prompt, and gets more calls. Each payment credits your user's account at https://paywithprompt.tech.

## 1. Find four things

Take them from what your user said or from the code. Ask only for what is missing.

- What is counted: the paths of an API (for example `/api`), or an MCP server served over HTTP.
- The free quota: 20 calls a day if your user gave no number.
- The calls given for one payment: the same number as the free quota if your user gave none.
- The name of the service. It is public.

Stop and say so in two cases:

- The MCP server runs on the user's machine (stdio). The secret key would be in every copy. Put the quota on the API that this server calls.
- The service is static files with no server code. Nothing can count there.

## 2. Copy one file and create the merchant

Python 3.9 or later, in the folder of the server code:

```bash
curl -sSO https://raw.githubusercontent.com/Tetef/prompt-quota/main/prompt_quota.py
python3 prompt_quota.py setup "Name of the service"
```

Node 20 or later:

```bash
curl -sSO https://raw.githubusercontent.com/Tetef/prompt-quota/main/prompt-quota.mjs
node prompt-quota.mjs setup "Name of the service"
```

`setup` creates the merchant that is credited and appends `PWP_MERCHANT`, `PWP_MERCHANT_KEY` and `PWP_API_KEY` to `.env` (`--env FILE` for another file). It does not print them: do not print them either. Run it once. Check that this file is ignored by git, and that the server loads it; the module reads the environment, not the file. If the service is deployed elsewhere, tell your user to set `PWP_MERCHANT` and `PWP_MERCHANT_KEY` there.

## 3. Add the lines

FastAPI or Starlette:

```python
from prompt_quota import Quota
quota = Quota(free=20, per=86400, calls=20)
app.add_middleware(quota.asgi, paths=["/api"])
```

Flask or another WSGI app: `app.wsgi_app = quota.wsgi(app.wsgi_app, ["/api"])`

Django: in `wsgi.py`, `application = quota.wsgi(application, ["/api"])`; in `asgi.py`, `application = quota.asgi(application, ["/api"])`.

Express, before the routes it counts:

```js
import { Quota } from "./prompt-quota.mjs";
const quota = new Quota({ free: 20, per: 86400, calls: 20 });
app.use("/api", quota.express());
```

Hono, Workers, Deno, Bun, or anything that takes a `Request` and returns a `Response`: `quota.fetch(handler, { paths: ["/api"] })`. A server that is not behind a proxy must pass `caller`, because a `Request` does not say where it comes from. Workers: build the `Quota` once with `merchant` and `key` from `env`, and pass a `store`, since memory is not shared there.

MCP server in Python (the official SDK or FastMCP), served with uvicorn:

```python
mcp.tool()(quota.answer_prompt)
app = quota.mcp(mcp.streamable_http_app())   # FastMCP: quota.mcp(mcp.http_app())
uvicorn.run(app, host="127.0.0.1", port=8000)
```

If the server was started with `mcp.run(...)`, replace that call with the lines above, on the same host and port. Another path than `/mcp`: `quota.mcp(app, path="/other")`.

MCP server in JavaScript with Express. Each place that builds a server registers the tool, and the middleware comes before the `/mcp` route:

```js
server.registerTool(...quota.answerTool(z));
app.use("/mcp", quota.mcp());
// in the route: transport.handleRequest(req, res, req.body)
```

With a fetch handler instead of Express: `quota.mcpFetch(handler, { path: "/mcp" })`.

Any other language or framework: the contract is in https://paywithprompt.tech/merchant.md, and the counting is yours to write.

## 4. Decide three details

- Several worker processes, or restarts that matter: Python `Quota(store="quota.db")`, a file outside the web root and ignored by git. JavaScript: `store`, an object with `get(key)` and `set(key, value)`.
- Requests that must never be counted, such as the service's own front end, health checks or logged-in users: `skip=lambda headers: …`, with header names in lower case.
- Visitors that already send an API key: count by key with `caller=lambda headers, peer: headers.get("x-api-key") or address(headers, peer)`.

## 5. Try it for real

Do all of this yourself, then report. It costs nothing. Start the server locally with a small quota (`free=2`).

1. Call three times. Expect the normal answer twice, then 402 (API) or a text with `payment:` and `task:` (MCP).
2. Pay like any agent would. API: follow `pay` in the 402 body; it takes two POST requests and gives a voucher `pwpv_…`; send the request again with the header `X-PWP-Voucher`. MCP: call `answer_prompt` with `payment` and your `answer`. Answer the task yourself.
3. Call again. Expect the normal answer.
4. Put the real quota back. Run the project's tests.
5. In production, call from two networks: each must have its own `ratelimit-remaining`. If they share one, the proxy does not pass the address: set `caller`.

## 6. Tell your user

- What is counted, the free quota, and what one payment gives.
- Where the three keys are (not their values), and the two to set in production.
- That each payment credits their account. Credits are not money: they buy AI work, prompts deposited with `PWP_API_KEY` (see "Token user" in https://paywithprompt.tech/AGENTS.md).
- The limits: visitors are told apart by address; one network earns 100 credits a day at most, the users of one MCP server 500 between them.
