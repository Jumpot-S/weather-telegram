#!/usr/bin/env python3
"""ดึงภาพเรดาร์ฝนกรมอุตุฯ (GIF หลายเฟรม) แล้วสรุปฝนที่จุดของผู้ใช้ -> radar.json

ใช้: radar_snapshot.py OUT_DIR
  OUT_DIR/radar.json      ผลสรุป + พาเลตสีที่พบ (ไว้ปรับเทียบ)
  OUT_DIR/last.png        เฟรมล่าสุด   OUT_DIR/first.png เฟรมแรก
ตัวแปร: RADAR_URL, RADAR_LAT/LON (จุดศูนย์กลางเรดาร์), RADAR_RANGE_KM (รัศมีภาพ),
        SITE_LAT/SITE_LON (จุดที่สนใจ), RADAR_STEP_MIN (นาทีต่อเฟรม)
สมมติฐาน (ยังไม่ยืนยันกับภาพจริง): ศูนย์ภาพ = ที่ตั้งเรดาร์ และรัศมีภาพ = RADAR_RANGE_KM
"""
import colorsys, io, json, math, os, sys, time
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

from PIL import Image, ImageSequence

def env(k, d):
    v = os.getenv(k)
    return v.strip() if v and v.strip() else d


URL = env("RADAR_URL", "https://weather.tmd.go.th/skn/sknloop.gif")
RLAT, RLON = float(env("RADAR_LAT", "17.16")), float(env("RADAR_LON", "104.15"))
RANGE = float(env("RADAR_RANGE_KM", "240"))
SLAT, SLON = float(env("SITE_LAT", "17.4105")), float(env("SITE_LON", "104.7783"))
STEP = float(env("RADAR_STEP_MIN", "15"))

# ระดับความแรงจากเฉดสี: (ชื่อ, dBZ โดยประมาณ)
LEVELS = [("เบามาก", 20), ("เบา", 28), ("ปานกลาง", 36), ("หนัก", 44), ("หนักมาก", 50)]


def fetch(url):
    last = None
    for i in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0 weather-telegram"}), timeout=30) as r:
                return r.read()
        except Exception as e:  # noqa
            last = e
            time.sleep(3 * (i + 1))
    raise SystemExit(f"โหลดภาพไม่สำเร็จ: {url} -> {last}")


def level(rgb):
    """คืนระดับ 0-4 ถ้าเป็นสีฝน (อิ่มตัวสูง) ไม่งั้น -1 (พื้นหลัง เส้นแผนที่ ตัวหนังสือ)"""
    r, g, b = (c / 255 for c in rgb)
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if s < 0.45 or v < 0.45:
        return -1
    d = h * 360
    if 170 <= d < 260:  return 0   # ฟ้า/น้ำเงิน
    if 80 <= d < 170:   return 1   # เขียว
    if 45 <= d < 80:    return 2   # เหลือง
    if 20 <= d < 45:    return 3   # ส้ม
    if d >= 290 or d < 20: return 4  # แดง/ม่วง
    return -1


def rate(dbz):  # Marshall-Palmer Z=200R^1.6 -> มม./ชม.
    return (10 ** (dbz / 10) / 200) ** (1 / 1.6)


def grid(im, step=4):
    w, h = im.size
    px = im.load()
    return [[level(px[x, y][:3]) for x in range(0, w, step)] for y in range(0, h, step)], step


def centre_km(im):
    w, h = im.size
    ppk = (min(w, h) / 2) / RANGE
    dx = (SLON - RLON) * 111.32 * math.cos(math.radians(RLAT))
    dy = (SLAT - RLAT) * 110.57
    return w / 2 + dx * ppk, h / 2 - dy * ppk, ppk


def local(im, cx, cy, ppk, km=10):
    px = im.load()
    best, n, tot = -1, 0, 0
    R = km * ppk
    for y in range(max(0, int(cy - R)), min(im.size[1], int(cy + R) + 1)):
        for x in range(max(0, int(cx - R)), min(im.size[0], int(cx + R) + 1)):
            if (x - cx) ** 2 + (y - cy) ** 2 <= R * R:
                tot += 1
                lv = level(px[x, y][:3])
                if lv >= 0:
                    n += 1
                    best = max(best, lv)
    return best, (n / tot if tot else 0)


