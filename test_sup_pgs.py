"""Tests for lossless Blu-ray SUP timing edits and bitmap decode."""

from __future__ import annotations

import struct
import unittest

from sup_pgs import (
    STATE_ACQUISITION,
    STATE_EPOCH_START,
    STATE_NORMAL,
    SEG_END,
    SEG_ODS,
    SEG_PCS,
    SEG_PDS,
    SEG_WDS,
    SupError,
    TimeEditError,
    decode_rle,
    format_time,
    linked_to_next,
    delta_ms_to_ticks,
    load_sup,
    ms_to_ticks,
    parse_time_to_ticks,
    payload_blobs,
    render_caption,
    revert_all,
    revert_caption,
    same_displayed_time,
    scale_all,
    set_caption_times,
    shift_all,
    shift_from_caption,
    write_sup,
    ycbcr_to_rgb,
)


def pack_segment(pts: int, seg_type: int, payload: bytes, dts: int = 0) -> bytes:
    return b"PG" + struct.pack(">IIBH", pts, dts, seg_type, len(payload)) + payload


def encode_rle(rows: list[list[int]]) -> bytes:
    out = bytearray()
    for row in rows:
        x = 0
        width = len(row)
        while x < width:
            color = row[x]
            run = 1
            while x + run < width and row[x + run] == color and run < 0x3FFF:
                run += 1
            out += _encode_run(color, run)
            x += run
        out += b"\x00\x00"
    return bytes(out)


def _encode_run(color: int, run: int) -> bytes:
    if color != 0 and run == 1:
        return bytes((color,))
    if color == 0 and run < 64:
        return bytes((0x00, run))
    if color == 0:
        return bytes((0x00, 0x40 | ((run >> 8) & 0x3F), run & 0xFF))
    if run < 64:
        return bytes((0x00, 0x80 | run, color))
    return bytes((0x00, 0xC0 | ((run >> 8) & 0x3F), run & 0xFF, color))


def pds(palette_id: int, entries: list[tuple[int, int, int, int, int]]) -> bytes:
    body = bytearray((palette_id, 0))
    for index, y, cr, cb, alpha in entries:
        body += bytes((index, y, cr, cb, alpha))
    return bytes(body)


def pcs(width, height, comp, state, palette_id, objects, frame_rate=0x10) -> bytes:
    body = struct.pack(
        ">HHBHBBBB",
        width,
        height,
        frame_rate,
        comp,
        state,
        0,
        palette_id,
        len(objects),
    )
    for obj in objects:
        flags = obj.get("flags", 0)
        body += struct.pack(">HBBHH", obj["id"], obj.get("window", 0), flags, obj["x"], obj["y"])
        if flags & 0x80:
            body += struct.pack(">HHHH", *obj["crop"])
    return body


def wds(x, y, width, height, window_id=0) -> bytes:
    return struct.pack(">BBHHHH", 1, window_id, x, y, width, height)


def ods(object_id, width, height, rle: bytes) -> bytes:
    data_length = len(rle) + 4
    return (
        struct.pack(">HBB", object_id, 0, 0xC0)
        + data_length.to_bytes(3, "big")
        + struct.pack(">HH", width, height)
        + rle
    )


def show_set(pts, comp, rows, palette, x, y, screen=(320, 180), state=STATE_EPOCH_START, flags=0, crop=None, dts=0):
    height = len(rows)
    width = len(rows[0]) if rows else 0
    rle = encode_rle(rows)
    obj = {"id": 0, "x": x, "y": y, "flags": flags}
    if crop is not None:
        obj["flags"] = flags | 0x80
        obj["crop"] = crop
    parts = [
        pack_segment(pts, SEG_PCS, pcs(screen[0], screen[1], comp, state, 0, [obj]), dts),
        pack_segment(pts, SEG_WDS, wds(x, y, width, height), dts),
        pack_segment(pts, SEG_PDS, pds(0, palette), dts),
        pack_segment(pts, SEG_ODS, ods(0, width, height, rle), dts),
        pack_segment(pts, SEG_END, b"", dts),
    ]
    return b"".join(parts), rle


def clear_set(pts, comp, screen=(320, 180), dts=0) -> bytes:
    return b"".join(
        [
            pack_segment(pts, SEG_PCS, pcs(screen[0], screen[1], comp, STATE_NORMAL, 0, []), dts),
            pack_segment(pts, SEG_WDS, b"\x00", dts),
            pack_segment(pts, SEG_END, b"", dts),
        ]
    )


def white_palette():
    return [(1, 255, 128, 128, 255)]


