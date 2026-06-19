# DMT API Stream Video

RTSP playback streaming API (OpenCV เท่านั้น) สำหรับดึงวิดีโอย้อนหลังจาก NVR หลายแหล่ง
แล้ว stream กลับเป็น MJPEG (`multipart/x-mixed-replace`) ให้ฝั่ง client

- **Program:** `DMT_apistream`
- **Version:** 1.1.8
- **Framework:** FastAPI + Uvicorn + OpenCV (FFmpeg backend)

---

## ภาพรวมการทำงาน

ระบบมีแหล่งวิดีโอ 3 ชั้น และจะ **ค้นหาตามลำดับ DC1 → DC2 → Plaza**
โดย *ข้าม error ทุกชนิด* แล้วลองชั้นถัดไปเรื่อย ๆ ถ้าหมดทุกชั้นยังเปิดไม่ได้
จึงค่อยแจ้ง error แล้วหยุด

| ชั้น | แหล่ง | รูปแบบ URL | Config |
|------|-------|-----------|--------|
| 1 | **DC1** | `cam/playback` (เหมือน Plaza) | NVR กลาง 1 ตัว + map `lane → channel` |
| 2 | **DC2** | `recordstream?streamid=...` (UID) | NVR กลาง 1 ตัว + map `lane → UID` |
| 3 | **Plaza** | `cam/playback` | NVR แยกต่อเลน (`nvr/user/password/channel`) |

### Flow การค้นหา

```
รับ /video_feed?lane_name=..&playtime=..
        │
        ▼
  parse playtime (ddmmyyyyHHMMSS) ──❌──► 400 Invalid format
        │ ok
        ▼
  ┌──────────────────────────────────────────────────────┐
  │ for tier in [DC1, DC2, Plaza]:                        │
  │   urls = resolve(tier, lane)                          │
  │   if urls is None:  # เลนไม่อยู่ในชั้นนี้              │
  │       continue       # ข้ามไปชั้นถัดไป                 │
  │   resp = start_stream(urls)   # เปิด + probe เฟรมแรก   │
  │   if resp: return resp   # ✅ เปิดได้ "และมีภาพจริง"   │
  │   else: continue         # เปิดไม่ได้/ไม่มีภาพ ลองต่อ  │
  └──────────────────────────────────────────────────────┘
        │
        ▼
  ไม่พบเลนในชั้นใดเลย ──► 404 Lane not found in any source
  พบเลนแต่เปิดสตรีมไม่ได้ ──► 504 Could not open video stream
```

**หลักการสำคัญ:** error ใด ๆ ระหว่างทาง (resolver error, config ไม่ครบ, เปิดสตรีมไม่ได้)
จะถูก log ไว้แล้ว *ข้ามไปชั้นถัดไป* — ไม่ทำให้ request ล้มกลางคัน
จะแจ้ง error กลับก็ต่อเมื่อ **ลองครบทุกชั้นแล้ว**

**First-frame probe:** การเปิด RTSP session สำเร็จ (`isOpened()=True`) *ไม่ได้แปลว่า*
มีคลิปบันทึกไว้ในช่วงเวลานั้น ระบบจึง "อ่านเฟรมแรก" ภายใน `first_frame_timeout_seconds`
ก่อนจะ commit สตรีมของชั้นนั้น — ถ้าเปิดได้แต่ไม่มีภาพ จะปิดแล้ว *ลองชั้นถัดไป* ทันที
(เฟรมแรกที่ probe ได้จะถูกส่งต่อให้ client เลย ไม่เสียเฟรม)

---

## API Endpoints

### `GET /video_feed`

สตรีมวิดีโอย้อนหลังของเลนที่ระบุ

| Query param | ชนิด | คำอธิบาย | ตัวอย่าง |
|-------------|------|----------|----------|
| `lane_name` | string | ชื่อเลน (key ใน DC1/DC2/Plaza config) | `AN01` |
| `playtime`  | string | เวลาเริ่ม รูปแบบ `ddmmyyyyHHMMSS` | `16092025111220` |

**Response**
- `200` — MJPEG stream (`multipart/x-mixed-replace; boundary=frame`)
- `400` — รูปแบบ `playtime` ไม่ถูกต้อง
- `404` — ไม่พบเลนในแหล่งใดเลย
- `504` — พบเลนแต่เปิดสตรีมไม่ได้ทุกชั้น

ตัวอย่าง:
```
GET http://<host>:8000/video_feed?lane_name=AN01&playtime=16092025111220
```

### `GET /isalive`

Health check — คืน `ok` (text/plain)

---

## Configuration — `DMT_apistream_config.json`

ถ้าไฟล์ไม่มีอยู่ ระบบจะสร้างให้อัตโนมัติจากค่า default

