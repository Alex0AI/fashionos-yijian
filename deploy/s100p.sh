#!/usr/bin/env bash
set -euo pipefail

project="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
data="${YIJIAN_RUNTIME_DIR:-$project/data/runtime}"
downloads="${YIJIAN_DOWNLOAD_DIR:-$data/downloads}"
archive="${YIJIAN_VENDOR_ARCHIVE:-$project/vendor/s100p_virtual_avatar_demo.tar.gz}"
vendor="$data/vendor/s100p_virtual_avatar_demo"
venv="$data/venv"
voice="${YIJIAN_VOICE_DIR:-$data/models/voice}"
gemma="${YIJIAN_GEMMA_DIR:-$data/models/gemma4_e2b}"
kws_name=sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20
wake_model="$data/models/kws/$kws_name"
asr_name=sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23
tts_name=vits-piper-zh_CN-xiao_ya-medium
vendor_hash=db3c0883eb2394fa518d2b6b5975bfaec50f07bad4f35c6e7d811d16d87e57a7

usage() {
  cat <<'EOF'
Usage: bash deploy/s100p.sh COMMAND
  preflight       Read board, dependency, video, audio and model readiness
  install-deps    Install Ubuntu USB, ALSA, FFmpeg and Gemma host dependencies
  prepare-voice   Stage vendor assets, Python, ASR/TTS and optional keyword spotter
  prepare-gemma   Stage the matching Gemma binary and official HBM weights
  prepare         Prepare voice and Gemma assets without starting services
  run             Start workers and the app in the foreground; Ctrl+C stops them
  run-voice       Start web, ASR, TTS and camera while Gemma weights are still staging

Set YIJIAN_CAMERA_DEVICE, YIJIAN_MIC_DEVICE, YIJIAN_SPEAKER_DEVICE from preflight.
Set YIJIAN_WAKE_ENABLED=1 only when the board microphone is configured.
EOF
}

fail() {
  printf '衣见部署：%s\n' "$*" >&2
  exit 1
}

require_board() {
  [[ "$(uname -s)" == Linux && "$(uname -m)" == aarch64 ]] ||
    fail '请在 ARM64 Linux RDK S100P 上运行此操作。'
}

require_root() {
  [[ "$EUID" == 0 ]] || fail '此操作需要板端 root 权限。'
}

preflight() {
  printf '=== 系统 / 存储 ===\n'
  uname -srm
  if [[ -r /proc/device-tree/model ]]; then
    tr -d '\000' </proc/device-tree/model
    printf '\n'
  fi
  if [[ -r /etc/version ]]; then cat /etc/version; fi
  if [[ -r /etc/os-release ]]; then awk -F= '/^PRETTY_NAME=/{print $2}' /etc/os-release; fi
  free -h || true
  df -h "$project" /run 2>/dev/null || true
  if [[ -r /proc/meminfo ]]; then
    awk '/^(MemAvailable|CmaTotal|CmaFree):/{print}' /proc/meminfo
  fi
  ls -ld /sys/kernel/debug/ion /sys/kernel/debug/dma_buf 2>/dev/null || true
  if command -v python3 >/dev/null; then python3 --version; fi

  printf '\n=== USB 摄像头 / ALSA ===\n'
  if command -v lsusb >/dev/null; then lsusb; fi
  if [[ -d /dev/v4l/by-id ]]; then ls -l /dev/v4l/by-id; fi
  if command -v v4l2-ctl >/dev/null; then
    v4l2-ctl --list-devices || true
    if [[ -n "${YIJIAN_CAMERA_DEVICE:-}" ]]; then
      v4l2-ctl --device "$YIJIAN_CAMERA_DEVICE" --list-formats-ext || true
    fi
  fi
  if command -v arecord >/dev/null; then arecord -l || true; fi
  if command -v aplay >/dev/null; then aplay -l || true; fi

  printf '\n=== 程序与模型 ===\n'
  for command in ffmpeg arecord aplay v4l2-ctl python3 curl tar; do
    command -v "$command" || printf 'MISSING %s\n' "$command"
  done
  local binary="$vendor/bin/gemma4_vlm_web"
  if [[ -x "$binary" ]]; then ldd "$binary" || true; fi
  local path
  for path in "$binary" "$gemma/model/gemma4-e2b_vit_ptq.hbm" \
    "$gemma/model/gemma4-e2b_lm_chunk_256_cache_4096_ptq.hbm" "$gemma/model/tok_embeddings.bin" \
    "$gemma/tokenizer/tokenizer.json" "$voice/$asr_name/tokens.txt" \
    "$voice/$tts_name/zh_CN-xiao_ya-medium.onnx"; do
    if [[ -s "$path" ]]; then ls -lh "$path"; else printf 'MISSING %s\n' "$path"; fi
  done
}

