"""Blu-ray PGS (SUP) reader and lossless timing editor.

A .sup file is a sequence of segments. Each segment is a 13-byte header
(PG, PTS, DTS, type, size) plus a payload. Subtitle bitmaps live in ODS
payloads as run-length data. This module never rewrites those payloads.
Saving copies every payload byte and only replaces the PTS and DTS fields.

Times are 90 kHz ticks stored in 32 bits, the same clock BDSup2Sub uses.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from sup_i18n import Note

MAGIC = b"PG"
HEADER_SIZE = 13

SEG_PDS = 0x14
SEG_ODS = 0x15
SEG_PCS = 0x16
SEG_WDS = 0x17
SEG_END = 0x80

STATE_NORMAL = 0x00
STATE_ACQUISITION = 0x40
STATE_EPOCH_START = 0x80
STATE_EPOCH_CONTINUE = 0xC0

TICKS_PER_SECOND = 90_000
TICKS_PER_MS = 90
PTS_MAX = 0xFFFFFFFF

# Full-range BT.709, the conversion BDSup2Sub applies to Blu-ray palettes.
_BT709_CR_R = 1.5747
_BT709_CB_G = 0.1873
_BT709_CR_G = 0.4681
_BT709_CB_B = 1.8556

_MAX_OBJECT_EDGE = 4096


class SupError(Exception):
    """The file is not a readable Blu-ray SUP, or a time edit is not allowed."""

    def __init__(self, key: str, **values: object) -> None:
        self.key = key
        self.values = values
        super().__init__(key)

    def __str__(self) -> str:
        from sup_i18n import t

        return t(self.key, **self.values)


class TimeEditError(SupError):
    """A requested time change would overlap another subtitle or invert it."""


def clamp_pts(value: int) -> int:
    if value < 0:
        return 0
    if value > PTS_MAX:
        return PTS_MAX
    return int(value)


def ticks_to_ms(ticks: int) -> int:
    return int(round(ticks / TICKS_PER_MS))


def ms_to_ticks(ms: int) -> int:
    return clamp_pts(int(round(ms * TICKS_PER_MS)))


def delta_ms_to_ticks(ms: int) -> int:
    """Signed millisecond offset. Unlike ms_to_ticks, a negative value stays negative."""
    return int(round(ms * TICKS_PER_MS))


def format_time(ticks: int) -> str:
    ms_total = ticks_to_ms(max(0, ticks))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def format_duration(ticks: int) -> str:
    ms_total = ticks_to_ms(max(0, ticks))
    seconds, millis = divmod(ms_total, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}.{millis:03d}"
    return f"{minutes}:{seconds:02d}.{millis:03d}"


def parse_time_to_ticks(text: str) -> int:
    """Parse an absolute time. Colons are h:m:s; a bare number is seconds.

    `ms` suffix means milliseconds. `,` is accepted as the decimal mark.
    """
    raw = text.strip().replace(",", ".")
    if not raw:
        raise SupError("time_empty")
    sign = 1
    if raw[0] in "+-":
        sign = -1 if raw[0] == "-" else 1
        raw = raw[1:].strip()
    if not raw:
        raise SupError("time_empty")

    lower = raw.lower()
    if lower.endswith("ms") and ":" not in raw:
        try:
            millis = float(raw[:-2].strip())
        except ValueError as exc:
            raise SupError("time_bad") from exc
        return clamp_pts(int(round(sign * millis * TICKS_PER_MS)))

    if ":" in raw:
        parts = raw.split(":")
        if len(parts) > 3:
            raise SupError("time_bad_hms")
        try:
            seconds = float(parts[-1])
            minutes = int(parts[-2])
            hours = int(parts[-3]) if len(parts) == 3 else 0
        except ValueError as exc:
            raise SupError("time_bad_hms") from exc
        if minutes < 0 or hours < 0 or seconds < 0:
            raise SupError("time_negative")
        total_ms = ((hours * 60 + minutes) * 60 + seconds) * 1000
        return clamp_pts(int(round(sign * total_ms * TICKS_PER_MS)))

    try:
        seconds = float(raw)
    except ValueError as exc:
        raise SupError("time_bad_hms") from exc
    return clamp_pts(int(round(sign * seconds * 1000 * TICKS_PER_MS)))


def same_displayed_time(ticks: int, text: str) -> bool:
    """True when the text still shows the same millisecond as ticks."""
    try:
        parsed = parse_time_to_ticks(text)
    except SupError:
        return False
    return ticks_to_ms(parsed) == ticks_to_ms(ticks)


def ycbcr_to_rgb(y: int, cr: int, cb: int) -> tuple[int, int, int]:
    cr -= 128
    cb -= 128
    red = round(y + _BT709_CR_R * cr)
    green = round(y - _BT709_CB_G * cb - _BT709_CR_G * cr)
    blue = round(y + _BT709_CB_B * cb)
    return _clip8(red), _clip8(green), _clip8(blue)


def _clip8(value: int) -> int:
    if value < 0:
        return 0
    if value > 255:
        return 255
    return value


@dataclass
class Segment:
    pts: int
    dts: int
    seg_type: int
    payload: bytes
    synthetic: bool = False
    orig_pts: int | None = None
    orig_dts: int | None = None

    def __post_init__(self) -> None:
        if not self.synthetic:
            if self.orig_pts is None:
                self.orig_pts = self.pts
            if self.orig_dts is None:
                self.orig_dts = self.dts


@dataclass
class CompositionObject:
    object_id: int
    window_id: int
    forced: bool
    cropped: bool
    x: int
    y: int
    crop: tuple[int, int, int, int] | None = None


@dataclass
class Pcs:
    width: int
    height: int
    frame_rate: int
    composition_number: int
    state: int
    palette_update: bool
    palette_id: int
    objects: list[CompositionObject]


@dataclass
class DisplaySet:
    segments: list[Segment]
    pcs: Pcs | None = None
    inserted: bool = False

    @property
    def pts(self) -> int:
        for segment in self.segments:
            if segment.seg_type == SEG_PCS:
                return segment.pts
        if self.segments:
            return self.segments[0].pts
        return 0

    def has_ods(self) -> bool:
        return any(segment.seg_type == SEG_ODS for segment in self.segments)


@dataclass
class RenderObject:
    object_id: int
    x: int
    y: int
    forced: bool
    width: int
    height: int
    rle: bytes
    crop: tuple[int, int, int, int] | None = None


@dataclass
class Caption:
    """One visible subtitle, from the display set that shows it until it clears."""

    start_ds: DisplaySet
    owned: list[DisplaySet]
    end_ds: DisplaySet | None
    end_owned: bool
    screen_w: int
    screen_h: int
    forced: bool
    objects: list[RenderObject]
    palette: dict[int, tuple[int, int, int, int]]
    original_end_ds: DisplaySet | None = None
    original_end_owned: bool = False
    inserted: list[DisplaySet] = field(default_factory=list)

    @property
    def start_ticks(self) -> int:
        return self.start_ds.pts

    @property
    def end_ticks(self) -> int:
        if self.end_ds is None:
            return self.start_ticks
        return self.end_ds.pts

    @property
    def duration_ticks(self) -> int:
        return max(0, self.end_ticks - self.start_ticks)


@dataclass(frozen=True)
class RenderedSubtitle:
    rgba: bytes
    width: int
    height: int
    x: int
    y: int
    screen_w: int
    screen_h: int

    @property
    def empty(self) -> bool:
        return self.width <= 0 or self.height <= 0


@dataclass
class SupStream:
    display_sets: list[DisplaySet]
    captions: list[Caption]
    warnings: list[Note] = field(default_factory=list)

    def iter_segments(self):
        for display in self.display_sets:
            yield from display.segments

    def is_modified(self) -> bool:
        for segment in self.iter_segments():
            if segment.synthetic:
                return True
            if segment.pts != segment.orig_pts or segment.dts != segment.orig_dts:
                return True
        return False


def load_sup(data: bytes) -> SupStream:
    if len(data) < HEADER_SIZE or data[:2] != MAGIC:
        raise SupError("not_pgs")
    segments, warnings = _parse_segments(data)
    if not segments:
        raise SupError("no_segments")
    display_sets = _group_display_sets(segments)
    _attach_pcs(display_sets, warnings)
    captions = _build_captions(display_sets, warnings)
    return SupStream(display_sets=display_sets, captions=captions, warnings=warnings)


def write_sup(stream: SupStream) -> bytes:
    out = bytearray()
    for segment in stream.iter_segments():
        payload = segment.payload
        if len(payload) > 0xFFFF:
            raise SupError("segment_too_big")
        out += MAGIC
        out += clamp_pts(segment.pts).to_bytes(4, "big")
        out += clamp_pts(segment.dts).to_bytes(4, "big")
        out.append(segment.seg_type & 0xFF)
        out += len(payload).to_bytes(2, "big")
        out += payload
    return bytes(out)


def payload_blobs(stream: SupStream) -> list[bytes]:
    """Original payloads in order, skipping display sets this editor inserted."""
    blobs: list[bytes] = []
    for display in stream.display_sets:
        if display.inserted:
            continue
        for segment in display.segments:
            blobs.append(segment.payload)
    return blobs


def shift_all(stream: SupStream, delta_ticks: int) -> bool:
    """Shift every display set. Returns True if any timestamp clamped at 0."""
    if delta_ticks == 0:
        return False
    clamped = False
    for display in stream.display_sets:
        if _shift_ds(display, delta_ticks):
            clamped = True
    return clamped


def shift_from_caption(stream: SupStream, index: int, delta_ticks: int) -> bool:
    """Shift this caption and every display set after it. Durations stay put."""
    _require_caption(stream, index)
    if delta_ticks == 0:
        return False
    caption = stream.captions[index]
    if delta_ticks < 0 and index > 0:
        previous = stream.captions[index - 1]
        if _linked(previous, caption):
            if caption.start_ticks + delta_ticks < previous.start_ticks:
                raise TimeEditError("shift_before_prev_start")
        elif caption.start_ticks + delta_ticks < previous.end_ticks:
            raise TimeEditError("shift_overlap_prev")
    clamped = False
    started = False
    for display in stream.display_sets:
        if display is caption.start_ds:
            started = True
        if started and _shift_ds(display, delta_ticks):
            clamped = True
    return clamped


def set_caption_times(stream: SupStream, index: int, new_start: int, new_end: int) -> None:
    """Move one caption. Bitmaps stay byte-for-byte; only timestamps change.

    When this caption's end is the next caption's start (one shared timestamp)
    and the new end is earlier, a clear display set is inserted so the next
    caption can stay where it is. That clear set has no bitmap.
    """
    _require_caption(stream, index)
    new_start = clamp_pts(new_start)
    new_end = clamp_pts(new_end)
    if new_end < new_start:
        raise TimeEditError("end_before_start")

    caption = stream.captions[index]
    old_start = caption.start_ticks
    old_end = caption.end_ticks
    if new_start == old_start and new_end == old_end:
        return

    if index > 0:
        previous = stream.captions[index - 1]
        if _linked(previous, caption):
            if new_start < previous.start_ticks:
                raise TimeEditError("start_before_prev_start")
        elif new_start < previous.end_ticks:
            raise TimeEditError("start_overlap_prev")

    if index + 1 < len(stream.captions):
        nxt = stream.captions[index + 1]
        if new_end > nxt.start_ticks:
            raise TimeEditError("end_overlap_next")

    if not caption.end_owned and new_end != old_end:
        _insert_clear(stream, caption, old_end)

    owned = list(caption.owned)
    if old_end == old_start:
        targets = []
        for display in owned:
            if display is caption.start_ds:
                targets.append(new_start)
            elif caption.end_owned and display is caption.end_ds:
                targets.append(new_end)
            else:
                targets.append(clamp_pts(display.pts + (new_start - old_start)))
    else:
        span_old = old_end - old_start
        span_new = new_end - new_start
        targets = []
        for display in owned:
            if display is caption.start_ds:
                targets.append(new_start)
            elif caption.end_owned and display is caption.end_ds:
                targets.append(new_end)
            else:
                rel = (display.pts - old_start) / span_old
                targets.append(clamp_pts(int(round(new_start + rel * span_new))))

    for display, target in zip(owned, targets):
        _shift_ds(display, target - display.pts)


def scale_all(stream: SupStream, factor: float) -> None:
    if factor <= 0:
        raise TimeEditError("factor_positive")
    if factor == 1:
        return
    for segment in stream.iter_segments():
        segment.pts = clamp_pts(int(round(segment.pts * factor)))
        if segment.dts:
            segment.dts = clamp_pts(int(round(segment.dts * factor)))


def revert_caption(stream: SupStream, index: int) -> None:
    """Put one caption's original segments back to the timestamps from the file."""
    _require_caption(stream, index)
    caption = stream.captions[index]
    restore = [display for display in caption.owned if not display.inserted]
    original_end = caption.original_end_ds
    if (
        original_end is not None
        and caption.original_end_owned
        and all(display is not original_end for display in restore)
    ):
        restore.append(original_end)
    for display in restore:
        _restore_ds(display)
    if caption.inserted:
        _drop_displays(stream, caption.inserted)
        caption.inserted.clear()
        caption.owned = [display for display in caption.owned if not display.inserted]
        caption.end_ds = caption.original_end_ds
        caption.end_owned = caption.original_end_owned


