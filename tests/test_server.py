#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""server.py 회귀 테스트 — 잘못된 JSON 본문은 500(서버 오류)이 아니라 400으로
응답해야 한다. 엔드포인트별로 응답 코드만 확인하고 렌더링은 하지 않는다."""

import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


class PostBodyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.srv.daemon_threads = True
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def _post(self, path, body):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=body,
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_cancel_bad_json_is_400(self):
        status, payload = self._post("/api/cancel", b"{oops")
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])

    def test_cancel_json_array_is_400(self):
        status, payload = self._post("/api/cancel", b"[1,2]")
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])

    def test_cancel_unknown_job_is_404(self):
        status, payload = self._post("/api/cancel", b'{"job_id": "no-such-job"}')
        self.assertEqual(status, 404)
        self.assertFalse(payload["ok"])

    def test_render_bad_json_is_400(self):
        status, payload = self._post("/api/render", b"{oops")
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])

    def test_health_ok(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/health", timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(resp.status, 200)
        self.assertTrue(payload["ok"])


if __name__ == "__main__":
    unittest.main()