install_deps() {
  require_board
  require_root
  apt-get update
  apt-get install -y ca-certificates curl wget python3-venv ffmpeg alsa-utils usbutils v4l-utils \
    libgflags2.2 libssl3 libopencv-core4.5d libopencv-imgproc4.5d libopencv-imgcodecs4.5d
}

stage_vendor() {
  [[ -r "$archive" ]] || fail "缺少官方数字人归档 $archive"
  local observed
  observed="$(sha256sum "$archive")"
  [[ "${observed%% *}" == "$vendor_hash" ]] || fail '官方数字人归档与本项目校验值不符。'
  if [[ -f "$vendor/.yijian-archive-sha256" ]] &&
     [[ "$(cat "$vendor/.yijian-archive-sha256")" == "$vendor_hash" ]]; then
    return
  fi
  [[ ! -e "$vendor" ]] || fail "请先保留旧的 vendor 目录 $vendor"
  mkdir -p "$data/vendor"
  local stage
  stage="$(mktemp -d "$data/vendor/.stage.XXXXXX")"
  tar -xzf "$archive" --no-same-owner -C "$stage"
  printf '%s\n' "$vendor_hash" >"$stage/s100p_virtual_avatar_demo/.yijian-archive-sha256"
  chmod 0755 "$stage/s100p_virtual_avatar_demo/bin/gemma4_vlm_web"
  mv -T "$stage/s100p_virtual_avatar_demo" "$vendor"
  rmdir "$stage"
}

prepare_python() {
  python3 -c 'import sys, venv; assert sys.version_info >= (3, 10)' ||
    fail '板端需要 Python 3.10+ 和 venv。'
  local venv_args=()
  local opencv=(opencv-python-headless==4.11.0.86)
  if [[ "${YIJIAN_USE_SYSTEM_NUMERICS:-0}" == 1 ]]; then
    # Production images sometimes already ship the matching Python board extensions.
    python3 -c 'import cv2, scipy, numpy; assert (cv2.__version__, scipy.__version__, numpy.__version__) == ("4.11.0", "1.15.3", "1.26.4")' ||
      fail '板载 NumPy、SciPy、OpenCV 与兼容版本不一致。'
    venv_args=(--system-site-packages)
    opencv=()
  fi
  if [[ ! -x "$venv/bin/python" ]]; then
    python3 -m venv "${venv_args[@]}" "$venv"
  elif [[ "${#venv_args[@]}" != 0 ]] && ! grep -q '^include-system-site-packages = true$' "$venv/pyvenv.cfg"; then
    fail '已有独立虚拟环境。请换用新的 YIJIAN_RUNTIME_DIR，或取消重用板载库。'
  fi
  local package_source=()
  if [[ -n "${YIJIAN_WHEELHOUSE:-}" ]]; then
    [[ -d "$YIJIAN_WHEELHOUSE" ]] || fail "离线 wheel 目录不存在：$YIJIAN_WHEELHOUSE"
    package_source=(--no-index --find-links "$YIJIAN_WHEELHOUSE")
  fi
  "$venv/bin/python" -m pip install --disable-pip-version-check --prefer-binary "${package_source[@]}" \
    -r "$project/requirements.txt" -r "$project/deploy/requirements-board.txt" "${opencv[@]}"
  "$venv/bin/python" -c 'import uvicorn, cv2, scipy, numpy, sherpa_onnx'
}

get_model() {
  local host_tag="$1" name="$2" target="$3"
  local package="$downloads/$name.tar.bz2"
  if [[ -d "$target/$name" ]]; then return; fi
  mkdir -p "$target" "$downloads"
  if [[ ! -s "$package" ]]; then
    local source="https://github.com/k2-fsa/sherpa-onnx/releases/download/$host_tag/$name.tar.bz2"
    if command -v curl >/dev/null; then
      curl --fail --location --retry 3 --continue-at - --output "$package.part" "$source"
    else
      wget --continue --output-document="$package.part" "$source"
    fi
    tar -tjf "$package.part" >/dev/null
    mv -T "$package.part" "$package"
  fi
  local stage
  stage="$(mktemp -d "$target/.stage.XXXXXX")"
  tar -xjf "$package" --no-same-owner -C "$stage" "$name"
  mv -T "$stage/$name" "$target/$name"
  rmdir "$stage"
}

