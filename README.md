# AIROBOT · 衣见

> **AIROBOT 本地 AI 穿搭助手**：基于 [FashionOS · 衣见](https://github.com/yangwinnietang/fashionos-yijian) 的品牌定制分支，聚焦 AIROBOT 智能衣橱与自然语言穿搭体验。保留上游作者署名、MIT 许可证与第三方声明。原版截图、视频及魔搭演示链接展示上游能力，尚非 AIROBOT 部署。

衣见是一套面向地瓜机器人 RDK S100P 的本地智能衣橱。出门前点选一件自己的衣服，告诉衣见要去的场合，它会从衣橱里挑选可穿单品，用普通话给出建议。满意的组合可以保存，下次直接翻看。

[![FashionOS · 衣见，本地智能衣橱](media/cover.webp)](https://modelscope.cn/studios/OceanZhengYang/fashionos-yijian)

[打开现场演示](https://oceanzhengyang-fashionos-yijian.ms.show/present.html) · [魔搭展页](https://modelscope.cn/studios/OceanZhengYang/fashionos-yijian) · [观看 30 秒宣传片](https://github.com/yangwinnietang/fashionos-yijian/releases/download/v0.1.0/fashionos-yijian-30s.mp4) · [工程实现与实测](ENGINEERING.md) · [竖版海报](media/poster-4x5.webp)

## 出门前怎么用

| 场景 | 衣见怎么帮忙 |
| --- | --- |
| 明天见客户 | 在衣橱里选中一件外套，说「明天见客户，这件外套怎么搭？」衣见按商务场合选同一衣橱里可穿的衣物，搭配卡能打开对应单品。 |
| 早上准备通勤 | 问「今天上班穿什么？」也可以接着说「换条裤子」。有备选时，衣见沿用这次搭配并换一条可穿的裤子。送洗单品会被排除。 |
| 换季整理衣橱 | 取景或上传照片，确认名称、类别、颜色和状态后入库。把常穿组合保存为一套搭配，下次进收藏直接找。 |

| 衣橱 | 搭配建议 | 已保存 |
| --- | --- | --- |
| ![衣橱页面](media/ui-wardrobe.webp) | ![按场合从衣橱中挑选](media/ui-recommendation.webp) | ![已保存的搭配](media/ui-saved.webp) |

宣传片和上方截图来自电脑上实际运行的界面、API 和独立示范衣橱。外壳画面来自原创 CAD 渲染。魔搭展页可浏览同一套界面、短片与硬件设计。[制作与素材来源](media/production.md)

## 产品设计

相机待机时保留摄影封面，打开取景后才显示实时画面。衣物录入保留确认步骤，名称、状态和可见属性可在网页修改。搭配结果既能听，也可在手机或电脑上回看和保存。[网页源代码](web/src/App.tsx) · [衣橱源代码](web/src/Wardrobe.tsx)

硬件由底座、翻领外壳和转台三件组成。可下载一份 STEP 装配和三份打印 STL，也可用建模脚本重新生成。[硬件设计与下载](hardware/collar/README.md)

![底座、翻领外壳与转台的 CAD 分解渲染](media/hardware-exploded.webp)

## 做了哪些工程

| 交付 | 可复查入口 |
| --- | --- |
| 三个网页入口覆盖提问、衣橱和收藏，后端用 SQLite 持久化衣物状态、实际单品 ID 和搭配。 | [网页入口](web/src/App.tsx) · [存储](yijian/wardrobe.py) · [搭配逻辑](yijian/styling.py) |
| USB 相机接入，sherpa-onnx 唤醒和中文识别，小雅语音合成，本地 Qwen2.5 短对话，以及 RDK 安装、离线传输和开机启动。 | [一轮交互](yijian/turns.py) · [设备适配](yijian/device.py) · [板端部署](deploy/README.md) |
| 20 项自动化测试，覆盖 11 项衣橱与语音业务、4 项只读工具测试和 5 项基准工具测试。 | [衣橱与语音](tests/test_wardrobe.py) · [工具试验](tests/test_picoclaw_tools.py) · [基准校验](tests/test_minicpm_compare.py) |

## 实机验证到哪里

- **S100P** 验证了 USB 相机取景、普通话识别、语音生成和扬声器播放。20 条合成普通话输入均得到有效的 24 kHz 音频。静音采集时，从音频输入端点到首段播放请求的 p50 为 2.15 秒、p95 为 4.41 秒。
- **Gemma4-E2B** 完成了视觉编码器在 BPU 上的独立加载和单核探针。完整图文服务和识别准确率等待验证。
- **对照试验**涵盖 MiniCPM-o 4.5 板端 CPU 图音推理、PicoClaw 只读工具调用。实验入口、实际结果与限制见工程记录。[工程实现与实测](ENGINEERING.md)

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
