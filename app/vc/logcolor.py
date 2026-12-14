"""Log footage (CL-01): find which log curve a camera recorded with and turn it back into Rec.709 colour at import.

A camera's log picture looks flat and grey: it keeps the scene's whole brightness range in the code values. At
import the 10-bit source is converted once, before it becomes the 8-bit H.264 the app plays and exports:
code values -> scene linear (the curve's decoding) -> Rec.709 primaries (a matrix from the camera gamut's xy
primaries, all D65) -> a filmic tone curve (ACES fit by Narkowicz, 18% grey near 44%, 90% white near 83%) ->
BT.1886 gamma. The whole chain is baked into a 3D LUT for ffmpeg's lut3d.

The curve formulas and primaries follow the camera makers' white papers as colour-science 0.4.7 implements them
(Sony S-Log2/3, Panasonic V-Log, Canon Log 1/2/3 v1.2, Fujifilm F-Log/F-Log2, Nikon N-Log, DJI D-Log,
ARRI LogC3 EI 800, HLG). Found on its own (source "metadata"): Sony's XML in the file (NonRealTimeMeta,
CaptureGammaEquation) and an HLG transfer tag. Every other camera is named by hand (log=vlog...).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import numpy as np

from .util import AppError

LUT_SIZE = 33
EXPOSURE = 0.6  # scales scene linear before the tone curve: 18% grey lands near 44%, like a camera's 709 LUT
HLG_WHITE = 0.9 / 0.26497  # HLG reference white (75% signal, scene 0.265) to 90% reflectance


def _slog(x: np.ndarray) -> np.ndarray:  # Sony S-Log (v1) on full-range values, out as reflectance
    x = (x * 1023 - 64) / 876
    return np.where(x >= 0.030001222851889303, 10 ** ((x - 0.616596 - 0.03) / 0.432699) - 0.037584,
                    (x - 0.030001222851889303) / 5.0) * 0.9


def _slog2(x: np.ndarray) -> np.ndarray:
    return 219 * _slog(x) / 155


def _slog3(x: np.ndarray) -> np.ndarray:
    cv = x * 1023
    return np.where(cv >= 171.2102946929, 10 ** ((cv - 420) / 261.5) * 0.19 - 0.01,
                    (cv - 95) * 0.01125 / (171.2102946929 - 95))


def _vlog(x: np.ndarray) -> np.ndarray:
    return np.where(x < 0.181, (x - 0.125) / 5.6, 10 ** ((x - 0.598206) / 0.241514) - 0.00873)


def _canon(x: np.ndarray, mid: float, slope: float, div: float) -> np.ndarray:
    d = np.abs(x - mid)
    return np.sign(x - mid) * (10 ** (d / slope) - 1) / div * 0.9


def _clog(x: np.ndarray) -> np.ndarray:
    return _canon(x, 0.12512248, 0.45310179, 10.1596)


def _clog2(x: np.ndarray) -> np.ndarray:
    return _canon(x, 0.092864125, 0.24136077, 87.09937546)


def _clog3(x: np.ndarray) -> np.ndarray:
    return np.select(
        (x < 0.097465473, x <= 0.15277891),
        (-(10 ** ((0.12783901 - x) / 0.36726845) - 1) / 14.98325, (x - 0.12512219) / 1.9754798),
        (10 ** ((x - 0.12240537) / 0.36726845) - 1) / 14.98325) * 0.9


def _flog_curve(a: float, b: float, c: float, d: float, e: float, f: float, cut2: float) -> Callable:
    def decode(x: np.ndarray) -> np.ndarray:
        return np.where(x < cut2, (x - f) / e, 10 ** ((x - d) / c) / a - b / a)
    return decode


def _nlog(x: np.ndarray) -> np.ndarray:
    return np.where(x < 452 / 1023, np.sign(x) * np.abs(x / (650 / 1023)) ** 3 - 0.0075,
                    np.exp((x - 619 / 1023) / (150 / 1023)))


def _dlog(x: np.ndarray) -> np.ndarray:
    return np.where(x <= 0.14, (x - 0.0929) / 6.025, (10 ** (3.89616 * x - 2.27752) - 0.0108) / 0.9892)


def _logc3(x: np.ndarray) -> np.ndarray:  # ALEXA LogC3, SUP 3.x, EI 800, linear scene exposure
    cut, a, b, c, d, e, f = 0.010591, 5.555556, 0.052272, 0.247190, 0.385537, 5.367655, 0.092809
    return np.where(x > e * cut + f, (10 ** ((x - d) / c) - b) / a, (x - f) / e)


def _hlg(x: np.ndarray) -> np.ndarray:
    a, b, c = 0.17883277, 0.28466892, 0.55991073
    x = np.clip(x, 0.0, None)
    return np.where(x <= 0.5, x * x / 3, (np.exp((x - c) / a) + b) / 12) * HLG_WHITE


# key: (label, decoder, default gamut, range of the code values ffmpeg hands over)
# Log curves are defined on code values (S-Log3 18% grey = 420 of 1023), so the picture is read as full range
# whatever its tag says; HLG is a broadcast signal, read as limited (tv) range.
CURVES: dict[str, tuple[str, Callable[[np.ndarray], np.ndarray], str, str]] = {
    "slog2": ("S-Log2", _slog2, "sgamut", "full"),
    "slog3": ("S-Log3", _slog3, "sgamut3cine", "full"),
    "vlog": ("V-Log", _vlog, "vgamut", "full"),
    "clog": ("Canon Log", _clog, "bt709", "full"),
    "clog2": ("Canon Log 2", _clog2, "cinema", "full"),
    "clog3": ("Canon Log 3", _clog3, "cinema", "full"),
    "flog": ("F-Log", _flog_curve(0.555556, 0.009468, 0.344676, 0.790453, 8.735631, 0.092864, 0.100537775223865),
             "fgamut", "full"),
    "flog2": ("F-Log2", _flog_curve(5.555556, 0.064829, 0.245281, 0.384316, 8.799461, 0.092864, 0.100686685370811),
              "fgamut", "full"),
    "nlog": ("N-Log", _nlog, "bt2020", "full"),
    "dlog": ("D-Log", _dlog, "dgamut", "full"),
    "logc3": ("ARRI LogC3", _logc3, "awg3", "full"),
    "hlg": ("HLG", _hlg, "bt2020", "tv"),
}

_BT2020 = ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046))
# key: (label, xy primaries R, G, B); every one has the D65 white point
GAMUTS: dict[str, tuple[str, tuple]] = {
    "sgamut": ("S-Gamut", ((0.73, 0.28), (0.14, 0.855), (0.10, -0.05))),
    "sgamut3": ("S-Gamut3", ((0.73, 0.28), (0.14, 0.855), (0.10, -0.05))),
    "sgamut3cine": ("S-Gamut3.Cine", ((0.766, 0.275), (0.225, 0.800), (0.089, -0.087))),
    "vgamut": ("V-Gamut", ((0.730, 0.280), (0.165, 0.840), (0.100, -0.030))),
    "cinema": ("Cinema Gamut", ((0.74, 0.27), (0.17, 1.14), (0.08, -0.10))),
    "fgamut": ("F-Gamut", _BT2020),
    "bt2020": ("Rec.2020", _BT2020),
    "dgamut": ("D-Gamut", ((0.71, 0.31), (0.21, 0.88), (0.09, -0.08))),
    "awg3": ("ARRI Wide Gamut 3", ((0.684, 0.313), (0.221, 0.848), (0.0861, -0.102))),
    "bt709": ("Rec.709", ((0.64, 0.33), (0.30, 0.60), (0.15, 0.06))),
}
D65 = (0.3127, 0.3290)

# Sony's XML: CaptureGammaEquation and CaptureColorPrimaries values
_SONY_GAMMA = (("s-log3", "slog3"), ("s-log2", "slog2"), ("hlg", "hlg"))
_SONY_PRIMARIES = (("s-gamut3-cine", "sgamut3cine"), ("s-gamut3", "sgamut3"), ("s-gamut", "sgamut"),
                   ("rec2020", "bt2020"), ("rec709", "bt709"))
_CHOICE = re.compile(r"^([a-z0-9]{2,12})(?::([a-z0-9]{2,16}))?$")


def _to_xyz(primaries: tuple) -> np.ndarray:
    """RGB to XYZ for xy primaries with a D65 white."""
    m = np.array([[x / y, 1.0, (1 - x - y) / y] for x, y in primaries]).T
    wx, wy = D65
    white = np.array([wx / wy, 1.0, (1 - wx - wy) / wy])
    return m * np.linalg.solve(m, white)


def gamut_matrix(gamut: str) -> np.ndarray:
    """Linear camera-gamut RGB to linear Rec.709 RGB."""
    return np.linalg.solve(_to_xyz(GAMUTS["bt709"][1]), _to_xyz(GAMUTS[gamut][1]))


def tone(x: np.ndarray) -> np.ndarray:
    """Scene linear (0.18 = grey card) to Rec.709 display code 0..1."""
    x = np.clip(x, 0.0, None) * EXPOSURE
    y = np.clip((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0)
    return y ** (1 / 2.4)


def restore(curve: str, gamut: str, rgb: np.ndarray) -> np.ndarray:
    """Log-encoded RGB (..., 3) in 0..1 to Rec.709 display RGB in 0..1."""
    linear = CURVES[curve][1](rgb)
    return tone(linear @ gamut_matrix(gamut).T)


def build_cube(curve: str, gamut: str, size: int = LUT_SIZE) -> str:
    """The restoration as an Adobe .cube 3D LUT (red changes fastest), like grade.build_cube."""
    axis = np.linspace(0.0, 1.0, size)
    b, g, r = np.meshgrid(axis, axis, axis, indexing="ij")
    out = restore(curve, gamut, np.stack([r, g, b], axis=-1).reshape(-1, 3))
    lines = [f'TITLE "Video Console {CURVES[curve][0]} to Rec.709"', f"LUT_3D_SIZE {size}",
             "DOMAIN_MIN 0 0 0", "DOMAIN_MAX 1 1 1"]
    lines += [f"{v[0]:.6f} {v[1]:.6f} {v[2]:.6f}" for v in out]
    return "\n".join(lines) + "\n"


def video_filter(curve: str, cube_name: str, in_range: str | None = None,
                 size: tuple[int, int] | None = None, scaler: str = "bilinear") -> str:
    """The -vf chain up to RGB after the LUT; the caller adds its own conversion to 4:2:0 BT.709 (media.TO_709).
    cube_name is relative to ffmpeg's working folder, which keeps a drive letter's colon out of the filter.
    in_range overrides the curve's usual range ("full" / "tv") for a file that says which it is.
    size scales the picture down in the same step (with scaler), before the LUT, which then has fewer pixels."""
    matrix = "bt2020" if curve == "hlg" else "bt709"
    rng = in_range or CURVES[curve][3]
    dims = f"w={size[0]}:h={size[1]}:flags={scaler}" if size else "w=trunc(iw/2)*2:h=trunc(ih/2)*2"
    return (f"scale={dims}:in_color_matrix={matrix}:in_range={rng},format=rgb48le,"
            f"lut3d=file={cube_name}:interp=tetrahedral")


def parse_choice(value: object) -> str:
    """The import's log option: "auto" (default), "off", or a curve with an optional gamut ("slog3:sgamut3cine")."""
    text = str(value or "").strip().lower()
    if text in ("", "auto"):
        return "auto"
    if text == "off":
        return "off"
    m = _CHOICE.match(text)
    if not m or m.group(1) not in CURVES or (m.group(2) and m.group(2) not in GAMUTS):
        names = "、".join(CURVES)
        raise AppError(f"Log 格式不正確：{text}（可用 auto、off，或 {names}，色域接在冒號後，例如 slog3:sgamut3cine）")
    return text


