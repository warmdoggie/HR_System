import json
import unittest
from unittest.mock import Mock, patch

from recruitment import model_gateway as gateway
from recruitment.agent_runtime import InvalidEdit, run_skill
from recruitment.agent_service import ModelUnavailable, run_agent


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        selector = patch("recruitment.agent_service.model_for", return_value=self.model)
        self.select = selector.start()
        self.addCleanup(selector.stop)
        axes = [["排期协调", 3, "独立排班", "制定替补预案", "分工不清", "如何应急？"]]
        self.quote = "当时是主管排的班，我没有参与。"
        profile = {"criteria": axes, "历轮面试": [
            {"轮次": "一面", "反馈": "需要核实", "问答": [["谁安排的？", self.quote]]}]}
        self.live = dict(live=True, question="核对分工", profile=profile, resume="协助主管",
                         brief=dict(skill="verify", rules=[], knowledge=[]))
        self.record = dict(context=dict(criteria=axes), answers=[dict(n=7, text=self.quote)])
        self.item = dict(axis=0, n=7, note="候选人独立安排了替班。")
        self.ref = dict(round="一面", index=0)

    def replies(self, *results):
        self.model.reset_mock()
        self.model.side_effect = [v if isinstance(v, Exception) else json.dumps(v) for v in results]

    def payload(self, turn):
        return json.loads(self.model.call_args_list[turn].args[0][1]["content"])

    def test_live_reads_only_when_requested_and_resolves_original(self):
        self.replies(dict(steps=[dict(round="一面"), dict(standard="0")]),
                     dict(message="主管排的班。", evidence=[self.ref]), dict(verdicts=["supported"]))
        answer = run_agent("/interview-chat", self.live)
        self.assertIn("一面第1题　" + self.quote, answer)
        self.select.assert_called_once_with("interview")
        for text in (self.quote, "制定替补预案"):
            self.assertNotIn(text, str(self.payload(0)))
            self.assertIn(text, str(self.payload(1)))
        self.assertNotIn("协助主管", str(self.payload(2)))
        self.assertNotIn("如何应急", str(self.payload(2)))
        self.replies(dict(message="独立排班", evidence=[self.ref]), dict(message="", evidence=[]))
        with self.assertRaises(InvalidEdit):
            run_agent("/interview-chat", self.live)

    def test_scope_checked_before_any_tool_is_run(self):
        task = {"context": {}}
        self.replies(dict(steps=[dict(standard="0"), dict(round="一面")]))
        with self.assertRaises(InvalidEdit):
            run_skill("recording", task, self.model, str, rounds={"一面": ["不应出现"]},
                      standards={"0": ["排班"]})
        self.assertEqual(task["context"], {})

    def test_wrong_tool_wrong_key_and_unconfirmed_write(self):
        for step in (dict(read="R-1"), dict(round="二面"), dict(standard="7"),
                     dict(save="通过"), dict(message="好", evidence=[], search="排班")):
            self.replies(step)
            with self.assertRaises(InvalidEdit):
                run_agent("/interview-chat", self.live)
            self.assertEqual(self.model.call_count, 1)

    def test_document_scope_and_draft_only(self):
        field = dict(id=0, name="要求", section="profile", draft="原稿", limit=50)
        document = dict(version=2, title="排班", instruction="精简", context={}, references=[],
                        fields=[field], sources={"A": dict(title="参考岗", fields=[["要求", "交接"]])})
        self.replies(dict(read="A"), dict(message="草稿", operations=[dict(op="set", id=0, text="新稿")]))
        result = json.loads(run_agent("/document-chat", document))
        self.select.assert_called_once_with("document")
        self.assertEqual(result["changes"], [dict(id=0, text="新稿")])
        self.assertEqual(field["draft"], "原稿")
        self.replies(dict(read="A"))
        with self.assertRaises(InvalidEdit):
            run_agent("/document-chat", dict(document, sources={}))

    def test_live_only_context_does_not_reach_registration(self):
        self.replies(dict(message="请核实", evidence=[]))
        run_agent("/interview-chat", dict(self.live, live=False))
        self.assertNotIn("历轮面试", str(self.payload(0)))
        self.assertNotIn(self.quote, str(self.payload(0)))
        self.assertEqual(self.model.call_count, 1)

    def test_model_and_scope_cannot_be_set_by_request(self):
        for path, payload in (("/document-chat", dict(model="x")), ("/recording-review", dict(tools=[])),
                              ("/interview-chat", dict(catalog={})), ("/offer", {})):
            with self.assertRaises(InvalidEdit):
                run_agent(path, payload)
        self.select.assert_not_called()
        self.select.return_value = None
        with self.assertRaises(ModelUnavailable):
            run_agent("/interview-chat", dict(self.live, live=False))
        self.select.assert_called_once_with("registration")

    def test_incorrect_claim_with_real_cv_quote(self):
        self.replies(dict(message="独立排班", evidence=["协助主管"]), dict(verdicts=["insufficient"]))
        answer = run_agent("/interview-chat", self.live)
        self.assertNotIn("独立排班", answer)
        self.assertIn("协助主管", answer)
        self.assertIn("不足", answer)

    def test_isolated_review_fails_closed(self):
        for reply, notice in ((dict(verdicts=["conflict"]), "冲突"), (TimeoutError(), "尚未核实"),
                              (dict(verdicts=[]), "尚未核实"), (dict(read="R-1"), "尚未核实")):
            self.replies(dict(message="", evidence=[self.item]), reply)
            result = json.loads(run_agent("/recording-review", self.record))
            self.assertIn(notice, result[0]["note"])
            self.assertNotIn("独立", result[0]["note"])
            self.assertEqual(result[0]["n"], 7)
            self.assertEqual(self.model.call_count, 2)

    def test_no_duplicate_invented_or_wrong_speaker_evidence(self):
        for answers in (self.record["answers"] * 2, [dict(n=7, text="排班", role="面试官")]):
            with self.assertRaises(InvalidEdit):
                run_agent("/recording-review", dict(self.record, answers=answers))
        self.model.assert_not_called()
        for evidence in ([self.item] * 2, [dict(self.item, n=8)]):
            self.replies(*[dict(message="", evidence=evidence)] * 2)
            with self.assertRaises(InvalidEdit):
                run_agent("/recording-review", self.record)

    def test_review_stays_inside_call_limit(self):
        self.record["context"]["criteria"] *= 3
        self.replies(*(dict(standard=str(i)) for i in range(3)), dict(message="", evidence=[self.item]))
        result = run_agent("/recording-review", self.record)
        self.assertIn("尚未核实", result)
        self.assertNotIn("独立", result)
        self.assertEqual(self.model.call_count, 4)

    def test_shared_model_and_legacy_registration_boundary(self):
        with patch.multiple(gateway, CHAT_ENABLED=True, CHAT_URL="https://example.invalid",
                            CHAT_MODEL="mock", DOC_OVERRIDE=False):
            for scene in ("document", "interview", "recording"):
                self.assertEqual(gateway.model_for(scene), gateway.model_for("registration"))
        with patch.multiple(gateway, CHAT_ENABLED=False, DOC_OVERRIDE=False), patch.object(
                gateway, "document_model", return_value="mock"):
            self.assertIsNone(gateway.model_for("registration"))
            for scene in ("interview", "recording"):
                self.assertEqual(gateway.model_for(scene), gateway.model_for("document"))
