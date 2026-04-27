"""
=============================================================
 🍽️  Restaurant Food Waste LINE Bot
 ใช้ Google Gemini (Free) + LINE Messaging API
=============================================================
"""

import os
import json
import base64
import sqlite3
import logging
from datetime import date, datetime
from flask import Flask, request, abort
import google.generativeai as genai
from linebot import LineBotApi, WebhookHandler
from linebot.exceptions import InvalidSignatureError
from linebot.models import (
    MessageEvent, ImageMessage, TextMessage, TextSendMessage
)
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv

load_dotenv()

# ─── Logging ───────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
log = logging.getLogger(__name__)

# ─── Config ────────────────────────────────────────────────
LINE_ACCESS_TOKEN = os.environ["69tpES4wG2yQTh6qMyDehd0MUVJGI4KLszjJg/3wzStgUVv65cfp0SgnYWSolrH+WxcyeiF1rLBLjAkF54hO8Qd/lpxbbKfPyM8gRygRzWHjyFejJ6tLYkxF3WafQ7oxyuD26G2Gj27iCPV3e5SsuQdB04t89/1O/w1cDnyilFU="]
LINE_SECRET       = os.environ["06e2fd1de97ae55177ac563dd327ee57"]
GEMINI_API_KEY    = os.environ["AIzaSyB-udu1hZgSp6J_gbX_njI37ykdHtm0Sn0"]
# กรอก Group ID ของกลุ่ม LINE (เอาจาก log ครั้งแรกที่มีข้อความเข้ามา)
TARGET_GROUP_ID   = os.environ.get("C6387d77900b635dacc0ad749dddd587d", "")
# เวลาส่งสรุปอัตโนมัติ (24h format)
DAILY_SUMMARY_HOUR   = int(os.environ.get("DAILY_SUMMARY_HOUR", 22))
DAILY_SUMMARY_MINUTE = int(os.environ.get("DAILY_SUMMARY_MINUTE", 0))

# ─── Init ──────────────────────────────────────────────────
app          = Flask(__name__)
line_bot_api = LineBotApi(LINE_ACCESS_TOKEN)
handler      = WebhookHandler(LINE_SECRET)

genai.configure(api_key=GEMINI_API_KEY)
gemini = genai.GenerativeModel("gemini-1.5-flash")   # Free tier ✅

DB_PATH = "waste.db"

# ═══════════════════════════════════════════════════════════
#  DATABASE
# ═══════════════════════════════════════════════════════════
def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS waste_log (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id    TEXT    NOT NULL,
                waste_type  TEXT    NOT NULL,
                quantity    TEXT    NOT NULL,
                unit        TEXT,
                description TEXT,
                date        TEXT    NOT NULL,
                created_at  TEXT    DEFAULT (datetime('now','localtime'))
            )
        """)
        conn.commit()
    log.info("✅ Database ready")


def log_waste(group_id: str, waste_type: str, quantity: str, unit: str, description: str):
    today = date.today().isoformat()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO waste_log (group_id, waste_type, quantity, unit, description, date) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (group_id, waste_type, quantity, unit, description, today)
        )
        conn.commit()


def get_summary(group_id: str, target_date: str = None):
    if not target_date:
        target_date = date.today().isoformat()
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute(
            "SELECT waste_type, quantity, unit, description, created_at "
            "FROM waste_log WHERE group_id=? AND date=? ORDER BY created_at",
            (group_id, target_date)
        )
        return cur.fetchall()


# ═══════════════════════════════════════════════════════════
#  AI ANALYSIS
# ═══════════════════════════════════════════════════════════
PROMPT = """
คุณคือ AI ผู้เชี่ยวชาญด้าน Food Waste Tracking สำหรับร้านอาหาร

วิเคราะห์รูปภาพนี้และระบุ:
1. ประเภทของเสีย/เศษอาหาร
2. ปริมาณโดยประมาณ (ตัวเลข)
3. หน่วย (กรัม / กิโลกรัม / ชิ้น / จาน / ถัง ฯลฯ)
4. รายละเอียดเพิ่มเติมสั้น ๆ

