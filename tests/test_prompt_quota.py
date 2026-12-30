"""python3 -m unittest discover tests"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]

import prompt_quota  # noqa: E402
from fake_pwp import FakePwp  # noqa: E402
from prompt_quota import Quota, address  # noqa: E402

A, B = "8.8.4.4", "9.9.9.9"


class Base(unittest.TestCase):
    def setUp(self):
        self.pwp = FakePwp()
        self.addCleanup(self.pwp.server.server_close)
        self.addCleanup(self.pwp.server.shutdown)

    def quota(self, **options):
        return Quota(**{"free": 2, "per": 100, "calls": 3, "merchant": "shop", "key": "pwpm_test", "base": self.pwp.url, **options})


class Address(unittest.TestCase):
    def test_the_caller_cannot_choose_its_address(self):
        self.assertEqual(address({"x-forwarded-for": "1.1.1.1"}, A), A)                    # no proxy: the peer
        self.assertEqual(address({"x-forwarded-for": f"1.1.1.1, {A}"}, "127.0.0.1"), A)    # a proxy: what it wrote last
        self.assertEqual(address({"x-forwarded-for": f"{A}, 10.0.0.7"}, "10.0.0.2"), A)    # two proxies of yours
        self.assertEqual(address({"x-real-ip": A}, "127.0.0.1"), A)
        self.assertEqual(address({}, "127.0.0.1"), "127.0.0.1")
        self.assertEqual(address({}, None), "unknown")

    def test_one_ipv6_network_is_one_visitor(self):
        one, two = address({}, "2a01:e0a:1:2::5"), address({}, "2a01:e0a:1:2:ffff::9")
        self.assertEqual(one, two)
        self.assertNotEqual(one, address({}, "2a01:e0a:1:3::5"))
        self.assertEqual(address({}, "::ffff:8.8.4.4"), A)


class Counting(Base):
    def test_free_calls_then_none_until_the_period_ends(self):
        quota = self.quota()
        self.assertEqual([quota.take(A)["ok"] for _ in range(3)], [True, True, False])
        self.assertTrue(quota.take(B)["ok"])
        now = prompt_quota.time.time()
        with mock.patch.object(prompt_quota.time, "time", lambda: now + 101):
            self.assertEqual(quota.take(A), {"ok": True, "left": 1, "paid": 0, "reset": 100})

    def test_a_voucher_is_spent_only_when_it_is_needed(self):
        quota, head = self.quota(), {"x-pwp-voucher": self.pwp.voucher()}
        self.assertEqual([quota.check(head, A)[0] for _ in range(2)], [0, 0])
        self.assertEqual(len(self.pwp.vouchers), 1)
        self.assertEqual([quota.check(head, A)[0] for _ in range(4)], [0, 0, 0, 402])
        self.assertEqual(quota.check({"x-pwp-voucher": "pwpv_made_up"}, A)[0], 402)
        extra = quota.check({"x-pwp-voucher": self.pwp.voucher()}, A)[2]
        self.assertEqual((extra["ratelimit-remaining"], extra["x-paid-calls-remaining"]), ("0", "2"))

    def test_paid_calls_outlive_the_period(self):
        quota = self.quota(free=0)
        quota.check({"x-pwp-voucher": self.pwp.voucher()}, A)
        now = prompt_quota.time.time()
        with mock.patch.object(prompt_quota.time, "time", lambda: now + 500):
            self.assertEqual([quota.take(A)["ok"] for _ in range(3)], [True, True, False])

    def test_the_402_says_how_to_wait_and_how_to_pay(self):
        quota = self.quota()
        for _ in range(2):
            quota.take(A)
        status, body, headers = quota.check({}, A)
        self.assertEqual((status, body["code"], headers["ratelimit-remaining"]), (402, "PAYMENT_REQUIRED", "0"))
        self.assertEqual(body["quota"]["calls_per_payment"], 3)
        self.assertIn("2 per 2 min", body["message"])
        self.assertEqual((body["task"], body["answer_with"]["path"]), ("2 + 2, digits only.", "/answer_prompt"))
        self.assertIn("Shall I", body["ask_your_user"])
        self.assertNotIn("permission", json.dumps(body))          # whether to ask is for the agent and its user to say

    def test_the_visitor_answers_here_and_ten_refusals_open_one_payment(self):
        quota = self.quota(free=0)
        with ThreadPoolExecutor(10) as pool:
            bodies = list(pool.map(lambda _: quota.check({}, A)[1], range(10)))
        payments = {body["answer_with"]["json"]["payment"] for body in bodies}
        self.assertEqual(len(payments), 1)
        sent = {"payment": payments.pop(), "answer": "5"}
        self.assertEqual(quota.answered({}, A, json.dumps(sent).encode())[0], 400)
        self.assertEqual(quota.answered({}, A, b"not json")[0], 400)
        self.assertEqual(quota.answered({}, A, json.dumps({**sent, "answer": "4"}).encode())[0], 200)
        self.assertEqual([quota.check({}, A)[0] for _ in range(4)], [0, 0, 0, 402])
        self.assertEqual(quota.check({}, B)[0], 402)

    def test_an_answer_accepted_while_the_service_is_down_counts_later(self):
        quota = self.quota(free=0)
        payment = quota.check({}, A)[1]["answer_with"]["json"]["payment"]
        with mock.patch.object(quota, "redeem", lambda *a: "UNREACHABLE"):
            quota.answered({}, A, json.dumps({"payment": payment, "answer": "4"}).encode())
            self.assertEqual(quota.check({}, A)[0], 503)
        self.assertEqual([quota.check({}, A)[0] for _ in range(4)], [0, 0, 0, 402])

    def test_when_pay_with_prompt_is_down_the_free_calls_still_work(self):
        self.pwp.down = True
        quota = self.quota()
        self.assertEqual([quota.check({}, A)[0] for _ in range(3)], [0, 0, 429])
        self.assertEqual(quota.check({"x-pwp-voucher": "pwpv_1"}, A)[0], 503)

    def test_a_file_shares_the_counts_and_holds_no_address(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "quota.db")
            one, two = self.quota(store=path), self.quota(store=path)
            self.assertEqual([one.take(A)["ok"], two.take(A)["ok"], one.take(A)["ok"]], [True, True, False])
            one._db.close(), two._db.close()
            with open(path, "rb") as file:
                self.assertNotIn(A.encode(), file.read())

    def test_no_keys_is_an_error_at_start(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"PWP_MERCHANT": "", "PWP_MERCHANT_KEY": ""}):
            here = os.getcwd()
            os.chdir(folder)
            try:
                with self.assertRaisesRegex(RuntimeError, "setup"):
                    Quota()
                for name in ("PWP_MERCHANT", "PWP_MERCHANT_KEY"):
                    del os.environ[name]
                with open(".env", "w") as file:
                    file.write("OTHER=1\nPWP_MERCHANT=shop\nPWP_MERCHANT_KEY='pwpm_test'\n")
                os.environ["PROMPT_QUOTA_FREE"] = "2"
                quota = Quota(free=20)
                self.assertEqual((quota.merchant, quota.key, quota.free), ("shop", "pwpm_test", 2))
            finally:
                os.chdir(here)


class Http(Base):
    def test_wsgi_counts_only_the_given_paths(self):
        served = []

        def app(environ, start_response):
            served.append(environ["PATH_INFO"])
            start_response("200 OK", [("content-type", "text/plain")])
            return [b"ok"]

        wrapped = self.quota().wsgi(app, ["/api"])

        def get(path, method="GET", sent=b""):
            out = {}
            body = b"".join(wrapped({"REQUEST_METHOD": method, "PATH_INFO": path, "REMOTE_ADDR": A,
                                     "wsgi.input": BytesIO(sent), "CONTENT_LENGTH": str(len(sent))},
                                    lambda s, h, *e: out.update(status=int(s[:3]), headers=dict(h))))
            return out["status"], out["headers"], body

        self.assertEqual([get("/api/x")[0] for _ in range(3)], [200, 200, 402])
        self.assertEqual(json.loads(get("/api/x")[2])["code"], "PAYMENT_REQUIRED")
        self.assertEqual((get("/apixel")[0], get("/")[0], get("/api/x", "OPTIONS")[0]), (200, 200, 200))
        self.assertEqual(len(served), 5)
        ask = json.loads(get("/api/x")[2])["answer_with"]
        self.assertEqual(ask["path"], "/api/answer_prompt")
        done = get(ask["path"], ask["method"], json.dumps({**ask["json"], "answer": "4"}).encode())
        self.assertEqual((done[0], json.loads(done[2])["ok"], get("/api/x")[0]), (200, True, 200))

    def test_asgi(self):
        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        wrapped = self.quota(skip=lambda headers: headers.get("authorization") == "ours").asgi(app, ["/api"])

        def get(path, *headers, body=None):
            sent = []

            async def receive():
                return {"type": "http.request", "body": body, "more_body": False}

            async def send(message):
                sent.append(message)

            asyncio.run(wrapped({"type": "http", "method": "POST" if body else "GET", "path": path, "client": (A, 1),
                                 "headers": list(headers)}, receive, send))
            return sent[0]["status"], dict(sent[0]["headers"]), sent[1]["body"]

        self.assertEqual(get("/api")[1][b"ratelimit-remaining"], b"1")
        self.assertEqual([get("/api")[0], get("/api")[0], get("/")[0]], [200, 402, 200])
        self.assertEqual(get("/api", (b"Authorization", b"ours"))[0], 200)
        ask = json.loads(get("/api")[2])["answer_with"]
        self.assertEqual(ask["path"], "/api/answer_prompt")
        self.assertEqual(get(ask["path"], body=json.dumps({**ask["json"], "answer": "4"}).encode())[0], 200)
        self.assertEqual(get("/api")[0], 200)


class Mcp(Base):
    def call(self, quota, name="lake", arguments=None, session=None, peer=A, tools=None):
        raw = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}})
        out = quota.rpc(raw.encode(), {"mcp-session-id": session} if session else {}, peer, tools)
        return None if out is None else (out["result"]["content"][0]["text"], out["result"]["isError"])

    def test_the_whole_exchange(self):
        quota = self.quota()
        self.assertEqual([self.call(quota), self.call(quota)], [None, None])      # None: the server answers
        text, bad = self.call(quota)
        self.assertTrue(bad)
        self.assertIn("payment: pwpc_1\ntask:\n---\n2 + 2, digits only.\n---", text)
        self.assertEqual(self.call(quota)[0], text)                               # asking again gives the same task
        self.assertIn("not the expected answer", self.call(quota, "answer_prompt", {"payment": "pwpc_1", "answer": "5"})[0])
        self.assertEqual(self.call(quota, "answer_prompt", {"payment": "pwpc_1", "answer": "4"})[1], False)
        self.assertEqual([self.call(quota) for _ in range(3)], [None] * 3)
        self.assertIn("pwpc_", self.call(quota)[0])

    def test_no_address_is_sent_and_the_merchant_key_is(self):
        quota = self.quota(free=0)
        self.call(quota)
        path, body, key = self.pwp.seen[-1]
        self.assertEqual((path, key, body["merchant"]), ("/api/v1/checkout", "pwpm_test", "shop"))
        self.assertNotIn(A, json.dumps(body))
        self.assertEqual(len(body["payer"]), 32)

    def test_a_new_session_has_no_new_free_calls_and_paid_calls_stay_in_theirs(self):
        quota = self.quota()
        self.call(quota, session="one"), self.call(quota, session="one")
        payment = self.call(quota, session="two")[0].split("payment: ")[1].split("\n")[0]
        self.call(quota, "answer_prompt", {"payment": payment, "answer": "4"}, session="two")
        self.assertIsNotNone(self.call(quota, session="one"))
        self.assertIsNone(self.call(quota, session="two"))

    def test_only_the_named_tools_count(self):
        quota = self.quota(free=0)
        self.assertIsNone(self.call(quota, "help", tools=["lake"]))
        self.assertIsNotNone(self.call(quota, "lake", tools=["lake"]))

    def test_a_voucher_that_could_not_be_spent_is_used_at_the_next_call(self):
        quota = self.quota(free=0)
        payment = self.call(quota)[0].split("payment: ")[1].split("\n")[0]
        with mock.patch.object(quota, "redeem", lambda *a: "UNREACHABLE"):
            self.call(quota, "answer_prompt", {"payment": payment, "answer": "4"})
        self.assertEqual([self.call(quota) for _ in range(3)], [None] * 3)
        self.assertIsNotNone(self.call(quota))

    def test_a_server_object_gets_the_tool_and_is_served(self):
        for maker in ("http_app", "streamable_http_app"):
            tools, quota = [], self.quota()

            class Server:
                def tool(self):
                    return tools.append

            setattr(Server, maker, lambda self: "the app")
            self.assertTrue(callable(quota.mcp(Server())))
            self.assertEqual([t.__name__ for t in tools], ["answer_prompt"])

    def test_other_messages_reach_the_server_and_a_batch_hides_nothing(self):
        quota = self.quota(free=0)
        self.assertIsNone(quota.rpc(b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}', {}, A))
        self.assertIsNone(quota.rpc(b"not json", {}, A))
        self.assertIn("error", quota.rpc(b'[{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"lake"}}]', {}, A))


class Setup(Base):
    def test_the_keys_go_to_the_file_and_not_to_the_screen(self):
        with tempfile.TemporaryDirectory() as folder:
            env = os.path.join(folder, ".env")
            with mock.patch("builtins.print") as said:
                prompt_quota.main(["setup", "My API", "--env", env, "--base", self.pwp.url])
            with open(env) as file:
                self.assertEqual(file.read(), "PWP_MERCHANT=shop\nPWP_MERCHANT_KEY=pwpm_test\nPWP_API_KEY=pwp_test\n")
            self.assertNotIn("pwpm_test", str(said.call_args_list))
            self.assertIn("Keep that file out of git", str(said.call_args_list))
            with open(os.path.join(folder, ".gitignore"), "w") as file:
                file.write("*.pyc")
            self.assertIn("added", prompt_quota._keep_out_of_git(env))
            self.assertIn("is in", prompt_quota._keep_out_of_git(env))
            with open(os.path.join(folder, ".gitignore")) as file:
                self.assertEqual(file.read(), "*.pyc\n.env\n")
            with self.assertRaises(SystemExit):
                prompt_quota.main(["setup", "My API", "--env", env, "--base", self.pwp.url])


if __name__ == "__main__":
    unittest.main()
