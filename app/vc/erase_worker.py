"""Erase boxes from every frame of a clip with LaMa (erase.py runs this in a Python that has simple-lama-inpainting
and a CUDA build of torch; the app's own Python may have neither, so this file imports nothing from the app).

usage: python erase_worker.py JOB.json
JOB: {"decode": ffmpeg argv writing rgb24 frames to stdout, "encode": ffmpeg argv reading them from stdin,
      "width", "height": the frame size, "frames": how many are expected,
      "boxes": per frame, a list of [x1, y1, x2, y2] in pixels (the last list holds for any frames past the end)}
Prints "P done total" after each frame; a failure exits 1 with its reason as the last line on stderr.

Each box is erased the way EditP erases text from a picture: LaMa fills it from a crop reaching
max(64, twice the box height) around it, and only the box's own pixels are put back. Where the picture around a
box has hardly changed since the frame before (a locked-off shot), the new fill is blended with the last one, so a
still background does not shimmer.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

STEADY = 4.0  # mean change (0..255) of the crop around a box below which it counts as unchanged
KEEP = 0.65  # share of the last fill kept then
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def fail(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
    sys.exit(1)


def context(box: list, w: int, h: int) -> tuple[int, int, int, int]:
    x1, y1, x2, y2 = box
    ctx = max(64, 2 * (y2 - y1))
    return max(0, x1 - ctx), max(0, y1 - ctx), min(w, x2 + ctx), min(h, y2 + ctx)


def erase(lama, frame: np.ndarray, box: list, last: dict) -> None:
    """Fill box in frame (in place); last carries this box's previous crop and fill between frames."""
    x1, y1, x2, y2 = box
    h, w = frame.shape[:2]
    cx1, cy1, cx2, cy2 = context(box, w, h)
    crop = np.ascontiguousarray(frame[cy1:cy2, cx1:cx2])
    mask = np.zeros(crop.shape[:2], np.uint8)
    mask[y1 - cy1:y2 - cy1, x1 - cx1:x2 - cx1] = 255
    filled = np.asarray(lama(Image.fromarray(crop), Image.fromarray(mask)), dtype=np.float32)
    filled = filled[:crop.shape[0], :crop.shape[1]]
    around = mask == 0
    if last.get("box") == box and around.any():
        change = np.abs(crop.astype(np.float32) - last["crop"]).mean(axis=2)[around].mean()
        if change < STEADY:
            filled = (1 - KEEP) * filled + KEEP * last["fill"]
    last.update(box=box, crop=crop.astype(np.float32), fill=filled)
    fill8 = np.clip(filled + 0.5, 0, 255).astype(np.uint8)
    frame[cy1:cy2, cx1:cx2] = np.where(mask[..., None] > 0, fill8, crop)


def main(path: str) -> None:
    job = json.loads(Path(path).read_text(encoding="utf-8"))
    import torch
    from simple_lama_inpainting import SimpleLama

    lama = SimpleLama(device=torch.device("cuda"))
    w, h, total, boxes = int(job["width"]), int(job["height"]), int(job["frames"]), job["boxes"]
    size = w * h * 3
    dec = subprocess.Popen(job["decode"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, creationflags=NO_WINDOW)
    enc = subprocess.Popen(job["encode"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, creationflags=NO_WINDOW)
    lasts: dict[int, dict] = {}
    done = 0
    try:
        while True:
            buf = dec.stdout.read(size)
            if len(buf) < size:
                break
            frame = np.frombuffer(buf, np.uint8).reshape(h, w, 3).copy()
            for i, box in enumerate(boxes[min(done, len(boxes) - 1)] if boxes else []):
                erase(lama, frame, box, lasts.setdefault(i, {}))
            enc.stdin.write(frame.tobytes())
            done += 1
            print(f"P {done} {max(total, done)}", flush=True)
    except OSError:
        pass  # the encoder stopped taking frames: its exit code below says why
    finally:
        try:
            enc.stdin.close()
        except OSError:
            pass
    if dec.poll() is None:
        dec.kill()
    enc.wait()
    dec.wait()
    if enc.returncode:
        fail(f"影片壓縮失敗（ffmpeg 結束代碼 {enc.returncode}）")
    if done == 0:
        fail(f"沒有讀到任何畫面（ffmpeg 結束代碼 {dec.returncode}）")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        fail("usage: python erase_worker.py JOB.json")
    main(sys.argv[1])