wake_requested() {
  case "${YIJIAN_WAKE_ENABLED:-0}" in 1|true|yes) return 0 ;; *) return 1 ;; esac
}

prepare_voice() {
  require_board
  stage_vendor
  prepare_python
  get_model asr-models "$asr_name" "$voice"
  get_model tts-models "$tts_name" "$voice"
  if wake_requested; then
    get_model kws-models "$kws_name" "$data/models/kws"
    [[ -x "$venv/bin/sherpa-onnx-cli" ]] || fail 'sherpa-onnx-cli 未安装。'
    printf '衣见衣见 @衣见衣见\n' >"$wake_model/keywords_yijian.txt"
    "$venv/bin/sherpa-onnx-cli" text2token --tokens "$wake_model/tokens.txt" \
      --tokens-type phone+ppinyin --lexicon "$wake_model/en.phone" \
      "$wake_model/keywords_yijian.txt" "$wake_model/keywords_yijian.tokens.tmp"
    grep -q '@衣见衣见' "$wake_model/keywords_yijian.tokens.tmp" || fail '衣见唤醒词未成功编码。'
    mv -T "$wake_model/keywords_yijian.tokens.tmp" "$wake_model/keywords.txt"
  fi
}

gemma_ready() {
  [[ -s "$gemma/model/gemma4-e2b_vit_ptq.hbm" &&
     -s "$gemma/model/gemma4-e2b_lm_chunk_256_cache_4096_ptq.hbm" &&
     -s "$gemma/model/tok_embeddings.bin" && -s "$gemma/tokenizer/tokenizer.json" ]]
}

prepare_gemma() {
  require_board
  require_root
  stage_vendor
  local linker
  linker="$(ldd "$vendor/bin/gemma4_vlm_web")"
  if [[ "$linker" == *"not found"* ]]; then
    printf '%s\n' "$linker" >&2
    fail 'Gemma 缺少运行库。请先检查系统镜像、地瓜运行库和 install-deps。'
  fi
  if ! gemma_ready; then
    local available
    available="$(df -Pk "$data" | awk 'NR==2 {print $4}')"
    [[ "$available" =~ ^[0-9]+$ ]] && ((available >= 12 * 1024 * 1024)) ||
      fail '首次准备 Gemma 需要约 12 GiB 可用存储。'
    mkdir -p "$data/downloads"
    local demo=s100p_gemma4_demo.tar.gz
    if [[ "$downloads" != "$data/downloads" && -s "$downloads/$demo" && ! -e "$data/downloads/$demo" ]]; then
      ln -s "$(realpath -- "$downloads/$demo")" "$data/downloads/$demo"
    fi
    python3 "$vendor/scripts/configure.py" --resource-root "$data" --gemma-root "$gemma"
    bash "$vendor/scripts/prepare_gemma.sh"
  fi
  gemma_ready || fail 'Gemma 模型资源未准备完毕。'
}

enable_camera() {
  "$venv/bin/python" - <<'PY'
import time
from yijian.device import Device, DeviceError

device = Device()
deadline = time.monotonic() + 10
while time.monotonic() < deadline:
    try:
        device.snapshot()
        print("MM101S frame ready.")
        break
    except DeviceError as error:
        last_error = error.message
        time.sleep(.25)
else:
    print(last_error)
PY
}

