"""Desktop Qwen line delivery preset validation and persistence."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio.server import APIError, Studio, validate_state


def role():
    return {"id": "narrator", "name": "旁白", "gender": "", "voice": "", "traits": "",
            "speed": 1, "gain": 0, "pause": 200, "seed": 42, "color": "#aaa"}


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        book = {"id": "delivery-book", "title": "节奏测试", "model": "qwen3", "roles": [role()],
                "chapters": [{"id": "ch-1", "name": "第一章", "text": "正文。", "lines": [
                    {"id": "line-1", "role": "narrator", "text": "正文。", "direction": "压低声音"}]}]}
        (self.root / "library-book.json").write_text(json.dumps(book, ensure_ascii=False), encoding="utf-8")

    def test_optional_enum_defaults_to_scene_and_rejects_unknown_values(self):
        state = {"rev": 0, "title": "书", "chapter": "章", "model": "qwen3", "roles": [role()],
                 "lines": [{"id": "line", "role": "narrator", "text": "台词。", "direction": ""}]}
        clean = validate_state(state, desktop_mode=True)
        self.assertNotIn("delivery", clean["lines"][0])
        for value in ("auto", "plain", "watch", "action", "urgent", "turn", "release"):
            state["lines"][0]["delivery"] = value
            self.assertEqual(validate_state(state, desktop_mode=True)["lines"][0]["delivery"], value)
        for value in ("unknown", None, [], 1):
            state["lines"][0]["delivery"] = value
            with self.assertRaises(APIError):
                validate_state(state, desktop_mode=True)

    def test_chapter_save_restart_and_render_cue_preserve_script_text(self):
        studio = Studio(self.root, self.root, start_worker=False, desktop_mode=True)
        opened = studio.open_chapter({"chapterId": "ch-1", "rev": studio.state()["rev"]})
        self.assertEqual(opened["lines"][0].get("delivery", "auto"), "auto")
        opened["lines"][0]["delivery"] = "urgent"
        saved = studio.put_state(opened)
        self.assertEqual(saved["lines"][0]["delivery"], "urgent")
        restored = Studio(self.root, self.root, start_worker=False, desktop_mode=True)
        self.assertEqual(restored.state()["lines"][0]["delivery"], "urgent")
        render_state = restored.state()
        self.assertEqual(render_state["lines"][0]["text"], "正文。")
        self.assertEqual(render_state["lines"][0]["delivery"], "urgent")
        self.assertEqual(render_state["lines"][0]["direction"], "压低声音")

    def test_single_line_delivery_round_trips_in_default_draft_state(self):
        studio = Studio(self.root, self.root, start_worker=False, desktop_mode=True)
        payload = studio.state()
        payload["lines"] = [{"id": "draft-line", "role": "narrator", "text": "一句话。",
                             "direction": "", "delivery": "turn"}]
        result = studio.put_state(payload)
        self.assertEqual(result["lines"][0]["delivery"], "turn")


if __name__ == "__main__":
    unittest.main()
