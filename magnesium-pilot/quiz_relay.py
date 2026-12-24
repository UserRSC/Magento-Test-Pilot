"""A single-use loopback adapter for one Hermes quiz session."""
import http.client
import json
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TAG = "qwen4:35b-a3b"
LIMIT = 4096
LOOPBACK = "127.0.0.1"
ENDPOINT = "/v1/chat/completions"
MAX_BODY = 2_000_000


class Exchange:
    def __init__(self, prompt, port, timeout):
        self.prompt = prompt
        self.token = secrets.token_hex(24)
        self.port = port
        self.timeout = timeout
        self.lock = threading.Lock()
        self.claimed = False
        self.closed = False
        self.connection = None
        self.finished = threading.Event()
        self.error = None
        self.answer = []
        self.metrics = {"http": [], "usage": None, "finish": None, "requests": 0}

    def fail(self, reason):
        with self.lock:
            self.error = self.error or reason

    def close(self):
        with self.lock:
            self.closed = True
            conn = self.connection
        if conn and conn.sock:
            try:
                conn.sock.shutdown(socket.SHUT_RDWR)
            except (AttributeError, OSError):
                pass

    def claim(self, body):
        # Only a recognised user task can spend the single generation budget.
        # Never relay system prompts, previous messages or tools.
        users = [m.get("content") for m in body.get("messages", [])
                 if isinstance(m, dict) and m.get("role") == "user"]
        content = users[0] if len(users) == 1 else None
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content
                              if isinstance(p, dict) and p.get("type") == "text")
        with self.lock:
            if self.closed:
                return False
            self.metrics["requests"] += 1
            if self.claimed:
                self.error = self.error or "extra_request"
            elif body.get("model") != TAG:
                self.error = "wrong_model"
            elif not isinstance(content, str) or self.prompt.rstrip() not in content:
                self.error = "wrong_task"
            if self.error:
                return False
            self.claimed = True
            return True

    def observe(self, obj):
        if obj.get("error") or obj.get("model", TAG) != TAG:
            self.fail("provider_error_or_wrong_model")
            return
        usage = obj.get("usage")
        if isinstance(usage, dict):
            self.metrics["usage"] = {k: usage[k] for k in (
                "prompt_tokens", "completion_tokens", "total_tokens") if type(usage.get(k)) is int}
            if self.metrics["usage"].get("completion_tokens", 0) > LIMIT:
                self.fail("output_limit_exceeded")
        for choice in obj.get("choices", []):
            msg = choice.get("delta") or choice.get("message") or {}
            if msg.get("tool_calls") or msg.get("function_call"):
                self.fail("unexpected_tool_request")
            if msg.get("content"):
                self.answer.append(msg["content"])
            finish = choice.get("finish_reason")
            if finish:
                self.metrics["finish"] = finish
                if finish != "stop":
                    self.fail("truncated" if finish == "length" else "unexpected_finish")

    def forward(self, handler, stream):
        payload = {"model": TAG, "temperature": 0, "max_tokens": LIMIT, "stream": stream,
                   "messages": [{"role": "user", "content": self.prompt}]}
        if stream:
            payload["stream_options"] = {"include_usage": True}
        start = time.monotonic()
        with self.lock:
            if self.closed:
                return
            self.connection = conn = http.client.HTTPConnection(LOOPBACK, self.port, timeout=self.timeout)
        try:
            conn.request("POST", ENDPOINT, json.dumps(payload), {"Content-Type": "application/json"})
            response = conn.getresponse()
            self.metrics["http"].append(response.status)
            if response.status != 200:
                self.fail("provider_http_error")
                handler.send_error(502)
                return
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream" if stream else "application/json")
            handler.end_headers()
            if stream:
                total = 0
                while True:
                    line = response.readline(MAX_BODY + 1)
                    total += len(line)
                    if not line or total > MAX_BODY:
                        self.fail("incomplete_stream")
                        break
                    if line.startswith(b"data:"):
                        data = line[5:].strip()
                        if data == b"[DONE]":
                            handler.wfile.write(b"data: [DONE]\n\n")
                            break
                        self.observe(json.loads(data))
                    handler.wfile.write(line)
            else:
                data = response.read(MAX_BODY + 1)
                if len(data) > MAX_BODY:
                    self.fail("oversize_response")
                    return
                self.observe(json.loads(data))
                handler.wfile.write(data)
        except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError):
            self.fail("provider_protocol_error")
        finally:
            conn.close()
            self.metrics["provider_seconds"] = round(time.monotonic() - start, 3)
            self.finished.set()


def listen(exchange):
    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != "/v1/models":
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"object": "list", "data": [
                {"id": TAG, "object": "model", "owned_by": "local"}]}).encode())

        def do_POST(self):
            if self.path != ENDPOINT or self.headers.get("Authorization") != "Bearer " + exchange.token:
                return self.send_error(403)
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= MAX_BODY:
                    raise ValueError
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict) or not exchange.claim(body):
                    return self.send_error(400)
            except (ValueError, TypeError, AttributeError):
                exchange.fail("malformed_request")
                return self.send_error(400)
            exchange.forward(self, body.get("stream") is True)

    server = ThreadingHTTPServer((LOOPBACK, 0), Relay)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    return server
