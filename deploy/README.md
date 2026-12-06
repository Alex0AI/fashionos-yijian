# 衣见 RDK S100P 部署

FashionOS · 衣见的板端部署使用 Gemma4-E2B、sherpa-onnx 中文 Zipformer、小雅与可选唤醒模型。应用调用厂商案例包中的 AArch64 Gemma 服务，以及 ASR、TTS、USB 摄像头和录音组件。开发预览可以先运行纯网页和本地衣橱。模型资源和官方案例包从各自的上游下载。[第三方与素材说明](../THIRD_PARTY_NOTICES.md)

## 获取官方案例包

在项目根目录用以下命令下载厂商案例包并核对脚本固定的 SHA-256。板卡离线时，可以在联网电脑下载原始文件，通过 USB 复制到板端。文件可放在 `vendor/`，也可通过 `YIJIAN_VENDOR_ARCHIVE` 指定其板端路径。[官方视觉交互数字人案例](https://developer.d-robotics.cc/s100_cases_doc/advanced/digital_human)

```bash
mkdir -p vendor
curl -fL https://archive.d-robotics.cc/downloads/rdk_demo/rdk_s100_demo/s100p_virtual_avatar_demo.tar.gz \
  -o vendor/s100p_virtual_avatar_demo.tar.gz
printf '%s  %s\n' \
  db3c0883eb2394fa518d2b6b5975bfaec50f07bad4f35c6e7d811d16d87e57a7 \
  vendor/s100p_virtual_avatar_demo.tar.gz | sha256sum -c -
```

## 首次准备

1. 在 RDK 上从项目目录执行 `bash deploy/s100p.sh preflight`，检查系统、剩余磁盘、设备枚举、摄像头可用的 MJPEG 格式和音频设备。Gemma 官方说明建议首次准备预留 12 GiB 存储，加载前普通可用内存保留 7 GiB。确认对应系统的地瓜动态库可用。按官方案例选用 `bpu_first` 时，切换 ION 后需重启。[Gemma4-E2B 案例](https://developer.d-robotics.cc/s100_cases_doc/intermediate/vlm)
2. 如果板端缺少 Python venv、FFmpeg、V4L2、ALSA 或 Ubuntu 原生依赖，可在有 APT 源时执行 `sudo bash deploy/s100p.sh install-deps`。
3. 在 **RDK** 运行 `sudo bash deploy/s100p.sh prepare`。它校验项目内官方数字人归档，准备独立 Python 环境，并获取 ASR/TTS 以及 Gemma 的官方模型。可分别运行 `prepare-voice` 和 `prepare-gemma`。要安装「衣见衣见」，在准备语音资源时设置 `YIJIAN_WAKE_ENABLED=1`。
4. 在开发机生成 `web/dist/` 并将其与应用代码一起复制到板端。板端启动脚本使用项目中的构建产物。

### 离线板卡

在有网络的电脑准备适用于 Ubuntu 22.04 ARM64、CPython 3.10 的 wheel 目录，传到板端后用 `YIJIAN_WHEELHOUSE` 指定其路径。

```bash
python -m pip download --dest wheelhouse --only-binary=:all: \
  --platform manylinux_2_35_aarch64 --platform manylinux_2_34_aarch64 \
  --platform manylinux_2_28_aarch64 --platform manylinux_2_27_aarch64 \
  --platform manylinux_2_17_aarch64 --platform manylinux2014_aarch64 \
  --implementation cp --python-version 3.10 --abi cp310 \
  -r requirements.txt -r deploy/requirements-board.txt opencv-python-headless==4.11.0.86
```

板端环境变量 `YIJIAN_DOWNLOAD_DIR` 指向存有以下原名压缩包的目录。测试时不需要外网。

如果系统 Python 已有 NumPy 1.26.4、SciPy 1.15.3 和 OpenCV 4.11.0，首次准备时可设置 `YIJIAN_USE_SYSTEM_NUMERICS=1` 复用板载版本。此时 wheel 目录可省略这三个包。Gemma 文件仍在转移时，可运行 `bash deploy/s100p.sh run-voice` 提前测 ASR、TTS 和相机。

- ASR 使用 [sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23.tar.bz2](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23.tar.bz2)。
- TTS 使用 [vits-piper-zh_CN-xiao_ya-medium.tar.bz2](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-zh_CN-xiao_ya-medium.tar.bz2)。
- 唤醒使用 [sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20.tar.bz2](https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20.tar.bz2)。
- Gemma 权重可通过 RDK 官方案例的配置文件在联网机器准备。将 `model/` 和 `tokenizer/` 传至同一板端目录，再用 `YIJIAN_GEMMA_DIR` 指向该目录。[S100P 模型资源说明](https://developer.d-robotics.cc/s100_cases_doc/intermediate/vlm)

### Windows USB 收尾

板卡已通过 ADB 授权连接，且板上已有正在运行的 `yijian-voice` 临时服务时，可从 Windows 项目目录运行下列命令。缓存必须保留原版官方 `s100p_gemma4_demo.tar.gz`，以及下载器写入的 `model/`、`tokenizer/` 正式文件。保持下载器运行。把 `<ADB 序列号>` 替换为 `adb devices` 中对应设备的序列号。

```powershell
.\deploy\windows-usb-finalize.ps1 `
  -AdbPath "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe" `
  -Device '<ADB 序列号>' -CacheDir .\vendor\board-cache `
  -BoardProject /home/sunrise/yijian -BoardCache /home/sunrise/yijian-vendor
```

脚本等齐五个正式文件并逐项校验长度和 SHA-256，然后推送缺失的文件。传输及板端校验期间语音服务仍在运行。切换到 `yijian-full` 后，脚本经 ADB 转发验证板端 Gemma4-E2B、ASR 和 TTS。如果确认失败，板端事务会尝试恢复语音服务。默认转发 Windows `18080` 至板端 `8080`，已存在的匹配转发会保留。运行前须已准备同一项目目录中的语音环境、网页构建产物，以及满足 Gemma 要求的板端运行库和内存配置。

可同时传入 `-PhotoPath` 和 `-SmokeResultPath`。服务切换成功后，脚本通过转发上传并识别指定照片，JSON 保存模型状态、耗时、实际衣物属性与模型指标。这项检查不保存衣物，也不触发语音播报。上传或识别失败时，脚本写入失败结果，已就绪的完整服务继续运行。

## 启动

```bash
sudo env \
  YIJIAN_CAMERA_DEVICE=/dev/video0 \
  YIJIAN_MIC_DEVICE=plughw:CARD=Deli1080PCamera,DEV=0 \
  YIJIAN_SPEAKER_DEVICE=plughw:CARD=Audio,DEV=0 \
  YIJIAN_WAKE_ENABLED=1 \
  YIJIAN_WEB_HOST=127.0.0.1 \
  bash deploy/s100p.sh run
```

用预检输出替换示例中的设备路径。摄像头可优先使用实际机器上的 `/dev/v4l/by-id/` 稳定路径。单独设置了 `YIJIAN_RUNTIME_DIR` 或 `YIJIAN_GEMMA_DIR` 时，沿用准备阶段的路径。启动默认网页端口为 8080，上面的回环绑定适用于 USB 转发。手机访问时，将网页服务绑定到受信任私有局域网的本机地址。这个应用没有账号层，衣橱访问权限依赖部署网络。板端按键录音、本地唤醒与板端扬声器无需浏览器麦克风。若从手机或笔记本使用浏览器麦克风，配置 `YIJIAN_TLS_CERT` 和 `YIJIAN_TLS_KEY`，让浏览器通过信任的 HTTPS 地址访问。没有 USB 摄像头时，可在浏览器上传照片。

可选的本地文字对话使用 llama.cpp 的 OpenAI 兼容服务。使用与你的 ARM64 系统相符的 `llama-server`，以及上游 Qwen2.5‑0.5B‑Instruct Q4_K_M 权重。以下命令把服务绑定到回环地址。[Qwen 官方 GGUF](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF) · [llama.cpp](https://github.com/ggml-org/llama.cpp)

```bash
llama-server --model /path/to/qwen2.5-0.5b-instruct-q4_k_m.gguf \
  --alias qwen-local --host 127.0.0.1 --port 18096 \
  --ctx-size 2048 --parallel 1 --threads 4 --n-gpu-layers 0
```

小雅新生成的语音默认增加 6 dB，板端扬声器与浏览器回放使用同一份 WAV。用 `YIJIAN_TTS_GAIN_DB` 在 0 至 12 dB 之间调整，设为 0 时输出原始语音。增益随波形峰值受限，最多放大至 −1 dBFS。

## 实测

保持服务运行，打开另一终端，在项目目录通过已准备好的环境执行：

```bash
data/runtime/venv/bin/python -m deploy.smoke \
  --camera --frame-out /tmp/yijian-measured.jpg \
  --asr-input /tmp/own-utterance.wav \
  --tts-text '我建议搭配深色西裤，见客户更稳妥。' \
  --tts-out /tmp/yijian-measured.wav
```

分别保留 ASR 的人工参考文本、衣物图像人工标签、模型实际输出与 TTS 音频。添加 `--play` 可测试已配置的板端扬声器。预热后重复同样输入，记录日志中的视觉模型首 Token、解码速度、进程峰值 RSS、语音识别时间和语音合成 RTF。ION/BPU 内存需由板端工具另测。端到端延迟从用户停止说话到第一段语音实际开始播放计算。

### PicoClaw 隔离试验

试验使用 [PicoClaw v0.3.1 官方 Linux ARM64 发布包](https://github.com/sipeed/picoclaw/releases/tag/v0.3.1)。归档 `picoclaw_Linux_arm64.tar.gz` 长度为 `21933591` 字节，SHA-256 为 `e78ab0de05d000698ff8b32458e71cb3134e52e9eaf540e3323a72e9914de060`。在 ARM64 板端将校验后的归档和 `deploy/picoclaw_pilot.py`、`deploy/picoclaw_wardrobe_tools.py` 放入 `/opt/yijian-picoclaw-v0.3.1`。以 root 拥有目录和文件，PicoClaw 本身由 systemd 分配临时低权限用户运行。

```bash
cd /opt/yijian-picoclaw-v0.3.1
sudo tar --no-same-owner -xf picoclaw_Linux_arm64.tar.gz picoclaw
sudo chown root:root . picoclaw picoclaw_pilot.py picoclaw_wardrobe_tools.py
sudo chmod 0755 . picoclaw
sudo chmod 0644 picoclaw_pilot.py picoclaw_wardrobe_tools.py
sudo python3 -B picoclaw_pilot.py run ./picoclaw /home/sunrise/yijian chat
sudo python3 -B picoclaw_pilot.py run ./picoclaw /home/sunrise/yijian list item look missing denied --fixture-backend
```

第一条运行命令通过板端 `127.0.0.1:18096` 的现有 Qwen 测试中文短句。第二条使用明确标记为 `fixture_replay` 的固定工具选择，核验 PicoClaw 能否执行封闭的衣物查询接口。已有单独启动且支持 `--jinja` 的回环测试服务时，改传 `--model-port 18111` 可以实测模型选择工具及组织结果。试验的 MCP 只读取独立测试衣物。网络命名空间仅含回环接口，代理只访问指定模型端口，试验进程结束后由 systemd 回收。

### MiniCPM-o 4.5 配对基准

在独立的 MiniCPM 源码树使用固定提交 `a64932ec615e1463158129feaf2f0752d0c07a2e`。沿用该树已经完成的 ARM64 CPU 构建。将 `项目路径`、`源码路径` 和 `构建路径` 替换为板端绝对路径，首次添加对比目标时执行以下操作。

```bash
cp 项目路径/deploy/minicpm_compare_native.cpp 源码路径/tools/omni/test/yijian_compare.cpp
cd 源码路径
patch -p1 < 项目路径/deploy/minicpm_compare_target.patch
cmake -S 源码路径 -B 构建路径
cmake --build 构建路径 --target llama-omni-yijian-compare --parallel 2
```

正式对比使用同一组 20 条基准普通话 WAV，以及同一语音问题和 10 张已人工标注的衣物照片。基准目录需要 `baseline.json`、`inputs/`、`photos/` 和 `photos/labels.json`。在项目目录运行下列命令，输出目录应为尚未创建的独立目录。

```bash
python3 -m deploy.minicpm_compare \
  --warm-binary 构建路径/bin/llama-omni-yijian-compare \
  --weights 权重路径/MiniCPM-o-4_5-Q4_K_M.gguf \
  --assets 源码路径/tools/omni/assets \
  --baseline-dir 基准目录 --output-dir 新结果目录
```

模型仅加载一次，两轮预热单独留档。每个计分轮重置 LLM 上下文，记录输入准备完成到首段有效 24 kHz PCM 的耗时，并保留输入预填充结束到首段 PCM 的独立耗时。基准侧记录的是静音播放请求，配对报告不含真实扬声器播放耗时。生成日志、逐轮文本与 WAV、衣物标签见 `comparison.json`。口语回复不能用作独立 ASR 转写评分，衣物类别及颜色按原始结果和标签复核。

缺少衣物基准识别结果时，仍可运行十张照片的候选诊断。报告会保留基准缺失状态和候选原文，类别及颜色词表匹配只作为人工复核线索。获得独立的衣物基准 JSON 后，可通过 `--vision-baseline` 指明文件，按原照片名合并有效配对。

只有原版 `llama-omni-single-test-omni` 时，改用 `--stock-binary`。该模式每轮单独启动，只统计冷启动过程，默认每种输入各测一轮。若需要完整的 30 轮冷诊断，可显式设置 `--cold-limit 0`。原版的 `--test` 数量是同一轮预填充的片段数，不能作为独立轮次计数。

两轮追问可以另开一个新结果目录，并在原生对比命令附加 `--followup-only`。该模式使用 `inputs/followup-first.wav` 和 `inputs/followup-second.wav`，保留同一运行时的 KV 上下文，记录第二轮输入前的缓存位置以及两轮的原始回复和 WAV。结果保存在 `followup.json`，不计入 30 轮基准。能否根据前文作答需要结合两条原始回复复核。
