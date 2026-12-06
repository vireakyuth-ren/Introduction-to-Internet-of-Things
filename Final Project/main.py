import sys, time, json, select
from machine import Pin, PWM, time_pulse_us

# ---------- CONFIG ----------
BINS = ["organic", "recyclable", "general"]
SERVO_PINS = [18, 19, 21]
TRIG_PINS  = [25, 26, 27]
ECHO_PINS  = [34, 35, 32]
ENTRY_TRIG, ENTRY_ECHO = 14, 33

BIN_EMPTY_CM = [22, 22, 22]   # distance sensor-to-bottom when empty (CALIBRATE)
BIN_FULL_CM  = [5, 5, 5]      # distance when "full" (keep > 2 cm blind zone)
ENTRY_TRIGGER_CM = 15         # item placed on tray closer than this
OPEN_ANGLE, CLOSED_ANGLE = 90, 0
OPEN_TIME_S = 4
FILL_REPORT_MS = 3000
# ----------------------------

servos = [PWM(Pin(p), freq=50) for p in SERVO_PINS]
trigs = [Pin(p, Pin.OUT) for p in TRIG_PINS]
echos = [Pin(p, Pin.IN) for p in ECHO_PINS]
e_trig, e_echo = Pin(ENTRY_TRIG, Pin.OUT), Pin(ENTRY_ECHO, Pin.IN)

def set_angle(servo, angle):
    # SG90: ~0.5ms (0 deg) to ~2.5ms (180 deg) at 50 Hz, duty range 0-1023
    servo.duty(int(26 + (angle / 180) * 102))

def measure(trig, echo):
    trig.value(0); time.sleep_us(5)
    trig.value(1); time.sleep_us(10)
    trig.value(0)
    t = time_pulse_us(echo, 1, 30000)
    if t < 0:
        return None
    return (t * 0.0343) / 2

def median_distance(trig, echo, n=5):
    vals = []
    for _ in range(n):
        d = measure(trig, echo)
        if d is not None:
            vals.append(d)
        time.sleep_ms(30)
    if not vals:
        return None
    vals.sort()
    return vals[len(vals) // 2]

def send(obj):
    print(json.dumps(obj))

for s in servos:
    set_angle(s, CLOSED_ANGLE)

poll = select.poll()
poll.register(sys.stdin, select.POLLIN)

lids_busy = False
last_fill = time.ticks_ms()
item_present = False
item_since = 0
buf = ""

def open_lid(i):
    global lids_busy
    lids_busy = True
    set_angle(servos[i], OPEN_ANGLE)
    time.sleep(OPEN_TIME_S)
    set_angle(servos[i], CLOSED_ANGLE)
    time.sleep(1)           # let lid settle before measuring
    lids_busy = False
    send({"evt": "done", "bin": i})

def report_fill():
    levels = []
    for i in range(len(BINS)):
        d = median_distance(trigs[i], echos[i])
        if d is None:
            levels.append(None)
            continue
        span = BIN_EMPTY_CM[i] - BIN_FULL_CM[i]
        pct = (BIN_EMPTY_CM[i] - d) / span * 100
        levels.append(round(max(0, min(100, pct)), 1))
    send({"evt": "fill", "levels": levels})

send({"evt": "ready"})

while True:
    # --- incoming commands from laptop ---
    if poll.poll(0):
        ch = sys.stdin.read(1)
        if ch == "\n":
            try:
                msg = json.loads(buf)
                if msg.get("cmd") == "open" and not lids_busy:
                    open_lid(int(msg["bin"]))
                elif msg.get("cmd") == "fill":
                    report_fill()
            except Exception as e:
                send({"evt": "error", "msg": str(e)})
            buf = ""
        else:
            buf += ch

    # --- entry tray detection ---
    d = measure(e_trig, e_echo)
    if d is not None and d < ENTRY_TRIGGER_CM and not lids_busy:
        if not item_present:
            item_present = True
            item_since = time.ticks_ms()
        elif time.ticks_diff(time.ticks_ms(), item_since) > 800:
            send({"evt": "item"})
            item_since = time.ticks_add(time.ticks_ms(), 5000)  # debounce
    else:
        item_present = False

    # --- periodic fill report (lids closed only) ---
    if not lids_busy and time.ticks_diff(time.ticks_ms(), last_fill) > FILL_REPORT_MS:
        report_fill()
        last_fill = time.ticks_ms()

    time.sleep_ms(50)
    