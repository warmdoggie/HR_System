import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import interview_audio as app

app.ADDRESS = ("127.0.0.1", 8767)
app.HOST = "%s:%d" % app.ADDRESS
app.ORIGIN = "http://" + app.HOST


class Preview(app.Handler):
    def reply(self, code, message, kind="text/plain; charset=utf-8"):
        if kind.startswith("text/html"):
            message = message.replace("http://127.0.0.1:8766", app.ORIGIN)
        super().reply(code, message, kind)


with app.ThreadingHTTPServer(app.ADDRESS, Preview) as server:
    app.load_models()
    print(app.ORIGIN, flush=True)
    server.serve_forever()
