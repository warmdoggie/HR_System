"""Local prototype. Run with python recruitment/interview_audio.py [--open].

Optional interview chat: set HR_CHAT_URL to the full chat/completions endpoint,
HR_CHAT_MODEL to the model ID and, if required, HR_CHAT_API_KEY before startup.
Restart the service after changing settings. Use an approved endpoint only:
sending a question forwards the applicable rules, job knowledge, resume text,
job profile and recent conversation. Document editing sends the current document,
applicable rules, draft and editing instructions without candidate records.
Set HR_DOC_URL, HR_DOC_MODEL and optionally HR_DOC_API_KEY to override only
the document assistant with a Chat Completions compatible endpoint.
On Windows the local Youlong model can also answer explicitly authorized
questions during a live interview. The microphone stream stays local.
Without either configuration, the page uses offline keyword lookup.
"""
import json
import os
import re
from html import escape
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.dom.minidom import parseString
from zipfile import ZipFile

if __package__:
    from .agent_runtime import run_skill
    from .document_agent import edit_document, InvalidEdit
else:
    from agent_runtime import run_skill
    from document_agent import edit_document, InvalidEdit

ROOT = Path(__file__).resolve().parents[1]
PAGE = Path(__file__).with_name("index.html")
OFFER_TEMPLATE = ROOT / ".local/offer/通用岗--入职邀请函.pptx"
WORK = ROOT / ".local/meeting38"
MODELS = Path.home() / ".cache/rea-video/models"
sys.path.insert(0, str(WORK / "deps"))
import numpy as np
import sherpa_onnx as so

ADDRESS = ("127.0.0.1", 8767)
HOST = "%s:%d" % ADDRESS
ORIGIN = "http://" + HOST
BUSY = threading.Lock()
RATE = 16000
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


INTERVIEW_SKILLS = {
    "compare": "对照岗位要求。列出有简历原句支持的相关经历和仍待核实的差距，不做总体打分。",
    "verify": "优先核实。针对招聘规则、简历缺口和已确认的风险经验，给出一至三项验证方法和观察点。",
    "questions": "准备面试题。参考岗位题库，针对本人经历设计两至三个行为问题，注明考察能力和原文依据。",
}


class NoChatRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def chat_answer(data):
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
    recent = []
    for turn in history[-8:]:
        if (not isinstance(turn, dict) or turn.get("role") not in ("user", "assistant")
                or not isinstance(turn.get("content"), str)):
            raise ValueError
        recent.append([turn["role"], turn["content"][:500]])
    context = {"招聘规则": brief["rules"], "岗位资料": profile, "同岗经验与题库": brief["knowledge"],
               "简历原文": resume, "recent": recent}
    task = dict(task=INTERVIEW_SKILLS[brief["skill"]], instruction=question, context=context)
    if live:
        task["task"] += (" 正在面试中。先给可直接使用的简短问法或核实重点，参考岗位和已有面试记录。"
                         "没有简历时只依据已提供的资料。档案摘要和前轮反馈不是简历原话。"
                         "无法听到正在录制的声音，不推测现场回答。")

    def validate(answer):
        evidence = answer.get("evidence")
        if not isinstance(evidence, list) or any(not isinstance(t, str) or not t.strip() or t not in resume for t in evidence):
            raise InvalidEdit("证据必须是简历原文中的连续文字。")
        message = answer["message"].strip()
        ids = {r["id"] for r in brief["rules"] + brief["knowledge"]}
        for step in context.get("results", []):
            ids.update(r["id"] for r in step["matches"])
        if not message or any(key not in ids for key in re.findall(r"\[([^\]]+)\]", message)):
            raise InvalidEdit("请核对回复和引用编号。")
        return message + "".join("\n简历原文　" + text for text in evidence)

    complete = partial(complete_chat, document=True) if live and not CHAT_ENABLED else complete_chat
    return run_skill("interview", task, complete, validate,
                     knowledge=brief["knowledge"] + brief.get("more", []), preference=data.get("preference", ""))


