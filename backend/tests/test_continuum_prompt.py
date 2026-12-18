"""Each Continuum desk's prompt can be rewritten and put back, like Hexapus's, with standing
instructions after it; what the app needs whatever the text says is always added last."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi import HTTPException  # noqa: E402

import continuum as ct  # noqa: E402
import continuum_api as api  # noqa: E402


class Assembly(unittest.TestCase):
    def test_a_desk_on_the_default_gets_the_default(self):
        s = ct.system_for({"prompt": "", "instructions": ""})
        self.assertTrue(s.startswith(ct.DEFAULT_PROMPT))
        self.assertTrue(s.endswith(ct.LOCKED))
        self.assertEqual(s, ct.SYSTEM)

    def test_an_edited_prompt_replaces_the_default_but_never_the_locked_part(self):
        s = ct.system_for({"prompt": "Only ever run one gold goal at a time.", "instructions": ""})
        self.assertTrue(s.startswith("Only ever run one gold goal at a time."))
        self.assertNotIn("You are the Continuum Transfunctioner", s)
        self.assertTrue(s.endswith(ct.LOCKED))
        self.assertIn("Answer with JSON:", s)
        self.assertIn("you never trade yourself", s)

    def test_instructions_come_after_the_prompt_and_before_the_locked_part(self):
        s = ct.system_for({"prompt": "", "instructions": "Keep crypto for the weekends."})
        mine = s.index("Keep crypto for the weekends.")
        self.assertGreater(mine, s.index("Plain sentences, no padding"))
        self.assertLess(mine, s.index(ct.LOCKED))
        self.assertIn("win where they disagree, inside the client's settings", s)

    def test_what_the_app_needs_is_locked_not_editable(self):
        self.assertIn("Answer with JSON:", ct.LOCKED)
        self.assertNotIn("Answer with JSON:", ct.DEFAULT_PROMPT)
        self.assertIn("Never name the AI model", ct.LOCKED)
        self.assertNotIn("—", ct.SYSTEM)


class Saving(unittest.TestCase):
    def row(self, prompt="", instructions=""):
        return {"id": "d1", "user_id": "u1", "settings": {"account": "123"}, "prompt": prompt,
                "instructions": instructions}

    def put(self, body, after=None):
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        with mock.patch.object(api, "_desk", return_value=self.row()), \
                mock.patch.object(api.db, "connect", return_value=conn), \
                mock.patch.object(ct, "log") as log, \
                mock.patch.object(ct, "get", return_value=after or self.row()):
            out = api.save_prompt(body, None, {"id": "u1"})
        sql = [c.args for c in conn.execute.call_args_list]
        return out, sql, log

    def test_the_default_text_saved_is_stored_as_no_edit(self):
        _out, sql, _log = self.put({"prompt": ct.DEFAULT_PROMPT + "\n"})
        self.assertEqual(sql[0][1][0], None)

    def test_an_edit_is_stored_and_logged(self):
        _out, sql, log = self.put({"prompt": "Be patient."})
        self.assertIn("prompt = %s", sql[0][0])
        self.assertEqual(sql[0][1][0], "Be patient.")
        self.assertIn("changed its prompt", log.call_args.args[2])

    def test_reset_and_instructions(self):
        _out, sql, log = self.put({"reset_prompt": True, "instructions": "  No energy.  "})
        self.assertIn("instructions = %s", sql[0][0])
        self.assertIn("prompt = NULL", sql[0][0])
        self.assertEqual(sql[0][1][0], "No energy.")
        self.assertIn("back to the default", log.call_args.args[2])

    def test_empty_and_too_long_are_refused(self):
        with self.assertRaises(HTTPException):
            self.put({"prompt": "   "})
        with self.assertRaises(HTTPException):
            self.put({"prompt": "x" * (ct.MAX_PROMPT_CHARS + 1)})

    def test_the_page_gets_the_prompt_the_default_and_whether_it_is_edited(self):
        out, _sql, _log = self.put({"instructions": "x"}, after=self.row(prompt="Mine."))
        self.assertEqual(out["prompt"], "Mine.")
        self.assertTrue(out["edited"])
        self.assertEqual(out["default_prompt"], ct.DEFAULT_PROMPT)
        self.assertNotIn("Answer with JSON", out["locked"])


if __name__ == "__main__":
    unittest.main()