class RleTest(unittest.TestCase):
    def test_rows_and_long_runs(self):
        rows = [
            [1, 1, 2],
            [0] * 70,
            [3] * 70,
        ]
        pixels = decode_rle(encode_rle(rows), 70, 3)
        self.assertEqual(list(pixels[0:3]), [1, 1, 2])
        self.assertEqual(pixels[70:140], bytearray(70))
        self.assertEqual(pixels[140:210], bytearray((3,)) * 70)

    def test_line_wraps_without_end_marker(self):
        # Two single-pixel runs and no EOL. The second pixel starts the next row
        # only after the first row is full, so a 1-pixel-wide image wraps.
        pixels = decode_rle(bytes((1, 2)), 1, 2)
        self.assertEqual(list(pixels), [1, 2])

    def test_neutral_ycbcr_is_white(self):
        self.assertEqual(ycbcr_to_rgb(255, 128, 128), (255, 255, 255))


class SupRoundTripTest(unittest.TestCase):
    def setUp(self):
        show, self.rle = show_set(
            ms_to_ticks(1000),
            1,
            [[1, 1], [1, 0]],
            white_palette(),
            10,
            20,
            dts=ms_to_ticks(1000),
        )
        show2, self.rle2 = show_set(
            ms_to_ticks(3000),
            3,
            [[1]],
            white_palette(),
            4,
            5,
            dts=0,
        )
        self.blob = show + clear_set(ms_to_ticks(2000), 2) + show2 + clear_set(ms_to_ticks(4000), 4)
        self.stream = load_sup(self.blob)

    def test_roundtrip_is_byte_identical(self):
        self.assertEqual(write_sup(self.stream), self.blob)
        self.assertEqual(self.stream.warnings, [])
        self.assertEqual(len(self.stream.captions), 2)
        self.assertEqual(self.stream.captions[0].start_ticks, ms_to_ticks(1000))
        self.assertEqual(self.stream.captions[0].end_ticks, ms_to_ticks(2000))
        self.assertFalse(linked_to_next(self.stream, 0))

    def test_render_white_pixel_and_position(self):
        rendered = render_caption(self.stream.captions[0])
        self.assertEqual((rendered.x, rendered.y, rendered.width, rendered.height), (10, 20, 2, 2))
        self.assertEqual(rendered.rgba[0:4], bytes((255, 255, 255, 255)))
        # Second row, second pixel is palette 0, which was never defined: transparent.
        self.assertEqual(rendered.rgba[12:16], bytes((0, 0, 0, 0)))

    def test_shift_keeps_payloads_and_dts_rules(self):
        clamped = shift_all(self.stream, ms_to_ticks(1000))
        self.assertFalse(clamped)
        self.assertEqual(payload_blobs(self.stream), payload_blobs(load_sup(self.blob)))
        self.assertEqual(self.stream.captions[0].start_ticks, ms_to_ticks(2000))
        written = write_sup(self.stream)
        reloaded = load_sup(written)
        self.assertEqual(reloaded.captions[1].start_ticks, ms_to_ticks(4000))
        # First show was authored with DTS == PTS, so both move. Second show keeps DTS at 0.
        first_dts = self.stream.display_sets[0].segments[0].dts
        second_dts = self.stream.display_sets[2].segments[0].dts
        self.assertEqual(first_dts, ms_to_ticks(2000))
        self.assertEqual(second_dts, 0)
        self.assertIn(self.rle, written)
        self.assertIn(self.rle2, written)

    def test_negative_shift_clamps_and_leaves_zero_dts(self):
        clamped = shift_all(self.stream, delta_ms_to_ticks(-2000))
        self.assertTrue(clamped)
        self.assertEqual(self.stream.captions[0].start_ticks, 0)
        self.assertEqual(self.stream.display_sets[2].segments[0].dts, 0)
        self.assertEqual(payload_blobs(self.stream), payload_blobs(load_sup(self.blob)))

    def test_scale_and_revert(self):
        scale_all(self.stream, 24 / 25)
        self.assertEqual(self.stream.captions[0].start_ticks, int(round(ms_to_ticks(1000) * 24 / 25)))
        self.assertEqual(self.stream.display_sets[2].segments[0].dts, 0)
        revert_all(self.stream)
        self.assertEqual(write_sup(self.stream), self.blob)
        self.assertFalse(self.stream.is_modified())


