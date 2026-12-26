import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from recruitment import agent_eval, agent_trace as tr
from recruitment.agent_runtime import InvalidEdit, run_skill


class AgentTraceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = patch.object(tr, "DB", Path(folder.name) / "test.sqlite3")
        db.start()
        self.addCleanup(db.stop)

    def test_only_operational_metadata_persisted(self):
        refs = []
        replies = iter([dict(search="机密查询"), dict(message="不保存的回答", evidence=[])])

        def model(_):
            refs.append(tr.usage(dict(prompt_tokens=80, completion_tokens=23)))
            return json.dumps(next(replies))

        with tr.trace("interview") as run:
            run_skill("interview", dict(instruction="简历私密正文"), model, str, knowledge=["机密查询"])
        tr.charge(refs[0], 0.0004)
        data = tr.dashboard()
        steps = data["tasks"][0]["runs"][0]["steps"]
        self.assertEqual([s["kind"] for s in steps], ["context", "model", "tool", "model", "validation"])
        self.assertEqual(steps[1]["usd"], 0.0004)
        self.assertEqual(steps[1]["input"], 80)
        self.assertEqual(steps[2]["hits"], 1)
        self.assertNotIn("usd", steps[3])
        self.assertEqual(data["tasks"][0]["id"], run["id"])
        for text in ("机密查询", "简历私密正文", "不保存的回答"):
            self.assertNotIn(text, json.dumps(data, ensure_ascii=False))

    def test_timeout_and_denial_leave_no_partial_success(self):
        with self.assertRaises(TimeoutError), tr.trace("interview"):
            tr.call_model(lambda _: self.raise_timeout(), [])
        with self.assertRaises(InvalidEdit), tr.trace("document"):
            run_skill("document", {}, lambda _: '{"save":"私人信息"}', str)
        blocked, failed = tr.dashboard()["tasks"]
        self.assertEqual(blocked["runs"][0]["steps"][-1]["kind"], "blocked")
        self.assertEqual(failed["runs"][0]["status"], "failed")
        self.assertTrue(failed["runs"][0]["steps"][0]["failed"])
        self.assertIsNone(tr.CURRENT.get())

    @staticmethod
    def raise_timeout():
        raise TimeoutError

    def test_recording_is_one_task_and_one_vote(self):
        with tr.trace("recording") as first:
            tr.event("context", segments=8)
        with tr.trace("recording", first["id"]):
            tr.event("context", segments=6)
        with tr.trace("document", first["id"]):
            pass
        self.assertEqual(tr.record_feedback(first["id"], "wrong"), ("recording", True))
        self.assertEqual(tr.record_feedback(first["id"], "wrong"), ("recording", False))
        tr.record_feedback(first["id"], "helpful")
        tasks = tr.dashboard()["tasks"]
        self.assertEqual(len(tasks), 2)
        self.assertEqual(len(tasks[1]["runs"]), 2)
        self.assertEqual(tasks[1]["feedback"], "helpful")
        with self.assertRaises(ValueError):
            tr.record_feedback(first["id"], "arbitrary text")
        with self.assertRaises(ValueError):
            tr.record_feedback("unknown", "wrong")

    def test_parallel_calls_are_isolated(self):
        def worker(number):
            with tr.trace("interview") as current:
                tr.event("context", fields=number)
            return current["id"], number

        with ThreadPoolExecutor(4) as pool:
            expected = dict(pool.map(worker, range(12)))
        self.assertEqual({t["id"]: t["runs"][0]["steps"][0]["fields"]
                          for t in tr.dashboard()["tasks"]}, expected)

    def test_storage_failure_does_not_discard_answer(self):
        tr.DB.mkdir()
        with tr.trace("document") as run:
            answer = tr.call_model(lambda _: "草稿", [])
        self.assertEqual(answer, "草稿")
        self.assertIsNone(run["id"])

    def test_offline_eval_never_uses_live_model_or_counts_as_user_task(self):
        with patch("recruitment.agent_service.model_for") as select:
            report = agent_eval.evaluate()
            selected = agent_eval.evaluate(scene="recording", trigger="missing")
            select.assert_not_called()
        self.assertEqual(len(report["cases"]), 9)
        self.assertTrue(all(case["passed"] for case in report["cases"]))
        self.assertEqual({case["scene"] for case in selected["cases"]}, {"recording"})
        self.assertEqual(tr.dashboard()["reports"][0], selected)
        self.assertEqual(tr.dashboard()["tasks"], [])

    def test_eval_detects_bad_model_output(self):
        with patch("recruitment.agent_eval.run_agent", return_value='{"changes":[]}'):
            report = agent_eval.evaluate(scene="document", live=True)
        self.assertFalse(report["cases"][0]["passed"])
        with self.assertRaises(ValueError):
            tr.record_feedback(report["cases"][0]["trace"], "helpful")