def review_interview(data):
    context = data["context"]
    axes = context["criteria"]
    lines = data["answers"]
    if not isinstance(axes, list) or not axes or not isinstance(lines, list) or not lines:
        raise InvalidEdit("请先确认候选人和岗位标准。")
    if any(type(row.get("n")) is not int or row["n"] < 0 or not row["text"].strip() for row in lines):
        raise InvalidEdit("转写片段缺失，请重新选择说话人。")
    allowed = {row["n"] for row in lines}

    def validate(result):
        evidence = result.get("evidence")
        if not isinstance(evidence, list) or len(evidence) > 2 * len(axes):
            raise InvalidEdit("请按要求返回 evidence 数组，每个维度最多两条。")
        checked = []
        for item in evidence:
            if not isinstance(item, dict):
                raise InvalidEdit("请返回含 axis、n、note 的对象。")
            axis, n, note = item.get("axis"), item.get("n"), item.get("note")
            if (type(axis) is not int or not 0 <= axis < len(axes)
                    or type(n) is not int or n not in allowed or not isinstance(note, str)
                    or not 0 < len(note.strip()) <= 160):
                raise InvalidEdit("只能引用给定的维度下标和回答原编号，说明限 160 字。")
            checked.append({"axis": axis, "n": n, "note": note.strip()})
        return json.dumps(checked, ensure_ascii=False)

    return run_skill("recording", {"context": context, "answers": lines},
                     lambda messages: complete_chat(messages, document=True), validate)


def document_answer(data):
    return edit_document(data, lambda messages: complete_chat(messages, document=True))


def record_usage(request_id, model, usage, key):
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
    with token_path().with_name("document-usage.jsonl").open("a", encoding="utf8") as log:
        log.write(json.dumps(entry, ensure_ascii=False) + "\n")


def complete_chat(messages, *, document=False):
    if document and DOC_OVERRIDE:
        url, model, key = DOC_URL, DOC_MODEL, os.getenv("HR_DOC_API_KEY")
    elif CHAT_ENABLED:
        url, model, key = CHAT_URL, CHAT_MODEL, os.getenv("HR_CHAT_API_KEY")
    elif document and (model := document_model()):
        url, key = "https://api.aigege.one/v1/chat/completions", read_token()
    else:
        raise ValueError
    payload = json.dumps({"model": model, "messages": messages, "stream": False},
                         ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = Request(url, data=payload, headers=headers)
    with build_opener(NoChatRedirect).open(req, timeout=45) as res:
        result = json.loads(res.read(1024**2))
        if document and not DOC_OVERRIDE and not CHAT_ENABLED:
            threading.Thread(target=record_usage, daemon=True,
                             args=(res.headers.get("X-Oneapi-Request-Id"), model, result.get("usage") or {}, key)).start()
        answer = result["choices"][0]["message"]["content"]
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError
    return answer.strip()


def load_models():
    global diarizer, recognizer, punctuation
    speech = next(WORK.glob("sherpa-onnx-sense*"))
    recognizer = so.OfflineRecognizer.from_sense_voice(
        model=str(speech / "model.int8.onnx"), tokens=str(speech / "tokens.txt"),
        language="zh", num_threads=4, use_itn=True)
    diarizer = so.OfflineSpeakerDiarization(so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(
            so.OfflineSpeakerSegmentationPyannoteModelConfig(
                str(MODELS / "sherpa-onnx-pyannote-segmentation-3-0/model.onnx")), num_threads=2),
        embedding=so.SpeakerEmbeddingExtractorConfig(
            str(next(MODELS.glob("3dspeaker_speech_campplus*.onnx"))), num_threads=2),
        clustering=so.FastClusteringConfig()))
    punct = next(WORK.glob("asr39/sherpa-onnx-punct*/*.onnx"))
    punctuation = so.OfflinePunctuation(so.OfflinePunctuationConfig(
        so.OfflinePunctuationModelConfig(str(punct), num_threads=2)))


def sentences(audio):
    # Keep one speaker per excerpt. Cut long turns at quiet points for short, seekable quotes.
    turns = diarizer.process(audio).sort_by_start_time()
    speakers = {}
    for turn in turns:
        start, stop = int(turn.start * RATE), min(len(audio), int(turn.end * RATE))
        speaker = speakers.setdefault(turn.speaker, len(speakers) + 1)
        while start < stop:
            end = stop
            if stop - start > RATE * 13:
                left = start + RATE * 6
                frames = audio[left:left + RATE * 6].reshape(-1, 320)
                quiet = np.convolve((frames * frames).mean(axis=1), np.ones(10), "valid")
                end = left + (int(quiet.argmin()) + 5) * 320
            stream = recognizer.create_stream()
            stream.accept_waveform(RATE, audio[max(0, start - 1280):end + 1280])
            recognizer.decode_stream(stream)
            text = stream.result.text.strip()
            if text:
                yield {"start": round(start / RATE, 2), "end": round(end / RATE, 2),
                       "speaker": speaker, "text": punctuation.add_punctuation(text) or text}
            start = end


