import json
import unittest
from unittest.mock import Mock, patch

from recruitment.document_agent import InvalidEdit, edit_document
from recruitment.agent_service import chat_answer, review_interview, run_agent


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.turns = []
        self.doc = dict(version=2, title="设计", instruction="参考交付流程", context={}, references=[],
                        fields=[dict(id=0, name="要求", section="profile", draft="原稿", limit=50)])

    def model(self, *answers):
        steps = iter(answers)

        def answer(messages):
            self.turns.append(json.loads(messages[1]["content"]))
            value = next(steps)
            return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return answer

    def test_read_search_repair_on_original_draft(self):
        self.doc["sources"] = {"R-1": dict(title="岗位甲", fields=[["要求", "样品验收"]])}
        self.doc["preference"] = "尽量简洁"
        complete = self.model({"read": "R-1"}, {"search": "样品"},
                              dict(message="草稿", operations=[dict(op="set", id=0, text="部分更新"),
                                                            dict(op="set", id=4, text="越界")]),
                              dict(message="完成", operations=[dict(op="set", id=0, text="正确结果")]))
        answer = json.loads(edit_document(self.doc, complete))
        self.assertEqual(answer["changes"], [{"id": 0, "text": "正确结果"}])
        self.assertEqual(self.turns[0]["context"]["style"], "尽量简洁")
        self.assertIn("样品验收", str(self.turns[2]["context"]["results"]))
        self.assertIn("correction", self.turns[3])
        self.assertEqual(self.turns[3]["fields"][0]["draft"], "原稿")

    def test_scoped_catalog_and_dynamic_retrieval(self):
        self.doc["catalog"] = {"A": dict(title="物流", fields=[["要求", "交付流程"]]),
                               "B": dict(title="会计", fields=[["要求", "报税细节"]])}
        self.doc["context"]["experience"] = [["其他"]]*6 + [["交付流程"]]
        edit_document(self.doc, self.model({"read": "A"}, dict(message="好", operations=[])))
        self.assertEqual(self.turns[0]["available"], {"A": "物流"})
        self.assertEqual(self.turns[0]["context"]["experience"][0], ["交付流程"])
        self.assertNotIn("报税细节", str(self.turns))

    def test_stop_on_repeated_tool_and_bad_format(self):
        self.doc["context"]["experience"] = [["交付流程"]]
        with self.assertRaises(InvalidEdit):
            edit_document(self.doc, self.model({"search": "流程"}, {"search": "流程"}))
        self.assertEqual(len(self.turns), 2)
        with self.assertRaises(InvalidEdit):
            edit_document(self.doc, self.model("bad", "bad"))
        self.assertEqual(len(self.turns), 4)

    def test_batch_plan_only_allows_scoped_reads(self):
        self.doc["sources"] = {"A": dict(title="设计甲", fields=[["要求", "验收"]]),
                               "B": dict(title="设计乙", fields=[["要求", "交付"]])}
        plan = {"steps": [{"read": "A"}, {"read": "B"}, {"search": "验收"}]}
        edit_document(self.doc, self.model(plan, dict(message="完成", operations=[])))
        context = self.turns[1]["context"]
        self.assertEqual(context["source"]["title"], "设计乙")
        self.assertEqual(context["previousSources"][0]["title"], "设计甲")
        self.assertIn("验收", str(context["results"]))
        with self.assertRaises(InvalidEdit):
            edit_document(self.doc, self.model({"steps": [{"save": "A"}]}))

    def test_interview_uses_same_search_and_repair(self):
        data = dict(question="准备问题", profile={}, resume="负责核查交期",
                    brief=dict(skill="questions", rules=[], knowledge=[],
                               more=[dict(id="经验4", text="交期核实")]))
        for error in (dict(message="[经验4]核查", evidence=["夸大业绩"]),
                      dict(message="[经验6]核查", evidence=[])):
            model = self.model(dict(search="交期"), error, dict(message="[经验4]核查", evidence=["核查交期"]),
                               dict(verdicts=["supported"]))
            self.assertIn("简历原文　核查交期", chat_answer(data, model))
            self.assertNotIn("经验4", str(self.turns[-4]))
            self.assertIn("correction", self.turns[-2])

    def test_live_interview_can_ask_about_prior_round_without_a_cv(self):
        data = dict(profile={"上轮反馈": "核对个人分工"}, resume="", question="怎么核实？",
                    brief=dict(skill="questions", rules=[], knowledge=[]))
        complete = Mock(return_value=json.dumps(dict(message="哪些工作是你独立完成的？", evidence=[])))
        with self.assertRaises(ValueError):
            chat_answer(data, complete)
        with patch("recruitment.agent_service.model_for", return_value=complete) as select:
            self.assertIn("独立完成", run_agent("/interview-chat", dict(data, live=True)))
            select.assert_called_once_with("interview")
            self.assertIn("核对个人分工", complete.call_args.args[0][1]["content"])

    def test_recording_only_uses_provided_segments_and_axes(self):
        task = dict(context=dict(criteria=[["验收", 3, "核查尺寸"]]),
                    answers=[dict(n=7, text="交付前我会核查尺寸。")])
        item = dict(axis=0, n=7, note="提到尺寸检查。")
        for invalid in (dict(item, axis=1), dict(item, n=0), dict(item, n=True)):
            bad = json.dumps(dict(message="", evidence=[invalid]))
            good = json.dumps(dict(message="", evidence=[dict(item, start=456, quote="编造")]))
            model = Mock(side_effect=[bad, good, '{"verdicts":["supported"]}'])
            self.assertEqual(json.loads(review_interview(task, model)), [item])
            self.assertEqual(model.call_count, 3)
            with self.assertRaises(InvalidEdit):
                review_interview(task, Mock(return_value=bad))

    def test_no_network_retry(self):
        def timeout(_):
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            edit_document(self.doc, timeout)
