"""A claim by instance id gets no challenge from the store (the id is the proof).
The client must go on to finish rather than stop at "The store issued no challenge",
or no localhost install can ever collect what it bought."""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import catalog  # noqa: E402


class _Resp:
    def __init__(self, data, status=200):
        self._d, self.status_code = data, status

    def json(self):
        return self._d

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class ClaimById(unittest.TestCase):
    def _run(self, start_reply):
        calls = []

        def post(url, params=None, **kw):
            calls.append(url.rsplit("/", 1)[-1])
            if url.endswith("/claim/start"):
                return _Resp(start_reply)
            return _Resp({"licence_key": "K", "modules": ["mt5-gateway"], "expires_at": None})

        fake = types.SimpleNamespace(post=post)
        with mock.patch.dict(sys.modules, {"curl_cffi": types.SimpleNamespace(requests=fake),
                                           "curl_cffi.requests": fake}), \
             mock.patch.object(catalog, "licence_key", return_value=""), \
             mock.patch.object(catalog, "set_licence_key") as saved:
            out = catalog.claim("es-" + "a" * 64)
        return out, calls, saved

    def test_id_claim_with_empty_challenge_finishes(self):
        out, calls, saved = self._run({"claim_token": "t", "challenge": "", "by_id": True})
        self.assertEqual(calls, ["start", "finish"])
        self.assertTrue(out["applied"])
        saved.assert_called_once_with("K")

    def test_host_claim_without_challenge_still_refused(self):
        out, calls, saved = self._run({"claim_token": "t", "challenge": ""})
        self.assertEqual(calls, ["start"])
        self.assertFalse(out["applied"])
        saved.assert_not_called()


if __name__ == "__main__":
    unittest.main()
