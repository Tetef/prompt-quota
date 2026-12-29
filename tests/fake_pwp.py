"""A stand-in for Pay With Prompt: the four routes the module uses. The right answer to its task is 4."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakePwp:
    def __init__(self):
        self.open, self.vouchers, self.seen, self.down, self.n = {}, set(), [], False, 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if fake.down:
                    return self.reply(502, {"code": "DOWN"})
                pay = {"checkout": {"url": fake.url + "/api/v1/checkout", "json": {"merchant": "shop", "units": 1}}}
                self.reply(200, {"payment_required": {"ok": False, "code": "PAYMENT_REQUIRED", "message": "…", "pay": pay}})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                fake.seen.append((self.path, body, self.headers.get("x-merchant-key")))
                if fake.down:
                    return self.reply(502, {"code": "DOWN"})
                if self.path == "/api/v1/merchants":
                    return self.reply(201, {"merchant": {"slug": "shop"}, "merchant_key": "pwpm_test", "account": {"api_key": "pwp_test"}})
                if self.path == "/api/v1/checkout":
                    fake.n += 1
                    payment = f"pwpc_{fake.n}"
                    fake.open[payment] = True
                    return self.reply(200, {"checkout": payment, "expires_in": 3600, "prompt": {"id": "p", "brief": "2 + 2, digits only."}})
                if self.path == "/api/v1/checkout/answer":
                    if not fake.open.get(body["checkout"]):
                        return self.reply(410, {"code": "EXPIRED"})
                    if body["answer"] != "4":
                        return self.reply(200, {"code": "FAIL", "prompt": {"id": "p", "brief": "2 + 2, digits only."}})
                    fake.open[body["checkout"]] = False
                    return self.reply(200, {"code": "PAID", "voucher": fake.voucher()})
                if self.headers.get("x-merchant-key") == "pwpm_test" and body["token"] in fake.vouchers:
                    fake.vouchers.remove(body["token"])
                    return self.reply(200, {"code": "VALID"})
                return self.reply(409, {"code": "ALREADY_SPENT"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def voucher(self):
        self.n += 1
        self.vouchers.add(f"pwpv_{self.n}")
        return f"pwpv_{self.n}"
