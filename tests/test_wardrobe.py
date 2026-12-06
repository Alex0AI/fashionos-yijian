import json
import struct
import tempfile
import time
import unittest
import wave
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from yijian.app import create_app
from yijian.device import TTS_PEAK_LIMIT, DeviceError, VisionResult, _boost_voice, _FollowupWindow, _pcm_to_wav
from yijian.styling import parse_attributes
from yijian.wardrobe import WardrobeError


def jpeg_fixture():
    image = BytesIO()
    Image.new("RGB", (60, 80), (38, 52, 67)).save(image, format="JPEG")
    return image.getvalue()


def wav_fixture():
    audio = BytesIO()
    with wave.open(audio, "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        stream.writeframes(bytes(40))
    return audio.getvalue()


class TestDevice:
    """Deterministic HTTP integration fixture. Hardware verification uses the actual services."""

    def __init__(self):
        self.wake = None
        self.followup = None
        self.paused = False
        self.playbacks = 0
        self.transcript = "衣见衣见，明天见客户可以穿这件吗？"

    def status(self):
        return {name: {"ready": True, "message": "fixture"} for name in (
            "camera", "vision", "asr", "tts", "microphone", "speaker", "wake")}

    def configure_wake(self, callback):
        self.wake = callback

    def set_wake_paused(self, value, *, followup=None):
        self.paused = value
        self.followup = followup

    def snapshot(self, *, trigger=None):
        return jpeg_fixture()

    def analyze(self, image, prompt, *, max_tokens, cancelled):
        return VisionResult(json.dumps({"category": "outerwear", "color": "深蓝",
                            "pattern": "纯色", "traits": ["西装款"], "needs_retake": False}), {})

    def capture_audio(self, stop):
        if not stop.wait(4):
            raise DeviceError("fixture_timeout", "Timed out waiting for the finish API")
        return wav_fixture()

    def transcribe(self, audio, *, cancelled):
        return self.transcript

    def synthesize(self, text, *, cancelled):
        return wav_fixture()

    def play_audio(self, audio, *, cancelled):
        self.playbacks += 1

    def close(self):
        pass


class TestDialogue:
    def __init__(self):
        self.answer = None
        self.calls = []

    def status(self):
        return {"ready": self.answer is not None, "message": "fixture"}

    def reply(self, text, history, context):
        self.calls.append((text, history, context))
        return self.answer


class FollowupAudioTest(unittest.TestCase):
    def test_limited_listening_filters_echo_and_captures_a_sentence(self):
        voiced = struct.pack("<h", 1400) * 320
        quiet = bytes(640)
        expired = _FollowupWindow(0.3, .012)
        for index in range(12):
            self.assertIsNone(expired.feed(voiced, index * .02))
        self.assertFalse(expired.recording)
        self.assertIsNone(expired.feed(voiced, .5))
        self.assertIsNone(expired.feed(quiet, .52))
        self.assertIsNone(expired.feed(quiet, 12.31))
        self.assertTrue(expired.finished)
        self.assertIsNone(expired.feed(voiced, 12.32))

        listening = _FollowupWindow(0.3, .012)
        for index in range(20):
            self.assertIsNone(listening.feed(voiced, 12.2 + index * .02))
        self.assertTrue(listening.recording)
        for index in range(37):
            self.assertIsNone(listening.feed(quiet, 12.6 + index * .02))
        self.assertEqual(listening.feed(quiet, 13.34), voiced * 20 + quiet * 38)
        self.assertTrue(listening.finished)
        listening.reset_capture()
        self.assertIsNone(listening.feed(voiced, 13.35))
        self.assertTrue(listening.finished)


class WardrobeHTTPTest(unittest.TestCase):
    def setUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.device = TestDevice()
        self.dialogue = TestDialogue()
        context = TestClient(create_app(data_dir=Path(data.name), device=self.device, dialogue=self.dialogue))
        self.client = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def add_item(self, name, category, color, status="available"):
        upload = self.client.post("/api/images", files={"file": ("real-input.jpg", jpeg_fixture(), "image/jpeg")})
        self.assertEqual(upload.status_code, 201)
        response = self.client.post("/api/garments", json={
            "name": name, "category": category, "color": color, "pattern": "纯色",
            "status": status, "image_id": upload.json()["image_id"],
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def result(self, turn_id):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            turn = self.client.get(f"/api/turns/{turn_id}").json()
            if turn["stage"] in {"done", "error", "cancelled"} and not self.client.get("/api/status").json()["active_turn_id"]:
                return turn
            time.sleep(0.01)
        self.fail("The turn did not finish")

    def test_spoken_reply_accepts_next_question_without_wake_word(self):
        self.device.transcript = "衣见衣见，你叫什么名字？"
        first_id = self.device.wake(wav_fixture(), time.monotonic())["id"]
        first = self.result(first_id)
        self.assertEqual(first["stage"], "done")
        self.assertEqual(first["source"], "wake")
        self.assertIn("to_playback_request_ms", first["timings"])
        self.assertIsNotNone(self.device.followup)

        followup = self.device.followup
        playbacks = self.device.playbacks
        self.device.transcript = ""
        self.assertIsNone(followup(wav_fixture(), time.monotonic()))
        self.assertIs(self.device.followup, followup)
        self.assertEqual(self.device.playbacks, playbacks)

        self.device.transcript = "你怎么帮我挑衣服？"
        second_id = self.device.followup(wav_fixture(), time.monotonic())["id"]
        self.assertNotEqual(second_id, first_id)
        second = self.result(second_id)
        self.assertEqual(second["stage"], "done")
        self.assertEqual(second["source"], "followup")
        self.assertEqual(second["transcript"], self.device.transcript)
        self.assertIn("to_playback_request_ms", second["timings"])
        self.assertIn({"role": "user", "content": first["transcript"]}, self.dialogue.calls[-1][1])
        self.assertIsNotNone(self.device.followup)

    def test_real_catalog_ids_availability_and_idempotent_saved_look(self):
        checked = self.add_item("藏青西装", "outerwear", "藏青")
        white = self.add_item("白衬衫", "top", "白色")
        pants = self.add_item("灰西裤", "bottom", "灰色")
        shoes = self.add_item("黑皮鞋", "shoes", "黑色")
        laundry = self.add_item("送洗西裤", "bottom", "黑色", "laundry")
        began = self.client.post("/api/turns", json={
            "source": "text", "use_camera": False, "text": "明天见客户适合这样穿吗？",
            "garment_id": checked["id"],
        })
        self.assertEqual(began.status_code, 202, began.text)
        turn = self.result(began.json()["id"])
        self.assertEqual(turn["stage"], "done")
        selected = {x["id"] for x in turn["recommendation"]["items"]}
        self.assertEqual(selected, {checked["id"], white["id"], pants["id"], shoes["id"]})
        self.assertNotIn(laundry["id"], selected)
        self.assertTrue(turn["recommendation"]["can_save"])
        audio = self.client.get(turn["audio_url"])
        self.assertTrue(audio.content.startswith(b"RIFF"))
        query = {"turn_id": turn["id"], "planned_date": "2026-12-06"}
        saved = self.client.post("/api/looks", json=query).json()
        self.assertEqual(self.client.post("/api/looks", json=query).json()["id"], saved["id"])
        self.assertEqual(len(self.client.get("/api/looks").json()["items"]), 1)
        self.assertEqual(self.client.delete(f"/api/looks/{saved['id']}").status_code, 204)

    def test_voice_turn_capture_transcripts_and_ambiguous_match(self):
        first = self.add_item("蓝外套一", "outerwear", "深蓝")
        second = self.add_item("蓝外套二", "outerwear", "深蓝")
        started = self.client.post("/api/turns", json={"source": "board"}).json()
        self.assertEqual(started["stage"], "recording")
        busy = self.client.post("/api/turns", json={"source": "text", "text": "换一套"})
        self.assertEqual(busy.status_code, 409)
        self.client.post(f"/api/turns/{started['id']}/finish")
        result = self.result(started["id"])
        self.assertEqual(result["stage"], "done")
        self.assertTrue(result["transcript"].startswith("明天见客户"))
        self.assertEqual(result["attributes"]["category"], "outerwear")
        self.assertEqual({x["id"] for x in result["candidate_matches"]}, {first["id"], second["id"]})
        self.assertFalse(result["recommendation"]["can_save"])
        self.assertEqual(self.client.get(result["image_url"]).headers["content-type"], "image/jpeg")

    def test_patch_validation_and_cancellation_release(self):
        item = self.add_item("白衬衫", "top", "白色")
        changed = self.client.patch(f"/api/garments/{item['id']}", json={"status": "laundry"})
        self.assertEqual(changed.json()["name"], item["name"])
        self.assertEqual(changed.json()["status"], "laundry")
        invalid = self.client.post("/api/images", files={"file": ("bad.jpg", b"not-an-image", "image/jpeg")})
        self.assertEqual(invalid.status_code, 422)
        turn_id = self.client.post("/api/turns", json={"source": "board"}).json()["id"]
        self.client.post(f"/api/turns/{turn_id}/cancel")
        self.assertEqual(self.result(turn_id)["stage"], "cancelled")

    def test_temporary_question_photo_does_not_enter_closet(self):
        upload = self.client.post("/api/images", files={"file": ("question.jpg", jpeg_fixture(), "image/jpeg")}).json()
        response = self.client.post("/api/turns", json={
            "source": "text", "text": "这件衣服适合明天见客户吗？",
            "image_id": upload["image_id"], "use_camera": False,
        })
        turn = self.result(response.json()["id"])
        self.assertEqual(turn["image_url"], upload["image_url"])
        self.assertEqual(turn["attributes"]["color"], "深蓝")
        self.assertEqual(self.client.get("/api/garments").json()["items"], [])

    def test_empty_wardrobe_advice_and_grounded_follow_up(self):
        started = self.client.post("/api/turns", json={
            "source": "text", "text": "明天见客户怎么搭配？", "use_camera": False,
        }).json()
        result = self.result(started["id"])["recommendation"]
        self.assertEqual(result["items"], [])
        self.assertIn("白衬衫", result["summary"])
        self.assertNotIn("衣橱里还缺", result["summary"])
        question = self.client.post("/api/turns", json={
            "source": "text", "text": "这件适合明天见客户吗？", "use_camera": False,
        }).json()
        self.assertIn("西装还是休闲外套", self.result(question["id"])["recommendation"]["summary"])
        follow_up = self.client.post("/api/turns", json={
            "source": "text", "text": "是深灰西装", "use_camera": False,
        }).json()
        result = self.result(follow_up["id"])
        self.assertEqual(result["recommendation"]["occasion"], "商务见面")
        self.assertIn("适合", result["recommendation"]["summary"])
        self.assertEqual(result["attributes"]["traits"], ["深灰西装"])

    def test_conversation_uses_recent_exchanges_without_camera(self):
        first = self.client.post("/api/turns", json={"source": "text", "text": "你好"}).json()
        first = self.result(first["id"])
        self.assertEqual(first["recommendation"]["kind"], "chat")
        self.assertIsNone(first["image_url"])
        self.dialogue.answer = "当然。你想先聊今天发生的哪件事？"
        second = self.client.post("/api/turns", json={"source": "text", "text": "陪我聊聊今天"}).json()
        second = self.result(second["id"])
        self.assertEqual(second["recommendation"]["summary"], self.dialogue.answer)
        self.assertIsNone(self.dialogue.calls[-1][2])
        self.assertEqual(self.dialogue.calls[-1][1][0], {"role": "user", "content": "你好"})
        self.assertEqual(self.dialogue.calls[-1][1][1]["role"], "assistant")

    def test_spoken_request_to_introduce_yourself_bypasses_wardrobe(self):
        self.dialogue.answer = "Test fixture should not improvise the product identity."
        started = self.client.post("/api/turns", json={"source": "text", "text": "介绍一下你自己"}).json()
        turn = self.result(started["id"])
        self.assertEqual(turn["recommendation"]["kind"], "chat")
        self.assertIn("我叫衣见", turn["recommendation"]["summary"])
        self.assertIsNone(turn["image_url"])
        self.assertEqual(self.dialogue.calls, [])

    def test_constrained_model_output_fails_as_structured_error(self):
        with self.assertRaises(WardrobeError):
            parse_attributes('{"category":[],"color":"白","pattern":"素色","needs_retake":false}')

    def test_speech_gain_preserves_format_and_limits_peaks(self):
        original = _pcm_to_wav(struct.pack("<3h", 0, 20000, -20000), rate=24000)
        self.assertEqual(_boost_voice(original, 0), original)
        with wave.open(BytesIO(_boost_voice(original, 6)), "rb") as audio:
            self.assertEqual((audio.getnchannels(), audio.getsampwidth(), audio.getframerate()), (1, 2, 24000))
            self.assertEqual(struct.unpack("<3h", audio.readframes(3)), (0, TTS_PEAK_LIMIT, -TTS_PEAK_LIMIT))


if __name__ == "__main__":
    unittest.main()
