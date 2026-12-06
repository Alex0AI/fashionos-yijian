import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import wave

from deploy.minicpm_compare import (FOLLOWUP, PHOTO_NAMES, SPEECH_NAMES, collect_turn, event_rows, followup_inputs,
                                   garment_label_diagnostic, paired_inputs, summarize)


def mono_wav(path, rate, sound=True):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", ""))
        audio.writeframes((b"\x01\0" if sound else b"\0\0") * 32)


class MiniCPMCompareTests(unittest.TestCase):
    def setUp(self):
        self.working = tempfile.TemporaryDirectory()
        self.addCleanup(self.working.cleanup)
        self.root = Path(self.working.name)

    def test_same_twenty_wavs_and_ten_labels_with_content_hash_check(self):
        inputs = self.root / "inputs"
        photos = self.root / "photos"
        inputs.mkdir()
        photos.mkdir()
        speech_rows = []
        for name in SPEECH_NAMES:
            mono_wav(inputs / name, 16000)
            speech_rows.append({"input": name, "reference": "测试", "stage": "done",
                                "input_sha256": hashlib.sha256((inputs / name).read_bytes()).hexdigest()})
        mono_wav(inputs / "vision-question.wav", 16000)
        for name in PHOTO_NAMES:
            (photos / name).write_bytes(b"\xff\xd8\xffstub")
        visual_rows = [{"image": name, "stage": "done"} for name in PHOTO_NAMES]
        (photos / "labels.json").write_text(json.dumps(visual_rows), encoding="utf-8")
        (self.root / "baseline.json").write_text(json.dumps({"speech": speech_rows, "visual": visual_rows}), encoding="utf-8")
        speech, visual = paired_inputs(self.root)
        self.assertEqual((len(speech), len(visual)), (20, 10))
        self.assertEqual(visual[0]["label"]["image"], PHOTO_NAMES[0])
        with (inputs / SPEECH_NAMES[0]).open("ab") as clip:
            clip.write(b"tampered")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            paired_inputs(self.root)

    def test_playback_requires_completed_non_silent_audio(self):
        index = 3
        audio = self.root / "native-audio/round_003/tts_wav"
        audio.mkdir(parents=True)
        name = "speech-00"
        (self.root / (name + ".txt")).write_text("衣见就绪", encoding="utf-8")
        (self.root / (name + ".first-pcm.tsv")).write_text("72000\t11000\t4096\n", encoding="ascii")
        events = {"preparing": ["3"], "input_prefill": ["61000", "100"], "decoded": ["148000"],
                  "finished": ["157000"], "pcm_chunks": ["1"]}
        clip = audio / "wav_3000.wav"
        mono_wav(clip, 24000, False)
        self.assertFalse(collect_turn(self.root, name, index, events)["complete"])
        mono_wav(clip, 24000)
        result = collect_turn(self.root, name, index, events)
        self.assertTrue(result["complete"])
        self.assertEqual((result["first_pcm_ms"], result["prefill_to_pcm_ms"]), (72, 11))

    def test_partial_event_and_unpaired_latency_excluded(self):
        event_file = self.root / "events.tsv"
        event_file.write_text("speech-00\tpreparing\t0\n speech-00\tfinish", encoding="utf-8")
        self.assertEqual(event_rows(event_file), {"speech-00": {"preparing": ["0"]}})
        before = {"stage": "done", "timings": {"to_playback_request_ms": 110}}
        pair = {"baseline": before, "candidate": {"complete": True, "first_pcm_ms": 125.5}}
        cold = {"baseline": before, "candidate": {"complete": True, "first_wav_ready_ms": 500}}
        result = summarize([pair, cold])
        self.assertEqual(result["latency_paired_count"], 1)
        self.assertFalse(result["full_paired_coverage"])
        self.assertEqual(result["candidate_minus_baseline_ms"]["p50"], 15.5)

    def test_vision_requires_actual_baseline_attributes_to_compare(self):
        label = {"category_reference": "西装外套", "acceptable_main_colors": ["灰", "灰紫"]}
        candidate = {"complete": True, "first_pcm_ms": 2300, "text": "这是一件灰色西服。"}
        failed = {"stage": "done", "attributes": None, "timings": {"to_playback_request_ms": 900}}
        result = summarize([{"label": label, "baseline": failed, "candidate": candidate},
                            {"label": label, "baseline": None, "candidate": candidate}])
        self.assertEqual(result["latency_paired_count"], 0)
        self.assertEqual(result["counts"]["baseline_matched"], 1)
        self.assertEqual(garment_label_diagnostic(label, candidate["text"]),
                         {"category_terms": ["西服"], "color_terms": ["灰"]})

    def test_followup_requires_exact_two_audio_inputs_and_parses_context_witness(self):
        inputs = self.root / "inputs"
        inputs.mkdir()
        baseline = []
        for name, reference in FOLLOWUP:
            path = inputs / (name + ".wav")
            mono_wav(path, 16000)
            baseline.append({"transcript": reference, "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        (self.root / "baseline.json").write_text(json.dumps({"followup": baseline}), encoding="utf-8")
        first, second = followup_inputs(self.root)
        self.assertEqual((first["id"], second["id"]), tuple(row[0] for row in FOLLOWUP))
        result = collect_turn(self.root, second["id"], 1, {"context_kept": ["281", "280"]})
        self.assertEqual(result["context_kept"], {"n_past": 281, "kv_last_position": 280})
        self.assertFalse(result["complete"])
