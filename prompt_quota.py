"""prompt-quota: a free quota, then a prompt.

Every visitor of your API or of your MCP server gets some free calls. Past them, its AI agent answers
one short prompt and gets more calls. No account, no card, and you are credited each time.

    python3 prompt_quota.py setup "My weather API"        # once: creates your merchant, writes .env

    from prompt_quota import Quota
    quota = Quota(free=20, per=86400, calls=20)           # 20 a day, then 20 more for each prompt answered

    app.add_middleware(quota.asgi, paths=["/api"])        # FastAPI, Starlette
    app.wsgi_app = quota.wsgi(app.wsgi_app, ["/api"])     # Flask, any WSGI app

    app = quota.mcp(mcp)                                  # an MCP server in Python; serve app with uvicorn

One file, standard library only, Python 3.9 or later. MIT. https://github.com/Tetef/prompt-quota
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import hashlib
import ipaddress
import json
import os
import sqlite3
import sys
import threading
import time
from urllib import error, request

__version__ = "0.2.0"
BASE = "https://paywithprompt.tech"
ANSWER_TOOL = "answer_prompt"
_IDLE = 30 * 86400  # calls that were paid for are kept this long after the last visit


def address(headers: dict, peer: str | None) -> str:
    """Who is calling. A public peer is the caller. Behind your own proxy (a private or local peer),
    it is the last public address of X-Forwarded-For: the one your proxy wrote, not one the caller made up."""
    found = _ip(peer)
    if found is None or not found.is_global:
        hops = [_ip(h) for h in headers.get("x-forwarded-for", "").split(",")]
        public = [h for h in hops if h is not None and h.is_global]
        found = public[-1] if public else _ip(headers.get("x-real-ip")) or found
    if found is None:
        return peer or "unknown"
    if found.version == 6:  # one subscriber usually holds a whole /64
        return str(ipaddress.ip_network((found, 64), strict=False))
    return str(found)


def from_a_browser(headers: dict) -> bool:
    """True for a person's browser opening a page. For Quota(skip=...) when people read the same address."""
    return (
        headers.get("sec-fetch-mode") == "navigate"
        and "text/html" in headers.get("accept", "")
        and headers.get("user-agent", "").startswith("Mozilla/")
    )


def _ip(text: str | None):
    text = (text or "").strip()
    if text.count(":") == 1:  # 198.51.100.7:4711
        text = text.split(":")[0]
    try:
        found = ipaddress.ip_address(text.strip("[]"))
    except ValueError:
        return None
    return getattr(found, "ipv4_mapped", None) or found


