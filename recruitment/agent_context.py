"""Local, request-scoped retrieval. Only selected records go to the language model."""
import json
import math
import re
from collections import Counter


def terms(text):
    result = set()
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+(?:-[a-z0-9]+)*", text.lower()):
        if word.isascii() or len(word) == 1:
            result.add(word)
        else:
            result.update(word[i:i+2] for i in range(len(word)-1))
    return result


def plain(item):
    if isinstance(item, dict):
        item = list(item.values())
    if isinstance(item, (tuple, list)):
        return " ".join(plain(value) for value in item)
    return "" if item is None else str(item)


def retrieve(query, entries, limit=4, *, fallback=False, budget=None):
    """Rank whole records by rare shared terms. Never truncate a selected record."""
    keys = terms(query)
    ranked, counts = [], Counter()
    for item in entries:
        hits = keys & terms(plain(item))
        counts.update(hits)
        if hits or fallback:
            ranked.append((hits, item))
    weights = {key: math.log1p(len(entries) / n) for key, n in counts.items()}
    ranked.sort(key=lambda pair: -math.fsum(weights[k] for k in pair[0]))
    chosen = []
    for _, item in ranked:
        if item in chosen:
            continue
        if budget is not None:
            size = len(json.dumps(item, ensure_ascii=False))
            if size > budget:
                continue
            budget -= size
        chosen.append(item)
        if len(chosen) == limit:
            break
    return chosen


def recent_turns(query, history):
    # Keep the last exchange and recover a relevant earlier exchange in original order.
    last = history[-2:]
    earlier = [history[i:i+2] for i in range(0, len(history)-3, 2)]
    for pair in retrieve(query, earlier, 1):
        return pair + last
    return last


def resume_passages(text):
    """Overlapping windows keep phrases at the boundary available for exact citation."""
    pieces = []
    for start in range(0, len(text), 600):
        pieces.append(text[start:start+720])
        if start + 720 >= len(text):
            break
    return pieces


def focus_profile(profile, query):
    """Rules and core criteria stay intact. Long portrait fields remain searchable."""
    portrait = profile.get("portrait")
    if not isinstance(portrait, dict) or len(plain(portrait)) <= 1200:
        return []
    required = {key: portrait[key] for key in ("必备条件", "胜任力红线") if portrait.get(key)}
    indexed = [{"topic": name, "text": value} for name, value in portrait.items()
               if value and name not in required]
    selected = retrieve(query, indexed, 3, budget=1500)
    profile["portrait"] = required | {row["topic"]: row["text"] for row in selected}
    profile["画像目录"] = list(portrait)
    return indexed
