import json
import unittest

from recruitment.document_agent import InvalidEdit, edit_document


class DocumentAgentTests(unittest.TestCase):
    def setUp(self):
        self.doc = dict(version=2, title="岗位", instruction="请整理", context={}, references=[],
                        fields=[dict(id=0, name="要求", section="profile", draft="甲。乙。", limit=40),
                                dict(id=1, name="职责", section="profile", draft="", limit=40),
                                dict(id=2, name="级别", section="axes", draft="3", kind="level", limit=1)])

    def apply(self, *operations):
        def model(messages):
            return json.dumps(dict(message="草稿", operations=operations))
        return json.loads(edit_document(self.doc, model))

    def test_workflow_does_not_depend_on_wording(self):
        for instruction in ("整理", "把题目移到面试参考", "Please reorganize this"):
            self.doc["instruction"] = instruction
            result = self.apply(dict(op="set", id=0, text="甲。"), dict(op="add", type="question",
                                topic="交付", behavior="乙。", basis="核对交付"))
            self.assertEqual(result["changes"], [dict(id=0, text="甲。")])
            self.assertEqual(result["references"][0]["behavior"], "乙。")
        self.doc["references"] = result["references"]
        key = self.doc["references"][0]["id"]
        self.assertEqual(self.apply(dict(op="update", id=key, topic="验收"))["references"][0]["topic"], "验收")
        self.assertEqual(self.apply(dict(op="delete", id=key))["references"], [])

    def test_order_is_independent_of_content(self):
        for key, name in zip(("A1", "A2", "A3"), ("采购", "沟通", "交付")):
            self.doc["fields"].append(dict(id=len(self.doc["fields"]), section="axes",
                                           kind="axis", key=key, draft=name, limit=12))
        self.doc["fields"].append(dict(id=6, section="axes", kind="order", draft="A1,A2,A3", limit=30))
        order = dict(op="set", id=6, text="A3,A1,A2")
        rename = dict(op="set", id=3, text="询价")
        for ops in ((order, rename), (rename, order)):
            self.assertEqual(self.apply(*ops)["changes"], [dict(id=3, text="询价"), dict(id=6, text="A3,A1,A2")])
        for bad in ("A1,A1,A2", "A1,A2", "A1,A3,A4"):
            with self.assertRaises(InvalidEdit):
                self.apply(rename, dict(order, text=bad))
        with self.assertRaises(InvalidEdit):
            self.apply(dict(op="set", id=3, text="沟通"), dict(op="set", id=4, text="采购"))

    def test_pay_is_a_numeric_monthly_amount(self):
        self.doc["fields"].append(dict(id=3, name="基本工资", section="pay", kind="money",
                                       draft="2500", limit=12))
        self.assertEqual(self.apply(dict(op="set", id=3, text="3000.50"))["changes"],
                         [dict(id=3, text="3000.50")])
        for bad in ("", "-1", "三千元", "3k", "1.234", "2500+奖金"):
            with self.assertRaises(InvalidEdit):
                self.apply(dict(op="set", id=3, text=bad))

    def test_atomic_rejection(self):
        move = dict(op="move", id=0, to=1, text="乙。")
        self.assertEqual(self.apply(move)["changes"], [dict(id=0, text="甲。"), dict(id=1, text="乙。")])
        for invalid in (dict(op="set", id=2, text="9"), dict(op="delete", id="unknown"),
                        dict(op="set", id=-1, text="x"), dict(op="save"), move):
            with self.assertRaises(InvalidEdit):
                self.apply(move, invalid)
            self.assertEqual(self.doc["fields"][0]["draft"], "甲。乙。")

    def test_only_named_sources_can_be_read(self):
        self.doc["sources"] = {"R-17": {"title": "采购", "fields": [["职责", "询价"]]}}
        def model(messages):
            doc = json.loads(messages[1]["content"])
            if "source" not in doc["context"]:
                self.assertNotIn("询价", messages[1]["content"])
                return '{"read":"R-17"}'
            self.assertEqual(doc["context"]["source"]["title"], "采购")
            return '{"message":"OK","operations":[]}'
        self.assertEqual(json.loads(edit_document(self.doc, model))["changes"], [])
        with self.assertRaises(InvalidEdit):
            edit_document(self.doc, lambda _: '{"read":"unknown"}')

    def test_rules_cannot_receive_questions(self):
        self.doc["fields"] = [dict(id=0, name="公司规则", draft="", section="rules", limit=60)]
        with self.assertRaises(InvalidEdit):
            self.apply(dict(op="add", type="question", topic="交付", behavior="乙", basis="核对"))

    def test_portrait_fields_are_independent_from_scoring_and_requirements(self):
        self.doc["fields"].extend([
            dict(id=3, name="必备条件", section="screen", draft="", limit=1500),
            dict(id=4, name="软素质与可观察行为", section="traits", draft="", limit=1500),
            dict(id=5, name="核算 · STAR 提问", section="axes", kind="guide", draft="原问题", limit=260),
            dict(id=6, name="核算 · 合格表现", section="axes", draft="能独立核算", limit=260),
        ])
        changes = [dict(id=3, text="有独立核算经历"), dict(id=4, text="核对单位和金额"), dict(id=5, text="")]
        self.assertEqual(self.apply(*[dict(op="set", **c) for c in changes])["changes"], changes)
        with self.assertRaises(InvalidEdit):
            self.apply(dict(op="set", id=6, text=""))

    def test_pasted_images_are_separate_from_document_text(self):
        self.doc["images"] = ["data:image/jpeg;base64,/9j/2Q=="]
        self.doc["context"]["experience"] = [["交付流程"]]
        replies = iter(['{"search":"交付"}', '{"message":"完成","operations":[]}'])

        def model(messages):
            text, image = messages[1]["content"]
            self.assertEqual(json.loads(text["text"])["instruction"], "请整理")
            self.assertNotIn("data:image", text["text"])
            self.assertEqual(image, {"type": "image_url", "image_url": {"url": self.doc["images"][0]}})
            return next(replies)

        result = edit_document(self.doc, model)
        self.assertNotIn("data:image", result)

    def test_invalid_images_never_reach_model(self):
        for images in (["https://example.org/a.jpg"], ["data:image/jpeg;base64,invalid"],
                       ["data:image/jpeg;base64,YQ=="], ["data:image/jpeg;base64,/9j/2Q=="] * 5):
            self.doc["images"] = images
            with self.assertRaises(InvalidEdit):
                edit_document(self.doc, lambda _: self.fail("invalid image forwarded"))