def revert_all(stream: SupStream) -> None:
    inserted = [display for display in stream.display_sets if display.inserted]
    if inserted:
        _drop_displays(stream, inserted)
    for display in stream.display_sets:
        _restore_ds(display)
    for caption in stream.captions:
        caption.inserted.clear()
        caption.owned = [display for display in caption.owned if not display.inserted]
        caption.end_ds = caption.original_end_ds
        caption.end_owned = caption.original_end_owned


def linked_to_next(stream: SupStream, index: int) -> bool:
    if index + 1 >= len(stream.captions):
        return False
    return _linked(stream.captions[index], stream.captions[index + 1])


def linked_to_previous(stream: SupStream, index: int) -> bool:
    if index <= 0:
        return False
    return _linked(stream.captions[index - 1], stream.captions[index])


def render_caption(caption: Caption) -> RenderedSubtitle:
    cached = getattr(caption, "_rendered", None)
    if isinstance(cached, RenderedSubtitle):
        return cached
    rendered = _render_caption(caption)
    caption._rendered = rendered  # type: ignore[attr-defined]
    return rendered


def decode_rle(rle: bytes, width: int, height: int) -> bytearray:
    """Decode a PGS object bitmap into one palette index per pixel.

    A 0x00 byte starts a run. The next flag byte stores the length in the
    low 6 bits, adds a second length byte when bit 6 is set, and reads a
    color when bit 7 is set. A length of 0 ends the line. Runs that fill
    the line exactly may omit that marker; the next run then wraps.
    """
    total = width * height
    pixels = bytearray(total)
    if width <= 0 or height <= 0 or total <= 0:
        return pixels
    index = 0
    length = len(rle)
    x = 0
    y = 0
    while index < length and y < height:
        value = rle[index]
        index += 1
        if value != 0:
            if x >= width:
                x = 0
                y += 1
                if y >= height:
                    break
            pixels[y * width + x] = value
            x += 1
            continue
        if index >= length:
            break
        flags = rle[index]
        index += 1
        run = flags & 0x3F
        if flags & 0x40:
            if index >= length:
                break
            run = (run << 8) | rle[index]
            index += 1
        if flags & 0x80:
            if index >= length:
                break
            color = rle[index]
            index += 1
        else:
            color = 0
        if run == 0:
            y += 1
            x = 0
            continue
        while run > 0 and y < height:
            if x >= width:
                x = 0
                y += 1
                if y >= height:
                    break
            room = width - x
            take = run if run < room else room
            if color:
                start = y * width + x
                pixels[start : start + take] = bytes((color,)) * take
            x += take
            run -= take
    return pixels


