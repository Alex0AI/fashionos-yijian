# 第三方与素材说明

项目 MIT 许可证适用于本仓库的原创代码和关联文档。以下资源从各自的原始发布方另行取得，适用其各自的许可。

| 资源 | 用途与出处 |
| --- | --- |
| 地瓜机器人 S100P 视觉交互数字人案例包 | 板端启动脚本复用官方包中的 ASR、TTS、相机和 Gemma 运行组件。官方包中的通知保留了 LiteAvatar 的 MIT 授权，以及 Gemma 运行服务所用 rdk_model_zoo 的 Apache-2.0 与依赖声明。[官方案例及下载](https://developer.d-robotics.cc/s100_cases_doc/advanced/digital_human) |
| Google Gemma 4 E2B | 上游模型卡标注 Apache-2.0。板端使用地瓜机器人适配的 HBM 资源，按厂商案例取得。[Google 模型卡](https://huggingface.co/google/gemma-4-E2B-it) · [RDK 视觉部署案例](https://developer.d-robotics.cc/s100_cases_doc/intermediate/vlm) |
| Qwen2.5-0.5B-Instruct-GGUF | 可选本地中文聊天模型。官方 GGUF 权重模型卡标注 Apache-2.0，推理使用 llama.cpp。[Qwen 模型卡](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF) · [llama.cpp](https://github.com/ggml-org/llama.cpp) |
| sherpa-onnx | 工具库采用 Apache-2.0。中文 Zipformer 识别模型和可选关键词检测资源分别按各自上游发布件提供。[工具库许可](https://github.com/k2-fsa/sherpa-onnx/blob/master/LICENSE) · [中文识别模型下载](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models) · [关键词模型下载](https://github.com/k2-fsa/sherpa-onnx/releases/tag/kws-models) |
| Xiao Ya 小雅中文语音 | 通过 sherpa-onnx 的 Piper 语音包使用。小雅单独的 `MODEL_CARD` 把数据集许可列为非商业使用，请以该声线的许可条款为准。[声线模型卡](https://huggingface.co/rhasspy/piper-voices/blob/main/zh/zh_CN/xiao_ya/medium/MODEL_CARD) |
| MiniCPM-o 4.5 | 可选 CPU 诊断。官方 GGUF 模型卡标注 Apache-2.0。诊断依赖的 llama.cpp-omni 源码和本仓库补丁中的上游片段采用 MIT。[官方 GGUF 模型卡](https://huggingface.co/openbmb/MiniCPM-o-4_5-gguf) · [保留的上游 MIT 声明](licenses/llama.cpp-omni-MIT.txt) |
| PicoClaw | 可选隔离的只读工具试验。参考 v0.3.1 的官方 ARM64 发布，项目采用 MIT。[PicoClaw 发布](https://github.com/sipeed/picoclaw/releases/tag/v0.3.1) |

Web 依赖通过 `web/package-lock.json` 安装。React、React DOM、Vite 和 Vite React 插件采用 MIT，Lucide React 采用 ISC，TypeScript 采用 Apache-2.0。Python 依赖的许可随各自的安装包提供。

## 项目展示与硬件文件

- `web/public/assets/atelier-cover.webp`、`atelier-empty.webp`、`atelier-full.webp`、`atelier-full-mobile.webp` 使用 ImageGen 为本项目生成。它们是预览图，实际衣橱以使用者上传或相机拍摄的照片为准。
- `hardware/collar` 中的装配和网格由同目录原创建模脚本生成，文件中是底座、翻领外壳与转台三件设计。建模工具 OCP 与 Open CASCADE 从其项目获取。[OCP](https://github.com/CadQuery/OCP) · [Open CASCADE](https://github.com/Open-Cascade-SAS/OCCT)
