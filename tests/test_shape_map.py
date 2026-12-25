"""Карта фигур: чанк shMP (docs/shape-map.md), карта рядом с generate, запись в обои."""
import copy
import dataclasses
import json
import struct
import zlib
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

import core
import registry
import shape_map
from core import Config, generate
from patch import Mask

SAMPLES = Path(__file__).parent / "shape_map"
EXPECTED = json.loads((SAMPLES / "expected.json").read_text(encoding="utf-8"))


# ---------- чанк ----------
def upper_edges(ids):
    s = ids.astype(int)
    e = np.zeros(s.shape, bool)
    e[1:] = (s[1:] > 0) & (s[:-1] < s[1:])
    return {(int(x), int(y)) for y, x in np.argwhere(e)}


@pytest.mark.parametrize("name", sorted(EXPECTED["good"]))
def test_good_sample(name):
    want = EXPECTED["good"][name]
    ids, kinds = shape_map.read_png(SAMPLES / name)
    assert ids.shape == (want["height"], want["width"])
    assert kinds == want["kinds"]
    assert ["".join(map(str, row)) for row in ids.tolist()] == want["rows"]
    assert upper_edges(ids) == {tuple(p) for p in want["upper_edges"]}


@pytest.mark.parametrize("name", EXPECTED["bad"])
def test_bad_sample(name):
    assert (SAMPLES / name).exists()
    assert shape_map.read_png(SAMPLES / name) is None


def test_missing_file_has_no_map(tmp_path):
    assert shape_map.read_png(tmp_path / "nothing.png") is None


def some_ids():
    ids = np.zeros((30, 50), np.uint8)
    ids[5:20, 10:40] = 1
    ids[12:28, 30:45] = 2
    return ids


def test_round_trip_through_png(tmp_path):
    info = PngInfo()
    info.add(shape_map.CHUNK, shape_map.encode(some_ids(), ["gear", "капля"]))
    Image.new("RGB", (50, 30)).save(tmp_path / "a.png", pnginfo=info)
    ids, kinds = shape_map.read_png(tmp_path / "a.png")
    assert np.array_equal(ids, some_ids())
    assert kinds == ["gear", "капля"]


@pytest.mark.parametrize("ids, kinds", [
    (some_ids(), ["gear"]),                                      # значение больше числа фигур
    (some_ids().astype(np.int32), ["a", "b"]),                   # не байты
    (some_ids(), ["a"] * 256),                                   # больше 255 фигур
    (np.zeros((1, 16385), np.uint8), []),                        # слишком широкая
    (some_ids(), ["a", "b" * shape_map.MAX_HEADER]),             # слишком длинный заголовок
], ids=["value", "dtype", "count", "width", "header"])
def test_encode_refuses_what_the_format_forbids(ids, kinds):
    with pytest.raises(ValueError):
        shape_map.encode(ids, kinds)


def payload(header, ids=None, tail=b""):
    head = header if isinstance(header, bytes) else json.dumps(header).encode()
    body = zlib.compress((some_ids() if ids is None else ids).tobytes())
    return b"\x01" + struct.pack(">I", len(head)) + head + body + tail


GOOD_HEADER = {"width": 50, "height": 30, "shapes": [{"kind": "a"}, {"kind": "b"}]}


def test_decode_ignores_unknown_keys():
    head = {**GOOD_HEADER, "new": [1], "shapes": [{"kind": "a", "z": 1}, {"kind": "b"}]}
    assert shape_map.decode(payload(head), (50, 30))[1] == ["a", "b"]


@pytest.mark.parametrize("data", [
    b"", b"\x01\x00\x00",
    payload({**GOOD_HEADER, "width": True}), payload({**GOOD_HEADER, "width": 50.0}),
    payload({**GOOD_HEADER, "shapes": None}), payload({**GOOD_HEADER, "shapes": ["a", "b"]}),
    payload({**GOOD_HEADER, "shapes": [{"kind": "a"}] * 256}), payload([]),
    payload(json.dumps(GOOD_HEADER).encode("utf-16")), payload(b"[" * 200_000),
    payload(GOOD_HEADER, tail=b"x"),
], ids=["empty", "short", "bool", "float", "no-shapes", "text-shapes", "256-shapes", "list", "utf-16", "deep", "tail"])
def test_decode_refuses_damaged_data(data):
    with pytest.raises(ValueError):
        shape_map.decode(data, (50, 30))


# ---------- карта рядом с generate ----------
MOVING = ["warp", "ripple", "kaleidoscope", "glitch"]
ALL_MOVING = ",".join(MOVING)


def config(effects="", **kw):
    return Config(**{**dict(size=(640, 360), shapes=(8, 12), effects=registry.parse_effects(effects)), **kw})


def tracked(cfg, seed):
    tracker = shape_map.ShapeTracker()
    img, _ = generate(cfg, seed, tracker)
    ids, kinds = shape_map.decode(tracker.encode(img.size), img.size)
    return img, ids, kinds


