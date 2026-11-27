"""Speech-driven face animation: SSML wrapping, frame assembly, and API passthrough.
No network: Azure and OpenAI are mocked; logs go to a temporary folder."""
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import server


def frame(value):
    return [value] * server.FACE_ANIMATION_CHANNELS


class SsmlTest(unittest.TestCase):
    def test_text_and_voice_are_escaped_and_request_blend_shapes(self):
        ssml = server._speech_ssml('Split & "steal" <now>?', 'en-US-Ava:DragonHDLatestNeural')
        root = ET.fromstring(ssml)  # Must be well-formed XML.
        ns = {"s": "http://www.w3.org/2001/10/synthesis", "m": "http://www.w3.org/2001/mstts"}
        voice = root.find("s:voice", ns)
        self.assertEqual(voice.get("name"), "en-US-Ava:DragonHDLatestNeural")
        self.assertEqual(voice.find("m:viseme", ns).get("type"), "FacialExpression")
        self.assertEqual("".join(voice.itertext()).strip(), 'Split & "steal" <now>?')


    def test_control_characters_do_not_break_ssml(self):
        root = ET.fromstring(server._speech_ssml("deal\x00?\x1b ok", "en-US-BrianNeural"))
        self.assertIn("deal", "".join(root.itertext()))


class FrameAssemblyTest(unittest.TestCase):
    def test_chunks_are_ordered_scaled_and_clamped(self):
        chunks = [(2, [frame(0.5), frame(2.0)]), (0, [frame(0.0), frame(0.25)])]
        result = server._collect_face_frames(chunks)
        self.assertEqual(result["fps"], 60)
        self.assertEqual(result["scale"], server.FACE_ANIMATION_SCALE)
        self.assertEqual([f[0] for f in result["frames"]], [0, 250, 500, 1000])
        self.assertTrue(all(len(f) == server.FACE_ANIMATION_CHANNELS for f in result["frames"]))

    def test_gap_holds_previous_pose_without_shifting_later_frames(self):
        result = server._collect_face_frames([(0, [frame(0.1)]), (3, [frame(0.9)])])
        self.assertEqual([f[0] for f in result["frames"]], [100, 100, 100, 900])

    def test_too_short_or_malformed_animation_is_dropped(self):
        self.assertIsNone(server._collect_face_frames([]))
        self.assertIsNone(server._collect_face_frames([(0, [frame(0.2)])]))
        self.assertIsNone(server._collect_face_frames([(0, [[0.1, 0.2], "bad"])]))


class FaceAnimationApiTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for target, value in (("LOG_ROOT", Path(directory.name)), ("HUMAN_PROCESSING_DELAY_SECONDS", 0)):
            patcher = patch.object(server, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        with server.SESSION_LOCK:
            server.SESSION_STORE.clear()
            server.GAME_STORE.clear()
            server.HUMAN_QUEUE.clear()
        server.AUDIO_CACHE.clear()
        server.AUDIO_BUSY.clear()
        env = patch.dict(os.environ, {"OPENAI_API_KEY": "test", "AZURE_SPEECH_KEY": "k",
                                      "AZURE_SPEECH_REGION": "eastus"})
        env.start()
        self.addCleanup(env.stop)
        model = Mock()
        model.chat.completions.create.return_value = SimpleNamespace(choices=[SimpleNamespace(
            finish_reason="stop", message=SimpleNamespace(content="Let's both split.", refusal=None))])
        ai = patch.object(server, "OpenAI", return_value=model)
        ai.start()
        self.addCleanup(ai.stop)
        self.client = server.app.test_client()
        self.face = {"fps": 60, "scale": 1000, "layout": "arkit55-azure", "frames": [[0] * 55, [500] * 55]}

    def ask(self, rid):
        return self.client.post("/api/ask", json={"session_id": "FACE_TEST", "avatar": "male",
                                                   "request_id": rid, "text": "Hi"})

    def test_face_track_reaches_client_but_is_not_saved(self):
        with patch.object(server, "_azure_speak_bytes", return_value=(b"RIFF-audio", [], self.face)):
            body = self.ask("face_request_001").get_json()
        self.assertEqual(body["face_animation"], self.face)
        retry = self.client.post("/api/interaction/FACE_TEST/face_request_001/audio").get_json()
        self.assertEqual(retry["face_animation"], self.face)
        saved = (Path(server.LOG_ROOT) / "FACE_TEST" / "state.json").read_text()
        self.assertNotIn("face_animation", saved)
        self.assertNotIn("audio_base64", saved)

    def test_two_value_speech_result_still_works(self):
        with patch.object(server, "_azure_speak_bytes", return_value=(b"RIFF-audio", [])):
            body = self.ask("legacy_request_001").get_json()
        self.assertIn("audio_base64", body)
        self.assertIsNone(body.get("face_animation"))


if __name__ == "__main__":
    unittest.main()
