import json, time, threading
import cv2, numpy as np, serial
import tensorflow as tf

# ---------- CONFIG ----------
PORT = "/dev/cu.usbserial-0001"  # ESP32 serial port (check in Device Manager)
BAUD = 115200 
CAM_INDEX = 1
CONF_THRESHOLD = 0.65
N_FRAMES = 5
FULL_ALERT_PCT = 80
USE_MQTT = True
MQTT_HOST, MQTT_TOPIC = "localhost", "smartbin/fill"

# Camera flip: None = off, 1 = mirror left/right, 0 = upside down, -1 = both
# (press F in the window to cycle through these)
FLIP_MODE = 1

# Motion trigger (replaces the entry sensor)
USE_MOTION_TRIGGER = True
MOTION_PIXEL_RATIO = 0.03    # fraction of pixels changed that counts as "item present"
SETTLE_SECONDS = 1.0         # item must stay in view this long before classifying
BUSY_TIMEOUT_S = 8           # stop waiting for the ESP32 "done" after this
LIVE_PREVIEW_EVERY = 6       # run a live prediction every N frames
# ----------------------------

model = tf.keras.models.load_model("waste_model.keras")
labels = json.load(open("labels.json"))           # alphabetical: general, organic, recyclable
BIN_ORDER = ["organic", "recyclable", "general"]  # must match ESP32 BINS order
IMG = 224

# ---- serial (optional) ----
ser = None
serial_stop = threading.Event()
try:
    ser = serial.Serial(PORT, BAUD, timeout=0.1, dsrdtr=False, rtscts=False)
    time.sleep(2)
    print("ESP32 connected on", PORT)
except Exception as e:
    print("WARNING: could not open", PORT, "-", e)
    print("Running in classification-only mode (no lids, no fill levels).")

mqttc = None
if USE_MQTT:
    import paho.mqtt.client as mqtt
    mqttc = mqtt.Client()
    try:
        mqttc.connect(MQTT_HOST, 1883)
    except OSError as e:
        print("WARNING: could not connect to MQTT broker at", MQTT_HOST, "-", e)
        mqttc = None
    else:
        mqttc.loop_start()

state = {"fill": [None, None, None], "item": False, "busy": False,
         "busy_since": 0.0, "last": "-", "conf": 0.0}


def serial_reader():
    buf = b""
    while not serial_stop.is_set():
        try:
            buf += ser.read(256)
        except serial.SerialException as e:
            if not serial_stop.is_set():
                print("WARNING: ESP32 serial read failed:", e)
            break
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            text = line.decode(errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                print("ESP32 serial:", text)
                continue
            evt = msg.get("evt")
            if evt == "ready":
                print("ESP32 firmware ready")
            elif evt == "item":
                state["item"] = True
            elif evt == "fill":
                state["fill"] = msg["levels"]
                if mqttc:
                    mqttc.publish(MQTT_TOPIC, json.dumps(
                        dict(zip(BIN_ORDER, msg["levels"]))))
            elif evt == "done":
                state["busy"] = False
                print("ESP32 completed lid", msg.get("bin", "?"))
            elif evt == "error":
                state["busy"] = False
                print("ESP32 firmware error:", msg.get("msg", "unknown error"))


if ser:
    serial_thread = threading.Thread(target=serial_reader, daemon=True)
    serial_thread.start()


def prep(f):
    return cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2RGB), (IMG, IMG))


def predict(batch):
    probs = model(batch, training=False).numpy().mean(axis=0)
    idx = int(np.argmax(probs))
    return labels[idx], float(probs[idx])


def send_open(bin_name):
    if ser is None:
        print("(no ESP32) would open:", bin_name)
        return
    state["busy"] = True
    state["busy_since"] = time.time()
    ser.write((json.dumps({"cmd": "open", "bin": BIN_ORDER.index(bin_name)}) + "\n").encode())


def gray_blur(frame):
    return cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (21, 21), 0)


def motion_ratio(background, frame):
    diff = cv2.absdiff(background, gray_blur(frame))
    _, th = cv2.threshold(diff, 25, 255, cv2.THRESH_BINARY)
    return float(np.count_nonzero(th)) / th.size