@pytest.mark.parametrize("fx", ["", *MOVING, "shadow,glow,outline," + ALL_MOVING + ",grain,vignette,aberration"])
def test_pixels_do_not_depend_on_the_map(fx):
    cfg = config(fx)
    plain, meta = generate(cfg, 5)
    tracker = shape_map.ShapeTracker()
    img, meta2 = generate(cfg, 5, tracker)
    assert img.tobytes() == plain.tobytes()
    assert meta2 == meta
    assert tracker.encode(img.size)


@pytest.fixture
def two_boxes():
    """Две формы с известными масками: большая полупрозрачная слева направо и малая поверх неё."""
    registry.load_plugins()

    @registry.register_shape("_test_big")
    def big(rng, W, H, unit):
        img = Image.new("L", (60, 40), 128)
        img.paste(127, (0, 0, 10, 40))     # меньше половины — не фигура
        return Mask(img, -5, 20)           # выходит за левый край

    @registry.register_shape("_test_small")
    def small(rng, W, H, unit):
        return Mask(Image.new("L", (20, 10), 255), 30, 30)

    yield ("_test_big", "_test_small")
    registry.SHAPES.pop("_test_big")
    registry.SHAPES.pop("_test_small")


def test_ids_go_from_back_to_front_from_half_coverage(two_boxes, monkeypatch):
    monkeypatch.setattr(core, "_pick_shapes", lambda rng, n, allowed: [registry.SHAPES[k] for k in reversed(two_boxes)])
    _, ids, kinds = tracked(config("shadow,glow,outline", size=(100, 80)), 1)
    want = np.zeros((80, 100), np.uint8)
    want[20:60, 5:55] = 1
    want[30:40, 30:50] = 2
    assert kinds == ["_test_big", "_test_small"]
    assert np.array_equal(ids, want)


@pytest.mark.parametrize("count", [255, 256, 300])
def test_many_shapes_share_the_first_id(count, monkeypatch):
    # фигура номер i — квадратик в своей клетке; площади убывают, поэтому порядок известен
    def shape(i):
        def fn(rng, W, H, unit):
            return Mask(Image.new("L", (1, count - i), 255), i, 0)
        return registry.ShapeInfo(f"k{i}", fn, 1.0)

    monkeypatch.setattr(core, "_pick_shapes", lambda rng, n, allowed: [shape(i) for i in range(count)])
    _, ids, kinds = tracked(config(size=(320, 300)), 3)
    rear = count - 254                     # столько самых дальних фигур под номером 1
    assert kinds == (["mixed"] if count > 255 else ["k0"]) + [f"k{i}" for i in range(rear, count)]
    assert ids[0, :count].tolist() == [1] * rear + list(range(2, 256))


def spread(mask, r):
    """Маска, расширенная на r пикселей во все стороны."""
    p = np.pad(mask, r)
    p = np.logical_or.reduce([p[d:d + mask.shape[0]] for d in range(2 * r + 1)])
    return np.logical_or.reduce([p[:, d:d + mask.shape[1]] for d in range(2 * r + 1)])


def far_pixels(ids, want):
    """Пиксели, не нашедшие своего номера в другой карте ближе 2 px (в обе стороны): (все, без волосков).

    Волосок — место тоньше 3 px: при пороге «половина» он может пропасть в одной из карт целиком."""
    far, solid = np.zeros(ids.shape, bool), np.zeros(ids.shape, bool)
    for v in np.union1d(ids, want):
        for a, b in ((ids == v, want == v), (want == v, ids == v)):
            lost = a & ~spread(b, 2)
            far |= lost
            solid |= lost & spread(~spread(~a, 1), 1)
    return int(far.sum()), int(solid.sum())


def true_ids(cfg, seed, monkeypatch):
    """Независимый эталон: настоящий эффект применяется к маске каждой фигуры, порог — половина."""
    masks, calls = [], []
    fill = core.fill_mask
    with monkeypatch.context() as mp:
        mp.setattr(core, "fill_mask", lambda m, *a: masks.append(m) or fill(m, *a))
        for name in {n for n, _ in cfg.effects}:
            info = registry.EFFECTS[name]

            def spy(img, rng, unit, _info=info, **p):
                calls.append((_info, copy.deepcopy(rng), unit, p))
                return _info.fn(img, rng, unit, **p)

            mp.setitem(registry.EFFECTS, name, dataclasses.replace(info, fn=spy))
        generate(cfg, seed)
    want = np.zeros(cfg.size[::-1], np.uint8)
    for i, m in enumerate(masks):
        layer = Image.new("L", cfg.size, 0)
        layer.paste(m.img, (m.x, m.y))
        layer = layer.convert("RGB")
        for info, rng, unit, p in calls:
            extra = {"channel_shift": 0.0} if info.name == "glitch" else {}
            layer = info.fn(layer, copy.deepcopy(rng), unit, **{**p, **extra})
        want[np.asarray(layer)[..., 1] >= 128] = i + 1
    return want


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("fx", [*MOVING, "warp:amount=90:cells=5", "ripple:angle=30:amplitude=25",
                                "kaleidoscope:segments=5:rotation=20:zoom=1.4", "glitch:slices=30", ALL_MOVING])
