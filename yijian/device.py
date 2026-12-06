"""Loopback adapters for the S100P vendor workers and the board's ALSA devices."""

from __future__ import annotations

import base64
import http.client
import io
import json
import math
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from array import array
from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Callable
from uuid import uuid4
import wave


MAX_IMAGE_BYTES = 1024 * 1024
MAX_AUDIO_BYTES = 6 * 1024 * 1024
MAX_AUDIO_SECONDS = 20
WAKE_WORD = "衣见衣见"
DEFAULT_TTS_GAIN_DB = 6.0
TTS_PEAK_LIMIT = int(32768 * 10 ** (-1 / 20))  # -1 dBFS

ERROR_MESSAGES = {
    "cancelled": "操作已取消。",
    "service_busy": "板端服务正在处理另一项请求。",
    "stale_request": "板端服务已重启，请重试。",
    "frame_unavailable": "暂未取得摄像头画面。",
    "frame_stale": "拍摄时没有可用的实时画面。",
    "camera_missing": "未发现已配置的 USB 摄像头。",
    "camera_unavailable": "板端摄像头暂时不可用。",
    "invalid_request": "板端服务拒绝了输入格式。",
    "inference_failed": "板端模型推理失败。",
}


class DeviceError(RuntimeError):
    def __init__(self, code: str, message: str | None = None):
        self.code = code
        self.message = message or ERROR_MESSAGES.get(code, "板端设备暂时不可用。")
        super().__init__(self.message)


@dataclass(frozen=True)
class DeviceSettings:
    vision_port: int = 8001
    asr_port: int = 18093
    tts_port: int = 18094
    camera_port: int = 18095
    mic_device: str = ""
    speaker_device: str = ""
    wake_enabled: bool = False
    wake_model_dir: str = ""
    vision_enabled: bool = True
    tts_gain_db: float = DEFAULT_TTS_GAIN_DB

    @classmethod
    def from_env(cls) -> DeviceSettings:
        def port(name: str, default: int) -> int:
            value = int(os.getenv(f"YIJIAN_{name}_PORT", str(default)))
            if not 1 <= value <= 65535:
                raise ValueError(f"YIJIAN_{name}_PORT is not a valid TCP port")
            return value

        try:
            gain_db = float(os.getenv("YIJIAN_TTS_GAIN_DB", str(DEFAULT_TTS_GAIN_DB)))
            if not 0 <= gain_db <= 12:
                raise ValueError
        except ValueError as error:
            raise ValueError("YIJIAN_TTS_GAIN_DB must be between 0 and 12") from error

        return cls(
            vision_port=port("VISION", 8001),
            asr_port=port("ASR", 18093),
            tts_port=port("TTS", 18094),
            camera_port=port("CAMERA", 18095),
            mic_device=os.getenv("YIJIAN_MIC_DEVICE", ""),
            speaker_device=os.getenv("YIJIAN_SPEAKER_DEVICE", ""),
            wake_enabled=os.getenv("YIJIAN_WAKE_ENABLED", "").lower() in ("1", "true", "yes"),
            wake_model_dir=os.getenv("YIJIAN_WAKE_MODEL_DIR", ""),
            vision_enabled=os.getenv("YIJIAN_VISION_ENABLED", "1").lower() not in ("0", "false", "no"),
            tts_gain_db=gain_db,
        )


@dataclass(frozen=True)
class VisionResult:
    text: str
    metrics: dict


@dataclass(frozen=True)
class _RequestKey:
    session_id: str
    generation: int
    turn_id: str

    @classmethod
    def new(cls) -> _RequestKey:
        return cls("yijian-" + uuid4().hex, 0, uuid4().hex)

    def headers(self) -> dict:
        return {
            "X-Session-Id": self.session_id, "X-Generation": str(self.generation),
            "X-Turn-Id": self.turn_id,
        }

    def body(self) -> dict:
        return {
            "session_id": self.session_id, "generation": self.generation,
            "turn_id": self.turn_id,
        }


