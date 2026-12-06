"""Run the offline MiniCPM-o comparison on the same inputs as the S100P baseline."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import time
import wave


SOURCE_REVISION = "a64932ec615e1463158129feaf2f0752d0c07a2e"
SPEECH_NAMES = [f"speech-{index:02}.wav" for index in range(20)]
PHOTO_NAMES = [f"garment-{index:02}.jpg" for index in range(10)]
FOLLOWUP = (("followup-first", "我刚认识你，介绍一下你自己。"),
            ("followup-second", "那你会怎么帮我挑衣服？"))
CATEGORY_ALIASES = {
    "西装外套": ("西服外套", "西装", "西服"),
    "连衣裙": ("连身裙", "一体裙", "礼服长裙"),
    "运动鞋": ("跑步鞋", "球鞋", "跑鞋"),
    "连帽卫衣": ("帽衫", "带帽卫衣", "套头卫衣"),
    "牛仔裤": ("丹宁裤",),
    "半身裙": ("半裙",),
    "针织开衫": ("针织外套", "开襟针织衫", "开衫"),
    "皮夹克": ("皮衣", "皮外套", "皮革夹克"),
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def input_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pcm_wave(path, *, rate):
    """Report playable PCM with a complete payload and at least one nonzero sample."""
    try:
        with wave.open(str(path), "rb") as audio:
            if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (rate, 1, 2):
                return None
            frames = audio.getnframes()
            pcm = audio.readframes(frames)
            if not frames or len(pcm) != 2 * frames or not any(pcm):
                return None
            return {"sample_rate": rate, "channels": 1, "frames": frames, "duration_s": frames / rate}
    except (OSError, EOFError, wave.Error):
        return None


def paired_inputs(baseline_dir, vision_baseline=None):
    baseline = read_json(baseline_dir / "baseline.json")
    speech = baseline["speech"]
    if [row["input"] for row in speech] != SPEECH_NAMES:
        raise ValueError("baseline must contain the original 20 speech inputs in order")
    labels = {row["image"]: row for row in read_json(baseline_dir / "photos/labels.json")}
    vision_document = read_json(vision_baseline) if vision_baseline else baseline
    vision = {row["image"]: row for row in vision_document.get("visual", []) if row["image"] in labels}
    if sorted(labels) != PHOTO_NAMES:
        raise ValueError("the label manifest must contain the 10 fixed garment photos")

    def case(name, clip, reference, source, photo=None, label=None):
        path = (baseline_dir / "inputs" / clip).resolve(strict=True)
        digest = input_hash(path)
        input_audio = pcm_wave(path, rate=16000)
        if not input_audio:
            raise ValueError(f"Invalid or silent 16 kHz mono PCM input: {path}")
        expected = source.get("input_sha256") if photo is None else vision_document.get("vision_question_sha256")
        if (expected or photo is None) and expected != digest:
            raise ValueError(f"Input SHA-256 disagrees with baseline: {path}")
        image = None
        image_digest = None
        if photo:
            image = (baseline_dir / "photos" / photo).resolve(strict=True)
            with image.open("rb") as handle:
                if handle.read(3) != b"\xff\xd8\xff":
                    raise ValueError(f"Invalid JPEG input: {image}")
            image_digest = input_hash(image)
            if source and source.get("input_sha256") and source["input_sha256"] != image_digest:
                raise ValueError(f"Image SHA-256 disagrees with baseline: {image}")
        wav = source.get("wav") if source else None
        audio_path = baseline_dir / "baseline-wav" / wav if wav else None
        return {"id": name, "speech": str(path), "input_sha256": digest, "input_audio": input_audio, "reference": reference,
                "image": str(image) if image else None, "image_sha256": image_digest,
                "label": label, "baseline": source,
                "baseline_wav": str(audio_path) if audio_path and audio_path.is_file() else None}

    paired_speech = [case(Path(row["input"]).stem, row["input"], row["reference"], row) for row in speech]
    paired_photos = [case(Path(name).stem, "vision-question.wav", "这件衣服是什么类别，主要是什么颜色？",
                          vision.get(name), name, labels[name]) for name in PHOTO_NAMES]
    return paired_speech, paired_photos


def event_rows(path):
    rows = {}
    if path.exists():
        # A watchdog can read the file while the native driver is writing an event.
        for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
            if line.endswith("\n"):
                name, stage, *payload = line.rstrip("\n").split("\t")
                rows.setdefault(name, {})[stage] = payload
    return rows


def followup_inputs(baseline_dir):
    recorded = read_json(baseline_dir / "baseline.json").get("followup", [])
    if len(recorded) != len(FOLLOWUP):
        raise ValueError("The two recorded baseline follow-up turns are required")
    cases = []
    for (name, reference), baseline in zip(FOLLOWUP, recorded):
        clip = (baseline_dir / "inputs" / (name + ".wav")).resolve(strict=True)
        audio = pcm_wave(clip, rate=16000)
        if not audio:
            raise ValueError(f"Invalid or silent 16 kHz mono PCM input: {clip}")
        digest = input_hash(clip)
        if baseline.get("input_sha256", digest) != digest:
            raise ValueError(f"Follow-up input SHA-256 disagrees with baseline: {clip}")
        cases.append({"id": name, "reference": reference, "speech": str(clip), "image": None,
                      "input_sha256": digest, "input_audio": audio, "baseline": baseline})
    return cases


def terminate(process):
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def warm_run(args, out, cases, ref_audio, *, followup=False):
    import resource
    from deploy.minicpm_omni_smoke import available_kib

    manifest = out / "turns.tsv"
    lines = [(case["id"], case["speech"], case["image"] or "") for case in cases]
    if any("\t" in part or "\n" in part or "\r" in part for line in lines for part in line):
        raise ValueError("Fixture paths must be single-line TSV values")
    manifest.write_text("".join("\t".join(line) + "\n" for line in lines), encoding="utf-8")
    events = out / "events.tsv"
    log_path = out / "native.log"
    command = [str(args.warm_binary), str(args.weights), str(ref_audio), str(manifest), str(out),
               str(args.context), str(args.threads), str(args.turn_timeout)]
    if followup:
        command.append("--followup")
    initial_mem = minimum_mem = available_kib()
    stop_reason = None
    with log_path.open("wb") as log:
        started = time.monotonic()
        deadline = started + args.startup_timeout
        progress = 0
        process = subprocess.Popen(command, cwd=out, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True,
                                   env={**os.environ, "OMNI_VOC_DEVICE": "cpu"})
        try:
            while process.poll() is None:
                available = available_kib()
                minimum_mem = min(minimum_mem, available)
                if available < 512 * 1024:
                    stop_reason = "linux_available_memory_below_512_mib"
                    break
                current = events.stat().st_size if events.exists() else 0
                now = time.monotonic()
                if current != progress:
                    progress = current
                    deadline = now + args.turn_timeout + 15
                if now > deadline:
                    stop_reason = "native_progress_timeout"
                    break
                time.sleep(.1)
        except KeyboardInterrupt:
            stop_reason = "operator_interrupted"
        finally:
            terminate(process)

    observed = event_rows(events)
    result = {"command": command, "native_log": str(log_path), "events": str(events),
              "wall_ms": round(1000 * (time.monotonic() - started), 1),
              "exit_code": process.returncode, "stop_reason": stop_reason,
              "starting_available_memory_kib": initial_mem, "sampled_minimum_available_memory_kib": minimum_mem,
              "native_peak_rss_kib": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
              "model_load_ms": milliseconds(observed.get("process", {}).get("loaded"))}
    return result, {case["id"]: collect_turn(out, case["id"], index, observed.get(case["id"], {}))
                    for index, case in enumerate(cases)}


def milliseconds(event, field=0):
    return round(int(event[field]) / 1000, 3) if event else None


def collect_turn(out, name, index, events):
    text_path = out / (name + ".txt")
    text = text_path.read_text(encoding="utf-8", errors="replace").strip() if text_path.exists() else None
    wav_root = out / "native-audio" / f"round_{index:03}" / "tts_wav"
    paths = sorted((path for path in wav_root.glob("wav_*.wav") if path.stem[4:].isdigit()),
                   key=lambda path: int(path.stem[4:]))
    audio = [{"file": str(path), **info} for path in paths
             if (info := pcm_wave(path, rate=24000))]
    pcm_path = out / (name + ".first-pcm.tsv")
    first_pcm = pcm_path.read_text(encoding="ascii").strip().split("\t") if pcm_path.is_file() else []
    if len(first_pcm) != 3 or any(not value.isdecimal() for value in first_pcm) or int(first_pcm[2]) == 0:
        first_pcm = None
    completed = bool(text and audio and first_pcm and "finished" in events)
    measurements = {"complete": completed, "attempted": "preparing" in events, "input_prefilled": "input_prefill" in events,
            "decoded": "decoded" in events, "generation_done": "finished" in events,
            "system_prefill_ms": milliseconds(events.get("system_prefill")),
            "input_prefill_ms": milliseconds(events.get("input_prefill")),
            "input_prefill_tokens": int(events["input_prefill"][1]) if "input_prefill" in events else None,
            "decode_return_ms": milliseconds(events.get("decoded")),
            "first_pcm_ms": milliseconds(first_pcm), "prefill_to_pcm_ms": milliseconds(first_pcm, 1),
            "first_pcm_samples": int(first_pcm[2]) if first_pcm else None,
            "valid_pcm_chunks": int(events["pcm_chunks"][0]) if "pcm_chunks" in events else None,
            "first_pcm_sample_rate": 24000 if first_pcm else None,
            "full_response_ms": milliseconds(events.get("finished")), "text": text,
            "text_file": str(text_path) if text_path.exists() else None,
            "audio_files": audio, "failure_stage": (events.get("failed") or [None])[0]}
    for stage in ("context_after", "context_kept"):
        if stage in events:
            count, position = events[stage]
            measurements[stage] = {"n_past": int(count), "kv_last_position": int(position)}
    return measurements


def stock_run(args, out, cases, ref_audio):
    from deploy.minicpm_omni_smoke import native_turn

    results = {}
    for case in cases:
        turn_dir = out / case["id"]
        native_out = turn_dir / "tools/omni/output"
        native_out.mkdir(parents=True)
        (native_out.parent / "assets").symlink_to(args.assets, target_is_directory=True)
        (turn_dir / "input0000.wav").symlink_to(case["speech"])
        if case["image"]:
            (turn_dir / "input0000.jpg").symlink_to(case["image"])
        command = [str(args.stock_binary), "-m", str(args.weights), "-ngl", "0", "-c", str(args.context),
                   "--ref-audio", str(ref_audio), "--test", "input", "1"]
        result = native_turn(args, turn_dir, native_out, command)
        result["audio_files"] = [{**audio, "file": str(path)} for audio in result["audio_files"]
                                 if pcm_wave(path := turn_dir / audio["file"], rate=24000)]
        result.update(attempted=True, complete=result["status"] == "complete" and bool(result["audio_files"]),
                      text="".join(result["reply_text"]), first_pcm_ms=None,
                      native_log=str(turn_dir / "native.log"), command=command)
        results[case["id"]] = result
    return {"mode": "one_cold_process_per_turn", "attempted": len(results)}, results


def quantiles(values):
    ordered = sorted(values)
    return {f"p{p}": ordered[math.ceil(p * len(ordered) / 100) - 1] for p in (50, 95)} if ordered else None


def garment_label_diagnostic(label, text):
    """A literal vocabulary audit. Raw model reply and reference stay in the report."""
    if not text:
        return None
    normalized = "".join(text.split())
    category = label["category_reference"]
    return {"category_terms": [term for term in (category, *CATEGORY_ALIASES.get(category, ())) if term in normalized],
            "color_terms": [term for term in label["acceptable_main_colors"] if term in normalized]}


def summarize(cases):
    compared = []
    counts = dict(planned=len(cases), baseline_matched=0, baseline_completed=0, baseline_valid_visual_results=0,
                  candidate_attempted=0, input_prefilled=0, decoded=0, text=0, first_pcm=0, playable_wav=0,
                  generation_done=0, candidate_complete=0)
    for row in cases:
        baseline, candidate = row["baseline"] or {}, row["candidate"]
        valid_visual = bool(row.get("label") and baseline.get("attributes"))
        counts["baseline_matched"] += bool(baseline)
        counts["baseline_completed"] += baseline.get("stage") == "done"
        counts["baseline_valid_visual_results"] += valid_visual
        for total, key in (("candidate_attempted", "attempted"), ("input_prefilled", "input_prefilled"),
                           ("decoded", "decoded"), ("text", "text"), ("playable_wav", "audio_files"),
                           ("generation_done", "generation_done"), ("candidate_complete", "complete")):
            counts[total] += bool(candidate.get(key))
        first = candidate.get("first_pcm_ms")
        counts["first_pcm"] += first is not None
        before = baseline.get("timings", {}).get("to_playback_request_ms")
        if ((not row.get("label") or valid_visual) and before is not None and first is not None
                and baseline.get("stage") == "done" and candidate.get("complete")):
            compared.append((before, first))
    return {"counts": counts, "latency_paired_count": len(compared), "full_paired_coverage": len(compared) == len(cases),
            "baseline_paired_ms": quantiles([base for base, _ in compared]),
            "candidate_paired_ms": quantiles([trial for _, trial in compared]),
            "candidate_minus_baseline_ms": quantiles([round(trial - base, 3) for base, trial in compared])}


def run_followup(args, out, ref_audio):
    cases = followup_inputs(args.baseline_dir)
    out.mkdir(parents=True, exist_ok=False)
    runtime, outcomes = warm_run(args, out, cases, ref_audio, followup=True)
    for row in cases:
        row["candidate"] = outcomes[row["id"]]
    first, second = (row["candidate"] for row in cases)
    context_after = first.get("context_after")
    continued = bool(context_after and context_after == second.get("context_kept"))
    complete = first["complete"] and second["complete"] and continued and runtime["exit_code"] == 0
    report = {"source_revision": SOURCE_REVISION, "mode": "isolated_two_turn_context_replay",
              "runtime": runtime, "turns": cases, "continued_kv_context": continued, "complete": complete,
              "quality_reference": "Review both raw replies. These prompts do not independently prove semantic recall.",
              "timing_scope": "session diagnostic only; excluded from warmed comparison percentiles"}
    path = out / "followup.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"report": str(path), "complete": complete, "continued_kv_context": continued}, ensure_ascii=False))
    return 0 if complete else 1


def main():
    parse = argparse.ArgumentParser(description=__doc__)
    binary = parse.add_mutually_exclusive_group(required=True)
    binary.add_argument("--warm-binary", type=Path, help="llama-omni-yijian-compare built from the pinned tree")
    binary.add_argument("--stock-binary", type=Path, help="llama-omni-single-test-omni for cold diagnostics only")
    parse.add_argument("--baseline-dir", type=Path, required=True)
    parse.add_argument("--vision-baseline", type=Path, help="optional separate baseline JSON with exact garment filenames")
    parse.add_argument("--followup-only", action="store_true", help="separate two-turn native context diagnostic")
    parse.add_argument("--weights", type=Path, required=True)
    parse.add_argument("--assets", type=Path, required=True)
    parse.add_argument("--output-dir", type=Path, required=True)
    parse.add_argument("--context", type=int, default=2048)
    parse.add_argument("--threads", type=int, default=4, help="native comparison driver only")
    parse.add_argument("--startup-timeout", type=int, default=1200)
    parse.add_argument("--turn-timeout", type=int, default=240)
    parse.add_argument("--timeout", type=int, default=1200, help="each stock cold process")
    parse.add_argument("--min-available-gib", type=float, default=10)
    parse.add_argument("--cold-limit", type=int, default=1, help="stock-only cases per modality; 0 runs all 30 cold")
    args = parse.parse_args()
    if os.name != "posix" or os.uname().machine != "aarch64":
        parse.error("run this comparison on the ARM64 Linux board")
    if min(args.context, args.threads, args.turn_timeout, args.startup_timeout, args.timeout) <= 0 or args.cold_limit < 0:
        parse.error("Invalid limits")
    if args.followup_only and not args.warm_binary:
        parse.error("--followup-only requires --warm-binary")
    for name in ("warm_binary", "stock_binary", "weights", "assets", "baseline_dir"):
        if getattr(args, name) is not None:
            setattr(args, name, getattr(args, name).resolve(strict=True))
    ref_audio = (args.assets / "default_ref_audio/default_ref_audio.wav").resolve(strict=True)
    from deploy.minicpm_omni_smoke import available_kib

    if available_kib() < args.min_available_gib * 1024**2:
        parse.error("available Linux memory is below the selected benchmark floor")
    out = args.output_dir.resolve()
    if args.followup_only:
        return run_followup(args, out, ref_audio)
    speech, photos = paired_inputs(args.baseline_dir, args.vision_baseline)
    out.mkdir(parents=True, exist_ok=False)
    cases = speech + photos
    warmups = [{**case, "id": f"warmup-{index}"} for index, case in enumerate((speech[0], photos[0]))]
    if args.warm_binary:
        runtime, outcomes = warm_run(args, out, warmups + cases, ref_audio)
        runtime["mode"] = "native_reuse_with_per_turn_llm_reset"
    else:
        cold_cases = (speech[:args.cold_limit] + photos[:args.cold_limit]) if args.cold_limit else cases
        warmups = []
        runtime, outcomes = stock_run(args, out, cold_cases, ref_audio)
    for row in cases + warmups:
        row["candidate"] = outcomes.get(row["id"], {"attempted": False, "complete": False})
    for row in photos:
        row["candidate_label_diagnostic"] = garment_label_diagnostic(row["label"], row["candidate"].get("text"))
    label_checks = [row["candidate_label_diagnostic"] for row in photos if row["candidate_label_diagnostic"] is not None]
    label_scores = {"diagnostic": "literal reference and synonym matching, with raw text retained for manual review",
                    "reply_count": len(label_checks), "category_terms_found": sum(bool(c["category_terms"]) for c in label_checks),
                    "color_terms_found": sum(bool(c["color_terms"]) for c in label_checks),
                    "both_terms_found": sum(bool(c["category_terms"] and c["color_terms"]) for c in label_checks)}
    report = {"source_revision": SOURCE_REVISION, "machine": os.uname().machine,
              "runtime": runtime, "baseline_report": str(args.baseline_dir / "baseline.json"),
              "vision_baseline_report": str(args.vision_baseline.resolve()) if args.vision_baseline else None,
              "configured_context": args.context, "configured_warm_llm_threads": args.threads if args.warm_binary else None,
              "configured_warm_max_new_tokens": 96 if args.warm_binary else None,
              "latency_reference": "complete WAV input ready to first valid PCM callback (candidate), versus first silent playback request (baseline)",
              "speech_transcript_comparability": "candidate reply text is not an independent ASR transcript",
              "photo_comparability": "same source photos by label and filename; per-pipeline decode and normalization",
              "warmup": warmups, "warmup_complete": bool(warmups) and all(row["candidate"]["complete"] for row in warmups),
              "speech": speech, "garments": photos, "candidate_garment_label_diagnostic": label_scores,
              "speech_summary": summarize(speech), "garment_summary": summarize(photos)}
    (out / "comparison.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"report": str(out / "comparison.json"), "mode": runtime["mode"],
                      "speech": report["speech_summary"], "garments": report["garment_summary"],
                      "candidate_garment_label_diagnostic": label_scores}, ensure_ascii=False))
    if args.warm_binary:
        candidate_complete = all(row["candidate"].get("complete") for row in cases)
        return 0 if candidate_complete and report["warmup_complete"] and runtime["exit_code"] == 0 else 1
    return 0 if any(row.get("complete") for row in outcomes.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