def _parse_segments(data: bytes) -> tuple[list[Segment], list[Note]]:
    segments: list[Segment] = []
    warnings: list[Note] = []
    offset = 0
    size = len(data)
    while offset < size:
        if offset + HEADER_SIZE > size:
            warnings.append(Note("tail_short", {"n": size - offset}))
            break
        if data[offset : offset + 2] != MAGIC:
            warnings.append(Note("bad_magic", {"offset": offset}))
            break
        pts = int.from_bytes(data[offset + 2 : offset + 6], "big")
        dts = int.from_bytes(data[offset + 6 : offset + 10], "big")
        seg_type = data[offset + 10]
        payload_size = int.from_bytes(data[offset + 11 : offset + 13], "big")
        payload_at = offset + HEADER_SIZE
        payload_end = payload_at + payload_size
        if payload_end > size:
            warnings.append(Note("truncated", {"offset": offset, "size": payload_size}))
            break
        segments.append(
            Segment(
                pts=pts,
                dts=dts,
                seg_type=seg_type,
                payload=bytes(data[payload_at:payload_end]),
            )
        )
        offset = payload_end
    return segments, warnings


def _group_display_sets(segments: list[Segment]) -> list[DisplaySet]:
    groups: list[DisplaySet] = []
    current: list[Segment] = []
    seen_pcs = False
    for segment in segments:
        if segment.seg_type == SEG_PCS and seen_pcs:
            groups.append(DisplaySet(current))
            current = []
            seen_pcs = False
        current.append(segment)
        if segment.seg_type == SEG_PCS:
            seen_pcs = True
        if segment.seg_type == SEG_END:
            groups.append(DisplaySet(current))
            current = []
            seen_pcs = False
    if current:
        groups.append(DisplaySet(current))
    return groups


