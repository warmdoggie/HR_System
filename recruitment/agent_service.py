"""Bind the three local HTTP entry points to server-selected agent capabilities."""
import json
import re

if __package__:
    from .agent_trace import CURRENT
    from .agent_context import focus_profile, plain, recent_turns, resume_passages, retrieve
    from .agent_runtime import InvalidEdit, check_claims, run_skill
    from .document_agent import edit_document
    from .model_gateway import model_for
else:
    from agent_trace import CURRENT
    from agent_context import focus_profile, plain, recent_turns, resume_passages, retrieve
    from agent_runtime import InvalidEdit, check_claims, run_skill
    from document_agent import edit_document
    from model_gateway import model_for

INTERVIEW_SKILLS = {
    "compare": "对照岗位要求。列出有简历原句支持的相关经历和仍待核实的差距，不做总体打分。",
    "verify": "优先核实。针对招聘规则、简历缺口和已确认的风险经验，给出一至三项验证方法和观察点。",
    "questions": "准备面试题。参考岗位题库，针对本人经历设计两至三个行为问题，注明考察能力和原文依据。",
}

REVIEW_NOTICE = {
    "conflict": "判断与原话有冲突，请核对原文。",
    "insufficient": "原话不足以支持判断，请核实具体分工和结果。",
    "unverified": "依据尚未核实，请查看原文。",
}


def project(record, fields):
    if not isinstance(record, dict):
        raise InvalidEdit("资料格式错误。")
    return {key: record[key] for key in fields if key in record}


def scope_standards(profile):
    """Keep the target and passing behaviour visible, retrieve extended rubric on demand."""
    axes = profile.get("criteria", [])
    if not isinstance(axes, list) or any(
            not isinstance(row, list) or len(row) < 3 or not isinstance(row[0], str)
            or type(row[1]) is not int or not 1 <= row[1] <= 5
            or not isinstance(row[2], str) for row in axes):
        raise InvalidEdit("请检查岗位能力标准。")
    profile["criteria"] = [row[:3] for row in axes]
    return {str(i): row[:6] for i, row in enumerate(axes) if len(row) > 3}


