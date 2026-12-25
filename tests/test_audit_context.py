import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts import dshsession


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class AuditContextTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "session.v4.jsonl"

    def audit(self, calls, results):
        rows = [{"type": "session", "version": 4, "id": "synthetic"}]
        for call_id, arguments in calls:
            rows.append({"type": "tool/call", "data": {
                "callId": call_id, "name": "read", "arguments": arguments}})
        for call_id in results:
            message = {"role": "tool", "content": [], "toolCallId": call_id,
                       "source": {"kind": "tool", "callId": call_id}}
            rows.append({"type": "tool/result", "data": {"message": message}})
        for seq, row in enumerate(rows[1:]):
            row.update(seq=seq, time=seq)
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return json.loads(subprocess.check_output([
            sys.executable, SCRIPTS / "audit_context.py", "--session", self.path, "--json"
        ]))["duplicateToolCalls"]

    def test_long_common_prefix(self):
        prefix = "p" * 400
        self.assertEqual(self.audit([("a", prefix + "1"), ("b", prefix + "2")], ["a", "b"]), [])

    def test_distinct_completed_ids(self):
        args = "x" * 500
        calls = [("a", args), ("b", args), ("pending", args)]
        self.assertEqual(self.audit(calls, ["a", "b", "orphan"]),
                         [{"name": "read", "count": 2, "arguments": args[:160]}])

    def test_duplicate_result_is_a_structural_problem(self):
        repeats = self.audit([("a", "{}")], ["a", "a"])
        lines, events, errors = dshsession.load_events(str(self.path))
        problems = dshsession.validate(events, errors, lines)["problems"]
        self.assertIn("seq 2: duplicate tool/result for callId a", problems)
        self.assertEqual(repeats, [])

    def test_structured_arguments_are_not_string_arguments(self):
        args = {"a": 1, "b": 2}
        calls = [("a", args), ("b", {"b": 2, "a": 1}), ("c", '{"a":1,"b":2}')]
        self.assertEqual(self.audit(calls, ["a", "b", "c"]),
                         [{"name": "read", "count": 2, "arguments": '{"a":1,"b":2}'}])

    def test_snapshot_and_order(self):
        self.audit([("a", "{}"), ("b", "{}")], ["a", "b"])
        header, a, b, ra, rb = self.path.read_bytes().splitlines()
        # A replay and a result preceding its own call cannot complete a second ID.
        raw = b"\n".join([header, a, ra, a, ra, rb, b]) + b"\n"
        from unittest.mock import patch
        with patch.object(dshsession, "read_bytes", return_value=raw) as read:
            with patch.dict(sys.modules, {"dshsession": dshsession}):
                from scripts import audit_context
                result = audit_context.audit(str(self.path))
        read.assert_called_once()
        self.assertEqual(result["logBytes"], len(raw))
        self.assertEqual(result["duplicateToolCalls"], [])