def _attach_pcs(display_sets: list[DisplaySet], warnings: list[Note]) -> None:
    for display in display_sets:
        for segment in display.segments:
            if segment.seg_type == SEG_PCS:
                try:
                    display.pcs = _parse_pcs(segment.payload)
                except SupError as exc:
                    warnings.append(Note(exc.key, dict(exc.values)))
                    display.pcs = None
                break


def _parse_pcs(payload: bytes) -> Pcs:
    if len(payload) < 11:
        raise SupError("pcs_short")
    width, height, frame_rate, composition_number = struct.unpack_from(">HHBH", payload, 0)
    state = payload[7]
    palette_update = (payload[8] & 0x80) != 0
    palette_id = payload[9]
    declared = payload[10]
    objects: list[CompositionObject] = []
    cursor = 11
    for _ in range(declared):
        if cursor + 8 > len(payload):
            break
        object_id, window_id, flags, x, y = struct.unpack_from(">HBBHH", payload, cursor)
        cursor += 8
        cropped = (flags & 0x80) != 0
        crop = None
        if cropped:
            if cursor + 8 > len(payload):
                break
            crop = struct.unpack_from(">HHHH", payload, cursor)
            cursor += 8
        objects.append(
            CompositionObject(
                object_id=object_id,
                window_id=window_id,
                forced=(flags & 0x40) != 0,
                cropped=cropped,
                x=x,
                y=y,
                crop=crop,
            )
        )
    return Pcs(
        width=width,
        height=height,
        frame_rate=frame_rate,
        composition_number=composition_number,
        state=state,
        palette_update=palette_update,
        palette_id=palette_id,
        objects=objects,
    )


