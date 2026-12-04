"""Extract a local image into a reviewable fixed-spacing candle template."""
import argparse
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw


def values(text, size):
    result = [float(x) for x in text.split(",")]
    if len(result) != size:
        raise argparse.ArgumentTypeError(f"Expected {size} comma-separated values")
    return result


def infer_grid(mask):
    counts = mask.sum(axis=0)
    active = np.flatnonzero(counts >= 3)
    groups = np.split(active, np.flatnonzero(np.diff(active) > 1) + 1)
    groups = [g for g in groups if 4 <= len(g) <= mask.shape[1] / 8]
    centers = np.array([(g[0] + g[-1]) / 2 for g in groups])
    if len(centers) < 6:
        raise ValueError("Too few isolated candle bodies. Supply --grid from the image.")
    width = float(np.median([len(g) for g in groups]))
    spans = np.linspace(max(4, width + 0.5), min(3.1 * width, mask.shape[1] / 6), 500)
    if not len(spans) or spans[-1] < spans[0]:
        raise ValueError("Cannot infer spacing. Supply --grid.")
    phase = np.exp(2j * np.pi * centers[:, None] / spans).mean(axis=0)
    i = int(np.argmax(abs(phase)))
    if abs(phase[i]) < 0.55:
        raise ValueError("Unclear regular spacing. Supply --grid and review the overlay.")
    step = spans[i]
    origin = np.angle(phase[i]) * step / (2 * np.pi)
    index = np.rint((centers - origin) / step)
    keep = abs(centers - origin - step * index) < step * 0.18
    step, origin = np.polyfit(index[keep], centers[keep], 1)
    return centers.min(), centers.max(), float(origin), float(step)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--roi", type=lambda s: values(s, 4), help="x0,y0,x1,y1 of price panel")
    parser.add_argument("--grid", type=lambda s: values(s, 3), help="first center x, spacing, count in original pixels")
    parser.add_argument("--colors", default="red-up", choices=["red-up", "green-up"])
    parser.add_argument("--exclude", default="", help="Comma-separated zero-based unclear candle indices")
    parser.add_argument("--ignore-y", type=lambda s: values(s, 2),
                        help="Original pixel range y0,y1 of a horizontal annotation, end exclusive")
    args = parser.parse_args()
    raw = args.image.read_bytes()
    rgb = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if rgb is None:
        raise ValueError("Unreadable image")
    rgb = cv2.cvtColor(rgb, cv2.COLOR_BGR2RGB)
    height, width = rgb.shape[:2]
    x0, y0, x1, y1 = map(int, args.roi or [0, 0, width, height])
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        raise ValueError("ROI must be inside the original image")
    roi = rgb[y0:y1, x0:x1]
    r, g, b = roi.astype(np.int16).transpose(2, 0, 1)
    red = (r-g > 20) & (r-b > 14) & (abs(g-b) < 48)
    green = (g-r > 19) & (g-b > 8)
    weak_red = (r-g > 10) & (r-b > 7) & (abs(g-b) < 35)
    weak_green = (g-r > 10) & (g-b > 5)
    ignore_y = None
    if args.ignore_y:
        top, bottom = map(int, args.ignore_y)
        if not y0 <= top < bottom <= y1:
            parser.error("--ignore-y must fall inside the ROI")
        ignore_y = [top, bottom]
        for mask in (red, green, weak_red, weak_green):
            mask[top-y0:bottom-y0] = False
    strong = red | green
    if args.grid:
        first, step, count = args.grid
        if step <= 2 or count < 6 or count != int(count):
            raise ValueError("Invalid --grid spacing or count")
        centers = first + step * np.arange(int(count))
    else:
        left, right, origin, step = infer_grid(strong)
        centers = x0 + origin + step * np.arange(round((left-origin)/step), round((right-origin)/step)+1)
    excludes = {int(i) for i in args.exclude.split(",") if i.strip()}
    overlay = Image.fromarray(rgb)
    draw = ImageDraw.Draw(overlay)
    rows = []
    for i, center in enumerate(centers):
        col = center - x0
        a = max(0, round(col-step*.39))
        b = min(x1-x0, round(col+step*.39)+1)
        if a >= b:
            raise ValueError(f"Candle {i} falls outside the ROI")
        pr = red[:, a:b].sum()
        pg = green[:, a:b].sum()
        use_red = bool(pr >= pg)
        body_mask = red if use_red else green
        wick_mask = weak_red if use_red else weak_green
        body_rows = body_mask[:, a:b].sum(axis=1)
        peak = body_rows.max()
        body = np.flatnonzero(body_rows >= max(2, peak*.54))
        low_confidence = peak < 4 or i in excludes
        if not len(body):
            body = np.flatnonzero(wick_mask[:, a:b].any(axis=1))
        if not len(body):
            rows.append({"x": float(center), "valid": False, "reason": "no visible colored pixels"})
            continue
        lt, lb = int(body[0]), int(body[-1])
        ca = max(a, round(col-step*.17))
        cb = min(b, round(col+step*.17)+1)
        wick = np.flatnonzero(wick_mask[:, ca:cb].any(axis=1))
        hi = min(lt, int(wick.min())) if len(wick) else lt
        lo = max(lb, int(wick.max())) if len(wick) else lb
        up = use_red == (args.colors == "red-up")
        op, cl = (lb, lt) if up else (lt, lb)
        clipped = a == 0 or b == x1-x0 or lt <= 1 or lb >= y1-y0-2
        reliable = not (low_confidence or clipped)
        record = {"x": float(center), "valid": True, "reliable": reliable,
                  "open": y1-y0-op, "high": y1-y0-hi, "low": y1-y0-lo, "close": y1-y0-cl,
                  "up": up, "high_censored": hi <= 1, "low_censored": lo >= y1-y0-2}
        rows.append(record)
        color = "#235fdb" if reliable else "#d48912"
        draw.rectangle((x0+a,y0+lt,x0+b-1,y0+lb), outline=color, width=1)
        if i % 5 == 0:
            draw.text((x0+a,max(y0,y0+lt-12)),str(i+1),fill=color)
    args.out.mkdir(parents=True, exist_ok=True)
    result = {"image_sha256":hashlib.sha256(raw).hexdigest(),"size":[width,height],
              "roi":[x0,y0,x1,y1],"colors":args.colors,"step":float(step),"bars":rows}
    if ignore_y:
        result["ignored_annotation_y"] = ignore_y
    (args.out/"template.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    overlay.save(args.out/"extraction-overlay.png")
    print(f"{len(rows)} positions, {sum(r.get('reliable', False) for r in rows)} reliable")


if __name__ == "__main__":
    main()