def chat_answer(data, complete):
    """Forward only a user-initiated turn to the configured chat completions endpoint."""
    if not isinstance(data, dict):
        raise ValueError
    profile, resume, question = data.get("profile"), data.get("resume"), data.get("question")
    brief = data.get("brief")
    history = data.get("history", [])
    live = data.get("live") is True
    if (not isinstance(profile, dict) or not isinstance(resume, str) or (not live and not resume.strip())
            or not isinstance(brief, dict) or brief.get("skill") not in INTERVIEW_SKILLS
            or not isinstance(brief.get("rules"), list) or not isinstance(brief.get("knowledge"), list)
            or not isinstance(question, str) or not question.strip() or len(question) > 1500
            or not isinstance(history, list)):
        raise ValueError
    profile_keys = ("name", "duties", "requirements", "portrait", "criteria", "draft")
    if live:
        profile_keys += ("面试轮次", "上轮反馈", "档案摘要", "历轮面试")
    profile = project(profile, profile_keys)
    standards = scope_standards(profile)
    rounds = {}
    original = profile.pop("历轮面试", [])
    if live and original:
        profile["历轮面试"] = []
        for row in original:
            summary = project(row, ("轮次", "反馈", "交接"))
            key = summary.get("轮次")
            if not isinstance(key, str) or not key or key in rounds:
                raise InvalidEdit("请核对面试轮次。")
            profile["历轮面试"].append(summary)
            pairs = row.get("问答", [])
            if not isinstance(pairs, list) or any(not isinstance(pair, list) or len(pair) != 2
                    or not all(isinstance(text, str) for text in pair) for pair in pairs):
                raise InvalidEdit("请核对面试问答。")
            if pairs:
                rounds[key] = pairs
    recent = []
    for turn in history[-8:]:
        if (not isinstance(turn, dict) or turn.get("role") not in ("user", "assistant")
                or not isinstance(turn.get("content"), str)):
            raise ValueError
        recent.append([turn["role"], turn["content"][:500]])
    fields = ("id", "topic", "kind", "text", "basis", "question", "note")
    rules = [project(row, ("id", "text")) for row in brief["rules"]]
    knowledge = [project(row, fields) for row in brief["knowledge"]]
    more = [project(row, fields) for row in brief.get("more", [])]
    recent = recent_turns(question, recent)
    previous = next((text for role, text in reversed(recent) if role == "user"), "")
    query = question + " " + previous
    focus = plain(profile["criteria"]) + " " + str(profile.get("requirements", ""))
    portrait = focus_profile(profile, query + " " + focus)
    library = knowledge + more
    selected = retrieve(query, library, 3, budget=1800)
    if not selected:
        selected = retrieve(focus, library, 2, budget=1400)
    context = {"招聘规则": rules, "岗位资料": profile, "同岗经验与题库": selected, "recent": recent}
    passages = []
    if len(resume) > 2400:
        passages = resume_passages(resume)
        context["简历片段"] = retrieve(query, passages, 2) or retrieve(focus, passages, 2, fallback=True)
    else:
        context["简历原文"] = resume
    task = dict(task=INTERVIEW_SKILLS[brief["skill"]], instruction=question, context=context)
    if live:
        task["task"] += (" 正在面试中。先给可直接使用的简短问法或核实重点，参考岗位和已有面试记录。"
                         "回答尽量在120字以内。原话由系统附上，无需重复。"
                         "没有简历时只依据已提供的资料。档案摘要和前轮反馈不是简历原话。"
                         "无法听到正在录制的声音，不推测现场回答。")

    def validate(answer):
        evidence = answer.get("evidence")
        if not isinstance(evidence, list) or len(evidence) > 8:
            raise InvalidEdit("请用 evidence 数组列出最多八条依据。")
        quotes = []
        for ref in evidence:
            if isinstance(ref, str) and ref.strip():
                source = next((s for s in context.get("简历片段", [resume]) if ref in s), None)
                if source is None:
                    raise InvalidEdit("只能引用本次已读取的简历原文。")
                start = source.index(ref)
                quotes.append(("简历原文", ref, source[max(0, start-80):start+len(ref)+80]))
            elif isinstance(ref, dict) and set(ref) == {"round", "index"}:
                key, index = ref["round"], ref["index"]
                pairs = context.get("rounds", {}).get(key, []) if isinstance(key, str) else []
                if type(index) is not int or not 0 <= index < len(pairs) or not pairs[index][1].strip():
                    raise InvalidEdit("只能引用已读取的轮次和实际回答下标。")
                quotes.append((f"{key}第{index+1}题", pairs[index][1], pairs[index][1]))
            else:
                raise InvalidEdit("请引用简历连续原文或已查阅的面试回答。")
        message = answer["message"].strip()
        ids = {r["id"] for r in rules + selected}
        for step in context.get("results", []):
            ids.update(r["id"] for r in step["matches"] if "id" in r)
        if not message or any(key not in ids for key in re.findall(r"\[([^\]]+)\]", message)):
            raise InvalidEdit("请核对回复和引用编号。")
        return message, quotes

    def review(validated, model):
        message, quotes = validated
        if quotes:
            verdict = check_claims([{"引文": [q[2] for q in quotes], "说明": message}], model)[0]
            message = REVIEW_NOTICE.get(verdict, message)
        return message + "".join(f"\n{label}　{text}" for label, text, _ in quotes)

    return run_skill("interview", task, complete, validate, rounds=rounds, standards=standards,
                     knowledge=library + portrait, passages=passages,
                     preference=data.get("preference", ""), review=review)