def analyze(path):
    pcm = path.with_suffix(".pcm")
    ffmpeg = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file"]
    subprocess.run(ffmpeg + ["-format_whitelist", "mov,mp3,wav,flac,ogg,matroska,webm,aac",
                   "-i", str(path), "-map", "0:a:0", "-t", "7201", "-ar", str(RATE),
                   "-ac", "1", "-f", "s16le", str(pcm)], check=True, timeout=300)
    if pcm.stat().st_size > RATE * 2 * 7200:
        raise ValueError("请将超过两小时的录音分段提交。")
    if pcm.stat().st_size < RATE * 2:
        raise ValueError("音频太短，请选择面试录音。")
    audio = np.fromfile(pcm, dtype="<i2").astype(np.float32)
    audio /= 32768
    lines = list(sentences(audio))
    if not lines:
        raise ValueError("未识别到清晰语音，请检查录音。")
    # Return a browser-playable copy with the same time origin, including any silence.
    playback = path.with_suffix(".mp3")
    subprocess.run(ffmpeg + ["-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", str(pcm),
                   "-b:a", "48k", str(playback)], check=True, timeout=300)
    return json.dumps(lines, ensure_ascii=False).encode(), playback


def offer_slide(source, edits):
    """Apply plain text and fitted font sizes to the local HR template only."""
    doc = parseString(source)
    paragraphs = doc.getElementsByTagName("a:p")
    for index, values, size in edits:
        paragraph = paragraphs[index]
        runs = paragraph.getElementsByTagName("a:r")
        if not runs:  # Empty department and position cells have no text run.
            fallback = doc.getElementsByTagName("a:tbl")[1].getElementsByTagName("a:r")[0]
            paragraph.insertBefore(fallback.cloneNode(True), paragraph.getElementsByTagName("a:endParaRPr")[0])
            runs = paragraph.getElementsByTagName("a:r")
        if not 0 < len(values) <= len(runs):
            raise ValueError
        for run in runs[len(values):]:
            paragraph.removeChild(run)
        for run, value in zip(runs, values):
            if not isinstance(value, str) or len(value) > 500:
                raise ValueError
            text = run.getElementsByTagName("a:t")[0]
            while text.firstChild:
                text.removeChild(text.firstChild)
            text.appendChild(doc.createTextNode(value))
        if size:
            if not 2350 <= size <= 3600:
                raise ValueError
            runs[0].getElementsByTagName("a:rPr")[0].setAttribute("sz", str(int(size)))
    # Impress overlays the centered logo on the invitation title.
    for pic in doc.getElementsByTagName("p:pic"):
        if pic.getElementsByTagName("p:cNvPr")[0].getAttribute("name") == "image 103":
            transform = pic.getElementsByTagName("a:xfrm")[0]
            offset = transform.getElementsByTagName("a:off")[0]
            offset.setAttribute("x", "1050000")
            offset.setAttribute("y", "1630000")
            extent = transform.getElementsByTagName("a:ext")[0]
            extent.setAttribute("cx", "4000000")
            extent.setAttribute("cy", "2169000")
    return doc.toxml(encoding="utf-8")


def offer_pdf(edits):
    office = shutil.which("soffice") or Path(os.environ.get("ProgramFiles", "")) / "LibreOffice/program/soffice.com"
    if not Path(office).is_file():
        raise FileNotFoundError
    if not isinstance(edits, list) or len(edits) != 2:
        raise ValueError
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        deck = work / "offer.pptx"
        with ZipFile(OFFER_TEMPLATE) as src, ZipFile(deck, "w") as dst:
            pages = {"ppt/slides/slide2.xml": edits[0], "ppt/slides/slide3.xml": edits[1]}
            for item in src.infolist():
                content = src.read(item)
                if item.filename in pages:
                    content = offer_slide(content, pages[item.filename])
                elif item.filename == "docProps/core.xml":
                    meta = parseString(content)
                    for tag, text in (("dc:title", "入职邀请函"), ("dc:creator", "浙江禾彩"), ("dc:subject", "")):
                        meta.getElementsByTagName(tag)[0].firstChild.data = text
                    content = meta.toxml(encoding="utf-8")
                dst.writestr(item, content)
        subprocess.run([str(office), "-env:UserInstallation=" + (work / "profile").as_uri(),
                        "--headless", "--convert-to", "pdf", "--outdir", directory, str(deck)],
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True,
                       capture_output=True, timeout=60)
        return (work / "offer.pdf").read_bytes()


