"""Model-independent document tools. Return drafts only; the browser owns persistence."""
import base64
import json
import re


if __package__:
    from .agent_context import recent_turns, retrieve
    from .agent_runtime import InvalidEdit, run_skill
else:
    from agent_context import recent_turns, retrieve
    from agent_runtime import InvalidEdit, run_skill


def apply_operations(fields, references, operations, allow_references, visible):
    values = [f["draft"] for f in fields]
    refs = {r["id"]: dict(r) for r in references}
    if not isinstance(operations, list) or len(refs) != len(references):
        raise InvalidEdit("无法识别这组修改，原稿已保留。")
    props = {"topic", "behavior", "basis", "probe"}
    for n, op in enumerate(operations):
        if not isinstance(op, dict):
            raise InvalidEdit("操作格式不正确。")
        action, i = op.get("op"), op.get("id")
        if action in ("set", "move"):
            text = op.get("text")
            if type(i) is not int or i not in visible or not isinstance(text, str):
                raise InvalidEdit("只能修改已读取的当前文档字段。")
            if action == "set":
                values[i] = text.strip()
            else:
                target = op.get("to")
                if (type(target) is not int or target not in visible or i == target
                        or not text.strip() or values[i].count(text) != 1):
                    raise InvalidEdit("无法唯一定位要移动的原文，请指出起止位置。")
                values[i] = values[i].replace(text, "", 1).strip()
                values[target] = (values[target] + "\n" + text).strip()
            continue
        if not allow_references:
            raise InvalidEdit("当前文档没有可编辑的面试参考。")
        if action == "add" and op.get("type") in ("question", "case"):
            i = f"new{len(refs)}_{n}"
            while i in refs:
                i += "_"
            refs[i] = {"id": i, "type": op["type"], "probe": ""}
        elif action in ("delete", "update") and isinstance(i, str) and i in visible and i in refs:
            if action == "delete":
                del refs[i]
                continue
        else:
            raise InvalidEdit("无法执行此操作，或所选条目为只读。")
        for key in props.intersection(op):
            if not isinstance(op[key], str):
                raise InvalidEdit("面试参考中的内容应为文本。")
            refs[i][key] = op[key].strip()

    identities = {f["draft"]: f["key"] for f in fields if f.get("kind") == "axis" and f.get("key")}
    axes = set()
    changes = []
    for i, (f, value) in enumerate(zip(fields, values)):
        if f.get("kind") == "axis":
            if not value or value in axes:
                raise InvalidEdit("能力维度不能为空或重名。")
            if value in identities and identities[value] != f.get("key"):
                raise InvalidEdit("移动已有能力请修改顺序字段，保留各能力原有的编号和内容。")
            axes.add(value)
        if f.get("kind") == "order":
            keys = [key.strip() for key in value.split(",")]
            if sorted(keys) != sorted(identities.values()):
                raise InvalidEdit("顺序必须包含每个能力编号各一次，用英文逗号隔开。")
            value = ",".join(keys)
        if value == f["draft"]:
            continue
        if f.get("kind") == "money" and not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", value):
            raise InvalidEdit("基本工资请按元/月填写数字，最多两位小数。")
        if (len(value) > f["limit"] or (not value and f["section"] == "axes" and f.get("kind") != "guide")
                or (f.get("kind") == "level" and value not in ("1", "2", "3", "4", "5"))):
            raise InvalidEdit("请检查字段长度、能力标准及目标等级。")
        changes.append({"id": i, "text": value})
    previous = {r["id"]: r for r in references}
    for i, r in refs.items():
        if r == previous.get(i):
            continue
        if any(not r.get(k) or len(r[k]) > limit for k, limit in
               (("topic", 48), ("behavior", 800), ("basis", 800))) or len(r["probe"]) > 800:
            raise InvalidEdit("面试参考需要考察能力、内容和目的，请检查是否缺项或过长。")
        if any(i != j and r["behavior"] == other["behavior"] for j, other in refs.items()):
            raise InvalidEdit("面试参考里已经有相同内容，请合并或改写。")
    return changes, list(refs.values())


