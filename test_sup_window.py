"""Offscreen checks for the SUP editor window."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from sup_pgs import load_sup, ms_to_ticks, revert_all
from test_sup_pgs import clear_set, show_set, white_palette
from sup_window import SupEditorWindow


def _sample() -> bytes:
    show, _rle = show_set(
        ms_to_ticks(1000),
        1,
        [[1, 1], [1, 1]],
        white_palette(),
        10,
        20,
    )
    later, _rle2 = show_set(
        ms_to_ticks(3000),
        3,
        [[1]],
        white_palette(),
        4,
        5,
        flags=0x40,
    )
    return show + clear_set(ms_to_ticks(2000), 2) + later + clear_set(ms_to_ticks(4000), 4)


class WindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tmpdir.name) / "sample.sup"
        self.blob = _sample()
        self.path.write_bytes(self.blob)
        self.window = SupEditorWindow()
        self.window.set_language("zh", persist=False)

    def tearDown(self):
        if self.window.stream is not None:
            revert_all(self.window.stream)
        self.window.close()
        self.tmpdir.cleanup()

    def test_open_preview_edit_and_save(self):
        self.window.open_path(self.path)
        self.assertEqual(self.window.table.rowCount(), 2)
        self.assertEqual(self.window.table.item(0, 1).text(), "00:00:01.000")
        self.assertEqual(self.window.table.item(0, 2).text(), "00:00:02.000")
        self.assertEqual(self.window.table.item(0, 4).text(), "")
        self.assertIn("強制", self.window.table.item(1, 4).text())

        image = self.window.preview_image
        self.assertIsNotNone(image)
        color = image.pixelColor(0, 0)
        self.assertEqual((color.red(), color.green(), color.blue(), color.alpha()), (255, 255, 255, 255))
        self.assertEqual(self.window.screen_map.boxes[0][:2], (10, 20))
        self.assertFalse(self.window.preview.pixmap().isNull())

        self.window.forced_only.setChecked(True)
        self.assertEqual(self.window.table.rowCount(), 1)
        self.assertEqual(self.window.table.item(0, 0).text(), "2")
        self.window.forced_only.setChecked(False)
        self.window._select_caption(0)

        self.window.end_edit.setText("00:00:01.500")
        self.window.apply_current_times()
        self.assertEqual(self.window.stream.captions[0].end_ticks, ms_to_ticks(1500))
        self.assertEqual(self.window.stream.captions[1].start_ticks, ms_to_ticks(3000))
        self.assertTrue(self.window.windowTitle().startswith("*"))

        self.window._nudge_start(100)
        self.assertEqual(self.window.stream.captions[0].start_ticks, ms_to_ticks(1100))
        self.assertEqual(self.window.start_edit.text(), "00:00:01.100")
        self.window._nudge_start(-100)
        self.assertEqual(self.window.stream.captions[0].start_ticks, ms_to_ticks(1000))

        saved = Path(self.tmpdir.name) / "out.sup"
        self.window.save_path(saved, confirm=False)
        reloaded = load_sup(saved.read_bytes())
        self.assertEqual(reloaded.captions[0].start_ticks, ms_to_ticks(1000))
        self.assertEqual(reloaded.captions[0].end_ticks, ms_to_ticks(1500))
        self.assertEqual(render_rgba(reloaded), render_rgba(load_sup(self.blob)))
        original_payloads = [segment.payload for segment in load_sup(self.blob).iter_segments()]
        self.assertEqual(
            [segment.payload for segment in reloaded.iter_segments()],
            original_payloads,
        )

        untouched = Path(self.tmpdir.name) / "same.sup"
        fresh = SupEditorWindow()
        try:
            fresh.open_path(self.path)
            fresh.save_path(untouched, confirm=False)
            self.assertEqual(untouched.read_bytes(), self.blob)
        finally:
            fresh.close()

    def test_jump(self):
        self.window.open_path(self.path)
        self.window.jump_edit.setText("00:00:03.200")
        self.window._jump_to_time()
        self.assertEqual(self.window._selected_index(), 1)
        self.assertIn("第 2 條", self.window.info_label.text())

    def test_english_language_switch(self):
        self.window.set_language("en", persist=False)
        self.assertEqual(self.window.open_button.text(), "Open")
        self.assertEqual(self.window.table.horizontalHeaderItem(1).text(), "Start")
        self.assertTrue(self.window.action_lang_en.isChecked())
        self.window.open_path(self.path)
        self.assertIn("Forced", self.window.table.item(1, 4).text())
        self.window.jump_edit.setText("00:00:03.200")
        self.window._jump_to_time()
        self.assertIn("Line 2", self.window.info_label.text())
        self.assertIn("Duration", self.window.duration_label.text())
        self.window.set_language("zh", persist=False)
        self.assertIn("第 2 條", self.window.info_label.text())
        self.assertIn("強制", self.window.table.item(1, 4).text())
        self.assertTrue(self.window.action_lang_zh.isChecked())


def render_rgba(stream):
    from sup_pgs import render_caption

    return [render_caption(caption).rgba for caption in stream.captions]


if __name__ == "__main__":
    unittest.main()
