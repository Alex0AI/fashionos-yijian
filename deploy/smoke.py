"""Exercise the real S100P loopback services and print measured results as JSON."""

import argparse
import io
import json
from pathlib import Path
import sys
import time
import unicodedata
import wave

from yijian.device import Device, DeviceError


def timed(operation):
    started = time.perf_counter()
    result = operation()
    return result, round((time.perf_counter() - started) * 1000, 2)


def character_error_rate(reference, text):
    def characters(value):
        return [char for char in value.casefold()
                if not char.isspace() and not unicodedata.category(char).startswith("P")]

    expected, actual = characters(reference), characters(text)
    if not expected:
        raise ValueError("ASR reference must contain letters or digits")
    distances = list(range(len(actual) + 1))
    for index, character in enumerate(expected, 1):
        following = [index]
        for other_index, other in enumerate(actual, 1):
            following.append(min(distances[other_index] + 1, following[-1] + 1,
                                 distances[other_index - 1] + int(character != other)))
        distances = following
    return round(distances[-1] / len(expected), 4)


def exercise(args, device):
    result = {"services": device.status()}
    if args.camera or args.image:
        image, capture_ms = timed(device.snapshot) if args.camera else (args.image.read_bytes(), None)
        if args.frame_out:
            args.frame_out.write_bytes(image)
        result["image"] = {
            "source": "usb_camera" if args.camera else str(args.image),
            "capture_ms": capture_ms, "bytes": len(image),
        }
        if not args.skip_vision:
            prediction, request_ms = timed(lambda: device.analyze(image, args.prompt))
            result["image"].update(request_ms=request_ms, text=prediction.text, model_metrics=prediction.metrics)
    if args.asr_input:
        transcript, request_ms = timed(lambda: device.transcribe(args.asr_input.read_bytes()))
        result["asr"] = {"text": transcript, "request_ms": request_ms, "input": str(args.asr_input)}
        if args.asr_reference:
            result["asr"].update(reference=args.asr_reference,
                                 cer=character_error_rate(args.asr_reference, transcript))
    if args.tts_text:
        audio, request_ms = timed(lambda: device.synthesize(args.tts_text))
        with wave.open(io.BytesIO(audio)) as generated:
            duration = generated.getnframes() / generated.getframerate()
            result["tts"] = {
                "request_ms": request_ms, "duration_s": round(duration, 3),
                "rtf": round(request_ms / 1000 / duration, 4),
                "sample_rate_hz": generated.getframerate(), "input": args.tts_text,
            }
        if args.tts_out:
            args.tts_out.write_bytes(audio)
        if args.play:
            _, playback_ms = timed(lambda: device.play_audio(audio))
            result["tts"]["playback_ms"] = playback_ms
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    images = parser.add_mutually_exclusive_group()
    images.add_argument("--camera", action="store_true")
    images.add_argument("--image", type=Path)
    parser.add_argument("--frame-out", type=Path)
    parser.add_argument("--skip-vision", action="store_true", help="Only capture the JPEG; Gemma need not be running")
    parser.add_argument("--prompt", default="观察画面里举起的衣物。仅描述可见的类别、颜色和花纹，用一两句中文回答。")
    parser.add_argument("--asr-input", type=Path)
    parser.add_argument("--asr-reference")
    parser.add_argument("--tts-text")
    parser.add_argument("--tts-out", type=Path)
    parser.add_argument("--play", action="store_true")
    args = parser.parse_args()
    device = Device()
    try:
        print(json.dumps(exercise(args, device), ensure_ascii=False, indent=2))
    except (DeviceError, OSError, ValueError) as error:
        print(json.dumps({"error": str(error), "code": getattr(error, "code", "file_error")},
                         ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        device.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
