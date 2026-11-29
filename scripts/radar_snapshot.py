#!/usr/bin/env python3
"""ดึงภาพเรดาร์ฝนกรมอุตุฯ (GIF หลายเฟรม) แล้วสรุปฝนที่จุดของผู้ใช้ -> radar.json

ใช้: radar_snapshot.py OUT_DIR
ภาพเรดาร์สกลนคร (800x800): ศูนย์กลาง = เมืองสกลนคร พิกเซล (437,393), วงนอก 240 กม. รัศมี ~364 px
แถบสีด้านซ้ายคือ dBZ (10.5-66.5) ใช้จับคู่สีฝนกับแถบนี้ เวลาของเฟรมอ่านจากข้อความท้ายภาพ (UTC) ด้วย OCR
ตัวแปร: RADAR_URL, RADAR_CX/CY/R_PX/RANGE_KM, RADAR_LAT/LON, SITE_LAT/SITE_LON, RAIN_DBZ
"""
import io, json, math, os, re, sys, time
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

import numpy as np
from PIL import Image, ImageSequence

BKK = timezone(timedelta(hours=7))


def env(k, d):
    v = os.getenv(k)
    return v.strip() if v and v.strip() else d


URL = env("RADAR_URL", "https://weather.tmd.go.th/skn/sknloop.gif")
RLAT, RLON = float(env("RADAR_LAT", "17.16")), float(env("RADAR_LON", "104.15"))
RANGE = float(env("RADAR_RANGE_KM", "240"))
CX, CY, RPX = float(env("RADAR_CX", "437")), float(env("RADAR_CY", "393")), float(env("RADAR_R_PX", "364"))
SLAT, SLON = float(env("SITE_LAT", "17.4105")), float(env("SITE_LON", "104.7783"))
RAIN_DBZ = float(env("RAIN_DBZ", "15"))
PPK = RPX / RANGE
LEG_VALUES = [66.5, 64, 61.5, 59, 56.5, 54, 51.5, 49, 46.5, 44, 41.5, 39, 36.5, 34, 31.5, 29,
              26.5, 24, 21.5, 19, 16.5, 11.5, 10.5]


def fetch(url):
    last = None
    for i in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0 weather-telegram"}), timeout=30) as r:
                return r.read(), dict(r.headers)
        except Exception as e:  # noqa
            last = e
            time.sleep(3 * (i + 1))
    raise SystemExit(f"โหลดภาพไม่สำเร็จ: {url} -> {last}")


def legend(im):
    a = np.asarray(im)
    cols = []
    for k in range(len(LEG_VALUES)):
        y = int(round(20 + 32.8 * k))
        cols.append(a[max(0, y - 4):y + 5, 58:63].reshape(-1, 3).mean(0))
    return np.array(cols)


def dbz_grid(im, leg):
    """พิกเซล -> dBZ (nan ถ้าไม่ใช่สีฝน) โดยหาสีใกล้สุดในแถบสี ตัดแถบสี ท้ายภาพ และนอกวง"""
    a = np.asarray(im).astype(float)
    d = np.linalg.norm(a[:, :, None, :] - leg[None, None, :, :], axis=3)
    idx, dm = d.argmin(2), d.min(2)
    vals = np.array(LEG_VALUES)[idx]
    ok = (dm < 32) & (idx >= 2)  # ข้ามสีขาว/ชมพูอ่อน (ตัวหนังสือ)
    h, w = ok.shape
    yy, xx = np.mgrid[0:h, 0:w]
    ok &= ((xx - CX) ** 2 + (yy - CY) ** 2 <= RPX ** 2) & (xx >= 75) & (yy < 780)
    return np.where(ok, vals, np.nan)


def ocr_time(im):
    try:
        import pytesseract
        c = im.convert("L").crop((100, 782, 700, 800))
        c = c.resize((c.width * 4, c.height * 4))
        m = re.search(r"(\d{4})-(\d\d)-(\d\d)\s+(\d\d):(\d\d):(\d\d)", pytesseract.image_to_string(c, config="--psm 7"))
        if m:
            return datetime(*map(int, m.groups()), tzinfo=timezone.utc)
    except Exception as e:  # noqa
        print("OCR:", e, file=sys.stderr)
    return None


