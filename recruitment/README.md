# 招聘与面试工作台

在已配置的 Windows 电脑上双击 `启动招聘工作台.cmd`，或在项目根目录运行 `python -X utf8 recruitment/interview_audio.py --open`。浏览器打开 [招聘工作台](http://127.0.0.1:8767/)。改动 Python 文件后重启服务，改动 `index.html` 后刷新页面即可。

使用原来的浏览器用户和地址。面试档案和录音保存在浏览器本地，直接打开 HTML、换用 localhost 或旧端口 8766 都会访问不同的存储空间。Git 只保存源码，不包含这些记录。

## 本机依赖

以下路径相对于项目根目录。迁移前单独备份需要的模型和模板，避免复制访谈原始资料。

- 本机使用 Python 3.13、FFmpeg，以及 `.local/meeting38/deps/` 中的 NumPy 2.5.5、sherpa-onnx 2.0.4。
- 启动时从 `.local/meeting38/sherpa-onnx-sense*/` 和 `.local/meeting38/asr39/sherpa-onnx-punct*/` 加载语音识别和标点模型，从用户目录 `~/.cache/rea-video/models/` 加载 pyannote 分段模型和 3dspeaker 声纹模型。
- 邀请函使用 `.local/offer/通用岗--入职邀请函.pptx`，导出 PDF 需 LibreOffice。
- 如需配置本机文档助手，运行 `配置文档助手模型.cmd`。密钥由当前 Windows 用户加密保存。其他模型配置见 `interview_audio.py` 开头说明。

## 开发与验证

界面在 `index.html`，服务入口在 `interview_audio.py`，AI 助手逻辑在 `agent_runtime.py` 和 `document_agent.py`，提示词在 `skills/`。在项目根目录运行 `python -X utf8 -m unittest discover -s recruitment`。
