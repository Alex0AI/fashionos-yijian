#!/usr/bin/env bash
set -euo pipefail

project="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
config=/etc/yijian/board.env
mode_file=/var/lib/yijian/startup-mode
bootstrap=yijian-startup.service

require_board() {
  if [[ "$EUID" != 0 || "$(uname -m)" != aarch64 || ! -r /proc/device-tree/model ]] ||
     [[ "$(tr -d '\000' </proc/device-tree/model)" != 'D-Robotics RDK S100P V1P1' ]]; then
    echo 'Run on the RDK S100P V1P1 as root.' >&2
    exit 1
  fi
  [[ "$project" == /home/sunrise/yijian ]] || {
    echo 'Expected the deployed project at /home/sunrise/yijian.' >&2
    exit 1
  }
}

health() {
  python3 - "$1" "$2" "$3" "${4:-}" <<'PY'
import json
import subprocess
import sys
import time
import urllib.request

mode, port, seconds, unit = sys.argv[1:]
deadline = time.monotonic() + int(seconds)
while True:
    if unit:
        check = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True)
        if check.stdout.strip() not in ("active", "activating"):
            sys.exit(f"{unit} exited before readiness.")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=3) as response:
            services = json.load(response)["board"]
        wake_ready = all(services[name]["ready"] is True for name in ("asr", "tts", "microphone", "wake"))
        vision = services["vision"]
        full_ready = vision["ready"] is True and vision.get("model") == "Gemma4-E2B" and vision.get("platform") == "S100P"
        if wake_ready and (mode == "voice" or full_ready):
            print(f"Yijian {mode} ready: wake + microphone + ASR + TTS" + (" + Gemma4-E2B" if mode == "full" else ""))
            sys.exit(0)
    except (OSError, KeyError, TypeError, ValueError):
        pass
    if time.monotonic() >= deadline:
        sys.exit(f"Yijian {mode} wake readiness timed out.")
    time.sleep(.5)
PY
}

unit_owned() {
  local profile="$1" unit="yijian-$1.service" command
  [[ "$(systemctl show "$unit" -p WorkingDirectory --value)" == "$project" &&
     "$(systemctl show "$unit" -p Transient --value)" == yes ]] || return 1
  command="$(systemctl show "$unit" -p ExecStart --value)"
  if [[ "$profile" == full ]]; then
    [[ "$command" =~ deploy/s100p\.sh[[:space:]]run[[:space:]] ]]
  else
    [[ "$command" =~ deploy/s100p\.sh[[:space:]]run-voice[[:space:]] ]]
  fi
}

assets_present() {
  local root="${1:?Gemma model path required}"
  [[ "$(stat -c %s -- "$root/model/gemma4-e2b_vit_ptq.hbm" 2>/dev/null)" == 344823144 &&
     "$(stat -c %s -- "$root/model/gemma4-e2b_lm_chunk_256_cache_4096_ptq.hbm" 2>/dev/null)" == 4760504264 &&
     "$(stat -c %s -- "$root/model/tok_embeddings.bin" 2>/dev/null)" == 1610612736 &&
     "$(stat -c %s -- "$root/tokenizer/tokenizer.json" 2>/dev/null)" == 32169626 ]]
}

remember_full() {
  local unit=yijian-full.service port remote_env gemma
  systemctl is-active --quiet "$unit" && unit_owned full || {
    echo 'An owned full service must be running before recording vision mode.' >&2
    exit 1
  }
  remote_env="$(systemctl show "$unit" -p Environment --value | tr ' ' '\n')"
  port="$(sed -n 's/^YIJIAN_WEB_PORT=//p' <<<"$remote_env")"
  gemma="$(sed -n 's/^YIJIAN_GEMMA_DIR=//p' <<<"$remote_env")"
  if [[ -z "$gemma" ]] || ! assets_present "$gemma"; then
    echo 'Full service model files do not match the expected layout.' >&2
    return 1
  fi
  health full "${port:-8080}" 4
  if [[ -r "$mode_file" && "$(<"$mode_file")" == full ]]; then return 0; fi
  install -d -m 0755 "$(dirname -- "$mode_file")"
  local staged
  staged="$(mktemp "$mode_file.XXXXXX")"
  printf 'full\n' >"$staged"
  mv -T -- "$staged" "$mode_file"
  printf 'Validated full boot mode saved in %s.\n' "$mode_file"
}

