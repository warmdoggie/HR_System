"""One OpenAI-compatible transport. Model selection stays on the server."""
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

if __package__:
    from . import agent_trace
else:
    import agent_trace

CHAT_URL = os.getenv("HR_CHAT_URL", "")
CHAT_MODEL = os.getenv("HR_CHAT_MODEL", "")
CHAT_ENABLED = bool(CHAT_URL and CHAT_MODEL and (
    CHAT_URL.startswith("https://") or (CHAT_URL.startswith("http://")
    and urlsplit(CHAT_URL).hostname in ("localhost", "127.0.0.1", "::1"))))
DOC_URL = os.getenv("HR_DOC_URL", "")
DOC_MODEL = os.getenv("HR_DOC_MODEL", "")
DOC_OVERRIDE = bool(DOC_URL or DOC_MODEL)
if DOC_OVERRIDE and not (DOC_MODEL and (DOC_URL.startswith("https://") or (
        DOC_URL.startswith("http://") and urlsplit(DOC_URL).hostname in ("localhost", "127.0.0.1", "::1")))):
    raise ValueError("请同时配置 HR_DOC_MODEL 和完整的 HTTPS 或本机 HR_DOC_URL。")
if os.name == "nt" and not (DOC_OVERRIDE or CHAT_ENABLED):
    if __package__:
        from .youlong_token import read_token, token_path
    else:
        from youlong_token import read_token, token_path


def document_model():
    if DOC_OVERRIDE:
        return DOC_MODEL
    if CHAT_ENABLED:
        return CHAT_MODEL
    if os.name == "nt" and token_path().is_file():
        model_path = token_path().with_suffix(".model")
        if model_path.is_file():
            return model_path.read_text(encoding="utf-8").strip()
    return ""


class NoChatRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def record_usage(request_id, model, usage, key, trace_ref=None):
    """Match by request ID only. Never persist messages, credentials or unrelated log entries."""
    entry = {"time": datetime.now().astimezone().isoformat(timespec="seconds"), "model": model,
             "request_id": request_id, "input": usage.get("prompt_tokens"),
             "output": usage.get("completion_tokens"), "quota": None, "usd": None}
    if request_id:
        req = Request("https://api.aigege.one/api/log/token", headers={"Authorization": "Bearer " + key})
        for delay in (1, 4):
            time.sleep(delay)
            try:
                with build_opener(NoChatRedirect).open(req, timeout=8) as res:
                    rows = json.load(res)["data"]
                row = next((r for r in rows if r["request_id"] == request_id and r["type"] == 2), None)
                if row is not None:
                    entry["quota"] = row["quota"]
                    entry["usd"] = row["quota"] / 500_000
                    break
            except (OSError, ValueError, TypeError, KeyError):
                continue
    agent_trace.charge(trace_ref, entry["usd"])
    with token_path().with_name("document-usage.jsonl").open("a", encoding="utf8") as log:
        log.write(json.dumps(entry, ensure_ascii=False) + "\n")


@dataclass(frozen=True)
class Model:
    url: str
    name: str
    key_env: str = ""

    def __call__(self, messages):
        key = os.getenv(self.key_env) if self.key_env else read_token()
        return complete_chat(messages, self.url, self.name, key, track_usage=not self.key_env)


def model_for(scene):
    # Preserve explicit channel overrides. A document-only token never enables CV registration.
    if scene not in ("document", "recording", "interview", "registration"):
        raise ValueError("Unknown scene")
    if DOC_OVERRIDE and scene in ("document", "recording"):
        return Model(DOC_URL, DOC_MODEL, "HR_DOC_API_KEY")
    if CHAT_ENABLED:
        return Model(CHAT_URL, CHAT_MODEL, "HR_CHAT_API_KEY")
    if scene == "registration":
        return None
    if DOC_OVERRIDE:
        return Model(DOC_URL, DOC_MODEL, "HR_DOC_API_KEY")
    if model := document_model():
        return Model("https://api.aigege.one/v1/chat/completions", model)
    return None


def complete_chat(messages, url, model, key, *, track_usage=False):
    payload = json.dumps({"model": model, "messages": messages, "stream": False},
                         ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = Request(url, data=payload, headers=headers)
    with build_opener(NoChatRedirect).open(req, timeout=45) as res:
        result = json.loads(res.read(1024**2))
        stats = result.get("usage") or {}
        ref = agent_trace.usage(stats)
        if track_usage:
            run = agent_trace.CURRENT.get()
            # A CLI benchmark exits immediately after its final model response.
            threading.Thread(target=record_usage, daemon=not (run and run["evaluation"]),
                             args=(res.headers.get("X-Oneapi-Request-Id"), model, stats, key, ref)).start()
        answer = result["choices"][0]["message"]["content"]
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError
    return answer.strip()
