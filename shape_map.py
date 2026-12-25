"""Карта фигур внутри PNG (чанк shMP): какая фигура видна в каждом пикселе. Формат — docs/shape-map.md."""
from __future__ import annotations

import copy
import functools
import inspect
import json
import struct
import zlib
from pathlib import Path

import numpy as np
from PIL import Image

import registry

CHUNK = b"shMP"
VERSION = 1
MAX_HEADER = 1 << 20
MAX_SIDE = 16384
MAX_SHAPES = 255
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def encode(ids: np.ndarray, kinds: list[str]) -> bytes:
    """Содержимое чанка для карты ids (H, W, uint8); kinds[i] — вид фигуры с номером i + 1."""
    if ids.dtype != np.uint8 or ids.ndim != 2:
        raise ValueError("карта должна быть массивом uint8 (H, W)")
    h, w = ids.shape
    if not (1 <= w <= MAX_SIDE and 1 <= h <= MAX_SIDE):
        raise ValueError(f"недопустимый размер карты {w}x{h}")
    if len(kinds) > MAX_SHAPES:
        raise ValueError(f"в карте не больше {MAX_SHAPES} фигур")
    if int(ids.max()) > len(kinds):
        raise ValueError("в карте есть номер без описания фигуры")
    head = json.dumps({"width": w, "height": h, "shapes": [{"kind": k} for k in kinds],
                       "generator": "PRG"}).encode("utf-8")
    if len(head) > MAX_HEADER:
        raise ValueError("слишком длинный заголовок карты")
    return struct.pack(">BI", VERSION, len(head)) + head + zlib.compress(ids.tobytes(), 6)


def decode(data: bytes, size: tuple[int, int]) -> tuple[np.ndarray, list[str]]:
    """Обратное к encode; size — (ширина, высота) картинки. ValueError, если карта повреждена."""
    if len(data) < 5:
        raise ValueError("чанк слишком короткий")
    version, n = struct.unpack_from(">BI", data)
    if version != VERSION:
        raise ValueError(f"неизвестная версия {version}")
    if n > MAX_HEADER or 5 + n > len(data):
        raise ValueError("неверная длина заголовка")
    try:
        head = json.loads(data[5:5 + n].decode("utf-8"))
    except RecursionError:
        raise ValueError("слишком глубокий заголовок") from None
    if not isinstance(head, dict):
        raise ValueError("заголовок — не объект")
    w, h, shapes = head.get("width"), head.get("height"), head.get("shapes")
    if type(w) is not int or type(h) is not int or not (1 <= w <= MAX_SIDE and 1 <= h <= MAX_SIDE):
        raise ValueError("неверный размер в заголовке")
    if (w, h) != tuple(size):
        raise ValueError("размер карты не совпадает с картинкой")
    if not isinstance(shapes, list) or len(shapes) > MAX_SHAPES:
        raise ValueError("неверный список фигур")
    if not all(isinstance(s, dict) and isinstance(s.get("kind"), str) for s in shapes):
        raise ValueError("неверное описание фигуры")
    unpacker = zlib.decompressobj()
    try:
        raw = unpacker.decompress(data[5 + n:], w * h + 1)  # лишний байт выдаёт слишком длинный поток
    except zlib.error as e:
        raise ValueError(f"поток повреждён: {e}") from None
    if len(raw) != w * h or not unpacker.eof or unpacker.unused_data:
        raise ValueError("неверная длина потока")
    ids = np.frombuffer(raw, np.uint8).reshape(h, w)
    if int(ids.max()) > len(shapes):
        raise ValueError("в карте есть номер без описания фигуры")
    return ids, [s["kind"] for s in shapes]


def read_png(path) -> tuple[np.ndarray, list[str]] | None:
    """Карта (ids, kinds) из файла PNG или None, если её нет или она повреждена."""
    try:
        png = Path(path).read_bytes()
        if not png.startswith(_PNG_SIGNATURE):
            return None
        pos, size = len(_PNG_SIGNATURE), None
        while True:
            length, kind = struct.unpack_from(">I4s", png, pos)
            if kind == b"IDAT":
                return None
            if kind in (b"IHDR", CHUNK):
                data = png[pos + 8:pos + 8 + length]
                (crc,) = struct.unpack_from(">I", png, pos + 8 + length)
                if zlib.crc32(kind + data) != crc:
                    return None
                if kind == CHUNK:
                    return decode(data, size) if size else None
                size = struct.unpack_from(">II", data)
            pos += 12 + length
    except (OSError, ValueError, struct.error):
        return None


def _keeps_error(fn):
    """Сбой карты не должен мешать генерации: первая ошибка запоминается, дальше карта не строится."""
    @functools.wraps(fn)
    def safe(self, *args):
        if self._error is None:
            try:
                fn(self, *args)
            except Exception as e:  # noqa: BLE001 — внутри может быть код любого плагина
                self._error = e
    return safe


class ShapeTracker:
    """Собирает карту фигур во время generate(cfg, seed, tracker); encode отдаёт готовый чанк."""

    def __init__(self):
        self._ids: np.ndarray | None = None
        self._kinds: list[str] = []
        self._error: Exception | None = None

    @_keeps_error
    def start(self, size: tuple[int, int], masks: list) -> None:
        """masks — [(Mask, вид фигуры)] от задних к передним."""
        extra = max(len(masks) - MAX_SHAPES, 0)  # самые дальние лишние фигуры делят номер 1
        canvas = Image.new("L", size, 0)
        half = [0] * 128 + [255] * 128
        for i, (mask, _) in enumerate(masks, 1):
            canvas.paste(max(i - extra, 1), (mask.x, mask.y), mask.img.point(half))
        kinds = [kind for _, kind in masks]
        self._kinds = ["mixed"] + kinds[extra + 1:] if extra else kinds
        self._ids = np.asarray(canvas)

    @_keeps_error
    def move(self, effect: registry.EffectInfo, rng, unit: float, params: dict) -> None:
        """Двигает карту так же, как effect сейчас сдвинет картинку; сам rng не трогает."""
        if effect.move_ids is None:
            return
        defaults = {k: v for k, v in registry.effect_params(effect.name).items() if v is not inspect.Parameter.empty}
        self._ids = effect.move_ids(self._ids, copy.deepcopy(rng), unit, **{**defaults, **params})

    def encode(self, size: tuple[int, int]) -> bytes:
        """Содержимое чанка для готовой картинки размера size; исключение, если карта не получилась."""
        if self._error is not None:
            raise self._error
        if self._ids is None or self._ids.shape != (size[1], size[0]):
            raise ValueError("размер карты фигур не совпадает с картинкой")
        return encode(self._ids, self._kinds)