def _build_captions(display_sets: list[DisplaySet], warnings: list[Note]) -> list[Caption]:
    epoch_rle: dict[int, tuple[int, int, bytes]] = {}
    epoch_palettes: dict[int, dict[int, tuple[int, int, int, int]]] = {}
    captions: list[Caption] = []
    current: Caption | None = None

    for display in display_sets:
        pcs = display.pcs
        if pcs is None:
            continue
        if pcs.state == STATE_EPOCH_START:
            epoch_rle.clear()
            epoch_palettes.clear()
        _apply_pds(display, epoch_palettes)
        _apply_ods(display, epoch_rle)

        if not pcs.objects:
            if current is not None:
                _close_caption(current, display, owned=True)
                captions.append(current)
                current = None
            continue

        start_new = current is None or pcs.state == STATE_EPOCH_START or display.has_ods()
        if start_new:
            if current is not None:
                _close_caption(current, display, owned=False)
                captions.append(current)
            current = _open_caption(display, pcs, epoch_rle, epoch_palettes, warnings)
        else:
            assert current is not None
            current.owned.append(display)
            _refresh_snapshot(current, pcs, epoch_rle, epoch_palettes, warnings)

    if current is not None:
        current.end_ds = None
        current.end_owned = False
        current.original_end_ds = None
        current.original_end_owned = False
        captions.append(current)
        warnings.append(Note("no_clear"))
    return captions


