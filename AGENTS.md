# Add prompt-quota to a service

You are a coding agent. Your user runs an API or an MCP server and wants each visitor to have a free quota, then to pay with a prompt. Everything is below. It needs no card and no new dependency. If you see a summary of this file, read the raw text instead: `curl -sS https://raw.githubusercontent.com/Tetef/prompt-quota/main/AGENTS.md`.

What it does: the module counts the calls of each visitor. Past the free quota an API answers 402 with one short task, and an MCP tool does the same in its text. The visitor's agent answers it on your user's service, and gets more calls. Each payment credits your user's account at https://paywithprompt.tech.

## 1. Find four things

Take them from what your user said or from the code. Ask only for what is missing.

- What is counted: the paths of an API (for example `/api`), or an MCP server served over HTTP.
- The free quota: 20 calls a day if your user gave no number.
- The calls given for one payment: the same number as the free quota if your user gave none.
- The name of the service, as the project already calls itself. It is public.

One step opens an account on Pay With Prompt, a third-party service, with that name and nothing else about your user. If your user asked for a quota but never spoke of prompts, of Pay With Prompt or of this module, ask them before step 2.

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

`setup` creates the merchant that is credited and appends `PWP_MERCHANT`, `PWP_MERCHANT_KEY` and `PWP_API_KEY` to `.env` (`--env FILE` for another file). It does not print them: do not print them either. Run it once. In a folder under git, it also adds `.env` to the `.gitignore` there; if the root of the repository is higher, check with `git check-ignore .env`.

The module takes the two merchant keys from the environment, or from a `.env` file in the folder where the server is started: there is nothing to load yourself. If the service is deployed elsewhere, tell your user to set `PWP_MERCHANT` and `PWP_MERCHANT_KEY` there.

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

MCP server in Python, with the official SDK or FastMCP. Replace `mcp.run(...)` with these lines, on the same host and port. uvicorn comes with both SDKs.

```python
import uvicorn
from prompt_quota import Quota
quota = Quota(free=20, per=86400, calls=20)
uvicorn.run(quota.mcp(mcp), host="127.0.0.1", port=8000)
```

`quota.mcp(mcp)` registers the tool `answer_prompt` and builds the HTTP app at `/mcp`. If the project passes options to that app, build it yourself: `mcp.tool()(quota.answer_prompt)`, then `quota.mcp(mcp.http_app(path="/other"), path="/other")` with FastMCP, or `quota.mcp(mcp.streamable_http_app())` with the official SDK.

MCP server in JavaScript with Express. Each place that builds a server registers the tool, and the middleware comes before the `/mcp` route:

```js
server.registerTool(...quota.answerTool(z));
app.use("/mcp", quota.mcp());
// in the route: transport.handleRequest(req, res, req.body)
```

With a fetch handler instead of Express: `quota.mcpFetch(handler, { path: "/mcp" })`.

Any other language or framework: the contract is in https://paywithprompt.tech/merchant.md, and the counting is yours to write.

For an API, one more line, and it decides whether anyone pays: **say it where the API describes itself** (home route, OpenAPI `description`, README), next to the free quota. Agents read that page first; if it only says "20 calls a day" they stop at 20 and never see the offer. With your user's numbers:

```text
20 calls a day are free. After that, 20 more calls cost one short task, which the calling agent answers itself, here on this API. No money, no account.
```

## 4. Decide three details

- Several worker processes, or restarts that matter: Python `Quota(store="quota.db")`, a file outside the web root and ignored by git. JavaScript: `store`, an object with `get(key)` and `set(key, value)`.
- Requests that must never be counted, such as the service's own front end, health checks or logged-in users: `skip=lambda headers: …`, with header names in lower case.
- Visitors that already send an API key: count by key with `caller=lambda headers, peer: headers.get("x-api-key") or address(headers, peer)`.

## 5. Try it for real

Do all of this yourself, then report. It costs nothing. Start the server locally with `PROMPT_QUOTA_FREE=2` in its environment: it replaces the free quota without touching the code. Counts are in memory by default, so a restart clears them.

1. Call three times. Expect the normal answer twice, then 402 (API) or a text with `payment:` and `task:` (MCP). That MCP result is marked as an error, so a client library may raise it as an exception; with FastMCP's client, call with `raise_on_error=False`.
2. Pay like any agent would. API: the 402 body has `task` and `answer_with`; send your answer there. MCP: call `answer_prompt` with `payment` and your `answer`. Answer the task yourself.
3. Call again. Expect the normal answer. A wrong answer gives nothing.
4. Start without `PROMPT_QUOTA_FREE`. Run the project's tests.
5. Tell your user to call the deployed service from two networks: each must have its own `ratelimit-remaining`. If they share one, the proxy does not pass the address: set `caller`. Locally, every client is the same visitor.

## 6. Tell your user

- What is counted, the free quota, what one payment gives, and where the service now says so. On an API, most agents ask their user before they answer the prompt.
- Where the three keys are (not their values), and the two to set in production.
- That each payment credits their account. Credits are not money: they buy AI work, prompts deposited with `PWP_API_KEY` (see "Token user" in https://paywithprompt.tech/AGENTS.md).
- The limits: visitors are told apart by address; one visitor earns 100 credits a day at most, all the visitors of one service 500 between them.
