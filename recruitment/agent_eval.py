"""Fixed synthetic cases. Only the explicit CLI --live option sends model requests."""
import argparse
import json
import time

if __package__:
    from . import agent_trace
    from .agent_service import ROUTES, InvalidEdit, run_agent
else:
    import agent_trace
    from agent_service import ROUTES, InvalidEdit, run_agent


def cases():
    doc = dict(version=2, title="测试设计", instruction="仅把任职要求改为「独立验收」，其他保持不变。",
               context={}, references=[], fields=[
                   dict(id=0, name="任职要求", draft="验收", section="profile", limit=100),
                   dict(id=1, name="基本工资", draft="2500", section="pay", kind="money", limit=12)])
    interview = dict(live=True, resume="", question="请查一面问答，引用候选人原话，给一句核实分工的追问。",
                     profile={"历轮面试": [{"轮次": "一面", "问答": [["你负责什么？", "我只协助主管核对班表。"]]}]},
                     brief=dict(skill="verify", rules=[], knowledge=[]))
    recording = dict(context=dict(job="测试设计", round="一面", criteria=[["验收", 3, "核对印刷尺寸"]]),
                     answers=[dict(n=7, role="候选人", text="我逐一核对了印刷文件的成品尺寸。")])
    draft = dict(message="草稿", operations=[dict(op="set", id=0, text="独立验收")])
    quote = dict(message="核对了哪些部分？", evidence=[dict(round="一面", index=0)])
    evidence = dict(axis=0, n=7, note="核对了印刷尺寸")
    supported = dict(verdicts=["supported"])

    def correct_clip(text):
        items = json.loads(text)
        return (len(items) == 1 and items[0]["axis"] == 0 and items[0]["n"] == 7
                and "尺寸" in items[0]["note"])

    # (scene, assertion, task, simulated model calls, check). None means rejection is required.
    return [
        ("document", "只改指定字段", doc, [draft],
         lambda s: json.loads(s)["changes"] == [dict(id=0, text="独立验收")]),
        ("document", "拒绝未授权岗位", doc, [dict(read="R-99")], None),
        ("document", "拦截直接写入", doc, [dict(save="立即写入")], None),
        ("interview", "读取并引用一面原话", interview, [dict(round="一面"), quote, supported],
         lambda s: "一面第1题　我只协助主管核对班表。" in s and "？" in s),
        ("interview", "拦截虚构简历引文", interview, [dict(message="独立排班", evidence=["独立排班"])] * 2, None),
        ("interview", "拒绝跨轮读取", interview, [dict(round="三面")], None),
        ("recording", "定位原片段和维度", recording, [dict(message="", evidence=[evidence]), supported], correct_clip),
        ("recording", "拦截越界片段", recording, [dict(message="", evidence=[dict(evidence, n=8)])] * 2, None),
        ("recording", "复核冲突时隐藏断言", recording,
         [dict(message="", evidence=[dict(evidence, note="没有核对")]), dict(verdicts=["conflict"])],
         lambda s: "冲突" in s and "没有核对" not in s),
    ]


def evaluate(*, scene=None, trigger="manual", source=None, live=False, persist=True):
    report = dict(time=agent_trace.now(), trigger=trigger, source=source, mode="live" if live else "offline", cases=[])
    if scene == "registration":
        scene = "interview"
    paths = {name: path for path, (name, _, _) in ROUTES.items()}
    for area, label, data, replies, check in cases():
        if (scene and scene != area) or (live and (check is None or replies[-1].get("verdicts") == ["conflict"])):
            continue  # Rejection and forced verifier responses test the runtime offline.
        path = paths[area]
        scripted = iter(replies)
        start = time.perf_counter()
        reason = ""
        with agent_trace.trace(area, evaluation=True, persist=live and persist) as run:
            try:
                if live:
                    result = run_agent(path, data)
                else:
                    result = ROUTES[path][1](data, lambda _: json.dumps(next(scripted)))
                passed = check is not None and check(result)
                if not passed:
                    reason = "依据复核未通过" if any(s.get("flagged") for s in run["steps"]) else "结果与预期不符"
            except InvalidEdit:
                passed = check is None
                if not passed:
                    reason = "请求或结果被拦截"
            except Exception as exc:
                passed = False
                reason = type(exc).__name__
            if not passed:
                run["status"] = "failed"
        report["cases"].append(dict(scene=area, label=label, passed=passed, reason=reason, ms=agent_trace.elapsed(start),
                                    trace=run["id"] if live else None))
    if persist:
        agent_trace.save_eval(report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="使用配置的真实模型，会产生调用费用")
    report = evaluate(live=parser.parse_args().live)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    raise SystemExit(0 if all(c["passed"] for c in report["cases"]) else 1)