def _open_caption(
    display: DisplaySet,
    pcs: Pcs,
    epoch_rle: dict[int, tuple[int, int, bytes]],
    epoch_palettes: dict[int, dict[int, tuple[int, int, int, int]]],
    warnings: list[Note],
) -> Caption:
    objects, forced = _snapshot_objects(pcs, epoch_rle, warnings)
    return Caption(
        start_ds=display,
        owned=[display],
        end_ds=None,
        end_owned=False,
        screen_w=pcs.width,
        screen_h=pcs.height,
        forced=forced,
        objects=objects,
        palette=dict(epoch_palettes.get(pcs.palette_id, {})),
    )


def _refresh_snapshot(
    caption: Caption,
    pcs: Pcs,
    epoch_rle: dict[int, tuple[int, int, bytes]],
    epoch_palettes: dict[int, dict[int, tuple[int, int, int, int]]],
    warnings: list[Note],
) -> None:
    objects, forced = _snapshot_objects(pcs, epoch_rle, warnings)
    if objects:
        caption.objects = objects
    caption.palette = dict(epoch_palettes.get(pcs.palette_id, caption.palette))
    caption.forced = caption.forced or forced
    caption.screen_w = pcs.width or caption.screen_w
    caption.screen_h = pcs.height or caption.screen_h
    caption._rendered = None  # type: ignore[attr-defined]


def _snapshot_objects(
    pcs: Pcs,
    epoch_rle: dict[int, tuple[int, int, bytes]],
    warnings: list[Note],
) -> tuple[list[RenderObject], bool]:
    objects: list[RenderObject] = []
    forced = False
    for comp in pcs.objects:
        forced = forced or comp.forced
        found = epoch_rle.get(comp.object_id)
        if found is None:
            warnings.append(Note("missing_object", {"object_id": comp.object_id}))
            continue
        width, height, rle = found
        if width <= 0 or height <= 0 or width > _MAX_OBJECT_EDGE or height > _MAX_OBJECT_EDGE:
            warnings.append(Note("bad_size", {"object_id": comp.object_id, "width": width, "height": height}))
            continue
        objects.append(
            RenderObject(
                object_id=comp.object_id,
                x=comp.x,
                y=comp.y,
                forced=comp.forced,
                width=width,
                height=height,
                rle=rle,
                crop=comp.crop if comp.cropped else None,
            )
        )
    return objects, forced


def _close_caption(caption: Caption, display: DisplaySet, owned: bool) -> None:
    caption.end_ds = display
    caption.end_owned = owned
    caption.original_end_ds = display
    caption.original_end_owned = owned
    if owned:
        caption.owned.append(display)


def _apply_pds(display: DisplaySet, palettes: dict[int, dict[int, tuple[int, int, int, int]]]) -> None:
    for segment in display.segments:
        if segment.seg_type != SEG_PDS or len(segment.payload) < 2:
            continue
        palette_id = segment.payload[0]
        entries = palettes.setdefault(palette_id, {})
        data = segment.payload[2:]
        usable = len(data) - (len(data) % 5)
        for offset in range(0, usable, 5):
            index, y, cr, cb, alpha = data[offset : offset + 5]
            entries[index] = (y, cr, cb, alpha)