run_services() {
  require_board
  require_root
  local with_vision="$1"
  [[ -x "$venv/bin/python" ]] || fail '请先运行 prepare-voice。'
  if [[ "$with_vision" == 1 ]]; then gemma_ready || fail '请先运行 prepare-gemma。'; fi
  export PYTHONPATH="$project:$vendor/app${PYTHONPATH:+:$PYTHONPATH}"
  export YIJIAN_WAKE_MODEL_DIR="${YIJIAN_WAKE_MODEL_DIR:-$wake_model}"
  export YIJIAN_VISION_PORT="${YIJIAN_VISION_PORT:-8001}"
  export YIJIAN_VISION_ENABLED="$with_vision"
  export YIJIAN_ASR_PORT="${YIJIAN_ASR_PORT:-18093}"
  export YIJIAN_TTS_PORT="${YIJIAN_TTS_PORT:-18094}"
  export YIJIAN_CAMERA_PORT="${YIJIAN_CAMERA_PORT:-18095}"
  export OMP_NUM_THREADS="${OMP_NUM_THREADS:-2}"
  local web_port="${YIJIAN_WEB_PORT:-8080}"
  if wake_requested; then
    [[ -n "${YIJIAN_MIC_DEVICE:-}" && -s "$YIJIAN_WAKE_MODEL_DIR/keywords.txt" ]] ||
      fail '唤醒需要配置 YIJIAN_MIC_DEVICE 并先准备唤醒模型。'
  fi
  local tls=()
  if [[ -n "${YIJIAN_TLS_CERT:-}" || -n "${YIJIAN_TLS_KEY:-}" ]]; then
    [[ -f "${YIJIAN_TLS_CERT:-}" && -f "${YIJIAN_TLS_KEY:-}" ]] || fail '请同时指定 TLS 证书和私钥。'
    tls=(--ssl-certfile "$YIJIAN_TLS_CERT" --ssl-keyfile "$YIJIAN_TLS_KEY")
  fi
  local ports=("$YIJIAN_ASR_PORT" "$YIJIAN_TTS_PORT" "$web_port")
  if [[ "$with_vision" == 1 ]]; then ports+=("$YIJIAN_VISION_PORT"); fi
  if [[ -n "${YIJIAN_CAMERA_DEVICE:-}" ]]; then
    [[ -e "$YIJIAN_CAMERA_DEVICE" ]] || fail "找不到摄像头 $YIJIAN_CAMERA_DEVICE"
    ports+=("$YIJIAN_CAMERA_PORT")
  fi
  "$venv/bin/python" - "${ports[@]}" <<'PY'
import socket
import sys
ports = [int(arg) for arg in sys.argv[1:]]
if len(set(ports)) != len(ports):
    sys.exit("衣见部署：服务端口配置有重复。")
for port in ports:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", port))
            sock.listen(1)
        except OSError:
            sys.exit(f"衣见部署：端口 {port} 已被占用。")
PY
  [[ -n "${YIJIAN_CAMERA_DEVICE:-}" ]] || printf '未配置板端摄像头，UI 仍可使用上传图片。\n'
  mkdir -p "$data/logs"
  pids=()
  cleanup() {
    if (("${#pids[@]}" > 0)); then
      kill "${pids[@]}" 2>/dev/null || true
      wait "${pids[@]}" 2>/dev/null || true
    fi
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  launch() {
    local name="$1"
    shift
    "$@" >"$data/logs/$name.log" 2>&1 &
    pids+=("$!")
  }
  cd -- "$project"
  if [[ "$with_vision" == 1 ]]; then
    launch gemma "$vendor/bin/gemma4_vlm_web" --host=127.0.0.1 --port="$YIJIAN_VISION_PORT" \
      --vision_hbm="$gemma/model/gemma4-e2b_vit_ptq.hbm" \
      --text_hbm="$gemma/model/gemma4-e2b_lm_chunk_256_cache_4096_ptq.hbm" \
      --tok_embeddings="$gemma/model/tok_embeddings.bin" --tokenizer_path="$gemma/tokenizer/tokenizer.json"
  else
    printf '本次只启动语音、摄像头和网页。Gemma 服务等权重到齐后启动。\n'
  fi
  launch asr "$venv/bin/python" "$vendor/app/asr_service.py" --models "$voice" --port "$YIJIAN_ASR_PORT"
  launch tts "$venv/bin/python" "$vendor/app/tts_service.py" --models "$voice" --tts-voice xiao_ya --port "$YIJIAN_TTS_PORT"
  if [[ -n "${YIJIAN_CAMERA_DEVICE:-}" ]]; then
    launch camera "$venv/bin/python" "$vendor/app/camera_service.py" \
      --device "$YIJIAN_CAMERA_DEVICE" --port "$YIJIAN_CAMERA_PORT"
    enable_camera >"$data/logs/camera-ready.log" 2>&1 || true
  fi
  launch web "$venv/bin/python" -m uvicorn "${YIJIAN_APP_IMPORT:-yijian.app:app}" \
    --host "${YIJIAN_WEB_HOST:-0.0.0.0}" --port "$web_port" "${tls[@]}"
  printf '衣见服务启动中，日志目录 %s/logs，网页端口 %s。\n' "$data" "$web_port"
  local result=0
  wait -n "${pids[@]}" || result=$?
  printf '一个衣见服务已退出，正在停止本次启动的进程。日志目录 %s/logs\n' "$data" >&2
  return "$result"
}

case "${1:-help}" in
  preflight) preflight ;;
  install-deps) install_deps ;;
  prepare-voice) prepare_voice ;;
  prepare-gemma) prepare_gemma ;;
  prepare) prepare_voice; prepare_gemma ;;
  run) run_services 1 ;;
  run-voice) run_services 0 ;;
  --help|-h|help) usage ;;
  *) usage; exit 2 ;;
esac