class TimingEditTest(unittest.TestCase):
    def test_shared_boundary_and_inserted_clear(self):
        first, rle = show_set(ms_to_ticks(1000), 1, [[1, 1]], white_palette(), 0, 0)
        second, _rle2 = show_set(ms_to_ticks(3000), 2, [[1]], white_palette(), 1, 1)
        blob = first + second + clear_set(ms_to_ticks(5000), 3)
        stream = load_sup(blob)
        self.assertTrue(linked_to_next(stream, 0))
        self.assertEqual(stream.captions[0].end_ticks, ms_to_ticks(3000))

        set_caption_times(stream, 1, ms_to_ticks(3500), ms_to_ticks(5000))
        self.assertEqual(stream.captions[0].end_ticks, ms_to_ticks(3500))
        self.assertEqual(stream.captions[1].start_ticks, ms_to_ticks(3500))

        set_caption_times(stream, 0, ms_to_ticks(1000), ms_to_ticks(2000))
        self.assertEqual(stream.captions[0].end_ticks, ms_to_ticks(2000))
        self.assertEqual(stream.captions[1].start_ticks, ms_to_ticks(3500))
        self.assertFalse(linked_to_next(stream, 0))
        written = write_sup(stream)
        self.assertIn(rle, written)
        self.assertEqual(written.count(rle), blob.count(rle))
        reloaded = load_sup(written)
        self.assertEqual(reloaded.captions[0].end_ticks, ms_to_ticks(2000))
        self.assertEqual(render_caption(reloaded.captions[0]).rgba[0], 255)

        with self.assertRaises(TimeEditError):
            set_caption_times(stream, 0, ms_to_ticks(1000), ms_to_ticks(4000))

        revert_all(stream)
        self.assertEqual(write_sup(stream), blob)

    def test_shift_from_caption_keeps_duration(self):
        first, _rle = show_set(ms_to_ticks(1000), 1, [[1]], white_palette(), 0, 0)
        blob = first + clear_set(ms_to_ticks(2000), 2)
        later, _rle2 = show_set(ms_to_ticks(4000), 3, [[1]], white_palette(), 2, 2)
        blob += later + clear_set(ms_to_ticks(4500), 4)
        stream = load_sup(blob)
        shift_from_caption(stream, 1, ms_to_ticks(500))
        self.assertEqual(stream.captions[0].start_ticks, ms_to_ticks(1000))
        self.assertEqual(stream.captions[1].start_ticks, ms_to_ticks(4500))
        self.assertEqual(stream.captions[1].end_ticks, ms_to_ticks(5000))
        with self.assertRaises(TimeEditError):
            shift_from_caption(stream, 1, delta_ms_to_ticks(-5000))

    def test_revert_one_caption_after_global_shift(self):
        first, _rle = show_set(ms_to_ticks(1000), 1, [[1]], white_palette(), 0, 0)
        blob = first + clear_set(ms_to_ticks(2000), 2)
        later, _rle2 = show_set(ms_to_ticks(4000), 3, [[1]], white_palette(), 2, 2)
        blob += later + clear_set(ms_to_ticks(4500), 4)
        stream = load_sup(blob)
        shift_all(stream, ms_to_ticks(1000))
        revert_caption(stream, 0)
        self.assertEqual(stream.captions[0].start_ticks, ms_to_ticks(1000))
        self.assertEqual(stream.captions[0].end_ticks, ms_to_ticks(2000))
        self.assertEqual(stream.captions[1].start_ticks, ms_to_ticks(5000))

    def test_crop_and_two_objects(self):
        rows = [[1, 2, 3, 4]]
        rle = encode_rle(rows)
        palette = [
            (1, 255, 128, 128, 255),
            (2, 0, 128, 128, 255),
            (3, 128, 128, 128, 255),
            (4, 255, 128, 128, 128),
        ]
        objects = [
            {"id": 0, "x": 5, "y": 6, "flags": 0xC0, "crop": (1, 0, 2, 1)},
            {"id": 1, "x": 8, "y": 6, "flags": 0},
        ]
        pcs_payload = pcs(100, 80, 1, STATE_EPOCH_START, 0, objects)
        ods1 = ods(1, 1, 1, encode_rle([[1]]))
        blob = b"".join(
            [
                pack_segment(ms_to_ticks(1000), SEG_PCS, pcs_payload),
                pack_segment(ms_to_ticks(1000), SEG_WDS, wds(5, 6, 4, 1)),
                pack_segment(ms_to_ticks(1000), SEG_PDS, pds(0, palette)),
                pack_segment(ms_to_ticks(1000), SEG_ODS, ods(0, 4, 1, rle)),
                pack_segment(ms_to_ticks(1000), SEG_ODS, ods1),
                pack_segment(ms_to_ticks(1000), SEG_END, b""),
                clear_set(ms_to_ticks(2000), 2, screen=(100, 80)),
            ]
        )
        stream = load_sup(blob)
        caption = stream.captions[0]
        self.assertTrue(caption.forced)
        rendered = render_caption(caption)
        self.assertEqual((rendered.x, rendered.y, rendered.width), (5, 6, 4))
        # Crop keeps colors 2 and 3, then a one-pixel gap, then object 1's white.
        self.assertEqual(rendered.rgba[3], 255)  # color 2 is opaque black
        self.assertEqual(rendered.rgba[0:3], bytes(ycbcr_to_rgb(0, 128, 128)))
        self.assertEqual(rendered.rgba[4:8][3], 255)
        self.assertEqual(rendered.rgba[8:12][3], 0)
        self.assertEqual(rendered.rgba[12:16], bytes((255, 255, 255, 255)))

    def test_split_ods_and_object_reused_after_clear(self):
        rows = [[1] * 40]
        rle = encode_rle(rows)
        split = 6
        data_length = len(rle) + 4
        first = (
            struct.pack(">HBB", 0, 0, 0x80)
            + data_length.to_bytes(3, "big")
            + struct.pack(">HH", 40, 1)
            + rle[:split]
        )
        second = struct.pack(">HBB", 0, 0, 0x40) + rle[split:]
        palette = pds(0, white_palette())
        show = b"".join(
            [
                pack_segment(ms_to_ticks(1000), SEG_PCS, pcs(320, 180, 1, STATE_EPOCH_START, 0, [{"id": 0, "x": 1, "y": 2}])),
                pack_segment(ms_to_ticks(1000), SEG_PDS, palette),
                pack_segment(ms_to_ticks(1000), SEG_ODS, first),
                pack_segment(ms_to_ticks(1000), SEG_ODS, second),
                pack_segment(ms_to_ticks(1000), SEG_END, b""),
            ]
        )
        again = b"".join(
            [
                pack_segment(
                    ms_to_ticks(3000),
                    SEG_PCS,
                    pcs(320, 180, 2, STATE_ACQUISITION, 0, [{"id": 0, "x": 3, "y": 4}]),
                ),
                pack_segment(ms_to_ticks(3000), SEG_END, b""),
            ]
        )
        blob = show + clear_set(ms_to_ticks(2000), 9) + again + clear_set(ms_to_ticks(3500), 10)
        stream = load_sup(blob)
        self.assertEqual(len(stream.captions), 2)
        first_image = render_caption(stream.captions[0])
        second_image = render_caption(stream.captions[1])
        self.assertEqual(first_image.width, 40)
        self.assertEqual(second_image.width, 40)
        self.assertEqual((second_image.x, second_image.y), (3, 4))
        self.assertEqual(first_image.rgba[0:4], second_image.rgba[0:4])


