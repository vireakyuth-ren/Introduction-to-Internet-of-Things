import time
import os
import network
import ntptime
import urequests
import ujson
from machine import Pin, SPI
from mfrc522 import MFRC522
import os
from dotenv import load_dotenv

load_dotenv()  # Load environment variables from .env file

# ======================= CONFIGURATION (edit this) =======================
WIFI_SSID = "BR"
WIFI_PASSWORD = "23456789"

FIREBASE_PROJECT_ID = os.getenv("FIREBASE_PROJECT_ID")     # Firebase console > Project settings
FIREBASE_API_KEY = os.getenv("FIREBASE_API_KEY")     # Firebase console > Project settings > Web API Key
COLLECTION = "attendance"

TZ_OFFSET_HOURS = 7          # Cambodia = UTC+7
CSV_PATH = "/sd/attendance.csv"
SAME_CARD_COOLDOWN_S = 3     # ignore the same card for 3 s (stops double logging)

# Student database: UID -> info.
# Scan each of your cards once: unknown UIDs are printed in the Shell, copy them here.
STUDENTS = {
    "A1B2C3D4": {"name": "Sok Dara",     "student_id": "e20230001", "major": "Computer Science"},
    "11223344": {"name": "Chan Sreyneang", "student_id": "e20230002", "major": "Telecommunication"},
    "13AFE406": {"name": "Try Sophavotey", "student_id":"e2025218", "major":"Cybersecurity"}
}
# ========================================================================

# ---------------- Hardware setup ----------------
buzzer = Pin(4, Pin.OUT, value=0)

# RC522 on hardware SPI(2) = VSPI default pins
rfid_spi = SPI(2, baudrate=1_000_000, polarity=0, phase=0,
               sck=Pin(18), mosi=Pin(23), miso=Pin(19))
rfid = MFRC522(rfid_spi, cs=16, rst=22)


def beep(seconds):
    buzzer.value(1)
    time.sleep(seconds)
    buzzer.value(0)


# ---------------- Wi-Fi ----------------
wlan = network.WLAN(network.STA_IF)


def connect_wifi(timeout_s=15):
    wlan.active(True)
    if wlan.isconnected():
        return True
    print("Connecting to Wi-Fi '%s' ..." % WIFI_SSID)
    wlan.connect(WIFI_SSID, WIFI_PASSWORD)
    start = time.time()
    while not wlan.isconnected():
        if time.time() - start > timeout_s:
            print("Wi-Fi FAILED (check SSID/password, use 2.4 GHz)")
            return False
        time.sleep(0.5)
    print("Wi-Fi OK, IP:", wlan.ifconfig()[0])
    return True


# ---------------- Time ----------------
def sync_time():
    ntptime.host = "pool.ntp.org"
    for attempt in range(5):
        try:
            ntptime.settime()           # sets RTC to UTC
            print("Time synced:", now_str())
            return True
        except Exception as e:
            print("NTP attempt", attempt + 1, "failed:", e)
            time.sleep(1)
    print("WARNING: time not synced, dates will be wrong")
    return False


def now_str():
    """Local time as 'YYYY-MM-DD HH:MM:SS'."""
    t = time.localtime(time.time() + TZ_OFFSET_HOURS * 3600)
    return "%04d-%02d-%02d %02d:%02d:%02d" % (t[0], t[1], t[2], t[3], t[4], t[5])


def utc_iso():
    """UTC time in RFC3339 for Firestore's timestampValue."""
    t = time.gmtime()
    return "%04d-%02d-%02dT%02d:%02d:%02dZ" % (t[0], t[1], t[2], t[3], t[4], t[5])


# ---------------- SD card ----------------
sd_ok = False


