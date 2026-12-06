"""Record a reproducible S100P baseline using the running local workers."""

import argparse
import hashlib
import io
import json
import math
import tempfile
import time
import wave
from pathlib import Path

from deploy.smoke import character_error_rate
from yijian.device import Device, _normalize_audio, _wav_format
from yijian.turns import Turns
from yijian.wardrobe import Wardrobe


SPEECH = (
    "介绍一下你自己。", "你叫什么名字？", "你可以帮我做什么？", "今天心情很好。",
    "给一只橘猫起个名字，只给一个名字。", "你喜欢晴天吗？", "给我讲一个很短的笑话。",
    "你可以听懂我说的话吗？", "你记得刚才聊了什么吗？", "你可以说得简单一点吗？",
    "我今天要去图书馆。", "我准备明天见客户。", "去面试怎么搭配？",
    "我周末出去散步，穿什么合适？", "衣橱里有哪几件衣服？", "衣柜里有多少件衣服？",
    "明天见客户，帮我从衣橱里挑一套。", "我要参加正式会议，怎么搭配？",
    "能不能叫我小林？", "谢谢你，我知道了。",
)
VISUAL_QUESTION = "这件衣服是什么类别，主要是什么颜色？"
WAKE_PHRASES = ("衣见衣见。", "衣见衣见，你叫什么名字？")
WAKE_NEGATIVES = ("这是一件衣服。", "我想听听你的意见。", "明天去见一见朋友。")


class BaselineDevice(Device):
    """The normal turn pipeline with a silent playback sink for batch tests."""

    def play_audio(self, wav, *, cancelled=None):
        if _wav_format(wav)[:3] != (1, 2, 24000):
            raise ValueError("Expected 24 kHz mono PCM playback")


def synthesize_input(device, path, text):
    if not path.exists():
        path.write_bytes(_normalize_audio(device.synthesize(text)))
    return path.read_bytes()


def wait_for_turn(turns, turn_id):
    deadline = time.monotonic() + 38
    while time.monotonic() < deadline:
        if turns.state()["active_turn"] is None:
            return turns.get(turn_id)
        time.sleep(.02)
    turns.cancel(turn_id)
    raise TimeoutError(f"Timed out waiting for baseline turn {turn_id}")


def seed_wardrobe(wardrobe, image):
    image_id = wardrobe.new_image(image)["image_id"]
    garments = (
        ("蓝色通勤西装", "outerwear", "深蓝", "available"),
        ("白衬衫", "top", "白", "available"),
        ("深灰西裤", "bottom", "深灰", "available"),
        ("黑皮鞋", "shoes", "黑", "available"),
        ("送洗外套", "outerwear", "深蓝", "laundry"),
    )
    return [wardrobe.save_garment({"name": name, "category": category, "color": color, "status": status,
                                  "pattern": "纯色", "material": "", "season": "四季", "tags": [],
                                  "image_id": image_id}) for name, category, color, status in garments]


def summarize(values):
    ordered = sorted(values)
    if not ordered:
        return None
    return {f"p{p}": ordered[math.ceil(p / 100 * len(ordered)) - 1] for p in (50, 95)}


def measure_turn(turns, wav, *, image_id=None, previous=None):
    began = time.monotonic()
    initial = turns.begin(source="wake", wave=wav, triggered_at=began, use_camera=False,
                          image_id=image_id, context_turn_id=previous)
    turn = wait_for_turn(turns, initial["id"])
    timing = turn["timings"]
    summary = turn.get("recommendation") or {}
    return turn, {"stage": turn["stage"], "transcript": turn["transcript"],
                  "answer": summary.get("summary"), "occasion": summary.get("occasion"),
                  "items": [{"id": item["id"], "name": item["name"]} for item in summary.get("items", [])],
                  "attributes": turn["attributes"], "warnings": turn["warnings"],
                  "error": turn["error"], "timings": timing}