def _apply_ods(display: DisplaySet, epoch_rle: dict[int, tuple[int, int, bytes]]) -> None:
    pending: dict[int, list] = {}
    for segment in display.segments:
        if segment.seg_type != SEG_ODS or len(segment.payload) < 4:
            continue
        payload = segment.payload
        object_id = int.from_bytes(payload[0:2], "big")
        sequence = payload[3]
        first = (sequence & 0x80) != 0
        if first or object_id not in pending:
            if len(payload) < 11:
                continue
            width = int.from_bytes(payload[7:9], "big")
            height = int.from_bytes(payload[9:11], "big")
            pending[object_id] = [width, height, bytearray(payload[11:])]
        else:
            pending[object_id][2].extend(payload[4:])
    for object_id, (width, height, rle) in pending.items():
        epoch_rle[object_id] = (width, height, bytes(rle))


def _render_caption(caption: Caption) -> RenderedSubtitle:
    pieces: list[tuple[int, int, int, int, bytes]] = []
    for obj in caption.objects:
        try:
            width, height, rgba = _object_rgba(obj, caption.palette)
        except SupError:
            continue
        if width <= 0 or height <= 0:
            continue
        pieces.append((obj.x, obj.y, width, height, rgba))
    if not pieces:
        return RenderedSubtitle(b"", 0, 0, 0, 0, caption.screen_w, caption.screen_h)

    min_x = min(item[0] for item in pieces)
    min_y = min(item[1] for item in pieces)
    max_x = max(item[0] + item[2] for item in pieces)
    max_y = max(item[1] + item[3] for item in pieces)
    box_w = max(1, max_x - min_x)
    box_h = max(1, max_y - min_y)
    canvas = bytearray(box_w * box_h * 4)
    for x, y, width, height, rgba in pieces:
        _blit(canvas, box_w, box_h, x - min_x, y - min_y, rgba, width, height)
    return RenderedSubtitle(
        rgba=bytes(canvas),
        width=box_w,
        height=box_h,
        x=min_x,
        y=min_y,
        screen_w=caption.screen_w,
        screen_h=caption.screen_h,
    )


def _object_rgba(obj: RenderObject, palette: dict[int, tuple[int, int, int, int]]) -> tuple[int, int, int, bytes]:
    indexes = decode_rle(obj.rle, obj.width, obj.height)
    src_w = obj.width
    src_h = obj.height
    origin_x = 0
    origin_y = 0
    out_w = src_w
    out_h = src_h
    if obj.crop is not None:
        crop_x, crop_y, crop_w, crop_h = obj.crop
        if crop_w <= 0 or crop_h <= 0:
            raise SupError("crop_empty")
        if crop_x < 0 or crop_y < 0 or crop_x + crop_w > src_w or crop_y + crop_h > src_h:
            crop_x = min(max(0, crop_x), src_w - 1)
            crop_y = min(max(0, crop_y), src_h - 1)
            crop_w = min(crop_w, src_w - crop_x)
            crop_h = min(crop_h, src_h - crop_y)
        origin_x, origin_y, out_w, out_h = crop_x, crop_y, crop_w, crop_h

    table = [(0, 0, 0, 0)] * 256
    for index, (y, cr, cb, alpha) in palette.items():
        if 0 <= index <= 255:
            red, green, blue = ycbcr_to_rgb(y, cr, cb)
            table[index] = (red, green, blue, alpha)
    rgba = bytearray(out_w * out_h * 4)
    for row in range(out_h):
        for col in range(out_w):
            color_index = indexes[(origin_y + row) * src_w + (origin_x + col)]
            red, green, blue, alpha = table[color_index]
            at = (row * out_w + col) * 4
            rgba[at : at + 4] = bytes((red, green, blue, alpha))
    return out_w, out_h, bytes(rgba)


