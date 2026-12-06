"""Measure a single isolated MiniCPM-o 4.5 turn on an AArch64 Linux host."""

import argparse
import json
import os
import re
import resource
import signal
import subprocess
import time
import wave
from pathlib import Path


def available_kib():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1])
    raise RuntimeError("MemAvailable is missing from /proc/meminfo")


def wave_info(path):
    try:
        with wave.open(str(path), "rb") as wav:
            frames = wav.getnframes()
            if frames and len(wav.readframes(frames)) == frames * wav.getsampwidth() * wav.getnchannels():
                return {"sample_rate": wav.getframerate(), "channels": wav.getnchannels(),
                        "sample_width_bytes": wav.getsampwidth(), "duration_s": frames / wav.getframerate()}
    except (OSError, wave.Error, EOFError):
        pass
    return None


def files_after(root, name):
    matches = (path for path in root.rglob(name) if path.is_file() and path.stat().st_size > 0)
    return sorted(matches, key=lambda path: [int(part) if part.isdecimal() else part
                                             for part in re.split(r"(\d+)", str(path))])


def native_turn(args, output, native_output, command):
    begin = time.monotonic()
    first = {}
    available_start = available_min = available_kib()
    if available_start < args.min_available_gib * 1024**2:
        raise SystemExit(f"Only {available_start / 1024**2:.2f} GiB of Linux memory is available.")
    timed_out = False
    log_path = output / "native.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            command, cwd=output, env={**os.environ, "OMNI_VOC_DEVICE": "cpu"},
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            while True:
                elapsed = time.monotonic() - begin
                available_min = min(available_min, available_kib())
                if "text_ready_ms" not in first and files_after(native_output, "llm_text.txt"):
                    first["text_ready_ms"] = round(1000 * elapsed, 1)
                if "first_wav_ready_ms" not in first:
                    for path in files_after(native_output, "*.wav"):
                        if wave_info(path):
                            first["first_wav_ready_ms"] = round(1000 * elapsed, 1)
                            first["first_wav"] = str(path.relative_to(output))
                            break
                if process.poll() is not None:
                    break
                if elapsed > args.timeout:
                    timed_out = True
                    break
                time.sleep(0.1)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()

    log = log_path.read_text(encoding="utf-8", errors="replace")
    timings = [line.strip() for line in log.splitlines() if "llama_perf_context_print:" in line]
    tokens_per_second = re.search(r"(?m)^.*?(?<!prompt )eval time\s*=.*?([0-9.]+) tokens per second", log)
    audio = []
    for path in files_after(native_output, "*.wav"):
        info = wave_info(path)
        if info:
            audio.append({"file": str(path.relative_to(output)), **info})
    text = [path.read_text(encoding="utf-8", errors="replace").strip()
            for path in files_after(native_output, "llm_text.txt")]
    finished = bool(files_after(native_output, "generation_done.flag"))
    passed = process.returncode == 0 and not timed_out and finished and audio and any(text)
    return {
        "status": "complete" if passed else "incomplete",
        "exit_code": process.returncode, "timed_out": timed_out,
        "full_process_ms": round(1000 * (time.monotonic() - begin), 1),
        "time_origin": "cold native process launch", **first,
        "starting_available_memory_kib": available_start,
        "sampled_minimum_available_memory_kib": available_min,
        "native_peak_rss_kib": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
        "decode_tokens_per_second": float(tokens_per_second[1]) if tokens_per_second else None,
        "native_perf_log": timings, "reply_text": text, "audio_files": audio,
        "generation_done": finished,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--weights", type=Path, required=True, help="Path to the Q4_K_M main GGUF")
    parser.add_argument("--assets", type=Path, required=True, help="tools/omni/assets from the pinned source")
    parser.add_argument("--image", type=Path, required=True, help="JPEG fixture")
    parser.add_argument("--speech", type=Path, required=True, help="16 kHz PCM WAV fixture")
    parser.add_argument("--output-dir", type=Path, required=True, help="New directory for this turn")
    parser.add_argument("--context", type=int, default=2048)
    parser.add_argument("--timeout", type=float, default=1200)
    parser.add_argument("--min-available-gib", type=float, default=0)
    args = parser.parse_args()

    speech = wave_info(args.speech)
    with args.image.open("rb") as image:
        is_jpeg = image.read(3) == b"\xff\xd8\xff"
    if not is_jpeg or not speech or (speech["sample_rate"], speech["channels"], speech["sample_width_bytes"]) != (16000, 1, 2):
        parser.error("Expected a JPEG and a non-empty 16 kHz mono 16-bit PCM WAV.")
    ref_audio = args.assets / "default_ref_audio/default_ref_audio.wav"
    for path in (args.binary, args.weights, ref_audio):
        if not path.is_file():
            parser.error(f"File missing: {path}")

    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=False)
    native_output = output / "tools/omni/output"
    native_output.mkdir(parents=True)
    (native_output.parent / "assets").symlink_to(args.assets.resolve(), target_is_directory=True)
    (output / "input0000.jpg").symlink_to(args.image.resolve())
    (output / "input0000.wav").symlink_to(args.speech.resolve())
    command = [str(args.binary.resolve()), "-m", str(args.weights.resolve()), "-ngl", "0", "-c", str(args.context),
               "--ref-audio", str(ref_audio.resolve()), "--test", "input", "1"]
    measured = native_turn(args, output, native_output, command)
    measured.update(image=str(args.image), speech=str(args.speech), speech_duration_s=speech["duration_s"],
                    command=command, log=str(output / "native.log"))
    report = json.dumps(measured, ensure_ascii=False, indent=2)
    (output / "result.json").write_text(report + "\n", encoding="utf-8")
    print(report)
    return 0 if measured["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