def rate(dbz):  # Marshall-Palmer Z=200R^1.6 -> มม./ชม.
    return (10 ** (dbz / 10) / 200) ** (1 / 1.6)


def label(dbz):
    if dbz < 20: return "เบามาก"
    if dbz < 30: return "เบา"
    if dbz < 40: return "ปานกลาง"
    if dbz < 50: return "หนัก"
    return "หนักมาก"


def disc(g, x, y, r):
    h, w = g.shape
    x0, x1, y0, y1 = max(0, int(x - r)), min(w, int(x + r) + 1), max(0, int(y - r)), min(h, int(y + r) + 1)
    sub = g[y0:y1, x0:x1]
    yy, xx = np.mgrid[y0:y1, x0:x1]
    m = (xx - x) ** 2 + (yy - y) ** 2 <= r * r
    v = sub[m]
    v = v[~np.isnan(v)]
    return float(v.max()) if v.size else None


def motion(g1, g2, dt_min, s=4):
    """เลื่อนของกลุ่มฝนจาก g1 ไป g2 (พิกเซลภาพเต็ม) ด้วย FFT cross-correlation บนหน้ากากฝน"""
    m1 = (~np.isnan(g1))[::s, ::s].astype(float)
    m2 = (~np.isnan(g2))[::s, ::s].astype(float)
    if m1.sum() < 20 or m2.sum() < 20:
        return None
    c = np.fft.ifft2(np.fft.fft2(m2) * np.conj(np.fft.fft2(m1))).real
    h, w = c.shape
    best, bs = -1, (0, 0)
    lim = max(2, int(120 * PPK * dt_min / 60 / s))  # ไม่เกิน 120 กม./ชม.
    for dy in range(-lim, lim + 1):
        for dx in range(-lim, lim + 1):
            v = c[dy % h, dx % w]
            if v > best:
                best, bs = v, (dx, dy)
    q = best / max(1.0, min(m1.sum(), m2.sum()))
    dx, dy = bs[0] * s, bs[1] * s
    return dx, dy, math.hypot(dx, dy) / PPK * 60 / dt_min, q


RADARS = {  # รหัส: (ชื่อ, url, lat, lon ของเรดาร์) ภาพทั้งสองใช้แม่แบบเดียวกัน (800x800 วง 240 กม.)
    "skn": ("สกลนคร", "https://weather.tmd.go.th/skn/sknloop.gif", 17.16, 104.15),
    "kkn": ("ขอนแก่น", "https://weather.tmd.go.th/kkn/kknloop.gif", 16.44, 102.84),
}


