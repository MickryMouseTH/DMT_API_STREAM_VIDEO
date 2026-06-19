# apistream.py
from fastapi import FastAPI, Query, HTTPException, Request
from fastapi.responses import StreamingResponse, PlainTextResponse
from fastapi.middleware.cors import CORSMiddleware

from datetime import datetime, timedelta
import cv2 as cv
from typing import Generator, Dict, Optional, List, Callable, Tuple
import os, time, uvicorn, sys, re
from urllib.parse import quote
from LogLibrary import Load_Config, Loguru_Logging

# ---------------- App Config ----------------
Program_Name = "DMT_apistream"
Program_Version = "1.1.8"  # OpenCV only — 3-tier search: DC1 -> DC2 -> Plaza

if getattr(sys, 'frozen', False):
    script_dir = os.path.dirname(sys.executable)
else:
    script_dir = os.path.dirname(os.path.abspath(__file__))

default_config = {
  # DC1: NVR กลาง (playback-style URL เหมือน Plaza) — ค้นเป็นชั้นแรก
  "DC1_config": {
    "nvr": "",
    "user": "",
    "password": "",
    "lanes": {
      "AN01": 1,
      "AN02": 2
    }
  },
  # DC2: NVR กลางแบบ UID (recordstream?streamid=...) — ค้นเป็นชั้นที่สอง
  "DC2_nvr_ip": "",
  "DC2_config": {
    "AN01": "86fe8578-....",
    "AN02": "10826ce2-...."
  },
  "api_config": {
    "ipaddress": "0.0.0.0",
    "port": 8000
  },
  # Plaza: NVR แยกต่อเลน (playback-style URL) — ค้นเป็นชั้นสุดท้าย
  "Plaza_config": {
    "BK01": {"nvr": "", "user": "", "password": "", "channel": 1},
    "DD11": {"nvr": "", "user": "", "password": "", "channel": 1}
  },
    "max_stream_seconds": "180",       # ความยาวสตรีมสูงสุดต่อครั้ง (วินาที) ครบแล้วหยุดเอง
    "no_frame_timeout_seconds": "60",  # ไม่มีภาพเข้ามาติดต่อกันเกินกี่วินาทีจะตัดสตรีม (กันค้าง)
    "first_frame_timeout_seconds": "5",# รอเฟรมแรกกี่วินาที ถ้าไม่ได้ภาพ = ชั้นนี้ใช้ไม่ได้ -> ลองชั้นถัดไป
    "log_Level": "DEBUG",
    "Log_Console": 1,
    "log_Backup": 30,
    "Log_Size": "100 MB"
}

config = Load_Config(default_config, Program_Name)
logger = Loguru_Logging(config, Program_Name, Program_Version)