def _blit(
    canvas: bytearray,
    dest_w: int,
    dest_h: int,
    dest_x: int,
    dest_y: int,
    src: bytes,
    src_w: int,
    src_h: int,
) -> None:
    for row in range(src_h):
        y = dest_y + row
        if y < 0 or y >= dest_h:
            continue
        for col in range(src_w):
            x = dest_x + col
            if x < 0 or x >= dest_w:
                continue
            src_at = (row * src_w + col) * 4
            alpha = src[src_at + 3]
            if alpha == 0:
                continue
            dest_at = (y * dest_w + x) * 4
            if alpha == 255:
                canvas[dest_at : dest_at + 4] = src[src_at : src_at + 4]
                continue
            inv = 255 - alpha
            dest_alpha = canvas[dest_at + 3]
            out_a = alpha + (dest_alpha * inv + 127) // 255
            if out_a == 0:
                continue
            for channel in range(3):
                mixed = src[src_at + channel] * alpha + (canvas[dest_at + channel] * dest_alpha * inv + 127) // 255
                canvas[dest_at + channel] = min(255, mixed // out_a)
            canvas[dest_at + 3] = min(255, out_a)


def _shift_ds(display: DisplaySet, delta: int) -> bool:
    """Shift PTS and a non-zero DTS. A DTS of 0 stays 0, matching common muxers.

    Returns True when a timestamp was clamped to 0 or to the 32-bit ceiling.
    """
    if delta == 0:
        return False
    clamped = False
    for segment in display.segments:
        new_pts = segment.pts + delta
        if new_pts < 0 or new_pts > PTS_MAX:
            clamped = True
        segment.pts = clamp_pts(new_pts)
        if segment.dts:
            new_dts = segment.dts + delta
            if new_dts < 0 or new_dts > PTS_MAX:
                clamped = True
            segment.dts = clamp_pts(new_dts)
    return clamped


def _restore_ds(display: DisplaySet) -> None:
    for segment in display.segments:
        if segment.synthetic or segment.orig_pts is None or segment.orig_dts is None:
            continue
        segment.pts = segment.orig_pts
        segment.dts = segment.orig_dts


def _insert_clear(stream: SupStream, caption: Caption, pts: int) -> None:
    pcs = caption.start_ds.pcs
    if pcs is None:
        raise TimeEditError("no_pcs_for_clear")
    composition_number = (pcs.composition_number + 1) & 0xFFFF
    clear = _make_clear_display(
        width=pcs.width,
        height=pcs.height,
        frame_rate=pcs.frame_rate,
        composition_number=composition_number,
        palette_id=pcs.palette_id,
        pts=pts,
    )
    anchor = caption.owned[-1]
    at = stream.display_sets.index(anchor) + 1
    stream.display_sets.insert(at, clear)
    caption.owned.append(clear)
    caption.end_ds = clear
    caption.end_owned = True
    caption.inserted.append(clear)


def _make_clear_display(
    width: int,
    height: int,
    frame_rate: int,
    composition_number: int,
    palette_id: int,
    pts: int,
) -> DisplaySet:
    pcs_payload = struct.pack(
        ">HHBHBBBB",
        width & 0xFFFF,
        height & 0xFFFF,
        frame_rate & 0xFF,
        composition_number & 0xFFFF,
        STATE_NORMAL,
        0,
        palette_id & 0xFF,
        0,
    )
    segments = [
        Segment(pts, 0, SEG_PCS, pcs_payload, synthetic=True),
        Segment(pts, 0, SEG_WDS, b"\x00", synthetic=True),
        Segment(pts, 0, SEG_END, b"", synthetic=True),
    ]
    display = DisplaySet(segments, inserted=True)
    display.pcs = _parse_pcs(pcs_payload)
    return display


def _drop_displays(stream: SupStream, doomed: list[DisplaySet]) -> None:
    doomed_ids = {id(item) for item in doomed}
    stream.display_sets = [display for display in stream.display_sets if id(display) not in doomed_ids]
    for caption in stream.captions:
        caption.owned = [display for display in caption.owned if id(display) not in doomed_ids]
        if caption.end_ds is not None and id(caption.end_ds) in doomed_ids:
            caption.end_ds = caption.original_end_ds
            caption.end_owned = caption.original_end_owned


def _linked(previous: Caption, nxt: Caption) -> bool:
    return (not previous.end_owned) and previous.end_ds is nxt.start_ds


def _require_caption(stream: SupStream, index: int) -> None:
    if index < 0 or index >= len(stream.captions):
        raise TimeEditError("no_such_caption")