cap = cv2.VideoCapture(CAM_INDEX)
if not cap.isOpened():
    print("Cannot open camera index", CAM_INDEX, "- try CAM_INDEX = 1")
    raise SystemExit

print("Ready. Click the camera window, then:")
print("  SPACE = classify now | B = save empty-tray background | A = auto on/off | F = flip camera | Q = quit")

background = None
auto_on = USE_MOTION_TRIGGER
flip = FLIP_MODE
FLIP_CYCLE = [None, 1, 0, -1]
armed = True
item_since = None
live_label, live_conf = "-", 0.0
frame_i = 0

while True:
    ok, frame = cap.read()
    if not ok:
        print("Camera read failed")
        break
    if flip is not None:
        frame = cv2.flip(frame, flip)
    frame_i += 1

    if frame_i % LIVE_PREVIEW_EVERY == 0:
        live_label, live_conf = predict(np.stack([prep(frame)]).astype("float32"))

    if state["busy"] and time.time() - state["busy_since"] > BUSY_TIMEOUT_S:
        state["busy"] = False
        print("No 'done' from ESP32, continuing")

    ratio = motion_ratio(background, frame) if background is not None else 0.0

    # ---- decide whether to classify this frame ----
    auto_trigger = False
    if auto_on and background is not None and not state["busy"]:
        if ratio < MOTION_PIXEL_RATIO / 3:
            armed = True
            item_since = None
        elif armed and ratio > MOTION_PIXEL_RATIO:
            if item_since is None:
                item_since = time.time()
            elif time.time() - item_since >= SETTLE_SECONDS:
                auto_trigger = True
        else:
            item_since = None

    # ---- overlay ----
    disp = frame.copy()
    cv2.putText(disp, f"live: {live_label} {live_conf:.0%}", (10, 28),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
    cv2.putText(disp, f"last: {state['last']} {state['conf']:.0%}", (10, 56),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)
    for i, name in enumerate(BIN_ORDER):
        v = state["fill"][i]
        txt = f"{name}: {'--' if v is None else str(v) + '%'}"
        full = v is not None and v >= FULL_ALERT_PCT
        cv2.putText(disp, txt + ("  FULL!" if full else ""), (10, 86 + 26 * i),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.65,
                    (0, 0, 255) if full else (255, 255, 255), 2)
    bg_txt = "background: NOT SET (press B on empty tray)" if background is None \
        else f"motion: {ratio:.1%}  auto: {'ON' if auto_on else 'OFF'}"
    cv2.putText(disp, bg_txt, (10, disp.shape[0] - 38),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
    cv2.putText(disp, "SPACE classify | B background | A auto | F flip | Q quit", (10, disp.shape[0] - 14),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
    cv2.imshow("Smart Bin", disp)

    key = cv2.waitKey(1) & 0xFF
    if key == ord("q"):
        break
    if key == ord("b"):
        background = gray_blur(frame)
        armed = True
        item_since = None
        print("Background saved")
    if key == ord("a"):
        auto_on = not auto_on
        print("Auto mode:", "ON" if auto_on else "OFF")

    if key == ord("f"):
        flip = FLIP_CYCLE[(FLIP_CYCLE.index(flip) + 1) % len(FLIP_CYCLE)]
        background = None          # old background no longer matches the flipped view
        print("Flip mode:", {None: "off", 1: "mirror", 0: "upside down", -1: "both"}[flip],
              "(press B again to save the background)")

    manual = key == ord(" ")
    esp_item = state["item"]
    state["item"] = False

    if (manual or esp_item or auto_trigger) and not state["busy"]:
        frames = []
        for _ in range(N_FRAMES):
            ok, f = cap.read()
            if ok:
                if flip is not None:
                    f = cv2.flip(f, flip)
                frames.append(f)
            time.sleep(0.05)
        if frames:
            label, conf = predict(np.stack([prep(f) for f in frames]).astype("float32"))
            if conf < CONF_THRESHOLD:
                print(f"low confidence ({label} {conf:.2f}) -> general")
                label = "general"
            state["last"], state["conf"] = label, conf
            print(f"-> {label} ({conf:.2f})")
            send_open(label)
        armed = False
        item_since = None

cap.release()
cv2.destroyAllWindows()
if ser:
    serial_stop.set()
    serial_thread.join()
    ser.close()