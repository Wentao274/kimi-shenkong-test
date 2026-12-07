#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared offline multimodal test assets (PNG images & lightweight MP4 video).
共享离线多模态测试素材生成与加载模块（PNG 测试图与轻量 MP4 视频，纯标准库实现，无外网依赖）。

Generates deterministic, high-contrast PNG test images locally under `app/assets/`
so multimodal capability tests (Kimi K3/K3.1, GLM-5.3-Flash, DeepSeek V4.1 Flash)
have unique, unambiguous ground-truth answers without relying on external image URLs.
"""
from __future__ import annotations

import base64
import io
import math
import os
import shutil
import struct
import wave
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

APP_DIR = Path(__file__).resolve().parent
ASSETS_DIR = APP_DIR / "assets"
LEGACY_VIDEO_SRC = APP_DIR / "kimi_bench" / "assets" / "kimi_k3_video_sample.mp4"

# Minimal crisp 5x7 bitmap font for unambiguous high-contrast OCR glyphs
FONT_5X7: Dict[str, List[str]] = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["01110", "10000", "11110", "10001", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11100", "10010", "10001", "10001", "10001", "10010", "11100"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    ":": ["00000", "00100", "00100", "00000", "00100", "00100", "00000"],
    " ": ["00000", "00000", "00000", "00000", "00000", "00000", "00000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
}


class Canvas:
    """Minimal RGB bitmap canvas encoding straight to uncompressed-filter PNG."""

    def __init__(self, width: int, height: int, bg: Tuple[int, int, int] = (255, 255, 255)):
        self.w = width
        self.h = height
        r, g, b = bg
        self.buf = bytearray([r, g, b] * (width * height))

    def rect(self, x0: int, y0: int, w: int, h: int, color: Tuple[int, int, int]) -> None:
        r, g, b = color
        x1 = max(0, min(self.w, x0 + w))
        y1 = max(0, min(self.h, y0 + h))
        x0 = max(0, x0)
        y0 = max(0, y0)
        row_bytes = bytes([r, g, b]) * max(0, x1 - x0)
        for y in range(y0, y1):
            start = (y * self.w + x0) * 3
            self.buf[start : start + len(row_bytes)] = row_bytes

    def circle(self, cx: int, cy: int, radius: int, color: Tuple[int, int, int]) -> None:
        r, g, b = color
        rr = radius * radius
        for y in range(max(0, cy - radius), min(self.h, cy + radius + 1)):
            dy = y - cy
            for x in range(max(0, cx - radius), min(self.w, cx + radius + 1)):
                dx = x - cx
                if dx * dx + dy * dy <= rr:
                    idx = (y * self.w + x) * 3
                    self.buf[idx : idx + 3] = bytes((r, g, b))

    def triangle(self, cx: int, top_y: int, height: int, half_base: int, color: Tuple[int, int, int]) -> None:
        for dy in range(height):
            y = top_y + dy
            if not (0 <= y < self.h):
                continue
            span = int(half_base * (dy + 1) / max(1, height))
            self.rect(cx - span, y, span * 2 + 1, 1, color)

    def draw_text(self, x: int, y: int, text: str, scale: int, color: Tuple[int, int, int]) -> None:
        cursor = x
        for ch in text.upper():
            glyph = FONT_5X7.get(ch, FONT_5X7[" "])
            for row_i, row in enumerate(glyph):
                for col_i, bit in enumerate(row):
                    if bit == "1":
                        self.rect(cursor + col_i * scale, y + row_i * scale, scale, scale, color)
            cursor += 6 * scale

    def to_png_bytes(self) -> bytes:
        raw = bytearray()
        stride = self.w * 3
        for y in range(self.h):
            raw.append(0)  # PNG filter type 0 (None)
            start = y * stride
            raw.extend(self.buf[start : start + stride])

        def chunk(tag: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(tag + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0)
        idat = zlib.compress(bytes(raw), level=9)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _build_vision_ocr_card() -> bytes:
    """Single-image test card: large crisp 'CODE: 7394' + 3 bright RED squares."""
    c = Canvas(520, 260, bg=(250, 252, 255))
    # Border
    c.rect(0, 0, 520, 8, (30, 64, 175))
    c.rect(0, 252, 520, 8, (30, 64, 175))
    c.rect(0, 0, 8, 260, (30, 64, 175))
    c.rect(512, 0, 8, 260, (30, 64, 175))
    # Top blue banner with crisp white text "CODE: 7394"
    c.rect(24, 24, 472, 92, (29, 78, 216))
    c.draw_text(44, 44, "CODE: 7394", scale=7, color=(255, 255, 255))
    # Bottom area: 3 distinct bright red squares
    red = (220, 38, 38)
    for i in range(3):
        c.rect(72 + i * 140, 148, 86, 86, red)
    return c.to_png_bytes()


def _build_compare_card_a() -> bytes:
    """Multi-image card A: 'ITEM A', price '120', bright GREEN circle cleanly below."""
    c = Canvas(420, 280, bg=(248, 253, 249))
    c.rect(0, 0, 420, 8, (22, 163, 74))
    c.rect(0, 272, 420, 8, (22, 163, 74))
    c.rect(0, 0, 8, 280, (22, 163, 74))
    c.rect(412, 0, 8, 280, (22, 163, 74))
    c.draw_text(36, 28, "ITEM A", scale=7, color=(15, 23, 42))
    c.draw_text(36, 108, "PRICE: 120", scale=5, color=(21, 128, 61))
    c.circle(210, 212, 38, (22, 163, 74))
    return c.to_png_bytes()


def _build_compare_card_b() -> bytes:
    """Multi-image card B: 'ITEM B', price '350', bright RED triangle cleanly below."""
    c = Canvas(420, 280, bg=(254, 248, 248))
    c.rect(0, 0, 420, 8, (220, 38, 38))
    c.rect(0, 272, 420, 8, (220, 38, 38))
    c.rect(0, 0, 8, 280, (220, 38, 38))
    c.rect(412, 0, 8, 280, (220, 38, 38))
    c.draw_text(36, 28, "ITEM B", scale=7, color=(15, 23, 42))
    c.draw_text(36, 108, "PRICE: 350", scale=5, color=(185, 28, 28))
    c.triangle(210, 174, 76, 44, (220, 38, 38))
    return c.to_png_bytes()


def _build_audio_sample_wav() -> bytes:
    """Offline 16kHz 16-bit mono PCM WAV: 3 crisp 880 Hz beeps separated by silence (~2.7s)."""
    sample_rate = 16000
    freq_hz = 880.0
    amplitude = 18000
    # Pattern: (duration_s, is_tone) -> 3 distinct beeps with clean silence gaps
    segments = [
        (0.25, False),
        (0.35, True),
        (0.45, False),
        (0.35, True),
        (0.45, False),
        (0.35, True),
        (0.50, False),
    ]
    fade_samples = int(0.01 * sample_rate)
    samples = bytearray()
    for dur, is_tone in segments:
        n = int(dur * sample_rate)
        if not is_tone:
            samples.extend(b"\x00\x00" * n)
            continue
        for i in range(n):
            env = 1.0
            if i < fade_samples:
                env = i / max(1, fade_samples)
            elif i >= n - fade_samples:
                env = (n - 1 - i) / max(1, fade_samples)
            val = int(amplitude * env * math.sin(2.0 * math.pi * freq_hz * i / sample_rate))
            samples.extend(struct.pack("<h", max(-32768, min(32767, val))))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(samples))
    return buf.getvalue()


GENERATORS = {
    "vision_ocr_card.png": _build_vision_ocr_card,
    "vision_compare_a.png": _build_compare_card_a,
    "vision_compare_b.png": _build_compare_card_b,
    "audio_sample.wav": _build_audio_sample_wav,
}


def ensure_assets(assets_dir: Optional[Path] = None) -> Dict[str, Path]:
    """Ensure all standard offline multimodal assets exist on disk; return filename -> Path."""
    target_dir = Path(assets_dir) if assets_dir else ASSETS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, Path] = {}
    for fname, builder in GENERATORS.items():
        p = target_dir / fname
        if not p.is_file() or p.stat().st_size == 0:
            p.write_bytes(builder())
        paths[fname] = p
    video_dst = target_dir / "video_sample.mp4"
    if not video_dst.is_file() and LEGACY_VIDEO_SRC.is_file():
        shutil.copy2(LEGACY_VIDEO_SRC, video_dst)
    if video_dst.is_file():
        paths["video_sample.mp4"] = video_dst
    elif LEGACY_VIDEO_SRC.is_file():
        paths["video_sample.mp4"] = LEGACY_VIDEO_SRC
    return paths


def resolve_asset_path(name_or_path: str, extra_search_dirs: Optional[List[str]] = None) -> Path:
    """Resolve an asset file by absolute/relative path or canonical asset name."""
    ensure_assets()
    raw = str(name_or_path or "").strip()
    if not raw:
        raise FileNotFoundError("素材路径为空 / Empty multimodal asset path")
    p = Path(raw)
    if p.is_absolute() and p.is_file():
        return p
    candidates: List[Path] = []
    for d in (extra_search_dirs or []):
        if d:
            candidates.append(Path(d) / raw)
            candidates.append(Path(d) / "assets" / p.name)
    candidates.extend([
        ASSETS_DIR / raw,
        ASSETS_DIR / p.name,
        APP_DIR / raw,
        APP_DIR.parent / raw,
        APP_DIR / "kimi_bench" / "assets" / p.name,
    ])
    if p.name == "kimi_k3_video_sample.mp4":
        candidates.append(ASSETS_DIR / "video_sample.mp4")
    if p.name == "video_sample.mp4":
        candidates.append(LEGACY_VIDEO_SRC)
    for c in candidates:
        if c.is_file():
            return c
    raise FileNotFoundError(f"多模态素材文件不存在 / Multimodal asset not found: {raw} (searched: {[str(x) for x in candidates[:6]]})")


def asset_data_url(name_or_path: str, extra_search_dirs: Optional[List[str]] = None) -> str:
    """Read an offline multimodal asset and return a Base64 data URL."""
    path = resolve_asset_path(name_or_path, extra_search_dirs=extra_search_dirs)
    ext = path.suffix.lower()
    mime_map = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".wav": "audio/wav",
        ".mp3": "audio/mp3",
        ".mpeg": "audio/mpeg",
        ".ogg": "audio/ogg",
        ".flac": "audio/flac",
    }
    mime = mime_map.get(ext, "application/octet-stream")
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


if __name__ == "__main__":
    created = ensure_assets()
    for name, path in created.items():
        print(f"OK {name}: {path} ({path.stat().st_size} bytes)")
