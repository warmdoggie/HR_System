import json
import unittest
from unittest.mock import Mock

from recruitment.agent_context import recent_turns, retrieve
from recruitment.agent_service import InvalidEdit, chat_answer, review_interview
from recruitment.document_agent import edit_document


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.fields = [
            dict(id=0, section="profile", name="任职要求", draft="核对交付物", limit=100),
            dict(id=1, section="screen", name="必备条件", draft="包装打样" * 330, limit=1500),
            dict(id=2, section="traits", name="软素质", draft="耐心细致" * 320, limit=1500),
            dict(id=3, section="rules", name="补充规则", draft="以原文件为准", limit=500)]
        self.doc = dict(version=2, title="设计", instruction="精简任职要求", context={}, references=[],
                        fields=self.fields)
        self.cv = "库存管理。" * 260 + "日常采购。" * 520 + "最后还负责校对印刷色卡。"
        self.live = dict(live=True, profile={}, resume=self.cv, question="库存管理",
                         brief=dict(skill="verify", rules=[], knowledge=[]))
        self.reply = dict(message="完成", operations=[])

    def model(self, *replies):
        self.calls = Mock(side_effect=[json.dumps(x) for x in replies])
        return self.calls

    def turn(self, i):
        return json.loads(self.calls.call_args_list[i].args[0][1]["content"])

    def test_document_visible_fields_keep_ids_and_rules(self):
        self.fields[2]["original"] = "细心"
        reply = dict(message="修改", operations=[dict(op="set", id=1, text="打样")])
        result = edit_document(self.doc, self.model(dict(section="screen"), reply))
        self.assertEqual([f["id"] for f in self.turn(0)["fields"]], [0, 2, 3])
        self.assertEqual(self.turn(0)["pending"], ["screen"])
        self.assertNotIn("包装打样", str(self.turn(0)))
        self.assertEqual(json.loads(result)["changes"], [dict(id=1, text="打样")])
        with self.assertRaises(InvalidEdit):
            edit_document(self.doc, self.model(reply, reply))

    def test_hidden_reference_is_preserved_until_loaded(self):
        refs = [dict(id=f"r{i}", topic="制版", behavior=str(i) * 700, basis="看原稿", probe="")
                for i in range(4)]
        self.doc["references"] = refs
        delete = dict(message="移除", operations=[dict(op="delete", id="r3")])
        with self.assertRaises(InvalidEdit):
            edit_document(self.doc, self.model(delete, delete))
        result = edit_document(self.doc, self.model(dict(section="all"), delete))
        self.assertEqual(json.loads(result)["references"], refs[:-1])

    def test_search_can_discover_job_outside_initial_shortlist(self):
        self.doc["catalog"] = {"B": dict(title="包装印刷", fields=[["颜色", "核对色卡编号"]]),
                               "C": dict(title="会计", fields=[["税率", "财务专用内容"]])}
        with self.assertRaises(InvalidEdit):
            edit_document(self.doc, self.model(dict(read="B")))
        edit_document(self.doc, self.model(dict(search="色卡"), dict(read="B"), self.reply))
        self.assertEqual(self.turn(0)["available"], {})
        self.assertEqual(self.turn(1)["available"], {"B": "包装印刷"})
        self.assertIn("核对色卡编号", str(self.turn(2)["context"]["source"]))
        self.assertNotIn("财务专用内容", str(self.turn(2)))

    def test_long_cv_quote_requires_retrieval(self):
        reply = dict(message="核对色卡", evidence=["校对印刷色卡"])
        with self.assertRaises(InvalidEdit):
            chat_answer(self.live, self.model(reply, reply))
        answer = chat_answer(self.live, self.model(dict(resume="色卡"), reply, dict(verdicts=["supported"])))
        self.assertNotIn("印刷色卡", str(self.turn(0)))
        self.assertIn("印刷色卡", str(self.turn(1)))
        self.assertIn("简历原文　校对印刷色卡", answer)

    def test_retrieval_of_existing_excerpt_is_acknowledged(self):
        self.live["resume"] = "库存管理。" + "日常采购。" * 600
        chat_answer(self.live, self.model(dict(resume="库存管理"), dict(message="核实", evidence=[])))
        self.assertEqual(self.turn(1)["completed"], [dict(resume="库存管理")])
        self.assertTrue(self.turn(1)["context"]["简历检索"][0]["片段下标"])
        self.assertEqual(self.turn(0)["context"]["简历片段"], self.turn(1)["context"]["简历片段"])

    def test_rules_and_screening_requirements_survive_context_selection(self):
        self.live["brief"]["rules"] = [dict(id="公司1", text="以原件为准")]
        self.live["profile"]["portrait"] = {"必备条件": "会计职称", "胜任力红线": "数据失真",
                                            "岗位难点": "供应链交接" * 300}
        chat_answer(self.live, self.model(dict(message="核实", evidence=[])))
        first = str(self.turn(0))
        for text in ("会计职称", "数据失真", "以原件为准"):
            self.assertIn(text, first)
        self.assertNotIn("供应链交接", first)

    def test_unseen_knowledge_id_is_rejected(self):
        self.live["brief"]["knowledge"] = [dict(id="经验9", text="校对色卡")]
        reply = dict(message="[经验9]核对", evidence=[])
        with self.assertRaises(InvalidEdit):
            chat_answer(self.live, self.model(reply, reply))
        self.assertIn("经验9", chat_answer(self.live, self.model(dict(search="色卡"), reply)))
        self.assertNotIn("经验9", str(self.turn(0)))

    def test_recording_uses_knowledge_without_turning_it_into_testimony(self):
        context = dict(criteria=[["验收", 3, "核对尺寸"]], knowledge=[dict(id="经验1", text="核对色卡")])
        data = dict(context=context, answers=[dict(n=3, text="我负责印刷。")])
        reply = dict(message="", evidence=[dict(axis=0, n=3, note="独立核对色卡")])
        result = review_interview(data, self.model(dict(search="色卡"), reply, dict(verdicts=["insufficient"])))
        self.assertNotIn("色卡", str(self.turn(0)))
        self.assertIn("核对色卡", str(self.turn(1)))
        self.assertEqual(self.turn(2)[0]["引文"], "我负责印刷。")
        self.assertIn("不足", result)
        with self.assertRaises(InvalidEdit):
            review_interview(data, self.model(dict(resume="色卡")))

    def test_history_keeps_current_and_relevant_pair_in_order(self):
        rows = [["user", "物流"], ["assistant", "交期"], ["user", "包装"], ["assistant", "检查"],
                ["user", "运营"], ["assistant", "直播"]]
        self.assertEqual(recent_turns("物流", rows), rows[:2]+rows[-2:])
        self.assertEqual(recent_turns("财务", rows), rows[-2:])

    def test_limits_and_empty_results(self):
        self.assertEqual(retrieve("对账", ["无关", "对账"*1000], budget=100), [])
        self.assertEqual(retrieve("SKU-23", ["SKU-2", "SKU-23"]), ["SKU-23"])
        self.live["brief"]["rules"] = [dict(id="公司1", text="规则"*17000)]
        with self.assertRaises(InvalidEdit):
            chat_answer(self.live, self.model({}))
        self.calls.assert_not_called()