ตอบเป็น JSON เท่านั้น ห้ามมี markdown หรือข้อความอื่น:
{
  "is_waste": true,
  "waste_type": "ชื่อประเภท เช่น ข้าวเหลือ / ผักเน่า / น้ำมันทอด",
  "quantity": "ตัวเลขปริมาณ",
  "unit": "หน่วย",
  "description": "รายละเอียดสั้น ๆ"
}

ถ้าไม่ใช่ food waste ให้ตอบ:
{"is_waste": false, "waste_type": "", "quantity": "0", "unit": "", "description": "ไม่พบ food waste"}
"""

def analyze_image(image_bytes: bytes) -> dict:
    """ส่งรูปให้ Gemini วิเคราะห์ แล้วคืน dict"""
    image_part = {
        "mime_type": "image/jpeg",
        "data": base64.b64encode(image_bytes).decode("utf-8")
    }
    response = gemini.generate_content([PROMPT, image_part])
    raw = response.text.strip()

    # ลอง clean JSON ถ้ามี fence
    for fence in ["```json", "```"]:
        if fence in raw:
            raw = raw.split(fence)[1].split("```")[0].strip()
            break

    return json.loads(raw)


# ═══════════════════════════════════════════════════════════
#  SUMMARY BUILDER
# ═══════════════════════════════════════════════════════════
def build_summary_text(group_id: str, target_date: str = None) -> str:
    if not target_date:
        target_date = date.today().isoformat()

    rows = get_summary(group_id, target_date)
    d_fmt = datetime.strptime(target_date, "%Y-%m-%d").strftime("%d/%m/%Y")

    header = (
        f"📊 สรุป Food Waste ประจำวัน\n"
        f"📅 {d_fmt}\n"
        f"{'─' * 28}\n\n"
    )

    if not rows:
        return header + "✅ ไม่มีข้อมูล Food Waste วันนี้"

    body = ""
    for i, (wtype, qty, unit, desc, ts) in enumerate(rows, 1):
        time_str = ts[11:16] if ts and len(ts) >= 16 else "--:--"
        body += f"{i}. 🗑️ {wtype}\n"
        body += f"   ⚖️ {qty} {unit}\n"
        body += f"   🕐 {time_str}  📝 {desc}\n\n"

    footer = (
        f"{'─' * 28}\n"
        f"📌 รวม {len(rows)} รายการ\n"
        f"⏰ อัปเดตล่าสุด: {datetime.now().strftime('%H:%M')}"
    )

    return header + body + footer


def send_daily_summary():
    """ส่งสรุปอัตโนมัติเข้ากลุ่ม (ตั้งเวลา)"""
    if not TARGET_GROUP_ID:
        log.warning("⚠️  TARGET_GROUP_ID ยังไม่ได้ตั้งค่า — ข้าม auto summary")
        return
    text = build_summary_text(TARGET_GROUP_ID)
    line_bot_api.push_message(TARGET_GROUP_ID, TextSendMessage(text=text))
    log.info("📤 ส่งสรุปรายวันเข้ากลุ่มแล้ว")


# ═══════════════════════════════════════════════════════════
#  WEBHOOK ROUTES
# ═══════════════════════════════════════════════════════════
@app.route("/webhook", methods=["GET", "POST"])
def webhook():
    # LINE ตรวจสอบ webhook ด้วย GET request
    if request.method == "GET":
        return "OK", 200

    # POST — ข้อความจริง
    signature = request.headers.get("X-Line-Signature", "")
    body      = request.get_data(as_text=True)
    log.info(f"📥 Webhook body: {body[:200]}")

    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        log.error("❌ Invalid signature")
        abort(400)

    return "OK", 200


# ─── Health check ─────────────────────────────────────────
@app.route("/", methods=["GET"])
def health():
    return {"status": "ok", "service": "Food Waste LINE Bot"}, 200


# ═══════════════════════════════════════════════════════════
#  LINE EVENT HANDLERS
# ═══════════════════════════════════════════════════════════
@handler.add(MessageEvent, message=ImageMessage)
def handle_image(event):
    source   = event.source
    group_id = getattr(source, "group_id", None) or source.user_id

    # Log group_id เพื่อนำไปตั้ง TARGET_GROUP_ID
    log.info(f"📸 Image from group_id: {group_id}")

    try:
        # ดึงรูปจาก LINE
        content     = line_bot_api.get_message_content(event.message.id)
        image_bytes = b"".join(content.iter_content())

        # วิเคราะห์ด้วย Gemini
        result = analyze_image(image_bytes)
        log.info(f"🤖 Gemini result: {result}")

        if result.get("is_waste"):
            wtype = result["waste_type"]
            qty   = result["quantity"]
            unit  = result["unit"]
            desc  = result["description"]

            log_waste(group_id, wtype, qty, unit, desc)

            reply = (
                f"✅ บันทึก Food Waste แล้ว!\n\n"
                f"🗑️ ประเภท: {wtype}\n"
                f"⚖️ ปริมาณ: {qty} {unit}\n"
                f"📝 {desc}\n\n"
                f"💡 พิมพ์ 'สรุปวันนี้' เพื่อดูยอดรวม"
            )
        else:
            reply = "ℹ️ ไม่พบ Food Waste ในรูปภาพนี้"

    except json.JSONDecodeError as e:
        log.error(f"JSON parse error: {e}")
        reply = "⚠️ AI ตอบกลับในรูปแบบที่ไม่ถูกต้อง กรุณาลองใหม่"
    except Exception as e:
        log.error(f"handle_image error: {e}", exc_info=True)
        reply = f"❌ เกิดข้อผิดพลาด: {str(e)[:100]}"

    line_bot_api.reply_message(event.reply_token, TextSendMessage(text=reply))


@handler.add(MessageEvent, message=TextMessage)
def handle_text(event):
    text     = event.message.text.strip().lower()
    source   = event.source
    group_id = getattr(source, "group_id", None) or source.user_id

    log.info(f"💬 Text '{text}' from {group_id}")

    # คำสั่ง: สรุปวันนี้
    if text in ["สรุปวันนี้", "สรุป", "summary", "รายงาน"]:
        reply = build_summary_text(group_id)
        line_bot_api.reply_message(event.reply_token, TextSendMessage(text=reply))

    # คำสั่ง: ดูรหัสกลุ่ม (สำหรับตั้ง TARGET_GROUP_ID)
    elif text in ["group id", "groupid", "group_id", "รหัสกลุ่ม"]:
        line_bot_api.reply_message(
            event.reply_token,
            TextSendMessage(text=f"🆔 Group ID:\n{group_id}")
        )

    # คำสั่ง: ช่วยเหลือ
    elif text in ["help", "ช่วยเหลือ", "วิธีใช้", "?"]:
        help_text = (
            "🤖 Food Waste Bot — วิธีใช้งาน\n"
            "─────────────────────────\n"
            "📸 ส่งรูปอาหาร → Bot วิเคราะห์และบันทึกอัตโนมัติ\n\n"
            "📝 คำสั่งข้อความ:\n"
            "• สรุปวันนี้ — ดูยอด waste ทั้งวัน\n"
            "• รหัสกลุ่ม — ดู Group ID\n"
            "• help — แสดงวิธีใช้\n\n"
            "⏰ Bot ส่งสรุปอัตโนมัติทุกคืน"
        )
        line_bot_api.reply_message(event.reply_token, TextSendMessage(text=help_text))


# ═══════════════════════════════════════════════════════════
#  SCHEDULER — ส่งสรุปอัตโนมัติทุกคืน
# ═══════════════════════════════════════════════════════════
def start_scheduler():
    scheduler = BackgroundScheduler(timezone="Asia/Bangkok")
    scheduler.add_job(
        send_daily_summary,
        "cron",
        hour=DAILY_SUMMARY_HOUR,
        minute=DAILY_SUMMARY_MINUTE,
        id="daily_summary"
    )
    scheduler.start()
    log.info(f"⏰ Scheduler เริ่มแล้ว — ส่งสรุปทุกคืน {DAILY_SUMMARY_HOUR:02d}:{DAILY_SUMMARY_MINUTE:02d}")


# ═══════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════
if __name__ == "__main__":
    init_db()
    start_scheduler()
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