def test_map_lines_up_with_the_picture(fx, seed, monkeypatch):
    cfg = config(fx)
    _, ids, _ = tracked(cfg, seed)
    _, still, _ = tracked(config(), seed)
    want = true_ids(cfg, seed, monkeypatch)
    assert far_pixels(still, want)[1] > 1000   # без движения карта заметно расходится с картинкой
    hairs, solid = far_pixels(ids, want)
    assert solid == 0
    assert hairs <= ids.size // 5000


# ---------- эффекты плагинов и сбои ----------
@pytest.fixture
def plugin():
    registry.load_plugins()
    added = []

    def add(fn, **kw):
        registry.register_effect("_test_fx", **kw)(fn)
        added.append("_test_fx")

    yield add
    for name in added:
        registry.EFFECTS.pop(name, None)


def test_effect_without_declaration_leaves_the_map_alone(plugin):
    plugin(lambda img, rng, unit: img.transpose(Image.Transpose.FLIP_LEFT_RIGHT))
    assert np.array_equal(tracked(config("_test_fx"), 1)[1], tracked(config(), 1)[1])


def test_move_ids_gets_the_same_rng_and_all_parameters(plugin):
    seen = []

    def shift(img, rng, unit, power=3.0, other=1):
        seen.append(("effect", rng.random(), unit, {"power": power, "other": other}))
        return img

    def move(ids, rng, unit, **params):
        seen.append(("map", rng.random(), unit, params))
        return np.roll(ids, 7, axis=1)

    plugin(shift, move_ids=move)
    ids = tracked(config("_test_fx:other=5"), 1)[1]
    by = {s[0]: s[1:] for s in seen}
    assert by["map"] == by["effect"] and by["map"][2] == {"power": 3.0, "other": 5}
    assert np.array_equal(ids, np.roll(tracked(config(), 1)[1], 7, axis=1))


def test_only_global_effects_can_move_ids():
    with pytest.raises(ValueError):
        registry.register_effect("_test_fx", registry.SCOPE_ELEMENT, move_ids=lambda ids, rng, unit: ids)


def broken(ids, rng, unit, **params):
    raise RuntimeError("сломанный плагин")


@pytest.mark.parametrize("move", [broken, lambda ids, rng, unit: ids[:-1], lambda ids, rng, unit: ids + 200.0],
                         ids=["raises", "wrong size", "wrong type"])
def test_failing_map_does_not_touch_the_picture(move, plugin):
    plugin(lambda img, rng, unit: img, move_ids=move)
    tracker = shape_map.ShapeTracker()
    img, _ = generate(config("_test_fx,grain"), 1, tracker)
    assert img.tobytes() == generate(config("grain"), 1)[0].tobytes()
    with pytest.raises(Exception):
        tracker.encode(img.size)


# ---------- обои ----------
WALLPAPER_CFG = {"palette": "random", "color": None, "hue": None, "scheme": "analogous", "dominance": 0.6,
                 "bg": "auto", "shapes": [5, 8], "effects": "shadow,warp", "variations": False}


@pytest.fixture
def wallpapers(tmp_path, monkeypatch):
    import wallpaper
    monkeypatch.setattr(wallpaper, "OUT_DIR", tmp_path / "wp")
    monkeypatch.setattr(wallpaper, "LOG", tmp_path / "wp.log")
    return lambda: (wallpaper.generate_for_monitors(WALLPAPER_CFG, [("a", 320, 200), ("b", 200, 320)]),
                    (tmp_path / "wp.log"))


def test_every_wallpaper_carries_its_map(wallpapers):
    paths, log = wallpapers()
    for path, size in zip(paths, [(320, 200), (200, 320)]):
        png = path.read_bytes()
        assert png.index(shape_map.CHUNK) < png.index(b"IDAT")
        ids, kinds = shape_map.read_png(path)
        assert ids.shape == size[::-1] and ids.any()
        assert set(kinds) <= set(registry.SHAPES)
        with Image.open(path) as img:
            assert img.size == size
            seed = int(path.stem.split("_s")[1])
            img.load()
        assert path.name.startswith("wp_") and seed >= 0
    assert not log.exists()


def test_wallpaper_is_saved_when_the_map_fails(wallpapers, monkeypatch):
    registry.load_plugins()
    monkeypatch.setitem(registry.EFFECTS, "warp", dataclasses.replace(registry.EFFECTS["warp"], move_ids=broken))
    paths, log = wallpapers()
    for path in paths:
        assert shape_map.read_png(path) is None
        with Image.open(path) as img:
            img.load()
    text = log.read_text(encoding="utf-8")
    assert "карта фигур" in text and "сломанный плагин" in text