wait_for_devices() {
  local until=$((SECONDS+20)) mic_seen=0
  while (( SECONDS < until )); do
    if arecord -L 2>/dev/null | grep -Fx -- "$YIJIAN_MIC_DEVICE" >/dev/null; then mic_seen=1; else mic_seen=0; fi
    if (( mic_seen )) && [[ -z "${YIJIAN_CAMERA_DEVICE:-}" || -e "$YIJIAN_CAMERA_DEVICE" ]]; then break; fi
    sleep 1
  done
  if (( !mic_seen )); then
    echo 'Configured board microphone did not enumerate.' >&2
    return 1
  fi
  if [[ -n "${YIJIAN_CAMERA_DEVICE:-}" && ! -e "$YIJIAN_CAMERA_DEVICE" ]]; then
    printf 'USB camera did not enumerate. Starting voice without the camera.\n'
    unset YIJIAN_CAMERA_DEVICE
  fi
}

launch_profile() {
  local profile="$1" verb=run-voice name timeout=55
  local args=()
  if [[ "$profile" == full ]]; then verb=run; timeout=145; fi
  [[ "$(systemctl show "yijian-$profile.service" -p LoadState --value)" == not-found ]] || {
    printf 'A yijian-%s unit exists. Verify its ownership before replacing it.\n' "$profile" >&2
    return 1
  }
  for name in YIJIAN_VENDOR_ARCHIVE YIJIAN_DOWNLOAD_DIR YIJIAN_WHEELHOUSE YIJIAN_GEMMA_DIR \
    YIJIAN_CAMERA_DEVICE YIJIAN_MIC_DEVICE YIJIAN_SPEAKER_DEVICE YIJIAN_WAKE_ENABLED \
    YIJIAN_WEB_HOST YIJIAN_WEB_PORT YIJIAN_TTS_GAIN_DB; do
    if [[ -v "$name" ]]; then args+=("--setenv=$name=${!name}"); fi
  done
  systemd-run --unit="yijian-$profile" --collect --property=Restart=on-failure --property=RestartSec=4s \
    --working-directory="$project" "${args[@]}" /bin/bash "$project/deploy/s100p.sh" "$verb" || return 1
  if health "$profile" "$YIJIAN_WEB_PORT" "$timeout" "yijian-$profile.service"; then return 0; fi
  if unit_owned "$profile"; then systemctl stop "yijian-$profile.service"; fi
  return 1
}

start_dialogue() {
  local root=/home/sunrise/yijian-vendor/dialogue runtime server model libs
  runtime="$root/runtime-b5058-a78ae"
  server="$runtime/llama-server"
  model="$root/qwen2.5-0.5b-instruct-q4_k_m.gguf"
  [[ "${YIJIAN_START_DIALOGUE:-1}" == 1 && -x "$server" && -f "$model" ]] || return 0
  if systemctl is-active --quiet yijian-dialogue.service; then return 0; fi
  [[ "$(systemctl show yijian-dialogue.service -p LoadState --value)" == not-found ]] || return 1
  [[ "$(stat -c %s -- "$model")" == 491400032 ]] || return 1
  printf '74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db  %s\n' "$model" |
    sha256sum -c --status - || return 1
  libs="$(LD_LIBRARY_PATH="$runtime" ldd "$server")" || return 1
  [[ "$libs" != *'not found'* ]] || return 1
  systemd-run --unit=yijian-dialogue --collect --working-directory="$runtime" \
    "--setenv=LD_LIBRARY_PATH=$runtime" "$server" \
    --model "$model" --alias qwen-local --host 127.0.0.1 --port 18096 --ctx-size 2048 \
    --parallel 1 --threads 4 --threads-batch 4 --batch-size 256 --ubatch-size 128 --n-gpu-layers 0 --no-webui
}