def sony_xml(path: Path) -> str:
    """Sony's NonRealTimeMeta XML, which XAVC files keep near the end (some near the start); "" when absent."""
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            head = f.read(2 * 1024 * 1024)
            f.seek(max(0, size - 8 * 1024 * 1024))
            tail = f.read()
    except OSError:
        return ""
    for chunk in (tail, head):
        m = re.search(rb"<NonRealTimeMeta[\s\S]*?</NonRealTimeMeta>", chunk)
        if m:
            return m.group(0).decode("utf-8", "replace")
    return ""


def _xml_value(xml: str, name: str) -> str:
    m = re.search(rf'name="{name}"\s+value="([^"]*)"', xml) or re.search(rf'<{name}[^>]*value="([^"]*)"', xml)
    return m.group(1).lower() if m else ""


def from_metadata(path: Path, probe: dict) -> tuple[str, str] | None:
    """(curve, gamut) the file says it was shot in, or None."""
    xml = sony_xml(path)
    if xml:
        gamma, primaries = _xml_value(xml, "CaptureGammaEquation"), _xml_value(xml, "CaptureColorPrimaries")
        curve = next((c for key, c in _SONY_GAMMA if key in gamma), None)
        if curve:
            gamut = next((g for key, g in _SONY_PRIMARIES if primaries.startswith(key)), CURVES[curve][2])
            return curve, gamut
    if probe.get("transfer") == "arib-std-b67":
        return "hlg", "bt2020"
    return None


def decide(path: Path, probe: dict, choice: str) -> dict | None:
    """What the import does with this video's colour: None for an ordinary picture, else
    {curve, gamut, label, source, restored}. "off" still records a log picture it found, unrestored."""
    if choice not in ("auto", "off"):
        curve, _, gamut = choice.partition(":")
        gamut = gamut or CURVES[curve][2]
        source = "manual"
    else:
        found = from_metadata(path, probe)
        if not found:
            return None
        (curve, gamut), source = found, "metadata"
    label = f"{CURVES[curve][0]} / {GAMUTS[gamut][0]}"
    return {"curve": curve, "gamut": gamut, "label": label, "source": source, "restored": choice != "off"}