def run(tag, name, URL, RLAT, RLON, od):
    data, hdr = fetch(URL)
    gif = Image.open(io.BytesIO(data))
    frames = [f.convert("RGB").copy() for f in ImageSequence.Iterator(gif)]
    times = [ocr_time(f) for f in frames]
    print(f"โหลด {URL}: {len(data)} ไบต์ {len(frames)} เฟรม เวลา(UTC)={[t.strftime('%H:%M') if t else None for t in times]} Last-Modified={hdr.get('Last-Modified')}")
    if all(times):
        order = sorted(range(len(frames)), key=lambda i: times[i])
    else:
        order = list(range(len(frames)))
        base = datetime.now(timezone.utc)
        times = [base - timedelta(minutes=15 * (len(frames) - 1 - i)) for i in range(len(frames))]
    frames = [frames[i] for i in order]
    times = [times[i] for i in order]
    leg = legend(frames[-1])
    grids = [dbz_grid(f, leg) for f in frames]

    dx_km = (SLON - RLON) * 111.32 * math.cos(math.radians(RLAT))
    dy_km = (SLAT - RLAT) * 110.57
    sx, sy = CX + dx_km * PPK, CY - dy_km * PPK
    now_utc = datetime.now(timezone.utc)
    age = (now_utc - times[-1]).total_seconds() / 60
    out = {"frames": len(frames), "site_px": [round(sx), round(sy)], "px_per_km": round(PPK, 3),
           "frame_time": times[-1].astimezone(BKK).isoformat(timespec="minutes"), "age_min": round(age),
           "frame_times": [t.astimezone(BKK).strftime("%H:%M") for t in times]}

    series = [disc(g, sx, sy, 3 * PPK) for g in grids]
    out["dbz_at_site"] = series
    cur = series[-1]
    raining = cur is not None and cur >= RAIN_DBZ
    out["now"] = {"level": 1 if raining else -1, "label": label(cur) if raining else "ไม่มีฝน",
                  "dbz": cur, "mm_per_h": round(rate(cur), 1) if raining else 0}
    if raining:
        k = 0
        while k < len(series) and series[-1 - k] is not None and series[-1 - k] >= RAIN_DBZ:
            k += 1
        step = (times[-1] - times[0]).total_seconds() / 60 / max(1, len(times) - 1)
        out["raining_for_min"] = round((times[-1] - times[-k]).total_seconds() / 60 + step) if k else 0

    # ทิศทางและความเร็ว จากเฟรมล่าสุดเทียบกับเฟรมก่อนหน้า ~30 นาที
    mv = None
    if len(frames) >= 2:
        j = len(frames) - 1
        while j > 0 and (times[-1] - times[j - 1]).total_seconds() < 25 * 60:
            j -= 1
        j = max(0, j - 1) if (times[-1] - times[j]).total_seconds() < 10 * 60 else j
        dt = (times[-1] - times[j]).total_seconds() / 60
        if dt >= 10:
            mv = motion(grids[j], grids[-1], dt)
    if mv:
        dx, dy, kmh, q = mv
        out["motion"] = {"dx_px": dx, "dy_px": dy, "kmh": round(kmh, 1), "quality": round(q, 2),
                         "toward_deg": round((math.degrees(math.atan2(dx, -dy)) + 360) % 360)}
        g = grids[-1]
        if kmh >= 5 and q >= 0.15:
            n = math.hypot(dx, dy)
            ux, uy = dx / n, dy / n

            def echo_at(d):  # ฝนที่ระยะ d กม. ต้นลม (ย้อนทิศที่เคลื่อนที่)
                x, y = sx - ux * d * PPK, sy - uy * d * PPK
                if not (0 <= x < 800 and 0 <= y < 800):
                    return None
                v = disc(g, x, y, 3 * PPK)
                return v is not None and v >= RAIN_DBZ

            if not raining:
                for d in range(0, 150):
                    if echo_at(d):
                        out["eta_km"] = d
                        out["eta_min"] = max(0, round(d / kmh * 60 - age))
                        break
            else:
                gap = 0
                for d in range(0, 200):
                    if echo_at(d) is False:
                        gap += 1
                        if gap >= 3:  # โล่งต่อเนื่อง 3 กม. = ท้ายกลุ่มฝน
                            out["clear_km"] = d - 2
                            out["remaining_min"] = max(0, round((d - 2) / kmh * 60 - age))
                            break
                    else:
                        gap = 0
    if not raining:  # ฝนที่ใกล้ที่สุดรอบจุด
        for r in range(5, 120, 5):
            v = disc(g := grids[-1], sx, sy, r * PPK)
            if v is not None and v >= RAIN_DBZ:
                out["nearest_echo_km"] = r
                break

    res = {**out, "name": name, "source": URL, "site": [SLAT, SLON], "step_min": 15,
           "fetched": now_utc.astimezone(BKK).isoformat(timespec="seconds")}
    frames[-1].save(os.path.join(od, f"last_{tag}.png"))
    print(tag, json.dumps(res, ensure_ascii=False))
    return res


def main():
    od = sys.argv[1] if len(sys.argv) > 1 else "."
    os.makedirs(od, exist_ok=True)
    only = os.getenv("RADAR_URL")
    out = {}
    for tag, (name, url, lat, lon) in RADARS.items():
        try:
            out[tag] = run(tag, name, only or url if tag == "skn" else url, lat, lon, od)
        except SystemExit as e:  # เรดาร์ตัวใดตัวหนึ่งล้มเหลวไม่ให้กระทบอีกตัว
            print(f"ข้าม {tag}: {e}", file=sys.stderr)
    if not out:
        sys.exit("ไม่มีเรดาร์ใดโหลดได้")
    res = {"fetched": datetime.now(BKK).isoformat(timespec="seconds"), "radars": out}
    with open(os.path.join(od, "radar.json"), "w") as f:
        json.dump(res, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