```jsonc
{
  // ── ชั้น 1: DC1 (NVR กลาง, URL แบบ playback) ──
  "DC1_config": {
    "nvr": "172.30.x.x",          // เว้นว่าง = ปิดใช้ชั้น DC1
    "user": "admin",
    "password": "P@ssw0rd",
    "lanes": {                    // map ชื่อเลน -> channel
      "AN01": 1,
      "AN02": 2
    }
  },

  // ── ชั้น 2: DC2 (NVR กลางแบบ UID) ──
  "DC2_nvr_ip": "172.30.54.15",   // เว้นว่าง = ปิดใช้ชั้น DC2
  "DC2_config": {                 // map ชื่อเลน -> streamid (UID)
    "AN01": "86fe8578-3be5-...",
    "AN02": "10826ce2-9f5f-..."
  },

  "api_config": { "ipaddress": "0.0.0.0", "port": 8000 },

  // ── ชั้น 3: Plaza (NVR แยกต่อเลน) ──
  "Plaza_config": {
    "BK01": { "nvr": "172.30.154.1", "user": "admin", "password": "P@ssw0rd", "channel": 1 },
    "DD11": { "nvr": "172.30.114.1", "user": "admin", "password": "P@ssw0rd", "channel": 1 }
  },

  "max_stream_seconds": "180",        // ความยาวสูงสุดต่อสตรีม (วินาที) ครบแล้วหยุดเอง
  "no_frame_timeout_seconds": "60",   // ไม่มีภาพติดต่อกันเกินนี้ -> ตัดสตรีม (กันค้าง)
  "first_frame_timeout_seconds": "5", // รอเฟรมแรกกี่วินาที ถ้าไม่ได้ภาพ -> ลองชั้นถัดไป
  "log_Level": "DEBUG",
  "Log_Console": 1,
  "log_Backup": 30,
  "Log_Size": "100 MB"
}
```

### หมายเหตุเรื่องเวลา (timezone)
- **DC1 / Plaza** ใช้ `playtime` เป็นเวลา local ตรง ๆ (`%Y_%m_%d_%H_%M_%S`)
- **DC2** ต้องการ UTC-string โดย shift **−7 ชั่วโมง** จาก local แล้วต่อท้าย `Z`
  (`%Y%m%dT%H%M%SZ`) — ตามที่ NVR ฝั่ง UID กำหนด

### Backward compatibility (migrate จากเวอร์ชันเดิม)
เวอร์ชันก่อนใช้ key `dc_nvr_ip` และ `DC_config` สำหรับ DC แบบ UID
โค้ดใหม่ยัง **อ่าน key เก่าได้** ถ้ายังไม่ได้เปลี่ยนชื่อ:

| key เก่า | key ใหม่ |
|----------|----------|
| `dc_nvr_ip` | `DC2_nvr_ip` |
| `DC_config` | `DC2_config` |
| `duration_seconds` | `max_stream_seconds` |
| `stall_seconds` | `no_frame_timeout_seconds` |

แนะนำให้เปลี่ยนเป็น key ใหม่เพื่อความชัดเจน (ชื่อสื่อความหมายตรงตัว)

---

## การรัน

```bash
pip install fastapi uvicorn opencv-python loguru
python apistream.py
```

รันที่ host/port ตาม `api_config` (ดีฟอลต์ `0.0.0.0:8000`)

---

## Log

- เขียนที่ `logs/DMT_apistream_<version>.log`
- หมุนไฟล์เมื่อถึง `Log_Size`, เก็บ `log_Backup` วัน, บีบอัดเป็น `.zip`
- รหัสผ่านใน RTSP URL จะถูก mask (`****`) ก่อน log เสมอ

---

## สรุปการแก้ไขในเวอร์ชัน 1.1.8

1. **เพิ่มแหล่งค้นหาเป็น 3 ชั้น** `DC1 → DC2 → Plaza` (เดิมมีแค่ Plaza → DC)
   พร้อมพฤติกรรม *ข้าม error แล้วลองชั้นถัดไป* จนครบทุกชั้น
2. **DC1** เป็น NVR กลางที่ใช้ URL playback แบบ Plaza (map `lane → channel`)
3. **First-frame probe:** ก่อน commit สตรีมของแต่ละชั้น จะ probe เฟรมแรกภายใน
   `first_frame_timeout_seconds` — "เปิดได้แต่ไม่มีภาพ" จะ fallback ไปชั้นถัดไป
   (เฟรมแรกที่ probe ได้ส่งต่อให้ client ไม่เสียเฟรม)
4. **เปลี่ยนชื่อ key ให้เข้าใจง่าย** (ยังอ่าน key เก่าได้เพื่อ migrate):
   `dc_nvr_ip→DC2_nvr_ip`, `DC_config→DC2_config`,
   `duration_seconds→max_stream_seconds`, `stall_seconds→no_frame_timeout_seconds`
5. **แก้ resource leak:** ปล่อย `VideoCapture` ที่เปิดไม่สำเร็จ / probe ไม่ผ่าน
6. **แก้ CORS:** `allow_credentials=False` เมื่อ `allow_origins=["*"]`
   (ค่าเดิมขัดกันตาม spec เบราว์เซอร์จะปฏิเสธ)
7. **แก้ validation:** Plaza `channel=0` ไม่ถูกตัดทิ้งผิด ๆ (เช็ค `None` แยกจาก falsy)
8. **NVR ไม่มี user/pass:** ละส่วน credential ออกจาก URL (กัน `rtsp://:@host`)
9. **parse config ปลอดภัยขึ้น** ด้วย `_to_int()` กัน config ใส่ค่าผิดชนิดแล้ว crash
10. รวม URL builder ของ DC1/Plaza เป็นฟังก์ชันเดียว (`build_playback_urls`) ลดโค้ดซ้ำ