def review_interview(data, complete):
    context = project(data["context"], ("job", "round", "criteria", "rules", "portrait"))
    axes = context["criteria"]
    lines = data["answers"]
    if not isinstance(axes, list) or not axes or not isinstance(lines, list) or not lines:
        raise InvalidEdit("请先确认候选人和岗位标准。")
    if any(not isinstance(row, dict) or type(row.get("n")) is not int or row["n"] < 0
           or not isinstance(row.get("text"), str) or not row["text"].strip()
           or row.get("role", "候选人") != "候选人" for row in lines):
        raise InvalidEdit("转写片段缺失，请重新选择说话人。")
    allowed = {row["n"]: row["text"] for row in lines}
    if len(allowed) != len(lines):
        raise InvalidEdit("转写片段编号重复，请核对录音。")
    lines = [project(row, ("n", "text")) for row in lines]
    context["rules"] = [project(row, ("id", "text")) for row in context.get("rules", [])]
    standards = scope_standards(context)
    query = " ".join(allowed.values())
    portrait = focus_profile(context, query)
    experience = [project(row, ("id", "topic", "text", "basis", "question", "note"))
                  for row in data["context"].get("knowledge", [])]
    context["同岗参考"] = retrieve(query, experience, 2, budget=1200)

    def validate(result):
        evidence = result.get("evidence")
        if not isinstance(evidence, list) or len(evidence) > 2 * len(axes):
            raise InvalidEdit("请按要求返回 evidence 数组，每个维度最多两条。")
        checked = []
        seen = {}
        for item in evidence:
            if not isinstance(item, dict):
                raise InvalidEdit("请返回含 axis、n、note 的对象。")
            axis, n, note = item.get("axis"), item.get("n"), item.get("note")
            if (type(axis) is not int or not 0 <= axis < len(axes)
                    or type(n) is not int or n not in allowed or not isinstance(note, str)
                    or not 0 < len(note.strip()) <= 160):
                raise InvalidEdit("只能引用给定的维度下标和回答原编号，说明限 160 字。")
            refs = seen.setdefault(axis, set())
            if n in refs or len(refs) >= 2:
                raise InvalidEdit("每项能力最多两条不同的原话依据。")
            refs.add(n)
            checked.append({"axis": axis, "n": n, "note": note.strip()})
        return checked

    def review(items, model):
        claims = [{"引文": allowed[item["n"]], "说明": item["note"]} for item in items]
        for item, verdict in zip(items, check_claims(claims, model)):
            item["note"] = REVIEW_NOTICE.get(verdict, item["note"])
        return json.dumps(items, ensure_ascii=False)

    return run_skill("recording", {"context": context, "answers": lines},
                     complete, validate, standards=standards, knowledge=experience + portrait, review=review)


# Public URLs stay compatible with saved copies of the prototype.
ROUTES = {
    "/document-chat": ("document", edit_document, 9 * 1024**2),
    "/interview-chat": ("interview", chat_answer, 1024**2),
    "/recording-review": ("recording", review_interview, 1024**2),
}

INPUTS = {
    "document": {"version", "title", "fields", "references", "sources", "catalog",
                 "preference", "context", "instruction", "images"},
    "interview": {"profile", "resume", "question", "brief", "history", "live", "preference"},
    "recording": {"context", "answers"},
}


class ModelUnavailable(Exception):
    pass


def run_agent(path, data):
    if path not in ROUTES or not isinstance(data, dict):
        raise InvalidEdit("无效的助手请求。")
    scene, handler, _ = ROUTES[path]
    if data.keys() - INPUTS[scene]:
        raise InvalidEdit("当前任务不支持这些参数。")
    if scene == "interview" and data.get("live") is not True:
        scene = "registration"
    model = model_for(scene)
    if model is None:
        raise ModelUnavailable
    run = CURRENT.get()
    if run is not None:
        run["scene"] = scene
        run["model"] = model.name if isinstance(getattr(model, "name", None), str) else "test"
    return handler(data, model)