class Handler(BaseHTTPRequestHandler):
    def header(self, code, size, kind):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()

    def reply(self, code, message, kind="text/plain; charset=utf-8"):
        content = message.encode()
        self.header(code, len(content), kind)
        self.wfile.write(content)

    def do_GET(self):
        if self.path == "/offer-template" and self.headers.get("Host") == HOST and self.headers.get("X-Interview") == "1":
            if not OFFER_TEMPLATE.is_file():
                return self.reply(404, "未配置入职邀请函模板")
            content = OFFER_TEMPLATE.read_bytes()
            self.header(200, len(content), "application/vnd.openxmlformats-officedocument.presentationml.presentation")
            return self.wfile.write(content)
        if self.headers.get("Host") != HOST or self.path != "/":
            return self.reply(404, "Not found")
        html = PAGE.read_text(encoding="utf-8")
        if model := document_model():
            mode = "enabled" if CHAT_ENABLED else "document"
            attrs = f'data-chat="{mode}" data-model="{escape(model, quote=True)}"'
            html = html.replace('id="hc-recruit"', f'id="hc-recruit" {attrs}', 1)
        self.reply(200, html, "text/html; charset=utf-8")

    def do_POST(self):
        if (self.path not in ("/analyze", "/interview-chat", "/document-chat", "/recording-review", "/offer-pdf") or self.headers.get("Host") != HOST
                or self.headers.get("Origin") != ORIGIN or self.headers.get("X-Interview") != "1"):
            return self.reply(403, "请从本机原型提交。")
        length = self.headers.get("Content-Length", "")
        if self.path == "/offer-pdf":
            if not length.isdecimal() or not 0 < int(length) <= 32768:
                return self.reply(413, "邀请函内容过长，请精简后重试。")
            try:
                self.connection.settimeout(30)
                pdf = offer_pdf(json.loads(self.rfile.read(int(length))))
            except (ValueError, TypeError, KeyError, IndexError):
                return self.reply(422, "邀请函内容与模板不匹配，请刷新后重试。")
            except (OSError, subprocess.SubprocessError):
                return self.reply(503, "PDF 生成失败，请检查本机 LibreOffice 和邀请函模板。")
            self.header(200, len(pdf), "application/pdf")
            return self.wfile.write(pdf)
        handlers = {"/interview-chat": chat_answer, "/document-chat": document_answer,
                    "/recording-review": review_interview}
        if self.path in handlers:
            if not CHAT_ENABLED and not document_model():
                return self.reply(503, "尚未配置对话模型。")
            limit = (9 if self.path == "/document-chat" else 1) * 1024**2
            if not length.isdecimal() or not 0 < int(length) <= limit:
                return self.reply(413, "消息过大，请减少附件或缩短内容。")
            try:
                self.connection.settimeout(30)
                data = json.loads(self.rfile.read(int(length)))
                if self.path == "/interview-chat" and not CHAT_ENABLED and data.get("live") is not True:
                    return self.reply(503, "尚未配置对话模型。")
                answer = handlers[self.path](data)
            except InvalidEdit as exc:
                return self.reply(422, str(exc))
            except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
                return self.reply(502, "无法取得模型回答。")
            return self.reply(200, answer)
        if not length.isdecimal() or not 0 < int(length) <= 512 * 1024**2:
            return self.reply(413, "请提交 512 MB 以内的非空文件。")
        if not BUSY.acquire(blocking=False):
            return self.reply(409, "本机正在处理另一段录音，请稍后重试。")
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "input.media"
                remaining = int(length)
                self.connection.settimeout(90)
                with path.open("wb") as target:
                    while remaining:
                        chunk = self.rfile.read(min(remaining, 1024**2))
                        if not chunk:
                            return
                        target.write(chunk)
                        remaining -= len(chunk)
                try:
                    transcript, audio = analyze(path)
                except ValueError as err:
                    return self.reply(422, str(err))
                except (subprocess.SubprocessError, RuntimeError, OSError):
                    return self.reply(422, "解码或分析失败，请检查文件是否含有可播放的声音。")
                # Four-byte big-endian JSON length, UTF-8 transcript, then MP3.
                self.header(200, 4 + len(transcript) + audio.stat().st_size, "application/octet-stream")
                self.wfile.write(len(transcript).to_bytes(4, "big") + transcript)
                with audio.open("rb") as src:
                    shutil.copyfileobj(src, self.wfile)
        finally:
            BUSY.release()


if __name__ == "__main__":
    try:
        server = ThreadingHTTPServer(ADDRESS, Handler)
    except OSError as exc:
        if getattr(exc, "winerror", 0) != 10048 or "--open" not in sys.argv:
            raise
        webbrowser.open(ORIGIN)
        sys.exit()
    load_models()
    print(ORIGIN, flush=True)
    if "--open" in sys.argv:
        webbrowser.open(ORIGIN)
    server.serve_forever()