def exercise_wake(device, folder, model):
    from wake_audio import AudioBlock
    from wake_word import KeywordDetector

    detector = KeywordDetector(model)
    results = []
    cases = [(text, True) for text in WAKE_PHRASES for _ in range(5)]
    cases.extend((text, False) for text in WAKE_NEGATIVES)
    for index, (text, expected) in enumerate(cases):
        wav = synthesize_input(device, folder / f"wake-{index:02}.wav", text)
        with wave.open(io.BytesIO(wav), "rb") as speech:
            pcm = bytes(3200 * 2) + speech.readframes(speech.getnframes()) + bytes(16000 * 2)
        detector.reset()
        hit_ms = None
        for offset in range(0, len(pcm) - 639, 640):
            block = AudioBlock(pcm[offset:offset + 640], 16000, offset // 2, time.monotonic())
            hits = detector.feed(block)
            if hits:
                hit_ms = (offset + 640) // 32
                break
        results.append({"reference": text, "expected_hit": expected, "hit_ms_from_clip_start": hit_ms})
    return results


def run(args):
    import resource

    inputs = args.output / "inputs"
    answers = args.output / "baseline-wav"
    inputs.mkdir(parents=True, exist_ok=True)
    answers.mkdir(exist_ok=True)
    device = BaselineDevice()
    with tempfile.TemporaryDirectory(prefix="yijian-omni-bench-") as data:
        wardrobe = Wardrobe(Path(data))
        inventory = seed_wardrobe(wardrobe, args.fixture.read_bytes())
        turns = Turns(device, wardrobe)
        try:
            cases = []
            for index, reference in enumerate(SPEECH):
                path = inputs / f"speech-{index:02}.wav"
                wav = synthesize_input(device, path, reference)
                turn, sample = measure_turn(turns, wav)
                sample.update(reference=reference, input=path.name, input_sha256=hashlib.sha256(wav).hexdigest(),
                              character_error_rate=character_error_rate(reference, sample["transcript"]))
                if turn["audio_url"]:
                    name = path.name
                    (answers / name).write_bytes(turns.get_audio(turn["id"]))
                    sample["wav"] = name
                cases.append(sample)

            vision_path = inputs / "vision-question.wav"
            visual_input = synthesize_input(device, vision_path, VISUAL_QUESTION)
            vision = []
            photos = sorted(args.photos.glob("*.jpg")) if args.photos else [args.fixture]
            if not photos:
                raise ValueError("The benchmark photo directory contains no JPEG fixtures")
            for photo in photos:
                image = wardrobe.new_image(photo.read_bytes())
                _, result = measure_turn(turns, visual_input, image_id=image["image_id"])
                vision.append({"image": photo.name, **result})

            first_question = synthesize_input(device, inputs / "followup-first.wav", "我刚认识你，介绍一下你自己。")
            second_question = synthesize_input(device, inputs / "followup-second.wav", "那你会怎么帮我挑衣服？")
            first, first_result = measure_turn(turns, first_question)
            _, second_result = measure_turn(turns, second_question, previous=first["id"])

            wake = exercise_wake(device, inputs, args.wake_model) if args.wake_model else []
            times = [case["timings"]["to_playback_request_ms"] for case in cases
                     if "to_playback_request_ms" in case["timings"]]
            result = {"speech_input": "board_synthesized_mandarin_wav", "playback": "silent_pcm_sink",
                      "latency_reference": "audio_endpoint_to_first_playback_request", "speech": cases,
                      "voice_latency_ms": summarize(times), "inventory": inventory, "visual": vision,
                      "followup": [first_result, second_result], "wake": wake,
                      "bench_process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
            (args.output / "baseline.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            return {"voice_completed": len(times), "vision_inputs": len(vision), "voice_latency_ms": summarize(times),
                    "wake_hits": sum(row["expected_hit"] and row["hit_ms_from_clip_start"] is not None for row in wake)}
        finally:
            turns.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--photos", type=Path)
    parser.add_argument("--wake-model", type=Path)
    print(json.dumps(run(parser.parse_args()), ensure_ascii=False))


if __name__ == "__main__":
    main()