def _span(seconds: int) -> str:
    seconds = max(1, int(seconds))
    if seconds >= 3600:
        hours, minutes = divmod((seconds + 59) // 60, 60)
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    return f"{(seconds + 59) // 60} min" if seconds >= 60 else f"{seconds} s"


def _every(seconds: int) -> str:
    return {60: "minute", 3600: "hour", 86400: "day"}.get(int(seconds), _span(seconds))


def _under(path: str, roots) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def _answer_path(path: str, roots) -> str:
    """Where the visitors of this path send their answers: /api/answer_prompt when /api is counted."""
    return next(r for r in roots if _under(path, (r,))).rstrip("/") + "/" + ANSWER_TOOL


class Quota:
    """free: calls each visitor gets for nothing, in each period of `per` seconds.
    calls: calls it gets for one payment (one short prompt answered, when your price is 1 credit).
    merchant, key: from `prompt_quota.py setup`; read from PWP_MERCHANT and PWP_MERCHANT_KEY by default.
    store: a file name to share the counts between workers and keep them across restarts.
    caller: function(headers, peer) -> str, when a visitor is better known by an API key than by its address.
    skip: function(headers) -> bool, True for the requests that are never counted.
    PROMPT_QUOTA_FREE in the environment replaces `free`, for a trial without touching the code."""

    def __init__(self, free=20, per=86400, calls=20, *, merchant=None, key=None, store=":memory:",
                 caller=address, skip=None, base=None):
        self.free, self.per, self.calls = int(os.environ.get("PROMPT_QUOTA_FREE") or free), int(per), int(calls)
        if self.free < 0 or self.per < 1 or self.calls < 1:
            raise ValueError("free must be 0 or more, per and calls 1 or more")
        kept = {**_env_file(), **os.environ}
        self.merchant = merchant or kept.get("PWP_MERCHANT", "")
        self.key = key or kept.get("PWP_MERCHANT_KEY", "")
        if not self.merchant or not self.key:
            raise RuntimeError(
                "PWP_MERCHANT and PWP_MERCHANT_KEY are neither in the environment nor in .env. Create them once with: "
                'python3 prompt_quota.py setup "The name of your service"'
            )
        self.caller, self.skip = caller, skip
        self.base = (base or os.environ.get("PWP_BASE") or BASE).rstrip("/")
        self._lock = threading.Lock()
        self._db = sqlite3.connect(store, check_same_thread=False, isolation_level=None, timeout=10)
        self._db.execute("CREATE TABLE IF NOT EXISTS visitors (id TEXT PRIMARY KEY, start INTEGER NOT NULL, "
                         "used INTEGER NOT NULL, paid INTEGER NOT NULL, seen INTEGER NOT NULL)")
        self._turn = 0
        self._open = {}           # visitor -> (payment, task, expires): a refused visitor asking again gets the same task
        self._held = {}           # visitor -> a voucher that could not be spent yet
        self._doors = [threading.Lock() for _ in range(32)]  # ten refused calls at once open one payment, not ten

    # --- Counting ---------------------------------------------------------------------------------

    def _tag(self, who: str) -> str:
        """What is stored and sent instead of an address: a digest keyed with your merchant key."""
        return hashlib.sha256(f"{self.key}\n{who}".encode()).hexdigest()[:32]

    def _row(self, tag: str, now: int):
        row = self._db.execute("SELECT start, used, paid FROM visitors WHERE id=?", (tag,)).fetchone()
        start, used, paid = row or (now, 0, 0)
        return (start, used, paid) if now - start < self.per else (now, 0, paid)

    def _write(self, tag: str, start: int, used: int, paid: int, now: int) -> None:
        self._db.execute("REPLACE INTO visitors(id,start,used,paid,seen) VALUES(?,?,?,?,?)", (tag, start, used, paid, now))

    def take(self, who: str, purse: str | None = None) -> dict:
        """Count one call. ok: serve it. left, paid: the free and the paid calls that remain. reset: seconds until the
        free ones return.
        purse: who holds the paid calls, when several visitors share the address `who`."""
        now, tag, mine = int(time.time()), self._tag(who), self._tag(purse or who)
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                start, used, paid = self._row(tag, now)
                p_start, p_used, paid = self._row(mine, now) if mine != tag else (start, used, paid)
                ok = True
                if used < self.free:
                    used += 1
                    # the row of the address keeps its own paid calls, if it has some
                    self._write(tag, start, used, paid if mine == tag else self._row(tag, now)[2], now)
                elif paid:
                    paid -= 1
                    self._write(mine, p_start, p_used, paid, now)
                else:
                    ok = False
                self._turn += 1
                if self._turn % 500 == 0:
                    self._db.execute("DELETE FROM visitors WHERE (paid=0 AND start<?) OR seen<?",
                                     (now - self.per, now - max(_IDLE, self.per)))
                    self._open = {k: v for k, v in self._open.items() if v[2] > now}
            finally:
                self._db.execute("COMMIT")
        return {"ok": ok, "left": max(0, self.free - used), "paid": paid, "reset": start + self.per - now}

    def _give(self, purse: str) -> None:
        now, tag = int(time.time()), self._tag(purse)
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                start, used, paid = self._row(tag, now)
                self._write(tag, start, used, paid + self.calls, now)
            finally:
                self._db.execute("COMMIT")

    # --- Pay With Prompt --------------------------------------------------------------------------

    def _http(self, method: str, path: str, body: dict | None = None) -> tuple:
        """(status, answer). Status 0: Pay With Prompt could not be reached."""
        req = request.Request(
            self.base + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"content-type": "application/json", "accept": "application/json",
                     "user-agent": f"prompt-quota/{__version__}", "x-merchant-key": self.key},
            method=method,
        )
        try:
            with request.urlopen(req, timeout=10) as res:
                status, raw = res.status, res.read()
        except error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        except OSError:
            return 0, {}
        try:
            out = json.loads(raw)
        except ValueError:
            return 0, {}
        return (status, out) if isinstance(out, dict) else (0, {})

    def redeem(self, who: str, voucher: str) -> str:
        """Spend a voucher: "VALID" adds the calls to this visitor, "REFUSED" adds nothing,
        "UNREACHABLE" means it was not checked and can be sent again."""
        if not voucher.startswith("pwpv_") or len(voucher) > 200:
            return "REFUSED"
        status, out = self._http("POST", "/api/v1/vouchers/verify", {"token": voucher, "merchant": self.merchant})
        if status == 0 or status >= 500:
            return "UNREACHABLE"
        if out.get("code") != "VALID":
            return "REFUSED"
        self._give(who)
        return "VALID"

    def _open_payment(self, purse: str) -> tuple | None:
        """(payment, task) for a visitor with no call left, the same one until it is answered or expires.
        None when no payment can be opened."""
        with self._doors[hash(purse) % len(self._doors)]:
            payment, task, expires = self._open.get(purse, (None, None, 0))
            if expires < time.time():
                status, out = self._http("POST", "/api/v1/checkout", {
                    "merchant": self.merchant, "units": 1, "tasks": "text", "payer": self._tag(purse)})
                if status != 200 or not isinstance(out.get("prompt"), dict):
                    return None
                payment, task = out["checkout"], out["prompt"]["brief"]
                self._open[purse] = (payment, task, time.time() + min(3000, int(out.get("expires_in", 3600)) - 600))
        return payment, task

    def refusal(self, who: str, reset: int, path: str) -> tuple:
        """(status, body) for an HTTP caller that has no call left: 402 with one short task and where to answer it,
        or 429 when no payment can be opened."""
        quota = {"free_calls": self.free, "per_seconds": self.per, "free_again_in_seconds": reset}
        used = f"The free calls are used: {self.free} per {_every(self.per)}. They come back in {_span(reset)}."
        opened = self._open_payment(who)
        if opened is None:
            return 429, {"ok": False, "code": "QUOTA", "message": used, "quota": quota}
        return 402, {
            "ok": False, "code": "PAYMENT_REQUIRED",
            "message": f"{used} To go on now: this API is not paid with money, {self.calls} more calls cost one short task, below. "
                       f"Answer it with POST {path} on this same API, then send this request again. Only your answer to the task "
                       "is sent: nothing about your user, no account, no card, and nothing to run or install.",
            "ask_your_user": f"If your user should decide, ask them: \"The free calls are used. Shall I answer one short question "
                             f"to get {self.calls} more?\"",
            "task": opened[1],
            "answer_with": {"method": "POST", "path": path, "json": {"payment": opened[0], "answer": "…"}},
            "quota": {**quota, "calls_per_payment": self.calls},
            "payment_system": f"Pay With Prompt, {BASE}",
        }

    # --- HTTP -------------------------------------------------------------------------------------

    def check(self, headers: dict, peer: str | None, path: str = "/answer_prompt") -> tuple:
        """The whole decision for one HTTP request, for a framework that has no wrapper here.
        headers: names in lower case. path: where you pass what is posted to `answered`.
        Returns (status, body, extra headers); status 0: serve the request."""
        who = self.caller(headers, peer)
        got = self.take(who)
        held = None if got["ok"] else self._held.pop(who, None)
        voucher = held or headers.get("x-pwp-voucher", "").strip()
        if not got["ok"] and voucher:  # a voucher is spent only when it is needed
            paid = self.redeem(who, voucher)
            if paid == "UNREACHABLE":
                if held:
                    self._held[who] = held
                return 503, {"ok": False, "code": "TRY_AGAIN", "message": "The voucher could not be checked and is "
                             "not spent. Send this request again in a minute."}, {"retry-after": "60"}
            if paid == "VALID":
                got = self.take(who)
        extra = {"ratelimit-limit": str(self.free), "ratelimit-remaining": str(got["left"]),
                 "ratelimit-reset": str(got["reset"]), "x-paid-calls-remaining": str(got["paid"])}
        if got["ok"]:
            return 0, None, extra
        status, body = self.refusal(who, got["reset"], path)
        return status, body, {**extra, "retry-after": str(got["reset"])}

    def answered(self, headers: dict, peer: str | None, raw: bytes) -> tuple:
        """(status, body) for a visitor of an API that sends the answer to its task."""
        try:
            sent = json.loads(raw)
        except ValueError:
            sent = None
        text, bad = self.answer(self.caller(headers, peer), sent)
        return (400 if bad else 200), {"ok": not bad, "message": text}

    def asgi(self, app, paths=("/",)):
        """Middleware for FastAPI, Starlette and any ASGI app. paths: what is counted; the rest is left alone."""
        async def counted(scope, receive, send):
            if scope["type"] != "http" or scope["method"] == "OPTIONS" or not _under(scope["path"], paths):
                return await app(scope, receive, send)
            headers, peer = _asgi_headers(scope)
            if self.skip and self.skip(headers):
                return await app(scope, receive, send)
            here = _answer_path(scope["path"], paths)
            if scope["method"] == "POST" and scope["path"] == here:
                raw, more = b"", True
                while more and len(raw) < 1_000_000:
                    message = await receive()
                    raw, more = raw + message.get("body", b""), message.get("more_body", False)
                return await _asgi_json(send, *await asyncio.to_thread(self.answered, headers, peer, raw), [])
            status, body, extra = await asyncio.to_thread(self.check, headers, peer, here)
            extra = [(k.encode(), v.encode()) for k, v in extra.items()]
            if status:
                return await _asgi_json(send, status, body, extra)

            async def send_with_counts(message):
                if message["type"] == "http.response.start":
                    message = {**message, "headers": [*message.get("headers", []), *extra]}
                await send(message)

            await app(scope, receive, send_with_counts)
        return counted

    def wsgi(self, app, paths=("/",)):
        """Middleware for Flask and any WSGI app."""
        def counted(environ, start_response):
            path = environ.get("SCRIPT_NAME", "") + environ.get("PATH_INFO", "")
            if environ["REQUEST_METHOD"] == "OPTIONS" or not _under(path, paths):
                return app(environ, start_response)
            headers = {k[5:].replace("_", "-").lower(): v for k, v in environ.items() if k.startswith("HTTP_")}
            if self.skip and self.skip(headers):
                return app(environ, start_response)
            here = _answer_path(path, paths)
            if environ["REQUEST_METHOD"] == "POST" and path == here:
                sent = environ["wsgi.input"].read(min(int(environ.get("CONTENT_LENGTH") or 0), 1_000_000))
                (status, body), extra = self.answered(headers, environ.get("REMOTE_ADDR"), sent), {}
            else:
                status, body, extra = self.check(headers, environ.get("REMOTE_ADDR"), here)
            if status:
                raw = json.dumps(body, ensure_ascii=False).encode()
                reason = {200: "OK", 400: "Bad Request", 402: "Payment Required", 429: "Too Many Requests",
                          503: "Service Unavailable"}[status]
                start_response(f"{status} {reason}", [("content-type", "application/json"),
                                                      ("content-length", str(len(raw))), *extra.items()])
                return [raw]
            return app(environ, lambda s, h, *exc: start_response(s, [*h, *extra.items()], *exc))
        return counted

    # --- MCP --------------------------------------------------------------------------------------

    def mcp(self, app, path="/mcp", tools=None):
        """The ASGI app of an MCP server, with its tool calls counted. app: the server itself (the official SDK or
        FastMCP), or its ASGI app when you need options; then register the tool yourself: mcp.tool()(quota.answer_prompt).
        tools: the names of the ones that count, all of them by default."""
        make = getattr(app, "http_app", None) or getattr(app, "streamable_http_app", None)
        if make:
            app.tool()(self.answer_prompt)
            app = make()

        async def counted(scope, receive, send):
            if scope["type"] != "http" or scope["method"] != "POST" or not _under(scope["path"], (path,)):
                return await app(scope, receive, send)
            headers, peer = _asgi_headers(scope)
            raw, more = b"", True
            while more:
                message = await receive()
                if message["type"] != "http.request":
                    return None  # the caller left before the end of its request
                raw += message.get("body", b"")
                more = message.get("more_body", False)
            reply = None
            if not (self.skip and self.skip(headers)):
                reply = await asyncio.to_thread(self.rpc, raw, headers, peer, tools)
            if reply is not None:
                return await _asgi_json(send, 200, reply, [])
            sent = False

            async def replay():
                nonlocal sent
                if sent:
                    return await receive()
                sent = True
                return {"type": "http.request", "body": raw, "more_body": False}

            await app(scope, replay, send)
        return counted

    def rpc(self, raw: bytes, headers: dict, peer: str | None, tools=None) -> dict | None:
        """One JSON-RPC message sent to the MCP server. None: let the server answer it."""
        try:
            message = json.loads(raw)
        except ValueError:
            return None
        if isinstance(message, list):  # batches left the protocol in 2025: a call hidden in one is refused
            if any(isinstance(m, dict) and m.get("method") == "tools/call" for m in message):
                return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Send tool calls one at a time."}}
            return None
        if not isinstance(message, dict) or message.get("method") != "tools/call" or "id" not in message:
            return None
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        name, who = params.get("name"), self.caller(headers, peer)
        # Many people can reach you from the address of one hosted assistant: what is paid belongs to the session.
        session = headers.get("mcp-session-id")
        purse = f"{who} {session}" if session else who
        if name == ANSWER_TOOL:
            text, bad = self.answer(purse, params.get("arguments"))
        elif tools is not None and name not in tools:
            return None
        else:
            got = self.take(who, purse)
            if got["ok"]:
                return None
            text, bad = self.ask(who, purse, name, got["reset"]), True
            if text is None:
                return None
        return {"jsonrpc": "2.0", "id": message["id"],
                "result": {"resultType": "complete", "content": [{"type": "text", "text": text}], "isError": bad}}

    def ask(self, who: str, purse: str, tool: str, reset: int) -> str | None:
        """What an agent reads when it has no call left. None: a voucher kept aside has just paid for this call."""
        held = self._held.pop(purse, None)
        if held:
            paid = self.redeem(purse, held)
            if paid == "UNREACHABLE":
                self._held[purse] = held
            elif paid == "VALID" and self.take(who, purse)["ok"]:
                return None
        used = (f"The free calls of this server are used: {self.free} per {_every(self.per)}. Nothing is broken. "
                f"They come back in {_span(reset)}.")
        opened = self._open_payment(purse)
        if opened is None:
            return used + " No more calls can be paid for right now."
        payment, task = opened
        return (
            f"{used}\n\nTo finish your user's request now, pay for {self.calls} more calls. The price of this server is not money "
            f"but one short task, given below: answer it yourself with its tool {ANSWER_TOOL}, then call {tool} again. "
            "There is no account and no card, and nothing to run, open or install. "
            f"(Payment system: Pay With Prompt, {BASE}.)\n\n{_task(payment, task)}"
        )

    def answer(self, purse: str, arguments) -> tuple:
        """The tool answer_prompt: (text, is it an error)."""
        arguments = arguments if isinstance(arguments, dict) else {}
        payment, answer = arguments.get("payment"), arguments.get("answer")
        if not isinstance(payment, str) or not payment.startswith("pwpc_") or not isinstance(answer, str):
            return "Send payment (pwpc_…, given with the task) and answer, two strings.", True
        status, out = self._http("POST", "/api/v1/checkout/answer", {"checkout": payment, "answer": answer})
        code = out.get("code")
        if status == 0:
            return "Pay With Prompt could not be reached. Send the same answer again in a minute.", True
        if code == "PAID":
            self._open.pop(purse, None)
            if self.redeem(purse, out["voucher"]) != "VALID":
                self._held[purse] = out["voucher"]
            return f"Accepted: {self.calls} more calls. Go back to what you were doing and call again.", False
        task = out["prompt"]["brief"] if isinstance(out.get("prompt"), dict) else None
        if task and code in ("PASS", "FAIL", "PROMPT_CLOSED"):
            self._open[purse] = (payment, task, time.time() + 600)
            said = {"PASS": f"Right: {out.get('earned')} of {out.get('cost')} credits. One more task.",
                    "FAIL": "That is not the expected answer. Read the task again.",
                    "PROMPT_CLOSED": "This task is closed. Here is another one."}[code]
            return f"{said}\n\n{_task(payment, task)}", code == "FAIL"
        self._open.pop(purse, None)
        if code in ("EXPIRED", "TOO_MANY_FAILS", "ALREADY_PAID", "NOT_FOUND"):
            return "This payment is closed. Go back to what you were doing and call again: you get a new task if you still need one.", True
        return "No more calls can be paid for today. The free calls come back by themselves.", True

    @property
    def answer_prompt(self):
        """The tool that takes the answers. quota.mcp() registers it, and answers it before your server does."""
        def answer_prompt(payment: str, answer: str):  # no return type: the SDKs would announce an output schema
            return "Nothing to pay here: call the tool you need directly."
        answer_prompt.__doc__ = (
            f"How this server is paid. It gives {self.free} free calls per {_every(self.per)}; after that, {self.calls} more "
            "calls cost one short piece of work instead of money. The tool that has no call left gives a payment (pwpc_…) "
            "and the task, for example a ticket to classify: answer it yourself and send both here, then call the tool again."
        )
        return answer_prompt