# -------- Helpers for safe config parsing --------
def _to_int(value, default: int) -> int:
    """แปลงค่าเป็น int อย่างปลอดภัย (config อาจส่งมาเป็น str)."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        logger.warning("Invalid int value {!r}; using default {}", value, default)
        return default


# -------- Settings --------
# ความยาวสตรีมสูงสุดต่อครั้ง (วินาที) — ครบเวลาแล้วหยุดเอง
# (รองรับชื่อ key เก่า "duration_seconds" เพื่อ migrate)
DURATION_SECONDS = _to_int(
    config.get("max_stream_seconds", config.get("duration_seconds", 60)), 60
)
# ไม่มีภาพเข้ามาติดต่อกันเกินกี่วินาทีจะตัดสตรีม (กันค้าง)
# (รองรับชื่อ key เก่า "stall_seconds" เพื่อ migrate)
STALL_SECONDS = _to_int(
    config.get("no_frame_timeout_seconds", config.get("stall_seconds", 60)), 60
)
# รอเฟรมแรกหลังเปิด session กี่วินาที — ถ้าไม่ได้ภาพถือว่าชั้นนี้ใช้ไม่ได้ แล้วลองชั้นถัดไป
PROBE_SECONDS = _to_int(config.get("first_frame_timeout_seconds", 5), 5)
logger.debug("Max stream duration (seconds): {}", DURATION_SECONDS)
logger.debug("No-frame timeout (seconds): {}", STALL_SECONDS)
logger.debug("First-frame probe timeout (seconds): {}", PROBE_SECONDS)

# --- API host/port ---
API_CFG: Dict[str, str] = config.get("api_config", {}) or {}
API_HOST = API_CFG.get("ipaddress", "0.0.0.0")
API_PORT = _to_int(API_CFG.get("port", 8000), 8000)

# --- DC1 (ชั้นแรก): NVR กลาง 1 ตัว ใช้ URL playback เหมือน Plaza, map lane -> channel ---
DC1_CFG: Dict[str, object] = config.get("DC1_config") or {}
DC1_NVR: str  = (DC1_CFG.get("nvr") or "")
DC1_USER: str = (DC1_CFG.get("user") or "")
DC1_PASS: str = (DC1_CFG.get("password") or "")
DC1_LANES: Dict[str, object] = {
    str(k).upper(): v for k, v in (DC1_CFG.get("lanes") or {}).items()
}

# --- DC2 (ชั้นสอง): NVR กลางแบบ UID (recordstream?streamid=...) ---
# รองรับ key เก่า (dc_nvr_ip / DC_config) เพื่อ migrate โดยไม่พัง
DC2_NVR_IP: str = (config.get("DC2_nvr_ip") or config.get("dc_nvr_ip") or "")
DC2_MAP_RAW: Dict[str, str] = config.get("DC2_config") or config.get("DC_config") or {}
DC2_MAP: Dict[str, str] = {str(k).upper(): v for k, v in DC2_MAP_RAW.items()}

# --- Plaza (ชั้นสุดท้าย): NVR แยกต่อเลน (lane -> {nvr/user/password/channel}) ---
PLAZA_RAW: Dict[str, dict] = config.get("Plaza_config") or {}
PLAZA_MAP: Dict[str, dict] = {str(k).upper(): v for k, v in PLAZA_RAW.items()}

logger.debug("API host from config: {}", API_HOST)
logger.debug("DC1 NVR: {} | lanes: {}", DC1_NVR, list(DC1_LANES.keys()))
logger.debug("DC2 NVR IP: {} | lanes: {}", DC2_NVR_IP, list(DC2_MAP.keys()))
logger.debug("Plaza lanes: {}", list(PLAZA_MAP.keys()))

# --------- RTSP options (OpenCV/FFmpeg backend) ----------
# ใช้ TCP, ลด latency และตั้ง network timeout
os.environ.setdefault(
    "OPENCV_FFMPEG_CAPTURE_OPTIONS",
    "rtsp_transport;tcp|fflags;discardcorrupt|flags;low_delay|reorder_queue_size;0|max_delay;2000000|stimeout;30000000|rw_timeout;30000000"
)
logger.debug("OPENCV_FFMPEG_CAPTURE_OPTIONS={}", os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS"))

# ---------- FastAPI app ----------
app = FastAPI(title="RTSP Record Stream API (OpenCV only)", debug=True)
app.add_middleware(
    CORSMiddleware,
    # หมายเหตุ: เมื่อ allow_origins=["*"] ห้ามตั้ง allow_credentials=True
    # (เบราว์เซอร์จะปฏิเสธ) — สตรีมนี้ไม่ได้ใช้ cookie/credential อยู่แล้ว
    allow_origins=["*"], allow_credentials=False, allow_methods=["*"], allow_headers=["*"],
)
logger.info("✅ FastAPI app initialized with CORS=*")


# ---------- Helpers: URL builders ----------
def _mask_rtsp(url: str) -> str:
    """ซ่อนรหัสผ่านใน RTSP URL ก่อน log."""
    return re.sub(r"(rtsp://[^:/]+:)([^@]+)(@)", r"\1****\3", url)


def build_playback_urls(host: str, username: str, password: str, channel,
                        start_dt: datetime, duration_sec: int) -> List[str]:
    """
    สร้าง RTSP playback URL แบบ cam/playback (ใช้กับ DC1 และ Plaza)
    - start_dt: เวลาเริ่มแบบ datetime (local)
    - duration_sec: ความยาวคลิป (วินาที)
    """
    channel = _to_int(channel, 1)

    end_dt = start_dt + timedelta(seconds=duration_sec)
    starttime_str = start_dt.strftime("%Y_%m_%d_%H_%M_%S")
    endtime_str   = end_dt.strftime("%Y_%m_%d_%H_%M_%S")

    # เข้ารหัส username/password เผื่อมีอักขระพิเศษ
    # ถ้าไม่มี user (NVR ไม่ต้อง login) ให้ละส่วน credential ออก กัน URL แบบ rtsp://:@host
    if username:
        user_enc = quote(str(username), safe="")
        pass_enc = quote(str(password), safe="")
        auth = f"{user_enc}:{pass_enc}@"
    else:
        auth = ""

    rtsp_url = (
        f"rtsp://{auth}{host}:554/cam/playback?"
        f"channel={channel}&starttime={starttime_str}&endtime={endtime_str}"
    )
    logger.debug("Built playback URL host={} channel={} {}->{}: {}",
                 host, channel, starttime_str, endtime_str, _mask_rtsp(rtsp_url))
    return [rtsp_url]


def build_uid_urls(host: str, uid: str, start: datetime) -> List[str]:
    """สร้าง RTSP URL แบบ recordstream?streamid=... (ใช้กับ DC2)."""
    # NVR ฝั่งนี้ต้องการเวลาแบบ UTC-string โดย shift -7 ชั่วโมงจาก local
    urls = [
        f"rtsp://{host}/recordstream?streamid={uid}"
        f"&playtime={(start - timedelta(hours=7)).strftime('%Y%m%dT%H%M%SZ')}",
    ]
    logger.debug("Built UID URL host={} uid={}: {}", host, uid, urls)
    return urls


# ---------- Source resolvers ----------
# แต่ละ resolver คืน list ของ URL ที่จะลองเปิด, หรือ None ถ้าเลนนี้ไม่มีในชั้นนั้น (ให้ข้ามไปชั้นถัดไป)
def resolve_dc1(lane: str, start_dt: datetime) -> Optional[List[str]]:
    if not DC1_NVR:
        return None
    channel = DC1_LANES.get(lane.upper())
    if channel is None:
        logger.debug("Lane {} not in DC1 lanes", lane)
        return None
    return build_playback_urls(DC1_NVR, DC1_USER, DC1_PASS, channel, start_dt, DURATION_SECONDS)


def resolve_dc2(lane: str, start_dt: datetime) -> Optional[List[str]]:
    if not DC2_NVR_IP:
        return None
    uid = DC2_MAP.get(lane.upper())
    if not uid:
        logger.debug("Lane {} not in DC2 config", lane)
        return None
    return build_uid_urls(DC2_NVR_IP, uid, start_dt)


def resolve_plaza(lane: str, start_dt: datetime) -> Optional[List[str]]:
    entry = PLAZA_MAP.get(lane.upper())
    if not entry:
        logger.debug("Lane {} not in Plaza config", lane)
        return None
    host = entry.get("nvr")
    user = entry.get("user")
    pw   = entry.get("password")
    ch   = entry.get("channel")
    # channel อาจเป็น 0 ได้ จึงเช็ค None แยกจาก falsy
    if not host or not user or not pw or ch is None:
        logger.warning("Incomplete Plaza_config entry for lane={}: {}", lane, entry)
        return None
    return build_playback_urls(host, user, pw, ch, start_dt, DURATION_SECONDS)


# ---------- OpenCV (no-retry per URL) ----------
def open_capture_once(rtsp_url: str):
    """
    เปิด RTSP และ probe เฟรมแรก
    - คืน (cap, first_frame) ถ้าเปิดได้ "และ" อ่านเฟรมแรกได้ภายใน PROBE_SECONDS
    - คืน None ถ้าเปิดไม่ได้ หรือเปิดได้แต่ไม่มีภาพ (ให้ผู้เรียกลองชั้น/URL ถัดไป)
    """
    logger.debug("OpenCV opening: {}", _mask_rtsp(rtsp_url))
    cap = cv.VideoCapture(rtsp_url, cv.CAP_FFMPEG)
    if not cap.isOpened():
        logger.warning("❌ OpenCV failed to open: {}", _mask_rtsp(rtsp_url))
        # ปล่อย handle ที่เปิดไม่สำเร็จเพื่อกัน resource leak
        try:
            cap.release()
        except Exception:
            pass
        return None

    try:
        cap.set(cv.CAP_PROP_BUFFERSIZE, 2)
    except Exception:
        pass

    # probe เฟรมแรก: เปิด session ได้ ไม่ได้แปลว่ามีคลิปในช่วงเวลานั้น
    probe_start = time.monotonic()
    while time.monotonic() - probe_start < PROBE_SECONDS:
        ok, frame = cap.read()
        if ok and frame is not None:
            logger.info("✅ OpenCV connected + first frame OK: {}", _mask_rtsp(rtsp_url))
            return cap, frame
        time.sleep(0.05)

    logger.warning("⚠️ Opened but no frame within {}s; treat as unusable: {}",
                   PROBE_SECONDS, _mask_rtsp(rtsp_url))
    try:
        cap.release()
    except Exception:
        pass
    return None


def gen_frames(vcap: cv.VideoCapture, duration_seconds: int, first_frame=None) -> Generator[bytes, None, None]:
    logger.info("🔁 Start streaming via OpenCV (limit {}s)", duration_seconds)
    start = time.monotonic()
    frames = 0
    last_ok = time.monotonic()
    try:
        # ส่งเฟรมแรกที่ได้จากตอน probe ก่อน เพื่อไม่ให้เสียเฟรม
        if first_frame is not None:
            ok_enc, buf = cv.imencode(".jpg", first_frame)
            if ok_enc:
                frames += 1
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + buf.tobytes() + b"\r\n"
        while True:
            if time.monotonic() - start >= duration_seconds:
                logger.info("⏹️ Auto stop after {}s. Frames sent: {}", duration_seconds, frames)
                break
            ok, frame = vcap.read()
            if not ok:
                if time.monotonic() - last_ok > STALL_SECONDS:
                    logger.error("❌ No frames for >{}s, stopping", STALL_SECONDS)
                    break
                time.sleep(0.1)
                continue
            last_ok = time.monotonic()
            ok_enc, buf = cv.imencode(".jpg", frame)
            if not ok_enc:
                logger.warning("JPEG encode failed; skipping frame")
                continue
            frames += 1
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + buf.tobytes() + b"\r\n"
    except Exception as e:
        logger.exception("OpenCV generator exception: {}", e)
    finally:
        try:
            vcap.release()
            logger.debug("OpenCV capture released")
        except Exception:
            pass


def start_stream_opencv(urls: List[str]) -> Optional[StreamingResponse]:
    """ลองเปิดแต่ละ URL; สำเร็จตัวแรกคืน StreamingResponse, ถ้าไม่ได้เลยคืน None."""
    total = len(urls)
    for idx, u in enumerate(urls, start=1):
        logger.info("▶️ Try {}/{}: {}", idx, total, _mask_rtsp(u))
        result = open_capture_once(u)
        if result is not None:
            cap, first_frame = result
            logger.info("🎥 Streaming: {}", _mask_rtsp(u))
            return StreamingResponse(
                gen_frames(cap, DURATION_SECONDS, first_frame),
                media_type="multipart/x-mixed-replace; boundary=frame",
            )
    logger.error("All attempts failed for provided URLs")
    return None


# ลำดับการค้นหา: DC1 -> DC2 -> Plaza
SEARCH_TIERS: List[Tuple[str, Callable[[str, datetime], Optional[List[str]]]]] = [
    ("DC1", resolve_dc1),
    ("DC2", resolve_dc2),
    ("Plaza", resolve_plaza),
]


# ---------- Routes ----------
@app.get("/video_feed")
def video_feed(
    request: Request,
    lane_name: str = Query(..., description="ชื่อเลน (key ใน DC1/DC2/Plaza config)"),
    playtime: str = Query(..., description="เวลารูปแบบ ddmmyyyyHHMMSS เช่น 16092025111220"),
):
    client = request.client.host if request.client else "unknown"
    logger.info("📥 /video_feed from {} - lane={}, playtime={}", client, lane_name, playtime)

    # parse time (local)
    try:
        dt_start = datetime.strptime(playtime, "%d%m%Y%H%M%S")
    except ValueError:
        logger.error("Invalid playtime format: {}", playtime)
        return PlainTextResponse("Invalid playtime format. Use ddmmyyyyHHMMSS.", status_code=400)

    # ค้นทีละชั้น DC1 -> DC2 -> Plaza, ข้าม error ทุกชนิดแล้วลองชั้นถัดไป
    attempted: List[str] = []   # ชั้นที่มีเลนนี้และได้ลองเปิดสตรีมจริง
    for name, resolver in SEARCH_TIERS:
        try:
            urls = resolver(lane_name, dt_start)
        except Exception as e:
            logger.warning("{} resolver error for lane={}: {} — skip to next", name, lane_name, e)
            continue

        if not urls:
            # เลนนี้ไม่มีในชั้นนี้ (หรือชั้นนี้ไม่ได้ตั้งค่า) — ข้ามไปชั้นถัดไป
            continue

        attempted.append(name)
        try:
            resp = start_stream_opencv(urls)
        except Exception as e:
            logger.warning("{} stream error for lane={}: {} — skip to next", name, lane_name, e)
            continue

        if resp is not None:
            logger.info("🎥 Streaming from {} (lane={})", name, lane_name)
            return resp

        logger.warning("{} could not start stream for lane={} — trying next tier", name, lane_name)

    # หมดทุกชั้นแล้วยังเปิดไม่ได้ -> แจ้ง error แล้วหยุด
    if not attempted:
        logger.error("Lane not found in any source (DC1/DC2/Plaza): {}", lane_name)
        return PlainTextResponse(
            f"Lane not found in any source (DC1/DC2/Plaza): {lane_name}",
            status_code=404,
        )

    logger.error("Could not open video stream for lane={} at {} (tried: {})",
                 lane_name, playtime, ", ".join(attempted))
    return PlainTextResponse(
        f"Could not open video stream for lane={lane_name} (tried: {', '.join(attempted)}).",
        status_code=504,
    )


@app.get("/isalive", response_class=PlainTextResponse)
def isalive():
    logger.debug("isalive check OK")
    return "ok"


# ---------- Run (uvicorn) ----------
if __name__ == "__main__":
    logger.info("🔊 Running on {}:{}", API_HOST, API_PORT)
    uvicorn.run(app, host=API_HOST, port=API_PORT, reload=False)
