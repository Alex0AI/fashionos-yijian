import asyncio
import copy
import logging
import re
import threading
import time
import wave as wav_file
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import partial
from io import BytesIO
from uuid import uuid4

from .dialogue import LocalDialogue, brief_chat, introduced_identity, is_style_question, recall_reply
from .device import DeviceError
from .styling import VISION_PROMPT, matching_candidates, parse_attributes, recommend, stated_garment
from .wardrobe import WardrobeError, utc_now


LOG = logging.getLogger(__name__)
TERMINAL = {"done", "error", "cancelled"}


@dataclass
class Turn:
    view: dict
    anchor_id: str | None
    previous: dict | None
    worker: threading.Thread | None = None
    stop_capture: threading.Event = field(default_factory=threading.Event)
    cancelled: threading.Event = field(default_factory=threading.Event)
    audio: bytes | None = None
    finished_at: float | None = None


def speech_parts(text: str) -> list[str]:
    boundary = re.search(r"[。？！]", text)
    if boundary and len(text) - boundary.end() > 10:
        return [text[:boundary.end()], text[boundary.end():]]
    return [text]


def join_wav(parts: list[bytes]) -> bytes:
    if len(parts) == 1:
        return parts[0]
    output = BytesIO()
    with wav_file.open(output, "wb") as target:
        for index, part in enumerate(parts):
            with wav_file.open(BytesIO(part), "rb") as source:
                if index == 0:
                    target.setparams(source.getparams())
                if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (
                        target.getnchannels(), target.getsampwidth(), target.getframerate()):
                    raise ValueError("TTS returned mismatched WAV formats")
                target.writeframes(source.readframes(source.getnframes()))
    return output.getvalue()