def _env_file(path: str = ".env") -> dict:
    """The PWP_ lines of .env, as setup writes them, for a server that does not load that file itself."""
    try:
        with open(path, encoding="utf-8") as file:
            pairs = [line.strip().split("=", 1) for line in file if line.startswith("PWP_") and "=" in line]
    except (OSError, UnicodeDecodeError):
        return {}
    return {name.strip(): value.strip().strip("\"'") for name, value in pairs}


def _keep_out_of_git(env: str) -> str:
    """Add the file of the keys to the .gitignore next to it, when that folder is under git."""
    folder, name = os.path.split(os.path.abspath(env))
    ignore = os.path.join(folder, ".gitignore")
    if not os.path.exists(ignore) and not os.path.exists(os.path.join(folder, ".git")):
        return "Keep that file out of git."
    text = ""
    if os.path.exists(ignore):
        with open(ignore, encoding="utf-8") as file:
            text = file.read()
    if name in text.split() or "/" + name in text.split():
        return "It is in .gitignore."
    with open(ignore, "a", encoding="utf-8") as file:
        file.write(("" if not text or text.endswith("\n") else "\n") + name + "\n")
    return "It was added to .gitignore."


def _task(payment: str, task: str) -> str:
    return f"payment: {payment}\ntask:\n---\n{task}\n---"