def _json_bytes(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _json_response(body: bytes) -> dict:
    try:
        value = json.loads(body)
    except (ValueError, UnicodeError) as error:
        raise DeviceError("invalid_response", "板端响应不是有效的 JSON。") from error
    if not isinstance(value, dict):
        raise DeviceError("invalid_response", "板端响应结构不正确。")
    return value


def _check_cancelled(cancelled: threading.Event | None) -> None:
    if cancelled is not None and cancelled.is_set():
        raise DeviceError("cancelled")


def _read_limited(response: http.client.HTTPResponse, limit: int) -> bytes:
    data = response.read(limit + 1)
    if len(data) > limit:
        raise DeviceError("response_too_large", "板端返回的数据超过大小限制。")
    return data


class _Worker:
    def __init__(self, name: str, port: int):
        self.name = name
        self.port = port

    @contextmanager
    def request(self, method, path, *, body=None, content_type=None, timeout=3,
                key=None, instance=None, cancelled=None):
        _check_cancelled(cancelled)
        headers = {"Connection": "close"}
        if content_type:
            headers["Content-Type"] = content_type
        if key:
            headers.update(key.headers())
            headers["X-Service-Instance"] = instance

        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        finished = threading.Event()
        monitor = None
        response = None
        try:
            connection.connect()
            active_socket = connection.sock

            def watch():
                if cancelled is None:
                    if finished.wait(timeout):
                        return
                else:
                    deadline = time.monotonic() + timeout
                    while not finished.wait(.05):
                        if cancelled.is_set() or time.monotonic() >= deadline:
                            break
                    else:
                        return
                try:
                    active_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            monitor = threading.Thread(target=watch, name=f"yijian-{self.name}-timeout", daemon=True)
            monitor.start()
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                try:
                    error = _json_response(_read_limited(response, 65536))
                    code = error.get("error", {}).get("code")
                except (DeviceError, AttributeError):
                    code = None
                if not isinstance(code, str):
                    code = "service_busy" if response.status == 409 else "service_unavailable"
                raise DeviceError(code, ERROR_MESSAGES.get(code, f"{self.name} 服务暂时不可用。"))
            if key and any(response.getheader(name) != value for name, value in headers.items()
                           if name.startswith("X-")):
                raise DeviceError("stale_response", "板端返回了其他请求的数据。")
            yield response
            _check_cancelled(cancelled)
        except (OSError, http.client.HTTPException) as error:
            _check_cancelled(cancelled)
            raise DeviceError("service_unavailable", f"{self.name} 服务连接中断或超时。") from error
        finally:
            finished.set()
            if response is not None:
                response.close()
            connection.close()
            if monitor is not None:
                monitor.join(.15)

    def health(self, *, timeout=1.3) -> dict:
        with self.request("GET", "/health", timeout=timeout) as response:
            return _json_response(_read_limited(response, 65536))

    def identity(self) -> tuple[_RequestKey, str]:
        health = self.health()
        instance = health.get("instance_id")
        if not health.get("ready") or not isinstance(instance, str) or not instance:
            raise DeviceError("service_not_ready", f"{self.name} 服务尚未就绪。")
        return _RequestKey.new(), instance

    def post(self, path, value, *, timeout=5, limit=65536, cancelled=None):
        key, instance = self.identity()
        body = _json_bytes(value)
        with self.request("POST", path, body=body, content_type="application/json", key=key,
                          instance=instance, timeout=timeout, cancelled=cancelled) as response:
            return _read_limited(response, limit)


def _image_type(image: bytes) -> str:
    if not isinstance(image, bytes) or not 8 <= len(image) <= MAX_IMAGE_BYTES:
        raise DeviceError("invalid_image", "图片应为 1 MiB 以内的 JPEG 或 PNG。")
    if image.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    raise DeviceError("invalid_image", "图片应为 JPEG 或 PNG。")


def _vision_events(response, key, instance):
    fields = []
    size = 0
    count = 0
    while True:
        line = response.readline(16385)
        if not line:
            break
        count += len(line)
        if count > MAX_IMAGE_BYTES or len(line) > 16384:
            raise DeviceError("response_too_large", "视觉推理响应超过大小限制。")
        line = line.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            content = line[5:].lstrip(b" ")
            size += len(content)
            if size > 16384:
                raise DeviceError("invalid_stream", "视觉推理事件超过大小限制。")
            fields.append(content)
        elif not line and fields:
            raw = b"\n".join(fields)
            fields.clear()
            size = 0
            if raw == b"[DONE]":
                yield None
                return
            value = _json_response(raw)
            if value.get("key") != key.body() or value.get("instance_id") != instance:
                raise DeviceError("stale_response", "视觉推理返回了其他请求的数据。")
            yield value


def _pcm_to_wav(pcm: bytes, rate: int = 16000) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(pcm)
    return output.getvalue()


def _wake_cue_wav() -> bytes:
    rate = 24000
    samples = array("h")
    for frequency, duration in ((740, .030), (988, .040)):
        length = round(rate * duration)
        for index in range(length):
            envelope = math.sin(math.pi * index / length) ** 2
            samples.append(round(3600 * envelope * math.sin(2 * math.pi * frequency * index / rate)))
    if sys.byteorder != "little":
        samples.byteswap()
    return _pcm_to_wav(samples.tobytes(), rate)


def _wav_format(data: bytes) -> tuple[int, int, int, int]:
    try:
        with wave.open(io.BytesIO(data), "rb") as audio:
            frames = audio.getnframes()
            channels, width, rate = audio.getnchannels(), audio.getsampwidth(), audio.getframerate()
            if (not rate or not frames or not channels or not width or
                    frames * channels * width > len(data) or
                    len(audio.readframes(frames)) != frames * channels * width):
                raise ValueError("invalid PCM framing")
            return channels, width, rate, frames
    except (wave.Error, EOFError, ValueError) as error:
        raise DeviceError("invalid_audio", "音频文件损坏或格式不受支持。") from error


def _boost_voice(data: bytes, gain_db: float) -> bytes:
    """Raise decoded mono PCM before it is sent to either playback destination."""
    if gain_db <= 0:
        return data
    with wave.open(io.BytesIO(data), "rb") as audio:
        samples = array("h")
        samples.frombytes(audio.readframes(audio.getnframes()))
    if sys.byteorder == "big":
        samples.byteswap()
    peak = max(abs(min(samples)), abs(max(samples))) if samples else 0
    if peak == 0 or peak >= TTS_PEAK_LIMIT:
        return data
    gain = min(10 ** (gain_db / 20), TTS_PEAK_LIMIT / peak)
    boosted = array("h", (round(sample * gain) for sample in samples))
    if sys.byteorder == "big":
        boosted.byteswap()
    return _pcm_to_wav(boosted.tobytes(), rate=24000)


def _normalize_audio(data: bytes, cancelled=None) -> bytes:
    _check_cancelled(cancelled)
    if not isinstance(data, bytes) or not 12 <= len(data) <= MAX_AUDIO_BYTES:
        raise DeviceError("invalid_audio", "请录入有效语音，文件须小于 6 MiB。")
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        container = "wav"
        channels, width, rate, frames = _wav_format(data)
        if frames > rate * MAX_AUDIO_SECONDS:
            raise DeviceError("audio_too_long", "请在 20 秒内说完。")
        if (channels, width, rate) == (1, 2, 16000):
            return data
    elif data.startswith(b"\x1a\x45\xdf\xa3"):
        container = "matroska"
    elif data.startswith(b"OggS"):
        container = "ogg"
    elif data[4:8] == b"ftyp":
        container = "mov"
    else:
        raise DeviceError("invalid_audio", "暂不支持该录音格式。")
    executable = shutil.which("ffmpeg")
    if executable is None:
        raise DeviceError("audio_decoder_unavailable", "板端未安装 FFmpeg，无法转换浏览器录音。")
    try:
        converted = subprocess.run(
            [executable, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "pipe",
             "-f", container, "-i", "pipe:0", "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
             "-t", str(MAX_AUDIO_SECONDS + .05), "-f", "s16le", "pipe:1"],
            input=data, capture_output=True, timeout=12, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise DeviceError("audio_decoder_unavailable", "板端转换录音失败或超时。") from error
    _check_cancelled(cancelled)
    if converted.returncode or not converted.stdout or len(converted.stdout) % 2:
        raise DeviceError("invalid_audio", "板端无法读取这段录音。")
    if len(converted.stdout) > 2 * 16000 * MAX_AUDIO_SECONDS:
        raise DeviceError("audio_too_long", "请在 20 秒内说完。")
    return _pcm_to_wav(converted.stdout)


class _FollowupWindow:
    """Wait briefly for a new utterance after speaker playback."""

    def __init__(self, opens_at: float, threshold: float):
        self.opens_at = opens_at
        self.deadline = opens_at + 12
        self.threshold_squared = (threshold * 32768) ** 2
        self.reset_capture()

    def reset_capture(self):
        self.audio = bytearray()
        self.voiced_run = 0
        self.quiet_run = 0
        self.recording = False
        self.finished = False

    def feed(self, pcm: bytes, now: float) -> bytes | None:
        if self.finished or now < self.opens_at:
            return None
        if not self.recording and now >= self.deadline:
            self.finished = True
            return None
        if not pcm:
            return None

        samples = array("h")
        samples.frombytes(pcm)
        if sys.byteorder != "little":
            samples.byteswap()
        voiced = sum(sample * sample for sample in samples) > self.threshold_squared * len(samples)
        self.voiced_run = self.voiced_run + len(samples) if voiced else 0
        self.audio.extend(pcm)
        if not self.recording:
            del self.audio[:-8000]  # 250 ms of audio leading into speech onset.
            self.recording = self.voiced_run >= 1600  # 100 ms rejects single impacts.
            return None

        self.quiet_run = 0 if self.voiced_run >= 960 else self.quiet_run + len(samples)
        max_bytes = 15 * 16000 * 2
        if self.quiet_run >= 12000 or len(self.audio) >= max_bytes:
            self.finished = True
            return bytes(self.audio[:max_bytes])
        return None


class _BoardAudio:
    """Route one vendor microphone stream to manual recording, follow-up, or wake."""

    def __init__(self, settings: DeviceSettings):
        self.settings = settings
        self.lock = threading.RLock()
        self.lifecycle = threading.Lock()
        self.output = threading.Lock()
        self.source = None
        self.listener = None
        self.callback = None
        self.callback_inflight = False
        self.followup: tuple[_FollowupWindow, Callable[[bytes, float], object]] | None = None
        self.wake_trim_samples = 0
        self.manual = None
        self.manual_limit = 0
        self.record_complete = threading.Event()
        self.paused = False
        self.playing = False
        self.mute_until = 0.0
        self.error = ""
        self.mic_verified = False
        self.speaker_verified = False
        self.wake_cue = _wake_cue_wav()
        self.last_ack_request_ms = None

    @staticmethod
    def _open_mic(args, **kwargs):
        # Match the streaming reader's cadence without the default 125 ms ALSA delivery period.
        return subprocess.Popen([*args, "--period-time=30000", "--buffer-time=120000"], **kwargs)

    def _start(self):
        if self.source is not None:
            return
        if not self.settings.mic_device:
            raise DeviceError("microphone_unconfigured", "板端麦克风未配置。")
        try:
            from wake_audio import MicSource, StreamingResampler

            source = MicSource(self.settings.mic_device, process_factory=self._open_mic)
            resampler = StreamingResampler()
            source.start(lambda block: self._feed(resampler.feed(block)), self._failed)
        except (ImportError, OSError, ValueError, RuntimeError) as error:
            raise DeviceError("microphone_unavailable", "板端麦克风或采集依赖不可用。") from error
        self.source = source

    def _stop(self):
        source, self.source = self.source, None
        if source is not None:
            source.close()

    def _failed(self, error):
        with self.lock:
            self.error = "板端录音已中断，请检查麦克风连接。"
            self.followup = None
            if self.listener:
                self.listener.fail(self.error)
            self.record_complete.set()

    def _feed(self, block):
        with self.lock:
            self.mic_verified = True
            if self.manual is not None:
                room = self.manual_limit - len(self.manual)
                self.manual.extend(block.pcm[:room])
                if len(self.manual) >= self.manual_limit:
                    self.record_complete.set()
            elif self.listener is not None:
                if self.followup is not None:
                    if self.callback_inflight:
                        return
                    pending = self.followup
                    window, callback = pending
                    endpoint = time.monotonic()
                    pcm = window.feed(block.pcm, endpoint)
                    if pcm is not None:
                        self._dispatch_question(callback, pcm, endpoint, pending=pending)
                        return
                    if not window.finished:
                        return
                    self.followup = None
                self._sync_listener()
                self.listener.feed(block)

    def _sync_listener(self):
        if self.listener is None:
            return
        enabled = (self.callback is not None and self.manual is None and not self.error
                   and not self.paused and not self.playing and not self.callback_inflight
                   and self.followup is None
                   and time.monotonic() >= self.mute_until)
        if enabled and not self.listener.enabled:
            self.listener.enable({})
        elif not enabled and self.listener.enabled:
            self.listener.disable()

    def _question(self, request):
        timing = request.capture_timing
        endpoint = (timing.endpoint_ns / 1e9 if timing and timing.endpoint_ns is not None
                    else time.monotonic())
        with wave.open(io.BytesIO(request.wav), "rb") as recording:
            recording.setpos(min(self.wake_trim_samples, recording.getnframes()))
            pcm = recording.readframes(recording.getnframes() - recording.tell())
        self._dispatch_question(self.callback, pcm, endpoint)

    def _dispatch_question(self, callback, pcm, endpoint, *, pending=None):
        if not pcm or callback is None or self.callback_inflight:
            return
        self.callback_inflight = True
        wav = _pcm_to_wav(pcm)

        def dispatch():
            accepted = None
            try:
                accepted = callback(wav, endpoint)
            finally:
                with self.lock:
                    self.callback_inflight = False
                    if pending is not None and self.followup is pending:
                        window, _ = pending
                        if accepted is None and time.monotonic() < window.deadline:
                            window.reset_capture()
                        else:
                            self.followup = None

        threading.Thread(target=dispatch, name="yijian-wake-turn", daemon=True).start()

    def _woke(self, _epoch, _context):
        listener = self.listener
        audio_start = listener.ring.end_sample - len(listener.audio) // 2
        # Retain a small overlap so a speaker who continues immediately isn't clipped.
        self.wake_trim_samples = max(0, listener.keyword_end - audio_start - 800)
        if self.settings.speaker_device:
            threading.Thread(target=self._acknowledge_wake, args=(time.monotonic(),),
                             name="yijian-wake-cue", daemon=True).start()

    def _acknowledge_wake(self, hit_at: float):
        if not self.output.acquire(blocking=False):
            return
        try:
            request_ms = round((time.monotonic() - hit_at) * 1000)
            result = subprocess.run(
                ["aplay", "-q", "-D", self.settings.speaker_device, "--period-time=20000", "--buffer-time=80000"],
                input=self.wake_cue, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=.6,
            )
            if result.returncode == 0:
                with self.lock:
                    self.last_ack_request_ms = request_ms
                    self.speaker_verified = True
        except (OSError, subprocess.TimeoutExpired):
            return
        finally:
            self.output.release()

    def configure_wake(self, callback):
        if not self.settings.wake_enabled:
            return
        if not self.settings.wake_model_dir or not Path(self.settings.wake_model_dir).is_dir():
            raise DeviceError("wake_unavailable", "衣见衣见唤醒模型未准备。")
        with self.lifecycle:
            try:
                from wake_listener import WakeListener
                from wake_word import KeywordDetector

                config = SimpleNamespace(keyword=WAKE_WORD, preroll_s=2.0, utterance_limit_s=17.0,
                                         followup_timeout_s=8.0, silence_s=.55)
                detector = KeywordDetector(self.settings.wake_model_dir)
                with self.lock:
                    self.error = ""
                    self.callback = callback
                    self.listener = WakeListener(config, detector, dict, self._woke, self._question)
                self._start()
            except (OSError, ValueError, RuntimeError, ImportError) as error:
                with self.lock:
                    self.error = "唤醒模型或板端麦克风未就绪。"
                    self.callback = None
                    self.listener = None
                raise DeviceError("wake_unavailable", self.error) from error

    def capture(self, stop: threading.Event, timeout_s: float) -> bytes:
        if type(timeout_s) not in (int, float) or not 0 < timeout_s <= MAX_AUDIO_SECONDS:
            raise ValueError("timeout_s must be between 0 and 20")
        with self.lifecycle:
            with self.lock:
                if self.manual is not None or self.playing or self.callback_inflight:
                    raise DeviceError("service_busy")
                self.followup = None
                self.manual = bytearray()
                self.manual_limit = int(timeout_s * 16000) * 2
                self.record_complete.clear()
                self._sync_listener()
            try:
                if self.error:
                    self._stop()
                    with self.lock:
                        self.error = ""
                self._start()
            except BaseException:
                with self.lock:
                    self.manual = None
                raise
        try:
            deadline = time.monotonic() + timeout_s
            while not stop.is_set() and time.monotonic() < deadline:
                if self.record_complete.wait(.025):
                    break
            with self.lock:
                if self.error:
                    raise DeviceError("microphone_unavailable", self.error)
                pcm = bytes(self.manual)
            if len(pcm) < 2 * 1600:
                raise DeviceError("no_speech", "录音太短，请重新说一次。")
            return _pcm_to_wav(pcm)
        finally:
            with self.lifecycle:
                with self.lock:
                    self.manual = None
                    subscribed = self.listener is not None
                if not subscribed:
                    self._stop()

    def set_paused(self, paused: bool, *, followup=None):
        with self.lock:
            self.paused = bool(paused)
            self.followup = None
            if not paused and followup is not None and self.listener and self.source and not self.error:
                # Leave a short margin for speaker echo before listening for the next sentence.
                opens_at = max(time.monotonic(), self.mute_until - .25)
                self.followup = (_FollowupWindow(opens_at, self.listener.threshold), followup)
            self._sync_listener()

    def listening(self) -> bool:
        with self.lock:
            return bool(self.followup or (self.listener and self.listener.status == "collecting"))

    def play(self, wav: bytes, cancelled: threading.Event | None):
        if not self.settings.speaker_device or not shutil.which("aplay"):
            raise DeviceError("speaker_unconfigured", "板端扬声器未配置。")
        if _wav_format(wav)[:3] != (1, 2, 24000):
            raise DeviceError("invalid_audio", "板端扬声器需要 24 kHz 单声道 PCM WAV。")
        _check_cancelled(cancelled)
        with self.lock:
            if self.playing or self.manual is not None:
                raise DeviceError("service_busy")
            self.playing = True
            self.followup = None
            self._sync_listener()
        try:
            with self.output, subprocess.Popen(["aplay", "-q", "-D", self.settings.speaker_device],
                                               stdin=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                start = time.monotonic()
                pending = wav
                while True:
                    try:
                        process.communicate(input=pending, timeout=.15)
                        break
                    except subprocess.TimeoutExpired:
                        pending = None
                        if (cancelled is not None and cancelled.is_set()) or time.monotonic() - start > 30:
                            process.kill()
                            process.communicate()
                            _check_cancelled(cancelled)
                            raise DeviceError("speaker_timeout", "播放语音超时。")
                if process.returncode:
                    raise DeviceError("speaker_unavailable", "板端扬声器无法播放语音。")
                with self.lock:
                    self.speaker_verified = True
        except OSError as error:
            raise DeviceError("speaker_unavailable", "板端扬声器无法播放语音。") from error
        finally:
            with self.lock:
                self.playing = False
                self.mute_until = time.monotonic() + .8

    def close(self):
        with self.lifecycle:
            with self.lock:
                self.callback = None
                self.followup = None
                self._sync_listener()
                self.listener = None
                self.record_complete.set()
            self._stop()


class Device:
    def __init__(self, settings: DeviceSettings | None = None):
        self.settings = settings or DeviceSettings.from_env()
        self.vision = _Worker("Gemma4-E2B", self.settings.vision_port)
        self.asr = _Worker("中文语音识别", self.settings.asr_port)
        self.tts = _Worker("小雅语音", self.settings.tts_port)
        self.camera = _Worker("USB 摄像头", self.settings.camera_port)
        self.audio = _BoardAudio(self.settings)
        self.camera_start = threading.Lock()
        self.audio_devices_cache = {}

    def _audio_status(self, device_id, program, browser_action, label):
        if not device_id:
            return {"ready": False, "message": "使用浏览器 " + browser_action}
        executable = shutil.which(program)
        if executable is None:
            return {"ready": False, "message": "板端 ALSA 工具未安装"}
        now = time.monotonic()
        expiry, names = self.audio_devices_cache.get(program, (0, set()))
        if now >= expiry:
            try:
                listed = subprocess.run([executable, "-L"], stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True, errors="replace",
                                        timeout=1.2, check=False)
                names = {line for line in listed.stdout.splitlines() if line and not line[0].isspace()}
            except (OSError, subprocess.TimeoutExpired):
                names = set()
            self.audio_devices_cache[program] = (now + 5, names)
        ready = device_id in names
        return {"ready": ready, "configured": True,
                "message": f"已枚举板端{label}" if ready else f"未枚举已配置的{label}"}

    def status(self) -> dict:
        def health(worker, ready_message):
            if worker is self.vision and not self.settings.vision_enabled:
                return {"ready": False, "message": "Gemma 权重待准备"}
            try:
                state = worker.health()
                if worker is self.camera:
                    ready = bool(state.get("enabled") and state.get("buffered_frames") and not state.get("error"))
                else:
                    ready = state.get("ready") is True
                result = {"ready": ready, "message": ready_message if ready else f"{worker.name} 尚未就绪",
                          "busy": state.get("busy", False)}
                if worker is self.vision:
                    for name in ("model", "platform", "vision_load_ms", "text_load_ms", "pid"):
                        if name in state:
                            result[name] = state[name]
                return result
            except DeviceError as error:
                return {"ready": False, "message": error.message}

        microphone = self._audio_status(self.settings.mic_device, "arecord", "录音", "麦克风")
        speaker = self._audio_status(self.settings.speaker_device, "aplay", "播放", "扬声器")
        if self.audio.error:
            microphone.update(ready=False, message=self.audio.error)
        elif microphone["ready"] and self.audio.mic_verified:
            microphone.update(ready=True, message="板端麦克风已采集声音")
        if speaker["ready"] and self.audio.speaker_verified:
            speaker.update(ready=True, message="板端扬声器已播放语音")
        wake_ready = bool(self.audio.listener and self.audio.source and self.audio.mic_verified and not self.audio.error)
        wake_message = ("本地唤醒已开启" if wake_ready
                        else self.audio.error or ("正在等待唤醒配置" if self.settings.wake_enabled else "唤醒未开启"))
        return {
            "camera": health(self.camera, "板端摄像头"),
            "vision": health(self.vision, "Gemma4-E2B · BPU"),
            "asr": health(self.asr, "sherpa-onnx · CPU"),
            "tts": health(self.tts, "小雅 · CPU"),
            "microphone": microphone, "speaker": speaker,
            "wake": {"ready": wake_ready, "message": wake_message, "keyword": WAKE_WORD,
                     "enabled": self.settings.wake_enabled, "paused": self.audio.paused,
                     "listening": self.audio.listening(), "last_ack_request_ms": self.audio.last_ack_request_ms},
        }

    def snapshot(self, *, trigger: float | None = None) -> bytes:
        if trigger is not None:
            if type(trigger) not in (float, int) or not math.isfinite(trigger) or trigger < 0:
                raise ValueError("trigger must be a monotonic timestamp in seconds")
            image = self.camera.post("/v1/snapshot", {"trigger_ns": round(trigger * 1e9)},
                                     limit=MAX_IMAGE_BYTES)
        else:
            with self.camera_start:
                state = self.camera.health()
                if not state.get("enabled"):
                    self.camera.post("/enabled", {"enabled": True})
                deadline = time.monotonic() + 2
                while True:
                    try:
                        with self.camera.request("GET", "/v1/preview", timeout=1.6) as response:
                            image = _read_limited(response, MAX_IMAGE_BYTES)
                        break
                    except DeviceError as error:
                        waiting = error.code in ("frame_unavailable", "frame_stale", "camera_unavailable",
                                                 "camera_disconnected", "invalid_frame")
                        if not waiting or time.monotonic() >= deadline:
                            raise
                        time.sleep(.08)
        if _image_type(image) != "image/jpeg":
            raise DeviceError("invalid_image", "摄像头未返回 JPEG 画面。")
        return image

    def analyze(self, image: bytes, prompt: str, *, max_tokens: int = 160,
                cancelled: threading.Event | None = None) -> VisionResult:
        if not self.settings.vision_enabled:
            raise DeviceError("service_not_ready", "Gemma 权重待准备。")
        content_type = _image_type(image)
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 2000:
            raise DeviceError("invalid_prompt", "视觉指令超过板端长度限制。")
        if type(max_tokens) is not int or not 1 <= max_tokens <= 256:
            raise ValueError("max_tokens must be between 1 and 256")
        key, instance = self.vision.identity()
        body = _json_bytes({"key": key.body(), "prompt": prompt, "max_tokens": max_tokens,
                            "image": "data:" + content_type + ";base64," + base64.b64encode(image).decode("ascii")})
        output = []
        metrics = None
        completed = False
        with self.vision.request("POST", "/v1/vlm/completions", body=body, content_type="application/json",
                                 key=key, instance=instance, timeout=75, cancelled=cancelled) as response:
            if response.getheader("Content-Type", "").split(";", 1)[0] != "text/event-stream":
                raise DeviceError("invalid_stream", "视觉服务未返回流式结果。")
            for sequence, event in enumerate(_vision_events(response, key, instance), 1):
                if event is None:
                    completed = True
                    break
                if type(event.get("seq")) is not int or event["seq"] != sequence or metrics is not None:
                    raise DeviceError("invalid_stream", "视觉推理事件顺序不正确。")
                if event.get("kind") == "error":
                    raise DeviceError("inference_failed")
                if event.get("kind") == "token" and isinstance(event.get("text"), str):
                    output.append(event["text"])
                elif event.get("kind") == "done":
                    metrics = {
                        name: value for name, value in event.items()
                        if type(value) in (int, float) and math.isfinite(value) and name in {
                            "vision_ms", "ttft_ms", "decode_ms", "total_ms", "tokens_per_second",
                            "prompt_tokens", "completion_tokens", "peak_rss_kib",
                        }
                    }
                    metrics["finish_reason"] = event.get("finish_reason")
                else:
                    raise DeviceError("invalid_stream", "视觉推理事件无法识别。")
        text = "".join(output).strip()
        if not completed or metrics is None or not text:
            raise DeviceError("incomplete_response", "视觉模型未完成回答。")
        if metrics["finish_reason"] != "stop":
            raise DeviceError("generation_truncated", "视觉结果达到长度上限，请简化指令后重试。")
        return VisionResult(text, metrics)

    def transcribe(self, audio: bytes, *, cancelled: threading.Event | None = None) -> str:
        wav = _normalize_audio(audio, cancelled)
        key, instance = self.asr.identity()
        with self.asr.request("POST", "/asr", body=wav, content_type="audio/wav", timeout=30,
                              key=key, instance=instance, cancelled=cancelled) as response:
            result = _json_response(_read_limited(response, 65536))
        text = result.get("text")
        if result.get("key") != key.body() or not isinstance(text, str):
            raise DeviceError("stale_response", "语音识别返回的请求标识或文本无效。")
        return text.strip()

    def synthesize(self, text: str, *, cancelled: threading.Event | None = None) -> bytes:
        if not isinstance(text, str) or not text.strip() or len(text) > 500:
            raise DeviceError("invalid_text", "语音回复应为 1 至 500 个字符。")
        key, instance = self.tts.identity()
        body = _json_bytes({"text": text, "voice": "xiao_ya", "segment_id": 0})
        with self.tts.request("POST", "/tts", body=body, content_type="application/json",
                              key=key, instance=instance, timeout=35, cancelled=cancelled) as response:
            if response.getheader("X-Segment-Id") != "0":
                raise DeviceError("stale_response", "小雅服务返回的语音片段标识不正确。")
            wav = _read_limited(response, MAX_AUDIO_BYTES)
        if _wav_format(wav)[:3] != (1, 2, 24000):
            raise DeviceError("invalid_audio", "小雅服务未返回 24 kHz 单声道 PCM。")
        _check_cancelled(cancelled)
        return _boost_voice(wav, self.settings.tts_gain_db)

    def capture_audio(self, stop: threading.Event, *, timeout_s=15) -> bytes:
        return self.audio.capture(stop, timeout_s)

    def configure_wake(self, callback) -> None:
        self.audio.configure_wake(callback)

    def set_wake_paused(self, paused: bool, *, followup=None) -> None:
        self.audio.set_paused(paused, followup=followup)

    def play_audio(self, wav: bytes, *, cancelled: threading.Event | None = None) -> None:
        self.audio.play(wav, cancelled)

    def close(self) -> None:
        self.audio.close()
