# FashionOS · 衣见

**从衣橱里，选今天。**

衣见是一套运行在地瓜机器人 RDK S100P 上的本地智能衣橱。选一件自己的衣服，告诉衣见今天要去哪里。衣见从衣橱里挑选可穿单品，用普通话给出建议，并把喜欢的整套搭配留在收藏里。

[![FashionOS · 衣见，本地智能衣橱](media/cover.webp)](https://modelscope.cn/studios/OceanZhengYang/fashionos-yijian)

[打开魔搭创空间](https://modelscope.cn/studios/OceanZhengYang/fashionos-yijian) · [观看 30 秒宣传片](https://github.com/yangwinnietang/fashionos-yijian/releases/download/v0.1.0/fashionos-yijian-30s.mp4) · [竖版海报](media/poster-4x5.webp)

## 从录入到保存

1. **录入衣物**。取景或上传照片，确认名称、类别、颜色和状态。
2. **问一套搭配**。说「衣见衣见，明天见客户穿什么？」条件取自场合和衣物，搭配卡链接回 SQLite 中的单品。
3. **保存常用组合**。把整套搭配存进收藏，下次出门前直接打开。

| 衣橱 | 搭配建议 | 已保存 |
| --- | --- | --- |
| ![衣橱页面](media/ui-wardrobe.webp) | ![按场合从衣橱中挑选](media/ui-recommendation.webp) | ![已保存的搭配](media/ui-saved.webp) |

## 板端架构

- **语音**使用 sherpa-onnx 做唤醒和中文识别，使用小雅在板端合成语音。
- **对话与搭配**可接入 llama.cpp 上的 Qwen2.5-0.5B-Instruct，应用负责根据场合和真实衣物选取搭配。
- **取景与视觉**使用 USB 摄像头，配置 RDK 的 Gemma4-E2B 服务后可提取图像中可见的类别、颜色等属性。
- **硬件**提供翻领外壳、底座、转台的 STEP、STL 和建模脚本。[硬件设计](hardware/collar/README.md)

## 电脑上启动

需要 Python 3.10 或更高版本，以及 Node.js 22.12 或更高版本。以下命令在 Windows PowerShell 中运行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd --prefix web ci
npm.cmd --prefix web run build
.\.venv\Scripts\python.exe -m uvicorn yijian.app:app --host 127.0.0.1 --port 8000
```

Linux 或 macOS 下，将 Python 路径替换为 `.venv/bin/python`，将 `npm.cmd` 替换为 `npm`。浏览器打开 [本地衣见](http://127.0.0.1:8000)。桌面可预览界面和衣橱操作，视觉与音频依赖对应的本地服务。

```powershell
.\.venv\Scripts\python.exe -m pip install httpx
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 部署到 RDK S100P

先构建网页。按板端说明取得官方数字人案例包、对应的 ARM64 依赖及模型，再运行预检、准备和启动。离线板卡可通过 USB 复制已下载的资源。浏览器交互可从 USB 转发接入，或使用受信任的私有局域网。[部署说明](deploy/README.md)

复现实验时，可用部署目录中的独立脚本测试 MiniCPM-o 4.5 的 CPU 推理和 PicoClaw 的只读工具调用。[实验说明](deploy/README.md)

## 源码与素材

本项目原创代码采用 MIT 许可证。模型、声线和板端运行时按上游许可提供。宣传片由实际界面录屏与外壳 CAD 渲染剪辑，示范衣橱使用有明确授权来源的照片。[项目许可证](LICENSE) · [第三方与素材说明](THIRD_PARTY_NOTICES.md) · [宣传片制作说明](media/production.md)