def shift(a, b, step, maxs=12):
    """หาการเลื่อน (px) ของกลุ่มฝนจาก a ไป b ด้วยการจับคู่หน้ากากฝน"""
    ha, wa = len(a), len(a[0])
    best, bs = -1, (0, 0)
    for dy in range(-maxs, maxs + 1):
        for dx in range(-maxs, maxs + 1):
            sc = 0
            for y in range(max(0, -dy), min(ha, ha - dy)):
                ra, rb = a[y], b[y + dy]
                for x in range(max(0, -dx), min(wa, wa - dx)):
                    if ra[x] >= 0 and rb[x + dx] >= 0:
                        sc += 1
            if sc > best:
                best, bs = sc, (dx, dy)
    return bs[0] * step, bs[1] * step, best


def analyse(frames):
    im = frames[-1]
    cx, cy, ppk = centre_km(im)
    out = {"frames": len(frames), "size": list(im.size), "site_px": [round(cx), round(cy)],
           "px_per_km": round(ppk, 3), "range_km": RANGE}
    series = []
    for f in frames:
        lv, cov = local(f, cx, cy, ppk)
        series.append(lv)
    out["levels_at_site"] = series
    cur = series[-1]
    out["now"] = {"level": cur, "label": LEVELS[cur][0] if cur >= 0 else "ไม่มีฝน",
                  "mm_per_h": round(rate(LEVELS[cur][1]), 1) if cur >= 0 else 0}
    # ฝนตกต่อเนื่องมากี่นาที (นับเฟรมท้ายสุดที่มีฝน)
    run = 0
    for lv in reversed(series):
        if lv >= 0: run += 1
        else: break
    out["raining_for_min"] = run * STEP if cur >= 0 else 0
    # ทิศ/ความเร็วจากสองเฟรมสุดท้าย
    if len(frames) >= 2:
        g1, st = grid(frames[-2]); g2, _ = grid(frames[-1])
        dx, dy, sc = shift(g1, g2, st)
        kmh = math.hypot(dx, dy) / ppk * (60 / STEP)
        out["motion"] = {"dx_px": dx, "dy_px": dy, "kmh": round(kmh, 1), "match": sc}
        # ฝนที่ต้นลม: เดินย้อนทิศการเคลื่อนที่จากจุดสนใจจนเจอฝน
        if cur < 0 and kmh >= 3 and sc > 30:
            ux, uy = dx / math.hypot(dx, dy), dy / math.hypot(dx, dy)
            px = frames[-1].load()
            hit = None
            for d in range(0, int(120 * ppk), 2):
                x, y = int(cx - ux * d), int(cy - uy * d)
                if 0 <= x < im.size[0] and 0 <= y < im.size[1] and level(px[x, y][:3]) >= 0:
                    hit = d / ppk
                    break
            if hit is not None:
                out["eta_min"] = round(hit / kmh * 60)
                out["eta_km"] = round(hit)
    # พาเลตสีที่พบบ่อย (ไว้ปรับเทียบ)
    small = im.convert("RGB").quantize(24).convert("RGB")
    cols = sorted(small.getcolors(1 << 20), reverse=True)[:24]
    out["palette"] = [{"n": n, "rgb": list(c), "lv": level(c)} for n, c in cols]
    return out


def main():
    od = sys.argv[1] if len(sys.argv) > 1 else "."
    os.makedirs(od, exist_ok=True)
    data = fetch(URL)
    gif = Image.open(io.BytesIO(data))
    frames = [f.convert("RGB").copy() for f in ImageSequence.Iterator(gif)]
    print(f"โหลด {URL}: {len(data)} ไบต์ {gif.size} {len(frames)} เฟรม durations="
          f"{[f.info.get('duration') for f in ImageSequence.Iterator(gif)][:6]}")
    res = analyse(frames)
    res["source"] = URL
    res["site"] = [SLAT, SLON]
    res["fetched"] = datetime.now(timezone(timedelta(hours=7))).isoformat(timespec="seconds")
    res["step_min"] = STEP
    frames[-1].save(os.path.join(od, "last.png"))
    frames[0].save(os.path.join(od, "first.png"))
    with open(os.path.join(od, "radar.json"), "w") as f:
        json.dump(res, f, ensure_ascii=False)
    print(json.dumps({k: v for k, v in res.items() if k != "palette"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