def mount_sd():
    global sd_ok
    try:
        # Built-in driver: slot 2 = SPI mode on the HSPI peripheral, custom pins
        from machine import SDCard
        sd = SDCard(slot=2, sck=Pin(14), mosi=Pin(15), miso=Pin(2), cs=Pin(13))
    except Exception as e:
        print("machine.SDCard failed (%s), trying sdcard.py driver..." % e)
        try:
            import sdcard
            spi = SPI(1, baudrate=1_000_000, sck=Pin(14), mosi=Pin(15), miso=Pin(2))
            sd = sdcard.SDCard(spi, Pin(13, Pin.OUT))
        except Exception as e2:
            print("SD card NOT available:", e2)
            return False
    try:
        os.mount(sd, "/sd")
    except OSError as e:
        if "EPERM" not in str(e):      # EPERM = already mounted
            print("SD mount error:", e)
            return False
    # create CSV with header if it doesn't exist yet
    try:
        os.stat(CSV_PATH)
    except OSError:
        with open(CSV_PATH, "w") as f:
            f.write("UID,Name,StudentID,Major,DateTime\n")
    sd_ok = True
    print("SD card mounted, logging to", CSV_PATH)
    return True


def save_to_sd(uid, info, dt):
    if not sd_ok:
        print("  [SD] skipped (no card)")
        return False
    try:
        with open(CSV_PATH, "a") as f:
            f.write("%s,%s,%s,%s,%s\n" % (uid, info["name"], info["student_id"], info["major"], dt))
        print("  [SD] saved")
        return True
    except Exception as e:
        print("  [SD] write error:", e)
        return False


# ---------------- Firestore ----------------
FIRESTORE_URL = ("https://firestore.googleapis.com/v1/projects/%s/databases/(default)/documents/%s?key=%s"
                 % (FIREBASE_PROJECT_ID, COLLECTION, FIREBASE_API_KEY))


def send_to_firestore(uid, info, dt):
    if not wlan.isconnected() and not connect_wifi():
        print("  [Firestore] skipped (no Wi-Fi)")
        return False
    doc = {
        "fields": {
            "uid":       {"stringValue": uid},
            "name":      {"stringValue": info["name"]},
            "studentId": {"stringValue": info["student_id"]},
            "major":     {"stringValue": info["major"]},
            "datetime":  {"stringValue": dt},
            "timestamp": {"timestampValue": utc_iso()},   # handy for sorting in console
        }
    }
    try:
        r = urequests.post(FIRESTORE_URL, data=ujson.dumps(doc),
                           headers={"Content-Type": "application/json"})
        ok = 200 <= r.status_code < 300
        if ok:
            print("  [Firestore] sent")
        else:
            print("  [Firestore] error", r.status_code, r.text[:200])
        r.close()
        return ok
    except Exception as e:
        print("  [Firestore] request failed:", e)
        return False


# ---------------- Main logic ----------------
def handle_card(uid):
    dt = now_str()
    info = STUDENTS.get(uid)
    if info:                                   # valid student
        print("\n[VALID] %s | %s | %s | %s | %s"
              % (uid, info["name"], info["student_id"], info["major"], dt))
        beep(0.3)
        save_to_sd(uid, info, dt)
        send_to_firestore(uid, info, dt)
    else:                                      # unknown card
        print("\nUnknown Card  (UID: %s)" % uid)
        beep(3)                                # nothing saved / sent


def main():
    print("=== Lab 5: Smart RFID Attendance ===")
    v = rfid.version()
    print("RC522 version: 0x%02X %s" % (v, "(check wiring!)" if v in (0x00, 0xFF) else "(OK)"))
    mount_sd()
    if connect_wifi():
        sync_time()
    beep(0.1)
    print("Ready. Tap a card...")

    last_uid = None
    last_time = 0
    while True:
        uid = rfid.read_uid()
        if uid:
            now = time.time()
            if uid != last_uid or now - last_time >= SAME_CARD_COOLDOWN_S:
                handle_card(uid)
                last_uid = uid
                last_time = time.time()
        time.sleep_ms(100)


main()