def document_images(images):
    """The browser re-encodes pasted bitmaps as JPEG. Never resolve external URLs."""
    if not isinstance(images, list) or len(images) > 4:
        raise InvalidEdit("一次最多发送 4 张图片。")
    prefix = "data:image/jpeg;base64,"
    for image in images:
        if not isinstance(image, str) or not image.startswith(prefix) or len(image) > 2 * 1024**2:
            raise InvalidEdit("图片格式不支持或过大，请重新截图。")
        try:
            raw = base64.b64decode(image[len(prefix):], validate=True)
        except ValueError:
            raise InvalidEdit("图片数据不完整，请重新粘贴。") from None
        if not raw.startswith(b"\xff\xd8\xff") or not raw.endswith(b"\xff\xd9"):
            raise InvalidEdit("图片数据不完整，请重新粘贴。")
    return images


def focus_document(doc):
    """Keep original IDs even if the model only sees a subset of a large draft."""
    sections = {}
    fields = doc["fields"]
    if len(json.dumps(fields, ensure_ascii=False)) > 2500:
        names = [(f["section"], f.get("name", "")) for f in fields]
        selected = {section for section, _ in retrieve(doc["instruction"], names, 5)}
        if not selected:
            content = [(f["section"], f["draft"]) for f in fields]
            selected.update(section for section, _ in retrieve(doc["instruction"], content, 2))
        selected.update(f["section"] for f in fields if "original" in f)
        if not selected:
            selected.add("profile")
        doc["fields"] = []
        for f in fields:
            if f["section"] in selected or f["section"] == "rules" or f.get("kind") in ("axis", "order"):
                doc["fields"].append(f)
            else:
                sections.setdefault(f["section"], []).append(f)
    refs = doc["references"]
    if len(json.dumps(refs, ensure_ascii=False)) > 2000:
        doc["references"] = retrieve(doc["instruction"], refs, 3, budget=1800)
        sections["references"] = [ref for ref in refs if ref not in doc["references"]]
    return sections


def edit_document(data, complete):
    if not isinstance(data, dict) or data.get("version") != 2:
        raise InvalidEdit("文档助手已更新，请刷新页面。")
    fields, instruction, context = data["fields"], data["instruction"], data["context"]
    if (not isinstance(instruction, str) or not 0 < len(instruction.strip()) <= 1500
            or not isinstance(fields, list) or not fields or not isinstance(context, dict)):
        raise ValueError
    for i, f in enumerate(fields):
        if (f["id"] != i or not isinstance(f["draft"], str) or f["section"] not in ("profile", "screen", "pay", "axes", "traits", "rules")
                or type(f["limit"]) is not int or not 1 <= f["limit"] <= 4000):
            raise ValueError
    refs = data["references"]
    editable = any(f["section"] == "profile" for f in fields)
    if not editable and refs:
        raise ValueError
    experience = context.get("experience", [])
    doc = dict(title=data["title"], fields=fields, instruction=instruction, references=refs,
               context={k: context[k] for k in ("plan", "companyRules") if context.get(k)})
    sections = focus_document(doc)
    if experience:
        doc["context"]["experience"] = retrieve(instruction, experience, budget=1800)
    if context.get("recent"):
        history = [[role, text[:300]] for role, text in context["recent"][-4:]]
        doc["context"]["recent"] = recent_turns(instruction, history)
    sources = {}
    knowledge = [{"content": row} for row in experience]
    selected = dict(data.get("sources", {}))
    catalog = data.get("catalog") or {}
    for key, source in {**catalog, **selected}.items():
        # Omit candidate information and never widen the document read scope.
        item = {k: source[k] for k in ("title", "fields", "references", "experience") if k in source}
        if "fields" in item:
            for group in ("fields", "references", "experience"):
                records = item.get(group, [])
                knowledge.extend({"sourceKey": key, "title": item["title"], "content": r} for r in records)
        sources[key] = item
    if sources:
        matches = retrieve(instruction, list(sources.items()), limit=6)
        doc["available"] = {key: sources[key]["title"] for key in selected}
        doc["available"].update({key: source["title"] for key, source in matches})

    def validate(answer):
        if "operations" not in answer:
            raise InvalidEdit("模型没有返回完整的操作清单，请重试。")
        visible = {f["id"] for f in doc["fields"]}
        visible.update(r["id"] for r in doc["references"] if isinstance(r["id"], str))
        changes, updated = apply_operations(fields, refs, answer["operations"], editable, visible)
        return json.dumps({"message": answer["message"][:800], "changes": changes,
                           "references": updated}, ensure_ascii=False)

    return run_skill("document", doc, complete, validate, sources=sources, knowledge=knowledge, sections=sections,
                     preference=data.get("preference", ""), images=document_images(data.get("images", [])))