boot() {
  : "${YIJIAN_MIC_DEVICE:?Configure the board microphone in /etc/yijian/board.env}"
  : "${YIJIAN_WEB_PORT:?Configure the loopback port in /etc/yijian/board.env}"
  [[ "${YIJIAN_WAKE_ENABLED:-0}" == 1 &&
     ( "${YIJIAN_WEB_HOST:-}" == 127.0.0.1 || "${YIJIAN_WEB_HOST:-}" == 0.0.0.0 ) &&
     "$YIJIAN_WEB_PORT" =~ ^[0-9]{1,5}$ ]] || {
    echo 'Startup requires enabled wake and a web listener reachable from loopback.' >&2
    return 1
  }
  local existing='' name
  for name in full voice; do
    if systemctl is-active --quiet "yijian-$name.service"; then
      if [[ -n "$existing" ]] || ! unit_owned "$name"; then
        echo 'Unexpected active profile; refusing duplicate services.' >&2
        return 1
      fi
      existing="$name"
    fi
  done
  if [[ -n "$existing" ]]; then
    health "$existing" "$YIJIAN_WEB_PORT" 45
  else
    wait_for_devices
    if [[ -r "$mode_file" && "$(<"$mode_file")" == full ]] &&
       [[ -n "${YIJIAN_GEMMA_DIR:-}" ]] && assets_present "$YIJIAN_GEMMA_DIR"; then
      if ! launch_profile full; then
        echo 'Full mode did not become ready. Falling back to voice.' >&2
        launch_profile voice
      fi
    else
      launch_profile voice
    fi
  fi
  if ! start_dialogue; then
    echo 'The optional local dialogue service could not start. Wake is ready.' >&2
  fi
}

install_boot() {
  install -d -m 0755 "$(dirname -- "$config")" "$(dirname -- "$mode_file")"
  if [[ ! -e "$config" ]]; then
    local staged
    staged="$(mktemp "$config.XXXXXX")"
    cat >"$staged" <<'ENV'
YIJIAN_VENDOR_ARCHIVE=/home/sunrise/yijian-vendor/s100p_virtual_avatar_demo.tar.gz
YIJIAN_DOWNLOAD_DIR=/home/sunrise/yijian-vendor/voice
YIJIAN_WHEELHOUSE=/home/sunrise/yijian-vendor/wheels
YIJIAN_GEMMA_DIR=/home/sunrise/yijian-vendor/gemma4_e2b
YIJIAN_CAMERA_DEVICE=/dev/video0
YIJIAN_MIC_DEVICE=plughw:CARD=Deli1080PCamera,DEV=0
YIJIAN_SPEAKER_DEVICE=plughw:CARD=Audio,DEV=0
YIJIAN_WAKE_ENABLED=1
YIJIAN_WEB_HOST=127.0.0.1
YIJIAN_WEB_PORT=8080
YIJIAN_START_DIALOGUE=1
ENV
    chmod 0600 "$staged"
    mv -T -- "$staged" "$config"
  fi
  local target="/etc/systemd/system/$bootstrap" unit_stage
  if [[ -e "$target" ]] && ! grep -Fxq '# Managed by deploy/yijian-startup.sh' "$target"; then
    echo "Existing unrecognized startup unit: $target" >&2
    return 1
  fi
  unit_stage="$(mktemp "$target.XXXXXX")"
  cat >"$unit_stage" <<'UNIT'
# Managed by deploy/yijian-startup.sh
[Unit]
Description=Start Yijian offline wake and model services
After=local-fs.target sound.target
StartLimitIntervalSec=600
StartLimitBurst=3

[Service]
Type=oneshot
EnvironmentFile=/etc/yijian/board.env
WorkingDirectory=/home/sunrise/yijian
ExecStart=/bin/bash /home/sunrise/yijian/deploy/yijian-startup.sh boot
TimeoutStartSec=280
Restart=on-failure
RestartSec=5s
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
UNIT
  chmod 0644 "$unit_stage"
  mv -T -- "$unit_stage" "$target"
  systemctl daemon-reload
  systemctl enable --now "$bootstrap"
}

case "${1:-help}" in
  install) require_board; install_boot ;;
  boot) require_board; boot ;;
  mark-full) require_board; remember_full ;;
  --help|-h|help) printf 'Usage: bash deploy/yijian-startup.sh {install|boot|mark-full}\n' ;;
  *) exit 2 ;;
esac
