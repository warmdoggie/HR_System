"""Store the recruitment workbench token for the current Windows user only."""
import ctypes
import os
from pathlib import Path


def token_path():
    return Path(os.environ["LOCALAPPDATA"]) / "HECI" / "recruitment" / "youlong.dpapi"


class Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def protect(data, *, decrypt=False):
    buffer = ctypes.create_string_buffer(data)
    src = Blob(len(data), ctypes.addressof(buffer))
    dest = Blob()
    api = ctypes.windll.crypt32
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dest)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(dest.data, dest.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dest.data))


def read_token():
    return protect(token_path().read_bytes(), decrypt=True).decode("ascii")


def setup():
    import tkinter as tk
    from tkinter import ttk

    window = tk.Tk()
    window.title("HECI 招聘工作台 · 游龙 AI")
    window.resizable(False, False)
    frame = ttk.Frame(window, padding=24)
    frame.pack()
    ttk.Label(frame, text="文档助手模型", font=("Microsoft YaHei UI", 14, "bold")).pack(anchor="w")
    ttk.Label(frame, text="仅供本机招聘工作台使用，由当前 Windows 用户加密保存。").pack(anchor="w", pady=(8, 14))
    path = token_path()
    model_path = path.with_suffix(".model")
    ttk.Label(frame, text="游龙模型 ID").pack(anchor="w")
    model = ttk.Entry(frame, width=52)
    model.pack(fill="x", ipady=5, pady=(4, 12))
    if model_path.is_file():
        model.insert(0, model_path.read_text(encoding="utf8").strip())
    ttk.Label(frame, text="令牌（留空沿用当前令牌）" if path.is_file() else "令牌").pack(anchor="w")
    entry = ttk.Entry(frame, width=52, show="●", exportselection=False)
    entry.pack(fill="x", ipady=5)
    status = ttk.Label(frame, text="请确认令牌支持该模型。保存后刷新工作台即可。")
    status.pack(anchor="w", pady=12)

    def save(event=None):
        value = entry.get().strip()
        name = model.get().strip()
        if not name or name.startswith("sk-") or not name.isprintable() or " " in name:
            status.config(text="请在模型 ID 栏填写平台提供的模型名称。")
            return
        if (value or not path.is_file()) and (not value.startswith("sk-") or len(value) < 16 or not value.isascii() or not value.isprintable() or " " in value):
            status.config(text="请检查令牌是否完整，以 sk- 开头且不含空格。")
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if value:
                encrypted = protect(value.encode("ascii"))
                if protect(encrypted, decrypt=True) != value.encode("ascii"):
                    raise ValueError
                temp = path.with_suffix(".tmp")
                temp.write_bytes(encrypted)
                temp.replace(path)
            temp = model_path.with_suffix(".tmp")
            temp.write_text(name, encoding="utf8")
            temp.replace(model_path)
        except (OSError, ValueError):
            status.config(text="加密保存失败，请检查本机目录权限。")
            return
        entry.delete(0, "end")
        window.destroy()

    ttk.Button(frame, text="加密保存", command=save).pack(side="right")
    ttk.Button(frame, text="取消", command=window.destroy).pack(side="right", padx=10)
    window.bind("<Return>", save)
    window.bind("<Escape>", lambda _: window.destroy())
    window.update_idletasks()
    x = (window.winfo_screenwidth() - window.winfo_reqwidth()) // 2
    y = (window.winfo_screenheight() - window.winfo_reqheight()) // 2
    window.geometry(f"+{x}+{y}")
    window.attributes("-topmost", True)
    window.after(1500, lambda: window.attributes("-topmost", False))
    model.focus_force()
    window.mainloop()


if __name__ == "__main__":
    setup()