class Turns:
    def __init__(self, device, wardrobe, dialogue=None, *, board_playback=True):
        self.device = device
        self.wardrobe = wardrobe
        self.dialogue = dialogue if dialogue is not None else LocalDialogue()
        self.board_playback = board_playback
        self.lock = threading.RLock()
        self.vision_lock = threading.Lock()
        self.active: Turn | None = None
        self.records: OrderedDict[str, Turn] = OrderedDict()
        self.listeners: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()

    def state(self) -> dict:
        with self.lock:
            latest = next(reversed(self.records.values()), None)
            return {"type": "state", "active_turn": copy.deepcopy(self.active.view) if self.active else None,
                    "latest_turn": copy.deepcopy(latest.view) if latest else None}

    def subscribe(self):
        listener = (asyncio.get_running_loop(), asyncio.Queue(maxsize=32))
        with self.lock:
            self.listeners.add(listener)
            listener[1].put_nowait(self.state())
        return listener

    def unsubscribe(self, listener):
        with self.lock:
            self.listeners.discard(listener)

    @staticmethod
    def _send(queue, payload):
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(payload)

    def _publish(self, payload):
        with self.lock:
            for loop, queue in tuple(self.listeners):
                if not loop.is_closed():
                    try:
                        loop.call_soon_threadsafe(self._send, queue, payload)
                    except RuntimeError:
                        self.listeners.discard((loop, queue))

    def _change(self, turn: Turn, **changes):
        with self.lock:
            turn.view.update(changes)
            self._publish({"type": "turn", "turn": copy.deepcopy(turn.view)})

    def _find(self, turn_id: str) -> Turn:
        record = self.records.get(turn_id)
        if record is None:
            raise WardrobeError("turn_missing", "这轮对话已结束或已过期，请重新提问。")
        return record

    def get(self, turn_id: str) -> dict:
        with self.lock:
            return copy.deepcopy(self._find(turn_id).view)

    def get_audio(self, turn_id: str) -> bytes:
        with self.lock:
            audio = self._find(turn_id).audio
            if not audio:
                raise WardrobeError("audio_missing", "这轮还没有可播放的语音。")
            return audio

    def begin(self, *, source, text="", use_camera=True, garment_id=None, image_id=None, context_turn_id=None,
              wave=None, triggered_at=None, asr_ms=None) -> dict:
        with self.lock:
            if self.active is not None:
                raise WardrobeError("turn_busy", "衣柜正在处理另一轮，请稍等或停止当前操作。")
            previous = self._find(context_turn_id) if context_turn_id else None
            if previous and previous.view["stage"] != "done":
                previous = None
            refers_to_new_picture = use_camera and re.search(r"这件|这一件|眼前|手上|镜头", text)
            anchor_id = garment_id or (previous.anchor_id if previous and not image_id and not refers_to_new_picture else None)
            if anchor_id:
                self.wardrobe.garment(anchor_id)
            if image_id:
                self.wardrobe.image_path(image_id)
            turn_id = uuid4().hex
            turn = Turn(
                view={"id": turn_id, "source": source, "stage": "recording" if source == "board" else "capturing",
                      "transcript": text, "image_url": None, "image_id": image_id,
                      "attributes": None, "recommendation": None,
                      "candidate_matches": [], "audio_url": None, "error": None, "warnings": [], "timings": {},
                      "created_at": utc_now()},
                anchor_id=anchor_id, previous=copy.deepcopy(previous.view) if previous else None,
            )
            self.active = turn
            self.records[turn_id] = turn
            while len(self.records) > 24:
                self.records.popitem(last=False)
            self.device.set_wake_paused(True)
            self._change(turn)
            initial_view = copy.deepcopy(turn.view)
            turn.worker = threading.Thread(target=self._run, args=(turn, use_camera, wave, triggered_at, asr_ms),
                                           daemon=True)
            turn.worker.start()
            return initial_view

    def on_wake(self, wave: bytes, triggered_at: float) -> dict | None:
        try:
            return self.begin(source="wake", wave=wave, triggered_at=triggered_at)
        except WardrobeError as exc:
            LOG.info("Wake ignored: %s", exc.code)
            return None

    def _on_followup(self, wave: bytes, triggered_at: float, *, context_turn_id: str) -> dict | None:
        began = time.monotonic()
        try:
            text = self._transcribe(wave)
            if text:
                return self.begin(source="followup", text=text, context_turn_id=context_turn_id,
                                  triggered_at=triggered_at, asr_ms=round((time.monotonic() - began) * 1000))
        except (DeviceError, WardrobeError) as exc:
            LOG.info("Follow-up ignored: %s", exc.code)
        return None

    def finish(self, turn_id: str) -> dict:
        with self.lock:
            turn = self._find(turn_id)
            if turn is self.active and turn.view["stage"] == "recording":
                turn.stop_capture.set()
            return copy.deepcopy(turn.view)

    def cancel(self, turn_id: str) -> dict:
        with self.lock:
            turn = self._find(turn_id)
            if turn is self.active:
                turn.stop_capture.set()
                turn.cancelled.set()
                self._change(turn, stage="cancelled")
            return copy.deepcopy(turn.view)

    def replay(self, turn_id: str) -> dict:
        with self.lock:
            turn = self._find(turn_id)
            if self.active:
                raise WardrobeError("turn_busy", "衣柜正在处理另一轮，请稍等。")
            if not turn.audio:
                raise WardrobeError("audio_missing", "这轮还没有可播放的语音。")
            self.active = turn
            turn.cancelled.clear()
            self.device.set_wake_paused(True)
            self._change(turn, stage="speaking", error=None)
            turn.worker = threading.Thread(target=self._replay, args=(turn,), daemon=True)
            turn.worker.start()
            return copy.deepcopy(turn.view)

    def _warn(self, turn: Turn, message: str):
        self._change(turn, warnings=[*turn.view["warnings"], message])

    def _release(self, turn: Turn):
        with self.lock:
            turn.finished_at = time.monotonic()
            if self.active is turn:
                self.active = None
                followup = None
                if (turn.view["source"] in {"wake", "followup", "board"} and turn.view["stage"] == "done"
                        and "to_playback_request_ms" in turn.view["timings"] and not turn.cancelled.is_set()):
                    followup = partial(self._on_followup, context_turn_id=turn.view["id"])
                self.device.set_wake_paused(False, followup=followup)
            self._publish(self.state())

    def _inherit_follow_up(self, turn: Turn, transcript: str):
        if turn.previous or not (stated_garment(transcript) or re.search(
                r"^(那|如果|换|还有|换成|改成|改穿)|换(条|件|双|个)|别的|另外", transcript)):
            return
        with self.lock:
            recent = next((record for record in reversed(self.records.values())
                           if record is not turn and record.finished_at and
                           record.view["stage"] == "done"), None)
            if recent and time.monotonic() - recent.finished_at <= 120:
                turn.previous = copy.deepcopy(recent.view)
                turn.anchor_id = recent.anchor_id

    def _history(self, turn: Turn) -> list[dict]:
        cutoff = time.monotonic() - 300
        with self.lock:
            records = [
                record.view
                for record in self.records.values()
                if record is not turn and record.view["stage"] == "done"
                and record.finished_at and record.finished_at >= cutoff
                and record.view["recommendation"] and record.view["transcript"]
            ][-2:]
            return [
                message for record in records
                for message in (
                    {"role": "user", "content": record["transcript"][:150]},
                    {"role": "assistant", "content": record["recommendation"]["summary"][:125]},
                )
            ]

    def _respond(self, turn, transcript, anchor, observed, styling, timings):
        history = self._history(turn)
        known = introduced_identity(transcript) or recall_reply(transcript, history)
        if known:
            return {"summary": known, "kind": "chat", "occasion": "", "items": [],
                    "missing": [], "can_save": False}, []
        if re.search(r"(?:衣橱|衣柜)(?:里|中)?(?:现在|目前)?(?:还)?(?:有哪|有什么|有几件|多少件)", transcript):
            items = [item for item in self.wardrobe.garments() if item["status"] != "archived"]
            if items:
                names = "、".join(item["name"] for item in items[:3])
                summary = f"衣橱里记了 {len(items)} 件，最近录入的是{names}。"
            else:
                summary = "目前还没录入衣服。你可以拍一件常穿的，我先从它帮你搭。"
            return {"summary": summary, "kind": "chat", "occasion": "", "items": items[:4],
                    "missing": [], "can_save": False}, []
        if styling:
            items = self.wardrobe.garments(available_only=True)
            result = recommend(transcript, items, anchor, observed, turn.previous)
            matches = matching_candidates(observed, items) if observed else []
            if not anchor and not observed and re.search(r"这件|这一件|眼前|手上这|镜头里的", transcript):
                clarifying = ("见客户时，版型利落更稳妥。你手上这件是西装还是休闲外套？"
                              if result["occasion"] == "商务见面"
                              else "我还没看清款式。这件是外套、上衣，还是裤子？")
                result.update(summary=clarifying, can_save=False, items=[], missing=[])
                return result, matches
            info = {
                "场合": result["occasion"],
                "可见衣物": observed or ({"品类": anchor["category"], "颜色": anchor["color"]} if anchor else None),
                "衣橱中确有的单品": [item["name"][:24] for item in result["items"][:4]],
                "可参考的搭配思路": result["summary"],
            }
        else:
            result = {"summary": brief_chat(transcript), "kind": "chat", "occasion": "",
                      "items": [], "missing": [], "can_save": False}
            info, matches = None, []
        if not turn.cancelled.is_set() and not (observed and observed["needs_retake"]):
            started = time.monotonic()
            reply = self.dialogue.reply(transcript, history, info)
            if reply:
                timings["dialogue_ms"] = round((time.monotonic() - started) * 1000)
                result["summary"] = reply
        return result, matches

    def _replay(self, turn: Turn):
        try:
            self.device.play_audio(turn.audio, cancelled=turn.cancelled)
        except DeviceError as exc:
            if not turn.cancelled.is_set():
                self._warn(turn, exc.message)
        finally:
            self._change(turn, stage="cancelled" if turn.cancelled.is_set() else "done")
            self._release(turn)

    def _freeze(self, turn: Turn, triggered_at: float | None) -> bytes | None:
        self._change(turn, stage="capturing")
        try:
            raw = self.device.snapshot(trigger=triggered_at)
            image = self.wardrobe.new_image(raw)
            self._change(turn, image_url=image["image_url"], image_id=image["image_id"])
            return self.wardrobe.image_path(image["image_id"]).read_bytes()
        except (DeviceError, WardrobeError) as exc:
            self._warn(turn, f"{exc.message} 你仍可从衣橱选一件衣物。")
            return None

    def analyze(self, image: bytes, *, cancelled=None) -> tuple[dict, dict]:
        if not self.vision_lock.acquire(blocking=False):
            raise WardrobeError("vision_busy", "衣见正在识别另一件衣物，请稍后重试。")
        try:
            result = self.device.analyze(image, VISION_PROMPT, max_tokens=96, cancelled=cancelled)
            return parse_attributes(result.text), result.metrics
        finally:
            self.vision_lock.release()

    def _transcribe(self, wave: bytes, cancelled=None) -> str:
        transcript = self.device.transcribe(wave, cancelled=cancelled)
        return re.sub(r"^\s*衣见[，,。！!\s]*衣见[，,。！!\s]*", "", transcript).strip()

    def _run(self, turn: Turn, use_camera: bool, wave: bytes | None, triggered_at: float | None, asr_ms: int | None):
        source = turn.view["source"]
        reference_time = triggered_at if triggered_at is not None else time.monotonic()
        timings = {"asr_ms": asr_ms} if asr_ms is not None else {}
        try:
            if source == "board":
                wave = self.device.capture_audio(turn.stop_capture)
                reference_time = time.monotonic()
            if turn.cancelled.is_set():
                return
            anchor = self.wardrobe.garment(turn.anchor_id) if turn.anchor_id else None
            raw = None
            uploaded = bool(turn.view["image_id"])
            if uploaded and not anchor:
                image_id = turn.view["image_id"]
                raw = self.wardrobe.image_path(image_id).read_bytes()
                self._change(turn, image_url=self.wardrobe.image_url(image_id))
            elif use_camera and not anchor and source == "text" and is_style_question(turn.view["transcript"]):
                raw = self._freeze(turn, triggered_at)
            if anchor:
                self._change(turn, image_url=anchor["image_url"])
            transcript = turn.view["transcript"]
            if wave:
                self._change(turn, stage="transcribing")
                began = time.monotonic()
                transcript = self._transcribe(wave, turn.cancelled)
                timings["asr_ms"] = round((time.monotonic() - began) * 1000)
                self._change(turn, transcript=transcript)
            if not transcript:
                raise WardrobeError("empty_speech", "没有听清问题。请靠近衣柜再说一次，或在网页输入。")
            if turn.cancelled.is_set():
                return
            styling = uploaded or is_style_question(transcript)
            self._inherit_follow_up(turn, transcript)
            fresh_picture = bool(re.search(r"这件|这一件|眼前|手上|镜头", transcript))
            if source in {"wake", "board", "followup"} and not uploaded:
                if turn.previous and not fresh_picture:
                    anchor = self.wardrobe.garment(turn.anchor_id) if turn.anchor_id else None
                    self._change(turn, image_url=turn.previous["image_url"],
                                 image_id=turn.previous.get("image_id"))
                    raw = None
                if use_camera and styling and (
                        fresh_picture or not (anchor or (turn.previous and turn.previous["attributes"]))):
                    if fresh_picture:
                        anchor = None
                        turn.anchor_id = None
                        self._change(turn, image_id=None, image_url=None)
                    raw = self._freeze(turn, triggered_at)
            if not styling:
                raw = None
                self._change(turn, image_url=None, image_id=None)
            observed = None
            if raw:
                self._change(turn, stage="recognizing")
                try:
                    observed, vision_metrics = self.analyze(raw, cancelled=turn.cancelled)
                    timings["vision"] = vision_metrics
                except (DeviceError, WardrobeError) as exc:
                    self._warn(turn, exc.message)
            elif styling and not anchor and turn.previous and not (source == "followup" and fresh_picture):
                observed = turn.previous["attributes"]
                self._change(turn, image_url=turn.previous["image_url"])
            if styling and not anchor and not observed:
                observed = stated_garment(transcript)
            if turn.cancelled.is_set():
                return
            self._change(turn, attributes=observed, stage="recommending")
            result, matches = self._respond(turn, transcript, anchor, observed, styling, timings)
            if turn.cancelled.is_set():
                return
            self._change(turn, recommendation=result, timings=timings, candidate_matches=matches)
            self._speak(turn, result["summary"], reference_time, timings)
            if not turn.cancelled.is_set():
                self._change(turn, stage="done", timings=timings)
        except (DeviceError, WardrobeError) as exc:
            if not turn.cancelled.is_set():
                self._change(turn, stage="error", error={"code": exc.code, "message": exc.message})
        except Exception:
            LOG.exception("Turn failed")
            if not turn.cancelled.is_set():
                self._change(turn, stage="error",
                             error={"code": "turn_error", "message": "这轮处理失败，请重试。"})
        finally:
            if turn.cancelled.is_set():
                self._change(turn, stage="cancelled")
            self._release(turn)

    def _speak(self, turn: Turn, text: str, reference_time: float, timings: dict):
        if turn.cancelled.is_set():
            return
        self._change(turn, stage="speaking")
        parts = []
        total_synthesis_ms = 0
        speaker_ready = self.board_playback
        for sentence in speech_parts(text):
            if turn.cancelled.is_set():
                return
            began = time.monotonic()
            try:
                part = self.device.synthesize(sentence, cancelled=turn.cancelled)
            except DeviceError as exc:
                if not turn.cancelled.is_set():
                    self._warn(turn, exc.message)
                break
            total_synthesis_ms += round((time.monotonic() - began) * 1000)
            parts.append(part)
            if speaker_ready and not turn.cancelled.is_set():
                playback_begin = round((time.monotonic() - reference_time) * 1000)
                try:
                    self.device.play_audio(part, cancelled=turn.cancelled)
                    if not turn.cancelled.is_set():
                        timings.setdefault("to_playback_request_ms", playback_begin)
                except DeviceError as exc:
                    speaker_ready = False
                    if not turn.cancelled.is_set():
                        self._warn(turn, exc.message)
        if parts and not turn.cancelled.is_set():
            try:
                turn.audio = join_wav(parts)
            except (wav_file.Error, ValueError, EOFError):
                LOG.warning("Incomplete TTS WAV, keeping the first readable segment")
                turn.audio = parts[0]
            timings["tts_ms"] = total_synthesis_ms
            self._change(turn, audio_url=f"/api/turns/{turn.view['id']}/audio", timings=timings)

    def close(self):
        with self.lock:
            worker = None
            if self.active:
                self.active.cancelled.set()
                self.active.stop_capture.set()
                worker = self.active.worker
        if worker:
            worker.join(timeout=1)
        self.device.close()
