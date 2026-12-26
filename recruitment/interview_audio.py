"""Local prototype. Run with python recruitment/interview_audio.py [--open].

Optional interview chat: set HR_CHAT_URL to the full chat/completions endpoint,
HR_CHAT_MODEL to the model ID and, if required, HR_CHAT_API_KEY before startup.
Restart the service after changing settings. Use an approved endpoint only:
sending a question forwards the applicable rules, job knowledge, resume text,
job profile and recent conversation. Document editing sends the current document,
applicable rules, draft and editing instructions without candidate records.
Set HR_DOC_URL, HR_DOC_MODEL and optionally HR_DOC_API_KEY to override
documents and recording review, plus live interviews if HR_CHAT is disabled.
On Windows the local Youlong model can also answer explicitly authorized
questions during a live interview. The microphone stream stays local.
Without either configuration, the page uses offline keyword lookup.
"""
import json
import os
from html import escape
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.dom.minidom import parseString
from zipfile import ZipFile

if __package__:
    from . import agent_trace, agent_eval
    from .agent_service import ROUTES, InvalidEdit, ModelUnavailable, run_agent
    from .model_gateway import model_for
else:
    import agent_trace, agent_eval
    from agent_service import ROUTES, InvalidEdit, ModelUnavailable, run_agent
    from model_gateway import model_for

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
        if getattr(self, "trace_id", None):
            self.send_header("X-Agent-Trace", self.trace_id)
        self.end_headers()

    def reply(self, code, message, kind="text/plain; charset=utf-8"):
        content = message.encode()
        self.header(code, len(content), kind)
        self.wfile.write(content)

    def do_GET(self):
        if self.headers.get("Host") == HOST and self.path == "/agent-monitor":
            return self.reply(200, PAGE.with_name("agent_monitor.html").read_text(encoding="utf8"),
                              "text/html; charset=utf-8")
        if self.path == "/offer-template" and self.headers.get("Host") == HOST and self.headers.get("X-Interview") == "1":
            if not OFFER_TEMPLATE.is_file():
                return self.reply(404, "未配置入职邀请函模板")
            content = OFFER_TEMPLATE.read_bytes()
            self.header(200, len(content), "application/vnd.openxmlformats-officedocument.presentationml.presentation")
            return self.wfile.write(content)
        if self.headers.get("Host") != HOST or self.path != "/":
            return self.reply(404, "Not found")
        html = PAGE.read_text(encoding="utf-8")
        if model := model_for("document"):
            mode = "enabled" if model_for("registration") else "document"
            attrs = f'data-chat="{mode}" data-model="{escape(model.name, quote=True)}" data-traces="1"'
            html = html.replace('id="hc-recruit"', f'id="hc-recruit" {attrs}', 1)
        else:
            html = html.replace('id="hc-recruit"', 'id="hc-recruit" data-traces="1"', 1)
        self.reply(200, html, "text/html; charset=utf-8")

    def do_POST(self):
        diagnostics = ("/agent-traces", "/agent-feedback", "/agent-eval")
        if (self.path not in ROUTES and self.path not in ("/analyze", "/offer-pdf", *diagnostics) or self.headers.get("Host") != HOST
                or self.headers.get("Origin") != ORIGIN or self.headers.get("X-Interview") != "1"):
            return self.reply(403, "请从本机原型提交。")
        length = self.headers.get("Content-Length", "")
        if self.path in diagnostics:
            if not length.isdecimal() or not 0 < int(length) <= 512:
                return self.reply(413, "无效请求。")
            try:
                self.connection.settimeout(10)
                data = json.loads(self.rfile.read(int(length)))
                if self.path == "/agent-traces":
                    result = agent_trace.dashboard()
                elif self.path == "/agent-eval":
                    result = agent_eval.evaluate()
                else:
                    if not isinstance(data, dict) or set(data) != {"id", "rating"}:
                        raise ValueError
                    scene, changed = agent_trace.record_feedback(data["id"], data["rating"])
                    result = {"saved": True}
                    if changed and data["rating"] not in ("", "helpful", "brief"):
                        result["evaluation"] = agent_eval.evaluate(scene=scene, trigger=data["rating"], source=data["id"])
            except ValueError:
                return self.reply(422, "反馈无效或原记录已过期。")
            except (OSError, sqlite3.Error):
                return self.reply(503, "本机运行记录暂不可用。")
            return self.reply(200, json.dumps(result, ensure_ascii=False), "application/json; charset=utf-8")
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
        if self.path in ROUTES:
            limit = ROUTES[self.path][2]
            if not length.isdecimal() or not 0 < int(length) <= limit:
                return self.reply(413, "消息过大，请减少附件或缩短内容。")
            try:
                self.connection.settimeout(30)
                data = json.loads(self.rfile.read(int(length)))
                with agent_trace.trace(ROUTES[self.path][0], self.headers.get("X-Agent-Parent")) as run:
                    try:
                        answer = run_agent(self.path, data)
                    except InvalidEdit:
                        run["status"] = "rejected"
                        raise
                self.trace_id = run["id"]
            except ModelUnavailable:
                return self.reply(503, "尚未配置对话模型。")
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