class ParseTest(unittest.TestCase):
    def test_time_text(self):
        self.assertEqual(parse_time_to_ticks("00:00:01.500"), ms_to_ticks(1500))
        self.assertEqual(parse_time_to_ticks("1,5"), ms_to_ticks(1500))
        self.assertEqual(parse_time_to_ticks("1500ms"), ms_to_ticks(1500))
        self.assertEqual(parse_time_to_ticks("1:02.5"), ms_to_ticks(62500))
        self.assertEqual(parse_time_to_ticks("-1"), 0)
        self.assertEqual(format_time(ms_to_ticks(1500)), "00:00:01.500")
        odd = ms_to_ticks(1000) + 40
        self.assertTrue(same_displayed_time(odd, format_time(odd)))
        with self.assertRaises(SupError):
            parse_time_to_ticks("nope")

    def test_rejects_non_pgs(self):
        with self.assertRaises(SupError):
            load_sup(b"SUP!")

    def test_error_text_follows_language(self):
        from sup_i18n import set_language

        set_language("en")
        try:
            with self.assertRaises(SupError) as caught:
                load_sup(b"SUP!")
            self.assertIn("not a Blu-ray", str(caught.exception))
            with self.assertRaises(SupError) as bad_time:
                parse_time_to_ticks("nope")
            self.assertIn("hours:minutes", str(bad_time.exception))
        finally:
            set_language("zh")
        with self.assertRaises(SupError) as caught:
            load_sup(b"SUP!")
        self.assertIn("不是 Blu-ray", str(caught.exception))

    def test_unchanged_apply_keeps_sub_millisecond_ticks(self):
        show, _rle = show_set(90_040, 1, [[1]], white_palette(), 0, 0, dts=0)
        blob = show + clear_set(180_000, 2)
        stream = load_sup(blob)
        set_caption_times(stream, 0, 90_040, 180_000)
        self.assertEqual(write_sup(stream), blob)


if __name__ == "__main__":
    unittest.main()