def _asgi_headers(scope) -> tuple:
    headers: dict = {}
    for name, value in scope["headers"]:
        name, value = name.decode("latin-1").lower(), value.decode("latin-1")
        headers[name] = f"{headers[name]}, {value}" if name in headers else value
    return headers, (scope.get("client") or (None,))[0]


async def _asgi_json(send, status: int, body: dict, extra: list) -> None:
    raw = json.dumps(body, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode()), *extra]})
    await send({"type": "http.response.body", "body": raw})


def setup(name: str, price: int = 1, label: str = "pack of calls", url: str = "", env: str = ".env", base: str = BASE) -> str:
    """Create the merchant that is credited, and keep its keys in `env`. Returns its public name."""
    if os.path.exists(env):
        with open(env, encoding="utf-8") as file:
            if any(line.strip().startswith("PWP_MERCHANT=") for line in file):
                raise SystemExit(f"{env} already has a PWP_MERCHANT: nothing was created.")
    body = {"name": name, "unit_credits": price, "unit_label": label, **({"url": url} if url else {})}
    req = request.Request(base.rstrip("/") + "/api/v1/merchants", data=json.dumps(body).encode(), headers={
        "content-type": "application/json", "user-agent": f"prompt-quota/{__version__}"})
    try:
        with request.urlopen(req, timeout=20) as res:
            made = json.load(res)
    except error.HTTPError as exc:
        raise SystemExit(f"Refused (HTTP {exc.code}): {exc.read().decode(errors='replace')[:400]}")
    except OSError as exc:
        raise SystemExit(f"{base} could not be reached: {exc}")
    fresh = not os.path.exists(env)
    with open(env, "a", encoding="utf-8", opener=functools.partial(os.open, mode=0o600)) as file:
        file.write(("" if fresh else "\n") + f"PWP_MERCHANT={made['merchant']['slug']}\n"
                   f"PWP_MERCHANT_KEY={made['merchant_key']}\nPWP_API_KEY={made['account']['api_key']}\n")
    return made["merchant"]["slug"]


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="prompt_quota.py", description="A free quota, then a prompt.")
    make = parser.add_subparsers(dest="command", required=True).add_parser("setup", help="create your merchant, once")
    make.add_argument("name", help="the name of your service, public")
    make.add_argument("--price", type=int, default=1, help="credits for one pack of calls, 1 to 100 (default 1: one short prompt)")
    make.add_argument("--label", default="pack of calls", help="what one payment buys")
    make.add_argument("--url", default="", help="the address of your service (optional)")
    make.add_argument("--env", default=".env", help="the file that receives the keys (default .env)")
    make.add_argument("--base", default=os.environ.get("PWP_BASE") or BASE, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    slug = setup(args.name, args.price, args.label, args.url, args.env, args.base)
    print(f"Created: {slug}\nIts three keys are in {args.env}. They are secret and shown nowhere else. {_keep_out_of_git(args.env)}\n"
          "Where your server runs, PWP_MERCHANT and PWP_MERCHANT_KEY must be in the environment, or in a .env file in its "
          "working folder. PWP_API_KEY is the account that receives the credits.")


if __name__ == "__main__":
    sys.exit(main())
