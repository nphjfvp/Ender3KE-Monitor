"""
Ender 3 V3 KE Monitor 2.0 – Live-Fehlersuche und Diagnose über WLAN (Windows, Python/tkinter)

Verbindung:
  - ws://<IP>:9999   Creality-Schnittstelle (ab Werk): Temperaturen, Status, Fehlercodes (key)
  - http://<IP>:7125 Moonraker (falls erreichbar, z. B. nach Root): Klipper-Meldungen,
                     Sondentest, klippy.log

Funktionen:
  Live:      Temperaturkurve, Erkennung von Anomalien bevor der Drucker abbricht,
             Protokoll aller Zustandswechsel, WLAN-Aussetzer, Push aufs Handy (ntfy)
  Fehler:    Übersetzung der Creality-Codes, Schnappschuss + Verlauf, Statistik
  Diagnose:  Heiztest Düse/Bett mit Trendvergleich, Sondentest (PROBE_ACCURACY), Endstops
  Analyse:   Log-Dateien/Log-Export (.zip/.tar.gz), klippy.log, HTML-Prüfbericht

Start:  pip install websocket-client   ->   python ender3ke_monitor.py
"""
import html
import os
import subprocess
import sys
import tempfile
import io
import json
import queue
import re
import statistics
import tarfile
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
import webbrowser
import zipfile
from collections import deque
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

import websocket  # pip install websocket-client

VERSION = "2.10"  # erhöhen + auf main pushen = neues Release (siehe README)
REPO = "nphjfvp/ender3ke-monitor"
LOGDIR = Path("logs")
CONFIG = Path("einstellungen.json")
STATSFILE = LOGDIR / "fehlerstatistik.json"
DIAGFILE = LOGDIR / "diagnose_historie.json"
ZFILE = LOGDIR / "z_offset_verlauf.json"
GCODE_DIR = "/usr/data/printer_data/gcodes/"  # virtual_sdcard-Pfad laut KE-Konfiguration
Z_LIMIT = 0.5  # mm – größere Korrekturen sind fast sicher ein Tippfehler
# Nachtmodus: leiser durch weniger Tempo, sanftere Beschleunigung, gedeckelten Bauteillüfter, Licht aus
NIGHT_DEFAULT = {"auto": True, "von": "22:00", "bis": "07:00", "tempo": 70, "beschl": 2000, "luefter": 70, "licht_aus": True}


def num_txt(v, nd=0):   # '100.000000' -> '100'; fehlt der Wert -> '–'
    try:
        return f"{float(v):.{nd}f}"
    except (TypeError, ValueError):
        return "–"


def in_window(hm, start, end):
    """'23:10' im Fenster '22:00'-'07:00'? Fenster dürfen über Mitternacht gehen."""
    return start <= hm < end if start <= end else (hm >= start or hm < end)
TEMPS = [("nozzleTemp", "targetNozzleTemp", "Düse"), ("bedTemp0", "targetBedTemp0", "Bett")]

# ---------------------------------------------------------------------------
# Creality-Fehlercodes ("key:xxxx" am Display) -> (Titel, Prüfschritte)
# Quellen: Creality-Wiki und -Forum zum Ender-3 V3 KE/SE
# ---------------------------------------------------------------------------
ERROR_CODES = {
    2194: ("Z-Referenzfahrt / CR-Touch fehlgeschlagen", [
        "CR-Touch beim Einschalten beobachten: Stift muss 2x aus- und einfahren; rote LED blinkt = Sondenfehler",
        "Flachbandkabel am Adapterboard im Druckkopf abziehen und fest neu stecken (häufigste Ursache)",
        "Stift von Hand antippen – läuft er leicht? Kein Filament/Schmutz im Sensor",
        "Kabel auf Knick/Quetschung entlang der X-Achse prüfen",
        "Diagnose-Tab: CR-Touch-Selbsttest → Finger-Test → Homing-Serie grenzt die Ursache ein"]),
    2022: ("Referenzfahrt X/Y/Z gescheitert oder Achse ruckelt (Motor/Endschalter)", [
        "Motorkabel X und Y am Mainboard: fest, nicht verdreht, nicht vertauscht?",
        "Endschalter: Fremdkörper am Y-Endschalter, der zu früh auslöst?",
        "Pins der Motor- und Endschalterkabel auf Verbiegen prüfen",
        "Diagnose-Tab: 'Referenzfahrt einzeln' zeigt, welche Achse scheitert"]),
    2401: ("Höhenanomalie – Dehnungsmessstreifen unter dem Bett", [
        "Düse von Filamentresten befreien (Rest auf der Düse verfälscht die Berührungsmessung)",
        "PEI-Platte abnehmen: nichts darunter, Magnetfläche sauber und plan",
        "Stecker Höhenmodul-Adapterplatine <-> Mainboard prüfen",
        "Kabel des Sensors am Bett auf Zug/Bruch durch die Y-Bewegung prüfen",
        "Wenn alles ok: Dehnungsmessstreifen-Modul tauschen (Ersatzteil)"]),
    2111: ("Druckstart: Start-G-Code passt nicht", [
        "Im Slicer das Profil 'Ender-3 V3 KE' wählen (kein Fremdprofil)",
        "Bei Orca/Cura den Start-G-Code aus dem Creality-Profil übernehmen"]),
    2171: ("Druckdatei passt nicht zum Drucker", ["Im Slicer 'Ender-3 V3 KE' als Drucker wählen und neu slicen"]),
    2529: ("Höhensensor-Chip abnormal (Sensor oder Umgebung) – von V3/V3 Plus bekannt", [
        "Vibrationen/Zugluft am Drucker vermeiden, Drucker steht stabil?",
        "Stecker der Höhensensor-Platine prüfen, sonst Sensor tauschen"]),
    2564: ("Düse heizt nicht wie erwartet (TE2564)", [
        "Stecker der Heizpatrone und des Thermistors am Druckkopf-Board prüfen",
        "Heizpatrone messen (Widerstand) und Thermistor (≈100 kΩ bei 25 °C)",
        "Bauteillüfter bläst auf die Düse? Silikonsocke drauf?"]),
    2565: ("Heizbett heizt nicht wie erwartet (CB2565)", [
        "Bettkabel am Bett auf Scheuerstellen/Bruch prüfen (bewegt sich mit Y)",
        "Stecker am Mainboard und am Bett prüfen, Netzteil unter Last messen"]),
}
WIKI = "https://wiki.creality.com/en/ender-series/ender-3-v3-ke/troubleshooting/{}-error-trouble-shooting"

# Klipper-/Creality-Logzeilen -> Erklärung
LOG_PATTERNS = [
    (r"Probe triggered prior to movement", "CR-Touch löst schon vor der Messfahrt aus – Stift klemmt, Sensor defekt oder Kabel"),
    (r"No trigger on probe after full movement", "Sonde hat nie ausgelöst – Stift fährt nicht aus, Kabel, oder Bett zu weit weg"),
    (r"BLTouch failed to (verify|raise|deploy)", "CR-Touch reagiert nicht korrekt (Klipper nutzt das BLTouch-Modul) – Kabel/Sensor"),
    (r"prtouch.*(err|fail|abnormal)", "Dehnungsmessstreifen-Modul (prtouch) meldet Fehler"),
    (r"Lost communication with MCU", "Verbindung zu einer Platine verloren (beim KE oft Druckkopf-Board) – Flachbandkabel!"),
    (r"Timer too close|Rescheduled timer in the past", "Timing-Fehler – Überlast oder gestörte Kommunikation zu einer Platine"),
    (r"ADC out of range", "Temperaturmesswert außerhalb des Bereichs – Thermistor offen/Kurzschluss"),
    (r"not heating at expected rate", "Heizer erreicht die Temperatur nicht schnell genug – Heizpatrone/Thermistor/Lüfter"),
    (r"Move out of range", "Bewegung außerhalb des Bauraums – Z-Offset oder G-Code prüfen"),
    (r"Endstop .* still triggered after retract", "Endschalter/Sonde bleibt ausgelöst – Sensor oder Kabel"),
    (r"TMC .* reports error|Unable to read tmc", "Schrittmotortreiber meldet Fehler – Motorkabel/Treiber"),
    (r"MCU '.*' shutdown", "Eine Platine hat abgeschaltet – Grund steht direkt dahinter"),
    (r"key\s*[:=]?\s*(2\d{3}|3\d{3})", None),  # Creality-Fehlercode -> ERROR_CODES
]
LOG_PATTERNS = [(re.compile(p, re.I), txt) for p, txt in LOG_PATTERNS]
PROBE_RE = re.compile(r"probe at (-?[\d.]+),\s*(-?[\d.]+) is z=(-?[\d.]+)", re.I)


def explain_code(code):
    """Text-Zeilen zu einem Creality-Fehlercode."""
    title, steps = ERROR_CODES.get(code, ("Unbekannter Code – nicht in der Tabelle", []))
    lines = [f"key {code}: {title}"] + [f"   -> {s}" for s in steps]
    lines.append(f"   Wiki (falls vorhanden): {WIKI.format(code)}")
    return lines


def analyze_log_text(text):
    """Wertet ein Klipper-/Creality-Log aus. Gibt Liste von (level, zeile) zurück."""
    hits = {}  # erklärung -> [anzahl, erste zeile, letzte zeile]
    probes = {}
    for line in text.splitlines():
        m = PROBE_RE.search(line)
        if m:
            probes.setdefault((round(float(m[1])), round(float(m[2]))), []).append(float(m[3]))
        for rx, txt in LOG_PATTERNS:
            m = rx.search(line)
            if m:
                key = txt or explain_code(int(m.group(1)))[0]
                h = hits.setdefault(key, [0, line.strip()[:160], ""])
                h[0] += 1
                h[2] = line.strip()[:160]
                break
    out = []
    if not hits:
        out.append(("info", "Keine bekannten Fehlermuster im Log gefunden."))
    for key, (n, first, last) in sorted(hits.items(), key=lambda kv: -kv[1][0]):
        out.append(("error", f"{n}x  {key}"))
        out.append(("info", f"   erste:  {first}"))
        if n > 1:
            out.append(("info", f"   letzte: {last}"))
        code = re.search(r"^key (\d+)", key)
        if code:
            out += [("info", l) for l in explain_code(int(code[1]))[1:]]
    # Wiederholgenauigkeit der Sonde: mehrfach gemessene Punkte
    repeats = {p: z for p, z in probes.items() if len(z) >= 3}
    if probes:
        out.append(("info", f"Sondenmessungen im Log: {sum(map(len, probes.values()))} an {len(probes)} Punkten"))
    for (x, y), z in repeats.items():
        spread = max(z) - min(z)
        level = "warn" if spread > 0.05 else "info"
        out.append((level, f"   Punkt X{x} Y{y}: {len(z)} Messungen, Streuung {spread:.3f} mm, σ {statistics.pstdev(z):.4f} mm"
                           + ("  -> zu groß, Sonde/Mechanik wackelt" if spread > 0.05 else "  -> gut")))
    return out


def read_log_file(path):
    """Liest .log/.txt direkt oder alle Textdateien aus .zip/.tar.gz (Creality-Log-Export)."""
    p = Path(path)
    name = p.name.lower()
    if name.endswith(".zip"):
        with zipfile.ZipFile(p) as z:
            return "\n".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if not n.endswith("/"))
    if name.endswith((".tar", ".tar.gz", ".tgz")):
        with tarfile.open(p) as t:
            return "\n".join(t.extractfile(m).read().decode("utf-8", "replace") for m in t.getmembers() if m.isfile())
    return p.read_text(encoding="utf-8", errors="replace")




def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def now_str():
    return datetime.now().strftime("%d.%m.%Y %H:%M:%S")


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path, data):
    Path(path).parent.mkdir(exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=1, ensure_ascii=False, default=str), encoding="utf-8")


# ---------------------------------------------------------------------------
# Live-Anomalieerkennung (ohne GUI, testbar)
# ---------------------------------------------------------------------------
class Detector:
    """Bekommt jede Statusänderung und meldet Auffälligkeiten, bevor der Drucker selbst abbricht.
    Liefert Liste von (level, text); level 'alarm' = wichtig (Push), 'warn' = Hinweis."""

    def __init__(self):
        self.samples = {k: deque(maxlen=1200) for k, _, _ in TEMPS}  # (t, ist, soll)
        self.reached = {}       # key -> Soll, bei dem die Temperatur erreicht wurde
        self.reached_at = {}    # key -> Zeitpunkt
        self.last_emit = {}     # (art, key) -> t
        self.anomalies = []     # (zeit, text) für den Bericht

    def _once(self, kind, key, t, every):
        if t - self.last_emit.get((kind, key), -1e9) < every:
            return False
        self.last_emit[(kind, key)] = t
        return True

    def feed(self, t, data, state):
        out = []
        for key, tkey, name in TEMPS:
            if key not in data:
                continue
            cur = num(data[key])
            if cur is None:
                continue
            target = num(state.get(tkey)) or 0
            s = self.samples[key]
            prev = s[-1] if s else None
            s.append((t, cur, target))

            if (cur < -5 or cur > 320) and self._once("unpl", key, t, 60):
                out.append(("alarm", f"{name}: unplausibler Messwert {cur:.1f} °C – Thermistor offen/Kurzschluss, Kabel prüfen"))
            if prev and t - prev[0] < 5 and abs(cur - prev[1]) > 10 and self._once("jump", key, t, 30):
                out.append(("warn", f"{name}: Sprung {prev[1]:.1f} → {cur:.1f} °C in {t - prev[0]:.1f} s – "
                                    "typisch für Wackelkontakt am Thermistor"))
            if target <= 0 or self.reached.get(key) != target:
                self.reached.pop(key, None)
            if target > 0 and abs(cur - target) < 3 and key not in self.reached:
                self.reached[key], self.reached_at[key] = target, t
            reached = key in self.reached

            if reached and cur < target - 10 and self._once("drop", key, t, 60):
                out.append(("alarm", f"{name}: {cur:.1f} °C bei Soll {target:.0f} °C – fällt ab! Vorstufe zu "
                                     "Thermal Runaway (Bauteillüfter, Silikonsocke, Heizpatrone, Thermistor prüfen)"))
            if reached and cur > target + 8 and self._once("over", key, t, 120):
                out.append(("warn", f"{name}: Überschwingen auf {cur:.1f} °C (Soll {target:.0f}) – PID-Tuning empfohlen"))
            if not reached and target > 0 and cur < target - 15:
                window = [x for x in s if t - x[0] <= 45]
                if window and t - window[0][0] >= 40 and all(x[2] == target for x in window):
                    rise = cur - window[0][1]
                    if rise < 2 and self._once("stall", key, t, 120):
                        out.append(("alarm", f"{name}: heizt kaum ({rise:+.1f} °C in 45 s, Soll {target:.0f} °C) – "
                                             "Heizpatrone/Heizbett, Stecker oder MOSFET prüfen. Drucker wird gleich "
                                             "'heizt nicht wie erwartet' melden"))
            if reached and t - self.reached_at[key] >= 60:
                hold = [x[1] for x in s if t - x[0] <= 60]
                if len(hold) >= 10:
                    sigma = statistics.pstdev(hold)
                    if sigma > 1.5 and self._once("osc", key, t, 600):
                        out.append(("warn", f"{name}: Temperatur unruhig (σ {sigma:.1f} °C über 60 s) – "
                                            "PID-Tuning oder Thermistor sitzt locker"))
        for level, text in out:
            self.anomalies.append((now_str(), text))
        return out

    def tick(self, t, state):
        """Drucker sendet nur Änderungen – stehende Werte hier nachtragen, sonst sieht man z. B. kein 'heizt nicht'."""
        stale = {k: state[k] for k, _, _ in TEMPS if k in state and (not self.samples[k] or t - self.samples[k][-1][0] >= 2)}
        return self.feed(t, stale, state) if stale else []


# ---------------------------------------------------------------------------
# Verbindung zum Drucker
# ---------------------------------------------------------------------------
WATCH_FIELDS = re.compile(r"err|state|status|warn|fault|abnormal|fail|home|level|selftest", re.I)
# Felder, die sich ständig ändern – nicht in den Ablauf schreiben
NOISY_FIELDS = re.compile(r"temp|time|progress|position|speed|flow|layer|length|pct|fan", re.I)
# shortcut: Bedeutung aus echten Logs abgeleitet (0/1/3), andere Werte roh anzeigen, bis sie beobachtet sind
STATE_NAMES = {0: "bereit", 1: "Druck/Start läuft", 3: "abgebrochen (Fehler)"}
POS_RE = re.compile(r"X:\s*(-?[\d.]+)\s*Y:\s*(-?[\d.]+)\s*Z:\s*(-?[\d.]+)")


def parse_pos(text):
    m = POS_RE.search(str(text or ""))
    return tuple(float(v) for v in m.groups()) if m else None


def home_text(value):
    """'X:1 Y:1 Z:0' -> 'X ja, Y ja, Z nein'"""
    axes = dict(re.findall(r"([XYZ]):\s*(\d)", str(value or "")))
    return ", ".join(f"{a} {'ja' if axes[a] == '1' else 'nein'}" for a in "XYZ" if a in axes) or "–"


# Aus Creality-Stock-Konfiguration des KE (printer.cfg / sensorless.cfg):
#  X/Y-Endstopp liegt bei negativen Koordinaten (X-13, Y-20)
#  G28 Z: Parkt bei X110 Y83 (CR-Touch y_offset 27 über Bettmitte), danach G1 X110 Y110 Z5
PHASES = [((110, 83), "Z-Referenzfahrt mit dem CR-Touch (Sonde über Bettmitte)"),
          ((110, 110), "Bettmitte – nach Z-Referenz bzw. Kalibrierung/Z-Offset mit Dehnungsmessstreifen")]
Z_HOMED_POS = (110, 110, 5)


def near(a, b, tol=1.5):
    return a is not None and all(abs(x - y) <= tol for x, y in zip(a, b))


def phase_of(pos):
    if not pos:
        return None
    for xy, name in PHASES:
        if near(pos[:2], xy):
            return name
    if pos[0] < 0:
        return "X-Referenzfahrt (Endstopp links)"
    if pos[1] < 0:
        return "Y-Referenzfahrt (Endstopp vorne)"
    return None


def warm_limit():
    """Letztes Ergebnis des Wärme-Tests: ab welcher Temperatur die Z-Referenz wieder klappte."""
    runs = load_json(DIAGFILE, {}).get("Wärme-Test") or []
    return next((r["grenze"] for r in reversed(runs) if r.get("grenze")), None)


def state_text(v):
    return f"{v} {STATE_NAMES[v]}" if v in STATE_NAMES else str(v)


class Printer:
    """Verbindungslogik ohne GUI. emit(level, payload): level = status|info|dim|warn|alarm|error."""

    def __init__(self, ip, emit):
        self.ip, self.emit = ip, emit
        self.state = {}
        self.changed = {}          # feld -> zeit der letzten Änderung
        self.history = deque(maxlen=6000)  # (zeit, düse, düse_soll, bett, bett_soll, zustand)
        self.detector = Detector()
        self.last_err = (0, 0)
        self.session_errors = []   # (zeit, code, titel)
        self.moonraker = False
        self.last_klipper = ""
        self.seen_gcode = 0.0
        self.running = True
        self.ws = None
        self.connected = False
        self.started = time.time()
        self.last_msg = 0.0
        self.msg_times = deque(maxlen=2000)
        self.gaps = []             # (zeit, dauer_s)
        self.in_gap = False
        self.reconnects = 0
        self.events = deque(maxlen=500)     # (zeit, feld, alt, neu) – Ablauf ohne Dauerrauschen
        self.positions = deque(maxlen=600)  # (zeit, (x, y, z))
        self.attempt_start = None
        self.err_state = None
        self.error_hook = None      # App: Selbstheilung automatisch starten
        self.layer_plan = []        # Schichten, bei denen M600 (Filamentwechsel) kommt
        self.layer_done = set()
        self.z_default = 0.0        # gemerkter Z-Offset, wird bei Schicht 1 jedes Drucks gesetzt
        self.z_applied = False
        self.runout_pause = False   # bei Filamentsensor-Meldung selbst pausieren
        self.night_cfg = dict(NIGHT_DEFAULT)
        self.night_manual = None    # None = nach Uhrzeit, True/False = von Hand
        self.night_on = None        # zuletzt angewendeter Modus in diesem Druck (None = noch keiner)
        self.day = {}               # Werte des Druckers vor dem Nachtmodus
        self.light_was_on = None
        self.last_enforce = 0.0
        self.lock = threading.Lock()

    # ---------- Creality-WebSocket (Port 9999) ----------
    def start(self):
        self.ws = websocket.WebSocketApp(
            f"ws://{self.ip}:9999",
            on_open=lambda ws: self._opened(),
            on_message=lambda ws, m: self.handle_message(m),
            on_error=lambda ws, e: self.emit("warn", f"WebSocket: {e}"),
            on_close=lambda ws, *a: self._closed(),
        )
        threading.Thread(target=self.ws.run_forever, kwargs={"reconnect": 5}, daemon=True).start()
        threading.Thread(target=self.poll_moonraker, daemon=True).start()
        threading.Thread(target=self.watchdog, daemon=True).start()

    def _opened(self):
        if self.last_msg:
            self.reconnects += 1
        self.connected = True
        self.last_msg = time.time()
        self.emit("info", f"Verbunden mit {self.ip}:9999")

    def _closed(self):
        if self.connected and self.running:
            self.emit("warn", "Verbindung getrennt – neuer Versuch in 5 s")
        self.connected = False

    def stop(self):
        self.running = False
        if self.ws:
            self.ws.close()

    def watchdog(self):
        while self.running:
            time.sleep(2)
            with self.lock:
                found = self.detector.tick(time.time(), self.state)
            for level, text in found:
                self.emit(level, text)
            try:
                self.night_tick()
            except Exception as e:  # Nachtmodus darf die Überwachung nie stoppen
                self.emit("warn", f"Nachtmodus: {e}")
            gap = time.time() - self.last_msg
            if self.connected and gap > 30 and not self.in_gap:
                self.in_gap = True
                self.emit("alarm", "Seit 30 s keine Daten vom Drucker – WLAN-Aussetzer oder Drucker hängt")

    def handle_message(self, msg):
        t = time.time()
        if self.in_gap:
            self.in_gap = False
            self.gaps.append((now_str(), round(t - self.last_msg)))
            self.emit("info", f"Daten wieder da nach {t - self.last_msg:.0f} s")
        self.last_msg = t
        self.msg_times.append(t)
        if "heart_beat" in msg:  # Drucker trennt sonst die Verbindung
            self.ws.send("ok")
            return
        try:
            data = json.loads(msg)
        except ValueError:
            return
        if not isinstance(data, dict):
            return

        first = not self.state
        old_state = self.state.get("state")
        for k, v in data.items():  # Zustandswechsel live mitprotokollieren
            old = self.state.get(k)
            if old == v or k not in self.state:  # erstes Paket nach dem Verbinden ist kein Wechsel
                continue
            self.changed[k] = t
            if not NOISY_FIELDS.search(k) and k != "err":
                self.events.append((t, k, old, v))
            if k == "autoLevelResult":
                self.record_z(v)
            if k == "autohome":
                self.emit("dim", f"Referenzfahrt: {home_text(v)}  ({v})")
            elif k == "state":
                self.emit("dim", f"Zustand: {state_text(old)} → {state_text(v)}")
            elif k != "err" and WATCH_FIELDS.search(k) and not isinstance(v, (dict, list)):
                self.emit("dim", f"{k}: {old} → {v}")
        pos = parse_pos(data.get("curPosition"))
        if pos and (not self.positions or self.positions[-1][1] != pos):
            self.positions.append((t, pos))
        self.state.update(data)  # Drucker schickt nur geänderte Felder
        new_state = self.state.get("state")
        if new_state == 1 and old_state not in (None, 1):
            self.attempt_start = t
            self.z_applied = False
            self.night_on = None    # Modus für den neuen Druck neu setzen
            self.emit("info", "Druckstart erkannt – Ablauf wird mitgeschnitten")
            lim, cur = warm_limit(), num(self.state.get("nozzleTemp"))
            if lim and cur is not None and cur > lim["duese"]:
                self.emit("alarm", f"Druckstart mit warmem Kopf: Düse {cur:.0f} °C – im Wärme-Test ging die "
                                   f"Z-Referenz erst unter {lim['duese']:.0f} °C wieder. 2194 ist wahrscheinlich.")
        self.history.append((t, num(self.state.get("nozzleTemp")), num(self.state.get("targetNozzleTemp")),
                             num(self.state.get("bedTemp0")), num(self.state.get("targetBedTemp0")),
                             self.state.get("state")))
        err = data.get("err")
        reported = False
        if isinstance(err, dict):
            ident = (err.get("errcode", 0), err.get("key", 0))
            if any(ident) and ident != self.last_err:
                self.on_error(ident, at_connect=first)
                reported = True
            elif not any(ident) and any(self.last_err):
                self.emit("info", "Fehler am Drucker quittiert")
            self.last_err = ident
        # gleicher Code bleibt stehen -> Drucker sendet err nicht neu; Wiederholung am Zustandswechsel erkennen
        if not reported and any(self.last_err) \
                and new_state != old_state and new_state == self.err_state and old_state is not None:
            self.on_error(self.last_err, again=True)
        with self.lock:
            found = self.detector.feed(t, data, self.state)
        for level, text in found:
            self.emit(level, text)
        self.watch_print(data, old_state)
        self.emit("status", dict(self.state))

    def record_z(self, value):
        """autoLevelResult ('2:0.04') = Messwert der Auto-Kalibrierung; Verlauf speichern, Ausreißer melden."""
        m = re.match(r"\s*(\d+)\s*:\s*(-?[\d.]+)", str(value or ""))
        if not m:
            return
        z = float(m[2])
        hist = load_json(ZFILE, [])
        prev = [h["wert"] for h in hist[-10:]]
        hist.append({"zeit": now_str(), "nr": int(m[1]), "wert": z,
                     "datei": Path(str(self.state.get("printFileName") or "")).name})
        save_json(ZFILE, hist[-500:])
        if len(prev) >= 3:
            med = statistics.median(prev)
            if abs(z - med) > 0.05:
                self.emit("warn", f"Z-Kalibrierung misst {z:+.3f} mm, sonst um {med:+.3f} mm – Abweichung "
                                  f"{z - med:+.3f} mm. Düse sauber? Bett/PEI-Platte plan? Erste Schicht beobachten.")

    def watch_print(self, data, old_state):
        """Schichtplan, gemerkter Z-Offset und Filamentsensor während des Drucks."""
        layer = data.get("layer")
        if layer == 1 and self.state.get("state") == 1 and self.z_default and not self.z_applied:
            self.z_applied = True
            self.send_gcode(f"SET_GCODE_OFFSET Z={self.z_default:.3f}")
            self.emit("info", f"Gemerkten Z-Offset {self.z_default:+.3f} mm für diesen Druck gesetzt")
        if isinstance(layer, int) and self.state.get("state") == 1:
            for target in self.layer_plan:
                if layer >= target and target not in self.layer_done:
                    self.layer_done.add(target)
                    self.send_gcode("M600")
                    self.emit("push", f"Schicht {target}: Filamentwechsel – Drucker pausiert. Filament wechseln, "
                                      "dann 'Weiter' drücken.")
        for k in ("materialStatus", "materialDetect"):
            if k in data and k in self.changed and self.changed[k] >= self.last_msg and old_state == 1:
                if self.runout_pause:
                    self.send_gcode("PAUSE")
                self.emit("alarm", f"Filamentsensor meldet {k} = {data[k]} – Filament leer oder gerissen? "
                                   + ("Druck pausiert. " if self.runout_pause else "")
                                   + "Im Tab 'Druck' wechseln, dann 'Weiter'.")

    def data_rate(self):
        t = time.time()
        return sum(1 for x in self.msg_times if t - x <= 60)

    def on_error(self, ident, at_connect=False, again=False):
        errcode, key = ident
        code = int(key or errcode)
        now = time.time()
        self.err_state = self.state.get("state")
        lines = explain_code(code)
        self.session_errors.append((now_str(), code, lines[0]))
        self.emit("error", f"Druckerfehler{' ERNEUT' if again else ''}: key={key}, errcode={errcode}")
        for line in lines:
            self.emit("warn", line)

        stats = load_json(STATSFILE, {})
        earlier = stats.get(str(code), [])
        if at_connect:
            self.emit("info", "   Der Fehler stand beim Verbinden schon an – was davor passierte, sieht die App nicht. "
                              "Neuen Versuch starten, dann wird der Ablauf aufgezeichnet.")
        else:
            if earlier:
                self.emit("warn", f"   Schon {len(earlier)}x aufgetreten, zuletzt {earlier[-1]}")
            stats[str(code)] = earlier + [datetime.now().strftime("%d.%m.%Y %H:%M")]
            save_json(STATSFILE, stats)

        analysis = self.failure_analysis(now, at_connect)
        for line in analysis["text"]:
            self.emit("info", "   " + line)

        prev = self.previous_failure(code)
        if prev and analysis.get("position") and prev.get("position"):
            same = all(abs(a - b) < 2 for a, b in zip(analysis["position"], prev["position"]))
            p1 = "X{} Y{} Z{}".format(*prev["position"])
            self.emit("warn", f"   Letzter Fehler {code} ({prev.get('zeit')}): Kopf bei {p1}"
                              + (f", nach {prev['dauer_s']} s" if prev.get("dauer_s") else "")
                              + (" → GLEICHE Stelle: reproduzierbar, eher Sensor/Mechanik als Wackelkontakt"
                                 if same else " → andere Stelle: eher Wackelkontakt/Kabel"))

        snap = LOGDIR / f"fehler_{code}_{datetime.now():%Y%m%d_%H%M%S}.json"
        recent = [h for h in list(self.history) if now - h[0] <= 120]
        save_json(snap, {"fehler": {"errcode": errcode, "key": key, "erklaerung": lines},
                         "analyse": {k: v for k, v in analysis.items() if k != "text"} | {"zeit": now_str()},
                         "analyse_text": analysis["text"], "status": self.state, "verlauf_2min": recent,
                         "ablauf": [(datetime.fromtimestamp(t).strftime("%H:%M:%S"), k, a, b)
                                    for t, k, a, b in self.events if now - t <= 600],
                         "positionen": [(round(t, 1), p) for t, p in self.positions if now - t <= 600],
                         "anomalien_vorher": self.detector.anomalies[-10:]})
        self.emit("info", f"   Schnappschuss: {snap.resolve()}")
        if self.error_hook and not at_connect:
            self.error_hook(code)

    def failure_analysis(self, now, at_connect):
        """Was hat der Drucker vor dem Fehler gemacht? Liefert Text + Kennwerte für den Vergleich."""
        out, res = [], {}
        start = self.attempt_start if self.attempt_start and now - self.attempt_start < 900 else None
        if start and not at_connect:
            res["dauer_s"] = round(now - start)
            out.append(f"Abbruch {now - start:.0f} s nach dem Druckstart")
        pos = parse_pos(self.state.get("curPosition"))
        if pos:
            res["position"] = pos
            out.append("Kopfposition beim Fehler: X{} Y{} Z{}".format(*pos))
            ph = phase_of(pos)
            if ph:
                res["phase"] = ph
                out.append(f"→ Phase laut KE-Konfiguration: {ph}")
        homes = [(t, v) for t, k, a, v in self.events if k == "autohome" and (not start or t >= start)]
        home_now = self.state.get("autohome")
        out.append(f"Referenzfahrt beim Fehler: {home_text(home_now)}")
        best = max((v for _, v in homes), key=lambda v: str(v).count(":1"), default=home_now)
        axes = dict(re.findall(r"([XYZ]):\s*(\d)", str(best or "")))
        if axes.get("X") == "1" and axes.get("Y") == "1" and axes.get("Z") != "1":
            res["befund"] = "Z-Referenz gescheitert"
            out.append("→ X und Y wurden referenziert, Z nie: die Z-Referenzfahrt mit dem CR-Touch ist gescheitert")
        elif homes and axes.get("Z") == "1":
            res["befund"] = "nach Referenzfahrt"
            out.append("→ Alle Achsen waren referenziert – Fehler danach (Kalibrierung/Z-Offset/Leveling)")
        if self.state.get("autoLevelResult"):
            out.append(f"autoLevelResult: {self.state['autoLevelResult']}")
        moves = [p for t, p in self.positions if not start or t >= start][-6:]
        if len(moves) >= 2:
            z = [m[2] for m in moves]
            out.append("Letzte Kopfpositionen: " + " → ".join("X{:g} Y{:g} Z{:g}".format(*m) for m in moves))
            if z[-1] < z[0] - 0.5:
                out.append(f"→ Z-Anzeige sank von {z[0]:g} auf {z[-1]:g} mm und blieb dort stehen "
                           "(ohne Z-Referenz nur relativ aussagekräftig)")
        steps = [(t, k, a, v) for t, k, a, v in self.events if (not start or t >= start - 2) and now - t <= 600]
        if steps:
            out.append("Ablauf:")
            out += [f"   {datetime.fromtimestamp(t):%H:%M:%S}  {k}: {a} → {v}" for t, k, a, v in steps[-12:]]
        return {**res, "text": out}

    def previous_failure(self, code):
        """Analyse des letzten gespeicherten Fehlers mit gleichem Code (aus früheren Schnappschüssen)."""
        for f in sorted(LOGDIR.glob(f"fehler_{code}_*.json"), reverse=True):
            a = load_json(f, {}).get("analyse")
            if a and a.get("position"):
                return a
        return None

    # ---------- Geschwindigkeit & Nachtmodus ----------
    def set_speed(self, pct):
        pct = max(10, min(300, int(pct)))
        self.send_gcode(f"M220 S{pct}")
        return pct

    def set_max_speed(self, mms):   # harte Obergrenze in mm/s, gilt für alle Bewegungen bis zum Neustart
        mms = max(20, min(500, int(mms)))
        self.send_gcode(f"SET_VELOCITY_LIMIT VELOCITY={mms}")
        return mms

    def set_light(self, on):
        if self.ws and self.ws.sock and self.ws.sock.connected:
            self.ws.send(json.dumps({"method": "set", "params": {"lightSw": 1 if on else 0}}))

    def night_wanted(self):
        if self.night_manual is not None:
            return self.night_manual
        c = self.night_cfg
        return bool(c.get("auto")) and in_window(datetime.now().strftime("%H:%M"), c["von"], c["bis"])

    def apply_mode(self, night):
        c = self.night_cfg
        if night:
            if not self.day:  # Tageswerte nur einmal merken, bevor wir sie ändern
                self.day = {"tempo": int(num(self.state.get("curFeedratePct")) or 100),
                            "beschl": int(num(self.state.get("accelerationLimits")) or 5000)}
            self.send_gcode(f"M220 S{c['tempo']}", quiet=True)
            self.send_gcode(f"SET_VELOCITY_LIMIT ACCEL={c['beschl']}", quiet=True)
            if c.get("licht_aus") and self.state.get("lightSw") == 1:
                self.light_was_on = True
                self.set_light(False)
            self.emit("push", f"Nachtmodus an: Tempo {c['tempo']} %, Beschleunigung {c['beschl']} mm/s², "
                              f"Bauteillüfter max. {c['luefter']} %" + (", Licht aus" if c.get("licht_aus") else ""))
        else:
            day = self.day or {"tempo": 100, "beschl": 5000}
            self.send_gcode(f"M220 S{day['tempo']}", quiet=True)
            self.send_gcode(f"SET_VELOCITY_LIMIT ACCEL={day['beschl']}", quiet=True)
            if self.light_was_on:
                self.set_light(True)
                self.light_was_on = None
            if self.night_on:  # nur melden, wenn vorher wirklich Nacht war
                self.emit("push", f"Nachtmodus aus: wieder Tempo {day['tempo']} %, Beschleunigung {day['beschl']} mm/s²")
            self.day = {}
        self.night_on = night

    def night_tick(self):
        """Alle 2 s: Modus nach Uhrzeit/Hand setzen und gegen Slicer-Befehle durchsetzen (die setzen Lüfter und
        Beschleunigung pro Schicht neu)."""
        if self.state.get("state") != 1:
            return
        want = self.night_wanted()
        if want != self.night_on and (want or self.night_on is not None):
            self.apply_mode(want)
        if not self.night_on or time.time() - self.last_enforce < 5:
            return
        c = self.night_cfg
        fan = num(self.state.get("modelFanPct"))
        accel = num(self.state.get("accelerationLimits"))
        if fan is not None and fan > c["luefter"] + 1:
            self.send_gcode(f"M106 S{round(c['luefter'] * 2.55)}", quiet=True)
            self.last_enforce = time.time()
        if accel is not None and accel > c["beschl"]:
            self.send_gcode(f"SET_VELOCITY_LIMIT ACCEL={c['beschl']}", quiet=True)
            self.last_enforce = time.time()

    def send_gcode(self, cmd, quiet=False):
        if not quiet:
            self.emit("info", f"> {cmd}")
        if self.ws and self.ws.sock and self.ws.sock.connected:
            self.ws.send(json.dumps({"method": "set", "params": {"gcodeCmd": cmd}}))
            return True
        self.emit("warn", "Nicht verbunden – Befehl nicht gesendet")
        return False

    # ---------- Moonraker (Port 7125), optional ----------
    def mr_get(self, path, raw=False):
        with urllib.request.urlopen(f"http://{self.ip}:7125{path}", timeout=3) as r:
            return r.read() if raw else json.load(r)["result"]

    def mr_gcode(self, script, timeout=60):
        """G-Code über Moonraker – wartet bis fertig, wirft RuntimeError mit Klipper-Fehlertext."""
        req = urllib.request.Request(f"http://{self.ip}:7125/printer/gcode/script",
                                     data=json.dumps({"script": script}).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)["result"]
        except urllib.error.HTTPError as e:
            try:
                msg = json.load(e).get("error", {}).get("message", str(e))
            except ValueError:
                msg = str(e)
            raise RuntimeError(msg) from None

    def moonraker_once(self):
        r = self.mr_get("/printer/objects/query?webhooks&print_stats")["status"]
        if not self.moonraker:
            self.moonraker = True
            self.emit("info", "Moonraker gefunden – Klipper-Fehlertexte, Sondentest und klippy.log aktiv")
        wh, ps = r["webhooks"], r.get("print_stats", {})
        self.printing = ps.get("state") == "printing"
        problem = ""
        if wh.get("state") in ("error", "shutdown"):
            problem = f"Klipper {wh['state']}: {wh.get('state_message', '').strip()}"
        elif ps.get("state") == "error":
            problem = f"Druckfehler: {ps.get('message', '')}"
        if problem and problem != self.last_klipper:
            self.emit("error", problem)
            self.explain_line(problem)
        self.last_klipper = problem
        for e in self.mr_get("/server/gcode_store?count=100")["gcode_store"]:
            if e["time"] > self.seen_gcode:
                self.seen_gcode = e["time"]
                text = e["message"]
                stamp = datetime.fromtimestamp(e["time"]).strftime("%H:%M:%S")
                self.emit("error" if text.startswith("!!") else "dim",
                          f"[Klipper {stamp}] {'>' if e['type'] == 'command' else '<'} {text}")
                self.explain_line(text)

    def explain_line(self, text):
        for rx, txt in LOG_PATTERNS:
            m = rx.search(text)
            if m:
                self.emit("warn", "   ↳ " + (txt or explain_code(int(m.group(1)))[0]))
                return

    def poll_moonraker(self):
        while self.running:
            try:
                self.moonraker_once()
            except Exception:
                if self.moonraker:
                    self.emit("warn", "Moonraker nicht mehr erreichbar")
                self.moonraker = False
            time.sleep(3)

    def download_klippy_log(self):
        for path in ("/server/files/logs/klippy.log", "/server/files/klippy.log"):
            try:
                return self.mr_get(path, raw=True)
            except Exception:
                continue
        return None


# ---------------------------------------------------------------------------
# Diagnose-Tests
# ---------------------------------------------------------------------------
HEAT_TESTS = {  # name: (feld, soll-feld, anzeige, befehl, ziel °C, timeout s, history-index)
    "Heiztest Düse": ("nozzleTemp", "targetNozzleTemp", "Düse", "M104", 200, 300, 1),
    "Heiztest Bett": ("bedTemp0", "targetBedTemp0", "Bett", "M140", 60, 600, 3),
}
PROBE_RE_RESULT = re.compile(r"probe accuracy results:.*?range ([\d.]+).*?standard deviation ([\d.]+)", re.I)


class Diagnostics:
    HOLD = 60  # s Haltezeit für die Stabilitätsmessung

    def __init__(self, printer, emit, ask=None):
        self.p, self.emit = printer, emit
        self.ask = ask or (lambda title, text, kind="yesno": True)  # GUI-Dialog, in Tests ersetzbar
        self.abort = threading.Event()
        self.path_ok = False

    def save(self, test, result):
        hist = load_json(DIAGFILE, {})
        prev = (hist.get(test) or [None])[-1]
        hist.setdefault(test, []).append(result)
        save_json(DIAGFILE, hist)
        return prev

    def heaters_off(self):
        self.abort.set()
        self.p.send_gcode("M104 S0", quiet=True)
        self.p.send_gcode("M140 S0", quiet=True)

    def wait(self, seconds):
        return self.abort.wait(seconds)  # True = abgebrochen

    def heat_test(self, test):
        key, tkey, name, cmd, target, timeout, idx = HEAT_TESTS[test]
        start = num(self.p.state.get(key))
        if start is None:
            return self.emit("warn", f"{test}: noch keine Temperaturdaten – erst verbinden")
        if start > target - 20:
            return self.emit("warn", f"{test}: {name} ist noch {start:.0f} °C warm – erst unter {target - 20} °C abkühlen lassen")
        self.emit("info", f"===== {test}: {start:.0f} → {target} °C =====")
        t0 = time.time()
        if not self.p.send_gcode(f"{cmd} S{target}"):
            return
        t_reach, samples = None, []

        def sample():
            cur = num(self.p.state.get(key))
            if cur is not None:
                samples.append((time.time(), cur))
            return cur
        try:
            while time.time() - t0 < timeout:
                if self.wait(0.5):
                    return self.emit("warn", f"{test} abgebrochen")
                cur = sample()
                if cur is not None and cur >= target - 2:
                    t_reach = time.time() - t0
                    break
            if t_reach is not None:
                self.emit("info", f"   Ziel erreicht nach {t_reach:.0f} s – halte {self.HOLD} s zur Stabilitätsmessung …")
                hold_end = time.time() + self.HOLD
                while time.time() < hold_end:
                    if self.wait(0.5):
                        return self.emit("warn", f"{test} abgebrochen")
                    sample()
        finally:
            self.p.send_gcode(f"{cmd} S0")
        result = {"zeit": now_str(), "start": round(start, 1), "ziel": target}
        verdict = []
        if t_reach is None:
            mx = max((v for _, v in samples), default=start)
            result.update(erreicht=False, max=round(mx, 1))
            verdict.append(("alarm", f"Ziel in {timeout} s nicht erreicht (max {mx:.0f} °C) – Heizung defekt/schwach"))
        else:
            ramp = [(t, v) for t, v in samples if start + 10 <= v <= target - 10]
            rate = (ramp[-1][1] - ramp[0][1]) / max(ramp[-1][0] - ramp[0][0], 1) * 60 if len(ramp) >= 2 else None
            hold = [v for t, v in samples if t >= t0 + t_reach]
            over = max(hold) - target if hold else 0
            sigma = statistics.pstdev(hold) if len(hold) >= 2 else 0
            result.update(erreicht=True, sekunden=round(t_reach), rate=rate and round(rate, 1),
                          ueberschwingen=round(over, 1), sigma=round(sigma, 2))
            verdict.append(("info", f"Aufheizzeit {t_reach:.0f} s" + (f", Rampe {rate:.0f} °C/min" if rate else "")))
            verdict.append(("warn" if over > 8 else "info", f"Überschwingen {over:+.1f} °C"
                            + (" – PID-Tuning empfohlen" if over > 8 else " – ok")))
            verdict.append(("warn" if sigma > 1 else "info", f"Stabilität σ {sigma:.2f} °C"
                            + (" – unruhig: PID oder Thermistor-Kontakt" if sigma > 1 else " – ok")))
        prev = self.save(test, result)
        if prev and prev.get("erreicht") and result.get("erreicht") and abs(prev["start"] - result["start"]) < 8:
            ratio = result["sekunden"] / max(prev["sekunden"], 1)
            msg = f"Vergleich mit {prev['zeit']}: {prev['sekunden']} s → {result['sekunden']} s"
            verdict.append(("warn", msg + " – deutlich langsamer! Heizpatrone/Heizbett, Stecker, Netzteil prüfen")
                           if ratio > 1.25 else ("info", msg))
        elif not prev:
            verdict.append(("info", "Erster Lauf – wird ab jetzt als Vergleich genutzt"))
        for level, text in verdict:
            self.emit(level, "   " + text)
        self.emit("info", f"===== {test} fertig, Heizung aus =====")

    def probe_test(self):
        if not self.p.moonraker:
            return self.emit("warn", "Sondentest braucht Moonraker (Port 7125) – ohne Root sieht die App die Messwerte nicht")
        self.emit("info", "===== Sondentest: G28 + PROBE_ACCURACY (10 Messungen in der Bettmitte) =====")
        since = time.time() - 1
        try:
            self.p.mr_gcode("G28", 180)
            if self.abort.is_set():
                return self.emit("warn", "Sondentest abgebrochen")
            self.p.mr_gcode("PROBE_ACCURACY SAMPLES=10", 300)
        except Exception as e:
            self.emit("error", f"   Klipper meldet: {e}")
            self.p.explain_line(str(e))
            return
        text = "\n".join(e["message"] for e in self.p.mr_get("/server/gcode_store?count=60")["gcode_store"]
                         if e["time"] >= since)
        m = PROBE_RE_RESULT.search(text)
        if not m:
            return self.emit("warn", "   Kein Ergebnis gefunden – Ausgabe steht im Log")
        rng, sd = float(m[1]), float(m[2])
        level, note = (("info", "sehr gut") if rng <= 0.02 else ("warn", "grenzwertig – Sonde reinigen/Halter prüfen")
                       if rng <= 0.05 else ("alarm", "schlecht – Sonde/Stift/Halterung wackelt, CR-Touch prüfen oder tauschen"))
        self.emit(level, f"   Streuung {rng:.4f} mm, σ {sd:.4f} mm → {note}")
        prev = self.save("Sondentest", {"zeit": now_str(), "range": rng, "sigma": sd})
        if prev:
            self.emit("info", f"   Letzter Test {prev['zeit']}: Streuung {prev['range']:.4f} mm")

    # ---------- Referenzfahrt / CR-Touch (Fehler 2194) ----------
    def axes(self):
        return dict(re.findall(r"([XYZ]):\s*(\d)", str(self.p.state.get("autohome") or "")))

    def wait_until(self, cond, timeout):
        end = time.time() + timeout
        while time.time() < end:
            if self.abort.is_set():
                return "abbruch"
            r = cond()
            if r:
                return r
            time.sleep(0.25)
        return "timeout"

    def check_path(self):
        """Kommen Befehle über WLAN an? Sichtbare Wirkung: Bett-Sollwert kurz auf 30 °C."""
        if self.path_ok:
            return True
        t0 = time.time()
        self.p.send_gcode("M140 S30", quiet=True)
        r = self.wait_until(lambda: num(self.p.state.get("targetBedTemp0")) == 30 or None, 8)
        self.p.send_gcode("M140 S0", quiet=True)
        if r is True:
            self.path_ok = True
            self.emit("dim", f"Befehlsweg ok ({time.time() - t0:.1f} s)")
            return True
        self.emit("alarm", "Befehle über WLAN kommen nicht an (Bett-Sollwert änderte sich nicht) – Test abgebrochen")
        return False

    def home_axis(self, axis, timeout):
        """G28 X oder G28 Y nach M84; ok, sobald autohome die Achse als referenziert meldet."""
        t0 = time.time()
        if not self.p.send_gcode(f"G28 {axis}"):
            return "fehler", 0

        def cond():
            if self.p.changed.get("err", 0) > t0:
                return "fehler"
            return "ok" if self.p.changed.get("autohome", 0) > t0 and self.axes().get(axis) == "1" else None
        return self.wait_until(cond, timeout), time.time() - t0

    def crtouch_test(self):
        self.emit("info", "===== CR-Touch-Selbsttest (keine Bewegung der Achsen) =====")
        if not self.check_path():
            return
        answers = {}
        for cmd, wait, key, question in (
                ("BLTOUCH_DEBUG COMMAND=pin_down", 2, "down", "Ist der Stift des CR-Touch jetzt AUSGEFAHREN (ragt nach unten)?"),
                ("BLTOUCH_DEBUG COMMAND=pin_up", 2, "up", "Ist der Stift jetzt wieder EINGEFAHREN?"),
                ("BLTOUCH_DEBUG COMMAND=self_test", 8, "self", "Ist der Stift beim Selbsttest mehrmals aus- und eingefahren?\n"
                                                              "(Nein wählen, wenn die LED rot blinkt)")):
            if cmd.endswith("pin_down"):
                self.p.send_gcode("BLTOUCH_DEBUG COMMAND=reset")
                if self.wait(1):
                    return
            self.p.send_gcode(cmd)
            if self.wait(wait):
                return
            answers[key] = self.ask("CR-Touch-Selbsttest", question, "yesno")
        self.p.send_gcode("BLTOUCH_DEBUG COMMAND=reset")
        if all(answers.values()):
            verdict = ("info", "Mechanik und Ansteuerung ok → als Nächstes Finger-Test (prüft die Signalleitung zurück)")
        elif not answers["down"] and not answers["up"]:
            verdict = ("alarm", "Stift reagiert gar nicht → Ansteuerung kommt nicht an: Flachbandkabel zum Druckkopf, "
                                "CR-Touch-Stecker am Düsenboard (E3V3-NOZZLE) prüfen, sonst Sensor defekt")
        elif answers["down"] and not answers["up"]:
            verdict = ("alarm", "Stift fährt aus, aber nicht wieder ein → klemmt/verschmutzt oder Sensor defekt")
        else:
            verdict = ("alarm", "Selbsttest gescheitert → CR-Touch defekt oder Versorgung instabil (Stecker prüfen)")
        self.emit(*verdict)
        self.save("CR-Touch-Selbsttest", {"zeit": now_str(), **answers, "ergebnis": verdict[1]})

    def finger_test(self):
        self.emit("info", "===== Finger-Test: Löst das CR-Touch-Signal die Z-Referenz aus? =====")
        if not self.check_path():
            return
        xy = self.axes()
        cmd = "G28 Z" if xy.get("X") == "1" and xy.get("Y") == "1" else "G28"
        t0 = time.time()
        if not self.p.send_gcode(cmd):
            return
        at_park = lambda: (self.p.changed.get("curPosition", 0) > t0 and
                           near((parse_pos(self.p.state.get("curPosition")) or (0, 0, 0))[:2], (110, 83))) or None
        r = self.wait_until(at_park, 90)
        if r is not True:
            return self.emit("warn", f"Kopf kam nicht an der Z-Parkposition X110 Y83 an ({r}) – erst 'Referenzfahrt "
                                     "Schritt für Schritt' machen")
        self.emit("alarm", "JETZT: Sobald Z nach unten fährt, den ausgefahrenen Stift von unten hochdrücken!")
        res, dt = self.home_result_after(t0, 90)
        pressed = self.ask("Finger-Test", "Hast du den Stift hochgedrückt, während Z nach unten fuhr?", "yesno")
        if res == "ok":
            verdict = ("info", "Z hat auf deinen Finger reagiert → Signalleitung und Sensor-Elektronik ok. Ursache eher: "
                               "Stift löst am Bett nicht aus (Stift verbogen/verschmutzt, Halter locker, Bett zu tief) "
                               "→ als Nächstes Homing-Serie")
        elif pressed:
            verdict = ("alarm", "Z hat NICHT reagiert, obwohl du gedrückt hast → Signal kommt nicht zurück: "
                                "Flachbandkabel, CR-Touch-Stecker am Düsenboard oder Sensor defekt")
        else:
            verdict = ("warn", "Ohne Drücken nicht aussagekräftig – Test wiederholen")
        self.emit(*verdict)
        self.emit("warn", "Achtung: Die Z-Höhe ist jetzt vom Finger gesetzt und falsch – der nächste Druck "
                          "macht ohnehin eine neue Referenzfahrt.")
        self.save("Finger-Test", {"zeit": now_str(), "ergebnis": res, "gedrueckt": pressed, "befund": verdict[1]})

    def home_result_after(self, t0, timeout):
        """Wartet nach gestartetem G28 auf Erfolg (Kopf bei X110 Y110 Z5) oder Fehler."""
        def cond():
            if self.p.changed.get("err", 0) > t0 or (self.p.changed.get("state", 0) > t0 and self.p.state.get("state") == 3):
                return "fehler"
            ax = self.axes()
            if self.p.changed.get("autohome", 0) > t0 and ax and all(v == "0" for v in ax.values()):
                return "fehler"
            if self.p.changed.get("curPosition", 0) > t0 and near(parse_pos(self.p.state.get("curPosition")), Z_HOMED_POS):
                return "ok"
            return None
        return self.wait_until(cond, timeout), time.time() - t0

    def homing_steps(self):
        self.emit("info", "===== Referenzfahrt Schritt für Schritt =====")
        if not self.check_path():
            return
        self.p.send_gcode("M84")  # Motoren aus -> alle Achsen gelten als nicht referenziert
        if self.wait(2):
            return
        for axes, timeout, what in (("X", 40, "Endstopp"), ("Y", 40, "Endstopp"), ("Z", 120, "mit CR-Touch")):
            self.emit("info", f"   G28 {axes} ({what}) …")
            t0 = time.time()
            if axes == "Z":
                self.p.send_gcode("G28 Z")
                res, dt = self.home_result_after(t0, timeout)
            else:
                res, dt = self.home_axis(axes, timeout)
            pos = parse_pos(self.p.state.get("curPosition"))
            where = "X{:g} Y{:g} Z{:g}".format(*pos) if pos else "?"
            if res != "ok":
                hint = {"X": "X-Endschalter/Kabel, Riemen, Hindernis links", "Y": "Y-Endschalter/Kabel, Riemen, Hindernis vorne",
                        "Z": "CR-Touch: Selbsttest + Finger-Test machen"}[axes]
                if res == "timeout" and axes != "Z":
                    hint += " (oder der Drucker meldet 'autohome' nicht – dann Ergebnis am Drucker prüfen)"
                self.emit("alarm", f"   G28 {axes}: {res} nach {dt:.0f} s bei {where} → {hint}")
                self.save("Referenzfahrt", {"zeit": now_str(), "gescheitert": axes, "ergebnis": res, "position": pos})
                return
            self.emit("info", f"   G28 {axes}: ok in {dt:.0f} s ({where})")
        self.emit("info", "   Alle Achsen referenziert – Referenzfahrt ist NICHT das Problem → Fehler liegt später "
                          "(Kalibrierung/Z-Offset/Leveling beim Druckstart)")
        self.save("Referenzfahrt", {"zeit": now_str(), "gescheitert": None})

    def homing_series(self, runs=5):
        self.emit("info", f"===== Homing-Serie: {runs}x komplette Referenzfahrt =====")
        if not self.check_path():
            return
        results = []
        for i in range(runs):
            t0 = time.time()
            if not self.p.send_gcode("G28"):
                return
            res, dt = self.home_result_after(t0, 150)
            if res == "abbruch":
                return self.emit("warn", "Homing-Serie abgebrochen")
            results.append(res == "ok")
            self.emit("info" if res == "ok" else "warn", f"   Lauf {i + 1}/{runs}: {res} ({dt:.0f} s)")
            if self.wait(2):
                return
        ok = sum(results)
        if ok == runs:
            verdict = ("info", f"{ok}/{runs} ok → Referenzfahrt stabil. Fehler beim Druckstart liegt danach "
                               "(Kalibrierung/Z-Offset): im Slicer/Drucker die Auto-Kalibrierung vor dem Druck testweise aus")
        elif ok == 0:
            verdict = ("alarm", f"0/{runs} ok → dauerhaft defekt: Selbsttest + Finger-Test zeigen, ob Sensor oder Kabel")
        else:
            verdict = ("alarm", f"{ok}/{runs} ok → SPORADISCH: typisch Wackelkontakt. Serie nochmal laufen lassen und "
                                "dabei das Flachbandkabel am Druckkopf leicht bewegen – fällt es dann öfter aus, ist es das Kabel")
        self.emit(*verdict)
        self.save("Homing-Serie", {"zeit": now_str(), "ok": ok, "laeufe": runs})

    # ---------- Fehler nur im warmen Zustand ----------
    def temps(self):
        return num(self.p.state.get("nozzleTemp")), num(self.p.state.get("bedTemp0"))

    def g28_once(self, label):
        t0 = time.time()
        if not self.p.send_gcode("G28"):
            return "fehler", 0
        res, dt = self.home_result_after(t0, 150)
        d, b = self.temps()
        self.emit("info" if res == "ok" else "warn",
                  f"   {label}: Referenzfahrt {res} ({dt:.0f} s) bei Düse {d or 0:.0f} °C, Bett {b or 0:.0f} °C")
        return res, dt

    def reset_retry(self):
        self.emit("info", "===== CR-Touch zurücksetzen + Referenzfahrt =====")
        if not self.check_path():
            return
        self.p.send_gcode("BLTOUCH_DEBUG COMMAND=reset")
        if self.wait(2):
            return
        res, _ = self.g28_once("Nach Reset")
        if res == "ok":
            self.emit("info", "Klappt nach Reset → der CR-Touch blieb im Fehlerzustand hängen. Umgehung: nach jedem "
                              "Druck diesen Knopf drücken statt aus/an und Stunden warten.")
        else:
            self.emit("warn", "Reset hilft nicht → eher Wärme/Wackelkontakt: Wärme-Test machen")
        self.save("Reset-Test", {"zeit": now_str(), "ergebnis": res})

    def thermal_test(self, heat_min=15, nozzle=220, bed=60, every_min=4, max_min=120):
        self.emit("info", f"===== Wärme-Test: kalt testen, {heat_min} min wie beim Drucken heizen, "
                          f"dann alle {every_min} min testen bis es wieder geht =====")
        if not self.check_path():
            return
        cold, _ = self.g28_once("Kalt")
        if cold == "abbruch":
            return
        if cold != "ok":
            self.emit("alarm", "Scheitert schon kalt → nicht temperaturabhängig: Selbsttest/Finger-Test/Homing-Serie")
            return self.save("Wärme-Test", {"zeit": now_str(), "kalt": cold})
        result = {"zeit": now_str(), "kalt": "ok", "heizen_min": heat_min, "versuche": []}
        try:
            self.p.send_gcode(f"M104 S{nozzle}")
            self.p.send_gcode(f"M140 S{bed}")
            self.emit("info", f"   Heize {heat_min} min (Düse {nozzle} °C, Bett {bed} °C, Kopf über der Bettmitte) …")
            if self.wait(heat_min * 60):
                return self.emit("warn", "Wärme-Test abgebrochen")
        finally:
            self.p.send_gcode("M104 S0")
            self.p.send_gcode("M140 S0")
        t_off = time.time()
        while time.time() - t_off < max_min * 60:
            minute = (time.time() - t_off) / 60
            res, _ = self.g28_once(f"{minute:.0f} min nach Heizende")
            if res == "abbruch":
                return
            d, b = self.temps()
            result["versuche"].append({"min": round(minute), "ergebnis": res, "duese": d, "bett": b})
            if res == "ok":
                break
            self.p.send_gcode("BLTOUCH_DEBUG COMMAND=reset", quiet=True)
            if self.wait(every_min * 60):
                return self.emit("warn", "Wärme-Test abgebrochen")
        tries = result["versuche"]
        if tries and tries[0]["ergebnis"] == "ok":
            verdict = ("info", "Klappt auch direkt nach dem Heizen → Wärme allein ist es nicht. Nach einem echten "
                               "Druck 'CR-Touch zurücksetzen' testen; sonst Bewegung/Kabel (Homing-Serie + Kabel bewegen).")
        elif tries and tries[-1]["ergebnis"] == "ok":
            last_fail = tries[-2] if len(tries) > 1 else tries[-1]
            ok = tries[-1]
            result["grenze"] = {"duese": max(ok["duese"] or 0, 35), "bett": ok["bett"], "minuten": ok["min"]}
            verdict = ("alarm", f"TEMPERATURABHÄNGIG bestätigt: warm gescheitert (Düse {last_fail['duese'] or 0:.0f} °C, "
                                f"Bett {last_fail['bett'] or 0:.0f} °C), nach {ok['min']} min wieder ok (Düse "
                                f"{ok['duese'] or 0:.0f} °C, Bett {ok['bett'] or 0:.0f} °C). Die App zeigt jetzt im Live-Tab "
                                "'Druckbereit' an. Ursache: Kabel/Stecker am Druckkopf öffnet bei Wärme oder CR-Touch "
                                "verträgt Wärme nicht → Stecker neu stecken, sonst CR-Touch tauschen.")
        else:
            verdict = ("alarm", f"Nach {max_min} min immer noch Fehler → Wärme-Test inkonsistent, Homing-Serie machen")
        self.emit(*verdict)
        result["befund"] = verdict[1]
        self.save("Wärme-Test", result)

    def cooldown(self):
        """Schneller abkühlen: Heizungen aus, Bauteillüfter voll, melden sobald unter der Wärme-Grenze."""
        lim = warm_limit()
        target = lim["duese"] if lim else 40
        self.emit("info", f"===== Schnell abkühlen bis Düse ≤ {target:.0f} °C"
                          + ("" if lim else " (Standardwert – Wärme-Test liefert den echten)") + " =====")
        if not self.check_path():
            return
        for cmd in ("M104 S0", "M140 S0", "M106 S255"):
            self.p.send_gcode(cmd)
        t0 = time.time()
        try:
            r = self.wait_until(lambda: (self.temps()[0] or 999) <= target or None, 3 * 3600)
        finally:
            self.p.send_gcode("M107")
        if r is True:
            d, b = self.temps()
            self.emit("alarm", f"Druckbereit: Düse {d:.0f} °C, Bett {b or 0:.0f} °C nach {(time.time() - t0) / 60:.0f} min")

    # ---------- Selbstcheck & Selbstheilung (laufen allein, ohne Rückfragen) ----------
    def heal_2194(self, source):
        """Heil-Leiter für 2194: Reset -> kalt werden lassen -> Motoren aus + warten. Prüft nach jeder Stufe."""
        self.emit("info", f"===== Selbstheilung 2194 ({source}) =====")
        if not self.check_path():
            return "kein Befehlsweg"
        lim = (warm_limit() or {}).get("duese", 35)
        stages = [("Reset", None), ("Abkühlen", lim), ("Motoren aus + 5 min", 300)]
        steps, cooled = [], False
        for i, (name, arg) in enumerate(stages, 1):
            if name == "Abkühlen":
                d = self.temps()[0]
                if d is not None and d > arg:
                    cooled = True
                    self.emit("info", f"   Stufe {i}/3: abkühlen bis Düse ≤ {arg:.0f} °C (Lüfter voll) …")
                    for cmd in ("M104 S0", "M140 S0", "M106 S255"):
                        self.p.send_gcode(cmd, quiet=True)
                    r = self.wait_until(lambda: (self.temps()[0] or 999) <= arg or None, 3600)
                    self.p.send_gcode("M107", quiet=True)
                    if r == "abbruch":
                        return "abgebrochen"
                else:
                    self.emit("info", f"   Stufe {i}/3: Kopf ist schon kalt ({d or 0:.0f} °C) – Test kalt")
            elif name.startswith("Motoren"):
                self.emit("info", f"   Stufe {i}/3: Motoren aus, {arg // 60} min Pause …")
                self.p.send_gcode("M84", quiet=True)
                if self.wait(arg):
                    return "abgebrochen"
            self.p.send_gcode("BLTOUCH_DEBUG COMMAND=reset", quiet=True)
            if self.wait(2):
                return "abgebrochen"
            res, _ = self.g28_once(f"Stufe {i}/3 ({name})")
            d, b = self.temps()
            steps.append({"stufe": name, "ergebnis": res, "duese": d, "bett": b})
            if res == "abbruch":
                return "abgebrochen"
            if res == "ok":
                meaning = {"Reset": "der CR-Touch hing im Fehlerzustand",
                           "Abkühlen": "der Fehler hängt an der Wärme" if cooled else
                                       "zweiter Versuch klappte – sporadisch, eher Wackelkontakt",
                           "Motoren aus + 5 min": "ein Zustand im Drucker hing, Wärme war es nicht"}[name]
                result = f"geheilt durch '{name}' – {meaning}"
                self.emit("push", f"Wieder druckbereit ({result}).")
                break
        else:
            result = "nicht heilbar per Software – Hardware: CR-Touch-Stecker/Flachbandkabel prüfen, Finger-Test machen"
            self.emit("alarm", f"Selbstheilung gescheitert: {result}")
        self.save("Selbstheilung", {"zeit": now_str(), "anlass": source, "stufen": steps, "ergebnis": result})
        return result

    def self_check(self):
        """Prüft alles, was ohne Hilfe geht: Befehlsweg, Fühler, Heizungen kurz, CR-Touch, Referenzfahrt."""
        self.emit("info", "===== Selbstcheck (läuft allein, ca. 3–5 min) =====")
        report = {"zeit": now_str()}
        if not self.check_path():
            return self.save("Selbstcheck", {**report, "befehlsweg": False})
        report["befehlsweg"] = True
        d, b = self.temps()
        if d is not None and b is not None and d < 40 and b < 40:
            ok = abs(d - b) < 6
            report["fuehler"] = ok
            self.emit("info" if ok else "warn", f"   Temperaturfühler in Ruhe: Düse {d:.1f} °C, Bett {b:.1f} °C – "
                      + ("plausibel" if ok else "weichen stark ab → Fühler/Kabel des abweichenden Heizers prüfen"))
        for key, cmd, target, name, seconds, min_rise in (("nozzleTemp", "M104", 80, "Düse", 60, 15),
                                                          ("bedTemp0", "M140", 40, "Bett", 90, 3)):
            start = num(self.p.state.get(key))
            if start is None or start > target - 10:
                self.emit("info", f"   Heizung {name}: übersprungen (schon {start or 0:.0f} °C warm)")
                continue
            self.p.send_gcode(f"{cmd} S{target}", quiet=True)
            aborted = self.wait(seconds)
            self.p.send_gcode(f"{cmd} S0", quiet=True)
            if aborted:
                return self.emit("warn", "Selbstcheck abgebrochen")
            rise = (num(self.p.state.get(key)) or start) - start
            ok = rise >= min_rise
            report[f"heizung_{name}"] = round(rise, 1)
            report[f"heizung_{name}_ok"] = ok
            self.emit("info" if ok else "alarm", f"   Heizung {name}: +{rise:.1f} °C in {seconds} s – "
                      + ("ok" if ok else "zu wenig → Heizelement, Stecker oder MOSFET prüfen"))
        self.p.send_gcode("BLTOUCH_DEBUG COMMAND=reset", quiet=True)
        if self.wait(2):
            return
        res, _ = self.g28_once("Referenzfahrt")
        report["referenz"] = res
        if res == "abbruch":
            return
        if res != "ok":
            report["heilung"] = self.heal_2194("Selbstcheck")
        bad = [k for k, v in report.items() if v is False or (k == "referenz" and v != "ok")]
        self.emit("push", "Selbstcheck fertig: " + ("alles ok" if not bad and res == "ok" else
                                                     f"Probleme bei {', '.join(bad) or 'Referenzfahrt'}"
                                                     + (f" – {report['heilung']}" if "heilung" in report else "")))
        self.save("Selbstcheck", report)

    # ---------- Filament (Creality-Makros des KE) ----------
    def filament(self, action):
        """Entladen/Laden über QUIT_MATERIAL/LOAD_MATERIAL (heizen auf 220 °C und fördern)."""
        macro, wait_s, done = {"entladen": ("QUIT_MATERIAL", 30, "Filament ist zurückgezogen – jetzt herausziehen."),
                               "laden": ("LOAD_MATERIAL", 60, "Geladen – kommt sauber Material aus der Düse? "
                                                              "Sonst 'Laden' noch einmal.")}[action]
        self.emit("info", f"===== Filament {action} =====")
        if not self.check_path():
            return
        t0 = time.time()
        self.p.send_gcode(macro)
        r = self.wait_until(lambda: (self.p.changed.get("targetNozzleTemp", 0) > t0
                                     and (num(self.p.state.get("targetNozzleTemp")) or 0) >= 200) or None, 15)
        if r is not True:
            return self.emit("alarm", f"Drucker reagiert nicht auf {macro} (Düse wird nicht geheizt) – über das "
                                      "Druckerdisplay wechseln")
        self.emit("info", "   Düse heizt …")
        r = self.wait_until(lambda: (num(self.p.state.get("nozzleTemp")) or 0) >= 215 or None, 300)
        if r is not True:
            return self.emit("warn", f"Filament {action}: Düse wurde nicht heiß ({r})")
        if self.wait(wait_s):
            return
        self.p.send_gcode("M104 S0", quiet=True)
        self.emit("push", done)

    def restart_print(self):
        """Letzte Druckdatei erneut starten (SDCARD_PRINT_FILE), prüft ob der Drucker wirklich startet."""
        path = str(self.p.state.get("printFileName") or "")
        if not path:
            return self.emit("warn", "Der Drucker meldet keine letzte Druckdatei")
        rel = path[len(GCODE_DIR):] if path.startswith(GCODE_DIR) else Path(path).name
        t0 = time.time()
        self.p.send_gcode(f'SDCARD_PRINT_FILE FILENAME="{rel}"')
        r = self.wait_until(lambda: (self.p.changed.get("state", 0) > t0 and self.p.state.get("state") == 1) or None, 30)
        self.emit("info" if r is True else "alarm", f"Neustart von {rel}: " + (
            "läuft" if r is True else "Drucker hat nicht gestartet – über das Display oder Creality Print starten"))

    def emergency_stop(self):
        self.abort.set()
        self.p.send_gcode("M112")
        self.emit("alarm", "NOT-HALT gesendet. Wirkt nur, wenn der Drucker den Befehl annimmt – sicher ist der "
                           "Netzschalter. Danach Drucker neu starten.")

    def endstops(self):
        if not self.p.moonraker:
            return self.emit("warn", "Abfrage braucht Moonraker (Port 7125)")
        for cmd in ("QUERY_ENDSTOPS", "QUERY_PROBE"):
            try:
                self.p.mr_gcode(cmd, 10)
            except Exception as e:
                self.emit("error", f"{cmd}: {e}")
        self.emit("info", "Antworten erscheinen gleich im Log (Klipper-Zeilen). 'TRIGGERED' ohne Grund = Schalter/Kabel prüfen")


# ---------------------------------------------------------------------------
# HTML-Prüfbericht
# ---------------------------------------------------------------------------
def build_report(p, analysis_lines):
    e = html.escape
    s = p.state
    rows = lambda pairs: "".join(f"<tr><th>{e(str(a))}</th><td>{e(str(b))}</td></tr>" for a, b in pairs)
    lst = lambda items: "<ul>" + "".join(f"<li>{e(str(i))}</li>" for i in items) + "</ul>" if items else "<p>keine</p>"
    stats = load_json(STATSFILE, {})
    diag = load_json(DIAGFILE, {})
    dauer = (time.time() - p.started) / 60
    diag_rows = []
    for test, runs in diag.items():
        r = runs[-1]
        detail = ", ".join(f"{k}={v}" for k, v in r.items() if k != "zeit")
        diag_rows.append((f"{test} ({len(runs)} Läufe)", f"{r['zeit']}: {detail}"))
    return f"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<title>Prüfbericht Ender 3 V3 KE</title><style>
body{{font-family:Segoe UI,Arial,sans-serif;max-width:900px;margin:2em auto;color:#222;line-height:1.45}}
h1{{font-size:1.5em}}h2{{font-size:1.15em;border-bottom:1px solid #ccc;padding-bottom:.2em;margin-top:1.6em}}
table{{border-collapse:collapse;width:100%}}th,td{{text-align:left;padding:4px 8px;border-bottom:1px solid #eee;vertical-align:top}}
th{{width:32%;color:#555;font-weight:600}}li{{margin:.2em 0}}.small{{color:#777;font-size:.85em}}
</style></head><body>
<h1>Prüfbericht Ender 3 V3 KE</h1>
<p class="small">Erstellt {now_str()} mit Ender 3 V3 KE Monitor {VERSION}</p>
<h2>Drucker</h2><table>{rows([("Hostname", s.get("hostname", "–")), ("Modell", s.get("model", "–")),
    ("Firmware", s.get("modelVersion", "–")), ("IP", p.ip), ("Moonraker", "ja" if p.moonraker else "nein")])}</table>
<h2>Verbindung (diese Sitzung, {dauer:.0f} min)</h2><table>{rows([("Datenpakete/min", p.data_rate()),
    ("WLAN-Aussetzer > 30 s", len(p.gaps)), ("Neuverbindungen", p.reconnects)])}</table>
<h2>Fehler dieser Sitzung</h2>{lst(f"{t}: {title}" for t, c, title in p.session_errors)}
<h2>Auffälligkeiten (Live-Erkennung)</h2>{lst(f"{t}: {x}" for t, x in p.detector.anomalies)}
<h2>Diagnose-Tests (letzter Lauf)</h2>{"<table>" + rows(diag_rows) + "</table>" if diag_rows else "<p>noch keine</p>"}
<h2>Fehlerstatistik (alle Sitzungen)</h2>{lst(f"{len(v)}x {explain_code(int(k))[0]} – zuletzt {v[-1]}"
    for k, v in sorted(stats.items(), key=lambda kv: -len(kv[1])))}
<h2>Letzte Log-Analyse</h2>{lst(analysis_lines)}
</body></html>"""


# ---------------------------------------------------------------------------
# Selbst-Update über GitHub Releases
# ---------------------------------------------------------------------------
def version_tuple(v):
    parts = [int(x) for x in re.findall(r"\d+", str(v))[:3]]
    return tuple(parts + [0] * (3 - len(parts)))


def latest_release():
    """(version, {assetname: url}, notes) des neuesten Releases oder None."""
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "Ender3KE-Monitor"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.load(r)
    assets = {a["name"]: a["browser_download_url"] for a in data.get("assets", [])}
    return data.get("tag_name", "").lstrip("v"), assets, data.get("body") or ""


def download(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Ender3KE-Monitor"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def install_update(assets):
    """Ersetzt die laufende EXE bzw. das Skript und startet neu. Gibt Fehlertext oder None zurück."""
    if getattr(sys, "frozen", False):  # PyInstaller-EXE
        url = assets.get("Ender3KE-Monitor.exe")
        if not url:
            return "Im Release fehlt Ender3KE-Monitor.exe"
        data = download(url)
        if not data.startswith(b"MZ") or len(data) < 1_000_000:
            return "Download ist keine gültige EXE"
        exe = Path(sys.executable)
        new = exe.with_name(exe.stem + ".update.exe")
        new.write_bytes(data)
        bat = Path(tempfile.gettempdir()) / "ender3ke_update.bat"
        bat.write_text(
            "@echo off\r\n:warte\r\n"
            f'tasklist /FI "PID eq {os.getpid()}" | find "{os.getpid()}" >nul && (timeout /t 1 /nobreak >nul & goto warte)\r\n'
            f'move /y "{new}" "{exe}" >nul\r\nstart "" "{exe}"\r\ndel "%~f0"\r\n', encoding="ascii", errors="replace")
        subprocess.Popen(["cmd", "/c", str(bat)], creationflags=0x08000000)  # CREATE_NO_WINDOW
        return None
    url = assets.get("ender3ke_monitor.py")
    if not url:
        return "Im Release fehlt ender3ke_monitor.py"
    data = download(url)
    compile(data, "ender3ke_monitor.py", "exec")  # wirft SyntaxError bei kaputtem Download
    me = Path(__file__).resolve()
    me.with_suffix(".py.bak").write_bytes(me.read_bytes())
    me.write_bytes(data)
    subprocess.Popen([sys.executable, str(me)], cwd=os.getcwd())
    return None


def send_push(topic, text):
    """Push aufs Handy über ntfy.sh (App 'ntfy' installieren, gleiches Thema abonnieren)."""
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=text.encode("utf-8"),
                                 headers={"Title": "Ender 3 V3 KE"})
    urllib.request.urlopen(req, timeout=5).close()


# ---------------------------------------------------------------------------
# Oberfläche
# ---------------------------------------------------------------------------
COLORS = {"Düse": "#d9480f", "Bett": "#1c7ed6"}


class App:
    LABELS = [("state", "Zustand"), ("nozzle", "Düse"), ("bed", "Bett"), ("printProgress", "Fortschritt"),
              ("printLeftTime", "Restzeit"), ("printFileName", "Datei"), ("err", "Fehlercode"),
              ("pos", "Position"), ("home", "Referenziert"), ("fan", "Bauteillüfter"), ("rate", "Daten/min"),
              ("mr", "Moonraker"), ("ready", "Druckbereit")]

    def __init__(self, root):
        self.root, self.q, self.printer, self.diag = root, queue.Queue(), None, None
        self.cfg = load_json(CONFIG, {"ip": "192.168.", "ntfy": ""})
        self.analysis = []
        self.last_push = 0
        LOGDIR.mkdir(exist_ok=True)
        self.logfile = open(LOGDIR / f"sitzung_{datetime.now():%Y%m%d_%H%M%S}.log", "a", encoding="utf-8")
        root.title(f"Ender 3 V3 KE Monitor {VERSION}")
        root.geometry("1100x800")
        root.minsize(900, 600)

        top = ttk.Frame(root, padding=6)
        top.pack(fill="x")
        ttk.Label(top, text="Drucker-IP:").pack(side="left")
        self.ip = tk.StringVar(value=self.cfg.get("ip", ""))
        ttk.Entry(top, textvariable=self.ip, width=16).pack(side="left", padx=4)
        self.btn = ttk.Button(top, text="Verbinden", command=self.toggle)
        self.btn.pack(side="left")
        self.conn = ttk.Label(top, text="● getrennt", foreground="#888")
        self.conn.pack(side="left", padx=10)
        self.only_problems = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="Log: nur Probleme", variable=self.only_problems).pack(side="right")

        paned = ttk.PanedWindow(root, orient="vertical")
        paned.pack(fill="both", expand=True, padx=6)
        nb = ttk.Notebook(paned)
        paned.add(nb, weight=3)
        self.build_live(nb)
        self.build_diag(nb)
        self.build_filament(nb)
        self.build_speed(nb)
        self.build_values(nb)
        self.build_analysis(nb)

        bottom = ttk.Frame(paned)
        paned.add(bottom, weight=2)
        self.log = scrolledtext.ScrolledText(bottom, font=("Consolas", 9), state="disabled", height=12)
        self.log.pack(fill="both", expand=True)
        for tag, fg, bold in (("error", "#c00000", True), ("alarm", "#c00000", True),
                              ("warn", "#b36b00", False), ("dim", "#888888", False)):
            self.log.tag_config(tag, foreground=fg, font=("Consolas", 9, "bold") if bold else None)
        self.log.tag_config("alarm", background="#ffe3e3")
        self.log.tag_config("push", foreground="#2b8a3e", font=("Consolas", 9, "bold"))
        cmdbar = ttk.Frame(bottom, padding=(0, 4))
        cmdbar.pack(fill="x")
        ttk.Label(cmdbar, text="G-Code:").pack(side="left")
        self.cmd = tk.StringVar()
        entry = ttk.Entry(cmdbar, textvariable=self.cmd)
        entry.pack(side="left", fill="x", expand=True, padx=4)
        entry.bind("<Return>", lambda e: self.send())
        ttk.Button(cmdbar, text="Senden", command=self.send).pack(side="left")

        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self.pump)
        root.after(1000, self.tick)
        self.append("info", f"Ender 3 V3 KE Monitor {VERSION} – IP eingeben und 'Verbinden' klicken")
        self.check_update(manual=False)

    # ---------- Tabs ----------
    def build_live(self, nb):
        tab = ttk.Frame(nb, padding=6)
        nb.add(tab, text="Live")
        box = ttk.LabelFrame(tab, text="Status", padding=6)
        box.pack(fill="x")
        self.vals = {}
        for i, (key, name) in enumerate(self.LABELS):
            ttk.Label(box, text=name + ":").grid(row=i // 6, column=(i % 6) * 2, sticky="e", padx=(8, 2))
            self.vals[key] = ttk.Label(box, text="–", width=15)
            self.vals[key].grid(row=i // 6, column=(i % 6) * 2 + 1, sticky="w")
        self.canvas = tk.Canvas(tab, height=230, background="white", highlightthickness=1,
                                highlightbackground="#ddd")
        self.canvas.pack(fill="both", expand=True, pady=(6, 0))

    def build_diag(self, nb):
        tab = ttk.Frame(nb, padding=10)
        nb.add(tab, text="Diagnose")
        moves = "Der Kopf fährt! Bett frei räumen, Hand in der Nähe des Netzschalters."
        groups = [
            ("Selbstcheck & Selbstheilung – laufen allein, ohne Rückfragen", [
                ("S  Selbstcheck", "Befehlsweg, Temperaturfühler, Heizungen kurz (Düse 80 °C, Bett 40 °C), CR-Touch, "
                 "Referenzfahrt – bei Fehler automatisch Selbstheilung", lambda: self.diag.self_check(), None),
                ("H  Selbstheilung 2194", "Reset → kalt werden lassen → Motoren aus + warten, nach jeder Stufe "
                 "Probe-Referenzfahrt; meldet, welche Stufe geholfen hat", lambda: self.diag.heal_2194("von Hand"), None),
            ]),
            ("Referenzfahrt / CR-Touch (Fehler 2194) – in dieser Reihenfolge", [
                ("1  CR-Touch-Selbsttest", "Stift aus/ein + Selbsttest, du bestätigst was du siehst – keine Achsbewegung",
                 lambda: self.diag.crtouch_test(), "Achte auf den Stift unter dem Druckkopf. Die App fragt dich nach jedem Schritt."),
                ("2  Referenzfahrt einzeln", "Motoren aus, dann G28 X, G28 Y, G28 Z einzeln – zeigt welche Achse scheitert",
                 lambda: self.diag.homing_steps(), moves),
                ("3  Finger-Test", "Z-Referenz starten, du drückst den Stift von Hand hoch – prüft die Signalleitung zurück",
                 lambda: self.diag.finger_test(),
                 moves + "\n\nAblauf: Kopf fährt zur Bettmitte (X110 Y83), dann senkt sich Z. Sobald die App "
                         "'JETZT' meldet und Z nach unten fährt: den Stift mit dem Finger/Schraubendreher von unten "
                         "hochdrücken – BEVOR die Düse das Bett erreicht."),
                ("4  Homing-Serie (5x)", "5 komplette Referenzfahrten – zeigt ob der Fehler dauerhaft oder sporadisch ist",
                 lambda: self.diag.homing_series(5), moves + "\n\nDauert ca. 5 Minuten."),
            ]),
            ("Fehler nur nach einem Druck (warm)", [
                ("A  CR-Touch zurücksetzen", "Reset des CR-Touch + Referenzfahrt – direkt nach einem Druck testen. "
                 "Klappt das, ersetzt es das Aus/An + Warten", lambda: self.diag.reset_retry(),
                 "Der Kopf fährt! Bett frei räumen."),
                ("B  Wärme-Test (1–2 h)", "Kalt testen, 15 min wie beim Drucken heizen, dann alle 4 min testen bis "
                 "es wieder geht – findet die Temperatur, ab der der Drucker wieder druckbereit ist",
                 lambda: self.diag.thermal_test(),
                 "Der Kopf fährt, Düse wird 220 °C und Bett 60 °C heiß (Kopf über der Bettmitte). "
                 "Danach testet die App alle 4 min eine Referenzfahrt. Nicht unbeaufsichtigt lassen."),
                ("C  Schnell abkühlen", "Heizung aus, Lüfter voll, Meldung (Ton/Handy) sobald unter der gemessenen Grenze",
                 lambda: self.diag.cooldown(), "Heizungen gehen aus, der Bauteillüfter läuft auf 100 %."),
            ]),
            ("Heizung", [
                ("Heiztest Düse", "200 °C: Aufheizzeit, Überschwingen, Stabilität, Vergleich mit früheren Läufen",
                 lambda: self.diag.heat_test("Heiztest Düse"), "Die Düse wird 200 °C heiß."),
                ("Heiztest Bett", "60 °C: findet schwaches Heizbett oder Kabelbruch",
                 lambda: self.diag.heat_test("Heiztest Bett"), "Das Bett wird 60 °C heiß."),
            ]),
            ("Mit Moonraker (nach Root)", [
                ("Sondentest", "G28 + 10 Messungen: Wiederholgenauigkeit des CR-Touch", self.diag_probe, moves),
                ("Endstops & Sonde", "Fragt Endschalter und Sonde ab", lambda: self.diag.endstops(), ""),
            ]),
        ]
        row = 0
        for title, tests in groups:
            ttk.Label(tab, text=title, font=("Segoe UI", 10, "bold")).grid(row=row, column=0, columnspan=2, sticky="w",
                                                                         pady=(10 if row else 0, 2))
            row += 1
            for name, desc, fn, warn in tests:
                ttk.Button(tab, text=name, width=24, command=lambda n=name, f=fn, w=warn: self.run_test(n, f, w)).grid(
                    row=row, column=0, sticky="w", pady=2)
                ttk.Label(tab, text=desc, wraplength=650).grid(row=row, column=1, sticky="w", padx=10)
                row += 1
        self.auto_heal = tk.BooleanVar(value=self.cfg.get("auto_heal", False))
        ttk.Checkbutton(tab, variable=self.auto_heal, command=self.save_auto_heal, text=(
            "Bei Fehler 2194 Selbstheilung automatisch starten (Kopf fährt und kühlt ohne Rückfrage, Push mit Ergebnis)")
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(10, 0))
        row += 1
        bar = ttk.Frame(tab)
        bar.grid(row=row, column=0, columnspan=2, sticky="w", pady=(14, 0))
        ttk.Button(bar, text="Test abbrechen (Heizung aus)", command=self.abort_test).pack(side="left")
        tk.Button(bar, text="NOT-HALT (M112)", bg="#c92a2a", fg="white", activebackground="#a51111",
                  command=self.emergency).pack(side="left", padx=10)
        ttk.Label(tab, foreground="#b36b00", text=(
            "Nur ohne laufenden Druck. Bei 2194 gibt es bewusst kein 'trotzdem drucken' – ohne Z-Referenz "
            "fährt die Düse ins Bett.")).grid(row=row + 1, column=0, columnspan=2, sticky="w", pady=6)

    def build_filament(self, nb):
        tab = ttk.Frame(nb, padding=10)
        nb.add(tab, text="Druck")
        send = lambda c: self.printer and self.printer.send_gcode(c)
        row = 0

        def head(text):
            nonlocal row
            ttk.Label(tab, text=text, font=("Segoe UI", 10, "bold")).grid(row=row, column=0, columnspan=2, sticky="w",
                                                                        pady=(10 if row else 0, 2))
            row += 1

        def line(name, desc, cmd):
            nonlocal row
            ttk.Button(tab, text=name, width=24, command=cmd).grid(row=row, column=0, sticky="w", pady=2)
            ttk.Label(tab, text=desc, wraplength=650).grid(row=row, column=1, sticky="w", padx=10)
            row += 1

        head("Druck steuern")
        line("Pause", "Druck anhalten (Kopf fährt zur Seite)", lambda: send("PAUSE"))
        line("Weiter", "Druck fortsetzen (nach Pause oder Filamentwechsel)", lambda: send("RESUME"))
        line("Stopp", "Druck abbrechen – Heizungen aus, Kopf nach hinten", self.stop_print)
        line("Neu starten", "Letzte Druckdatei noch einmal drucken", lambda: self.confirm_then(
            "Neu starten", "Die letzte Druckdatei noch einmal drucken? Bett frei?", self.diag.restart_print))

        head("Erste Schicht: Z-Offset (während des Drucks)")
        z = ttk.Frame(tab)
        z.grid(row=row, column=0, columnspan=2, sticky="w")
        row += 1
        ttk.Button(z, text="▲ Düse höher 0,02", command=lambda: self.babystep(+0.02)).pack(side="left")
        ttk.Button(z, text="▼ Düse tiefer 0,02", command=lambda: self.babystep(-0.02)).pack(side="left", padx=4)
        ttk.Button(z, text="Als Standard merken", command=self.save_z).pack(side="left", padx=4)
        ttk.Button(z, text="Z-Verlauf", command=self.show_z).pack(side="left", padx=4)
        self.z_label = ttk.Label(z, text="")
        self.z_label.pack(side="left", padx=10)
        self.z_now = float(self.cfg.get("z_default", 0.0))
        self.update_z_label()

        head("Filament")
        line("Entladen", "Heizt auf 220 °C und zieht das Filament zurück – Meldung, sobald es raus kann",
             lambda: self.run_test("Entladen", lambda: self.diag.filament("entladen"), None))
        line("Laden", "Neues Filament bis zum Extruder einstecken, dann hier: heizt und fördert 150 mm",
             lambda: self.run_test("Laden", lambda: self.diag.filament("laden"), None))
        line("Wechsel im Druck (M600)", "Pausiert, fährt den Kopf nach hinten links und hoch, entlädt", lambda: send("M600"))
        self.runout = tk.BooleanVar(value=self.cfg.get("runout_pause", False))
        ttk.Checkbutton(tab, variable=self.runout, command=self.save_runout, text=(
            "Meldet der Filamentsensor 'leer', pausiert die App den Druck selbst (zusätzlich zur Firmware)")).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=4)
        row += 1
        plan = ttk.LabelFrame(tab, text="Mehrfarbig: Filamentwechsel bei Schicht …", padding=8)
        plan.grid(row=row, column=0, columnspan=2, sticky="we", pady=(10, 0))
        self.layers = tk.StringVar()
        ttk.Entry(plan, textvariable=self.layers, width=24).pack(side="left")
        ttk.Button(plan, text="Übernehmen", command=self.set_layer_plan).pack(side="left", padx=6)
        ttk.Label(plan, foreground="#666", wraplength=520, text=(
            "z. B. '12, 30' – bei Beginn dieser Schichten pausiert der Drucker zum Wechsel (M600), du bekommst einen "
            "Ton/Push. Filament wechseln, dann 'Weiter'.")).pack(side="left", padx=8)

    def build_speed(self, nb):
        tab = ttk.Frame(nb, padding=10)
        nb.add(tab, text="Tempo & Nacht")
        ttk.Label(tab, text="Geschwindigkeit (wirkt sofort, auch während des Drucks)",
                  font=("Segoe UI", 10, "bold")).grid(row=0, column=0, columnspan=6, sticky="w")
        self.speed = tk.IntVar(value=100)
        ttk.Button(tab, text="−10", width=5, command=lambda: self.speed_step(-10)).grid(row=1, column=0, pady=4)
        ttk.Button(tab, text="−5", width=5, command=lambda: self.speed_step(-5)).grid(row=1, column=1)
        ttk.Spinbox(tab, from_=10, to=300, increment=1, width=6, textvariable=self.speed).grid(row=1, column=2, padx=4)
        ttk.Label(tab, text="%").grid(row=1, column=3, sticky="w")
        ttk.Button(tab, text="+5", width=5, command=lambda: self.speed_step(5)).grid(row=1, column=4)
        ttk.Button(tab, text="+10", width=5, command=lambda: self.speed_step(10)).grid(row=1, column=5)
        ttk.Button(tab, text="Setzen", command=lambda: self.speed_step(0)).grid(row=1, column=6, padx=6)
        self.speed_info = ttk.Label(tab, text="Drucker meldet: –", foreground="#666")
        self.speed_info.grid(row=2, column=0, columnspan=8, sticky="w")
        self.mms_info = ttk.Label(tab, text="Kopf gerade: – mm/s", font=("Segoe UI", 11, "bold"))
        self.mms_info.grid(row=3, column=0, columnspan=8, sticky="w", pady=(6, 0))
        lim = ttk.Frame(tab)
        lim.grid(row=4, column=0, columnspan=8, sticky="w", pady=4)
        ttk.Label(lim, text="Höchstgeschwindigkeit").pack(side="left")
        self.max_speed = tk.IntVar(value=500)
        ttk.Spinbox(lim, from_=20, to=500, increment=10, width=6, textvariable=self.max_speed).pack(side="left", padx=4)
        ttk.Label(lim, text="mm/s").pack(side="left")
        ttk.Button(lim, text="Begrenzen", command=self.max_speed_set).pack(side="left", padx=6)
        ttk.Label(lim, text="(ab Werk 500 – schnellere Stellen im Druck werden darauf gekappt)", foreground="#666").pack(side="left")

        n = self.cfg.setdefault("nacht", dict(NIGHT_DEFAULT))
        box = ttk.LabelFrame(tab, text="Nachtmodus – leiser drucken", padding=10)
        box.grid(row=5, column=0, columnspan=8, sticky="we", pady=(16, 0))
        self.nv = {k: tk.StringVar(value=str(n[k])) for k in ("von", "bis", "tempo", "beschl", "luefter")}
        self.n_auto = tk.BooleanVar(value=n["auto"])
        self.n_light = tk.BooleanVar(value=n["licht_aus"])
        ttk.Checkbutton(box, text="Automatisch von", variable=self.n_auto).grid(row=0, column=0, sticky="w")
        ttk.Entry(box, textvariable=self.nv["von"], width=6).grid(row=0, column=1)
        ttk.Label(box, text="bis").grid(row=0, column=2, padx=4)
        ttk.Entry(box, textvariable=self.nv["bis"], width=6).grid(row=0, column=3)
        for r, (k, label, unit) in enumerate((("tempo", "Tempo", "% (Tag: 100 %)"),
                                              ("beschl", "Beschleunigung", "mm/s² (Drucker ab Werk: 5000)"),
                                              ("luefter", "Bauteillüfter höchstens", "%")), start=1):
            ttk.Label(box, text=label).grid(row=r, column=0, sticky="w", pady=2)
            ttk.Entry(box, textvariable=self.nv[k], width=7).grid(row=r, column=1, sticky="w")
            ttk.Label(box, text=unit, foreground="#666").grid(row=r, column=2, columnspan=3, sticky="w")
        ttk.Checkbutton(box, text="Druckerlicht aus", variable=self.n_light).grid(row=4, column=0, sticky="w", pady=4)
        bar = ttk.Frame(box)
        bar.grid(row=5, column=0, columnspan=6, sticky="w", pady=(8, 0))
        ttk.Button(bar, text="Speichern", command=self.save_night).pack(side="left")
        ttk.Button(bar, text="Jetzt Nacht", command=lambda: self.night_manual(True)).pack(side="left", padx=6)
        ttk.Button(bar, text="Jetzt Tag", command=lambda: self.night_manual(False)).pack(side="left")
        ttk.Button(bar, text="Nach Uhrzeit", command=lambda: self.night_manual(None)).pack(side="left", padx=6)
        self.night_info = ttk.Label(box, text="", foreground="#666", wraplength=700)
        self.night_info.grid(row=6, column=0, columnspan=6, sticky="w", pady=(8, 0))
        ttk.Label(tab, foreground="#666", wraplength=820, text=(
            "Leiser wird es vor allem durch weniger Beschleunigung (das Bett ruckt weniger) und den gedeckelten "
            "Lüfter. Der Slicer setzt Lüfter und Beschleunigung pro Schicht neu – die App drückt sie im Nachtmodus "
            "alle paar Sekunden wieder herunter. Der Druck dauert nachts entsprechend länger.")).grid(
            row=6, column=0, columnspan=8, sticky="w", pady=10)

    def max_speed_set(self):
        try:
            val = int(self.max_speed.get())
        except (tk.TclError, ValueError):
            return self.append("warn", "Höchstgeschwindigkeit: bitte eine Zahl eingeben")
        if not self.printer:
            return self.append("warn", "Erst verbinden")
        self.max_speed.set(self.printer.set_max_speed(val))

    def speed_step(self, delta):
        try:
            val = int(self.speed.get()) + delta
        except (tk.TclError, ValueError):
            return self.append("warn", "Geschwindigkeit: bitte eine Zahl eingeben")
        if not self.printer:
            return self.append("warn", "Erst verbinden")
        self.speed.set(self.printer.set_speed(val))

    def save_night(self):
        try:
            n = {"auto": self.n_auto.get(), "licht_aus": self.n_light.get(),
                 "von": self.nv["von"].get().strip(), "bis": self.nv["bis"].get().strip(),
                 "tempo": max(10, min(100, int(self.nv["tempo"].get()))),
                 "beschl": max(500, min(5000, int(self.nv["beschl"].get()))),
                 "luefter": max(0, min(100, int(self.nv["luefter"].get())))}
        except ValueError:
            return self.append("warn", "Nachtmodus: Tempo, Beschleunigung und Lüfter als ganze Zahlen eingeben")
        if not all(re.fullmatch(r"[0-2]\d:[0-5]\d", n[k]) for k in ("von", "bis")):
            return self.append("warn", "Nachtmodus: Uhrzeiten als HH:MM, z. B. 22:00")
        self.cfg["nacht"] = n
        save_json(CONFIG, self.cfg)
        if self.printer:
            self.printer.night_cfg = dict(n)
            if self.printer.night_on:
                self.printer.night_on = None  # neue Werte beim nächsten Takt anwenden
        self.append("info", "Nachtmodus gespeichert")

    def night_manual(self, value):
        if not self.printer:
            return self.append("warn", "Erst verbinden")
        self.printer.night_manual = value
        self.append("info", {True: "Nachtmodus von Hand an", False: "Nachtmodus von Hand aus",
                             None: "Nachtmodus wieder nach Uhrzeit"}[value]
                    + ("" if self.printer.state.get("state") == 1 else " – greift beim nächsten Druck"))

    def confirm_then(self, title, text, fn):
        if self.printer and messagebox.askyesno(title, text, parent=self.root):
            threading.Thread(target=fn, daemon=True).start()

    def stop_print(self):
        if self.printer and messagebox.askyesno("Stopp", "Druck wirklich abbrechen?", parent=self.root):
            self.printer.send_gcode("CANCEL_PRINT")

    def babystep(self, dz):
        if not self.printer or self.printer.state.get("state") != 1:
            return self.append("warn", "Z-Korrektur nur während eines Drucks")
        if abs(self.z_now + dz) > Z_LIMIT:
            return self.append("warn", f"Mehr als ±{Z_LIMIT} mm Korrektur – da stimmt etwas anderes nicht")
        self.z_now = round(self.z_now + dz, 3)
        self.printer.send_gcode(f"SET_GCODE_OFFSET Z_ADJUST={dz:+.3f} MOVE=1")
        self.update_z_label()

    def save_z(self):
        self.cfg["z_default"] = self.z_now
        save_json(CONFIG, self.cfg)
        if self.printer:
            self.printer.z_default = self.z_now
        self.append("info", f"Z-Offset {self.z_now:+.3f} mm gemerkt – wird ab jetzt bei Schicht 1 jedes Drucks gesetzt"
                    if self.z_now else "Gemerkter Z-Offset gelöscht")
        self.update_z_label()

    def update_z_label(self):
        self.z_label.config(text=f"aktuell {self.z_now:+.3f} mm, gemerkt {float(self.cfg.get('z_default', 0)):+.3f} mm")

    def show_z(self):
        hist = load_json(ZFILE, [])
        if not hist:
            return self.append("info", "Noch keine Z-Kalibrierung aufgezeichnet (kommt beim nächsten Druckstart)")
        vals = [h["wert"] for h in hist]
        self.append("info", f"===== Z-Kalibrierung: {len(vals)} Messungen, Median {statistics.median(vals):+.3f} mm, "
                            f"Spanne {min(vals):+.3f} … {max(vals):+.3f} mm =====")
        for h in hist[-15:]:
            self.append("info", f"   {h['zeit']}  {h['wert']:+.3f} mm  {h['datei']}")

    def save_runout(self):
        self.cfg["runout_pause"] = self.runout.get()
        save_json(CONFIG, self.cfg)
        if self.printer:
            self.printer.runout_pause = self.runout.get()

    def set_layer_plan(self):
        layers = sorted({int(x) for x in re.findall(r"\d+", self.layers.get())})
        if self.printer:
            self.printer.layer_plan, self.printer.layer_done = layers, set()
        self.append("info", f"Schichtplan: {', '.join(map(str, layers)) or 'keiner'}"
                    + ("" if self.printer else " – gilt ab dem Verbinden"))

    def save_auto_heal(self):
        self.cfg["auto_heal"] = self.auto_heal.get()
        save_json(CONFIG, self.cfg)

    def on_printer_error(self, code):  # aus dem Verbindungs-Thread
        if code == 2194 and self.cfg.get("auto_heal") and not (getattr(self, "test_thread", None)
                                                                and self.test_thread.is_alive()):
            self.emit("info", "Selbstheilung startet automatisch …")
            self.test_thread = threading.Thread(target=lambda: self.diag.heal_2194("automatisch nach Fehler"),
                                                daemon=True)
            self.diag.abort.clear()
            self.test_thread.start()

    def build_values(self, nb):
        tab = ttk.Frame(nb, padding=6)
        nb.add(tab, text="Alle Werte")
        ttk.Label(tab, text="Alles, was der Drucker sendet – gelb = in den letzten 5 s geändert").pack(anchor="w")
        self.tree = ttk.Treeview(tab, columns=("wert", "geaendert"), show="tree headings")
        self.tree.heading("#0", text="Feld")
        self.tree.heading("wert", text="Wert")
        self.tree.heading("geaendert", text="zuletzt geändert")
        self.tree.column("#0", width=220)
        self.tree.column("wert", width=560)
        self.tree.column("geaendert", width=140)
        self.tree.tag_configure("new", background="#fff3bf")
        sb = ttk.Scrollbar(tab, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)

    def build_analysis(self, nb):
        tab = ttk.Frame(nb, padding=10)
        nb.add(tab, text="Analyse & Bericht")
        actions = [
            ("Log-Datei analysieren …", "Log-Export vom USB-Stick (.zip/.tar.gz) oder .log öffnen und auswerten", self.analyze_file),
            ("klippy.log holen", "Klipper-Log direkt vom Drucker laden und auswerten (braucht Moonraker)", self.save_klippy),
            ("Fehlerstatistik", "Welche Fehlercodes wie oft aufgetreten sind (alle Sitzungen)", self.show_stats),
            ("Prüfbericht erstellen", "HTML-Bericht mit Drucker, Fehlern, Auffälligkeiten und Tests – im Browser als PDF drucken",
             self.make_report),
            ("Nach Updates suchen", f"Installierte Version {VERSION} – prüft GitHub ({REPO}) auf eine neuere",
             lambda: self.check_update(manual=True)),
        ]
        for r, (name, desc, fn) in enumerate(actions):
            ttk.Button(tab, text=name, width=24, command=fn).grid(row=r, column=0, sticky="w", pady=4)
            ttk.Label(tab, text=desc, wraplength=650).grid(row=r, column=1, sticky="w", padx=10)
        push = ttk.LabelFrame(tab, text="Handy-Benachrichtigung (ntfy)", padding=8)
        push.grid(row=len(actions), column=0, columnspan=2, sticky="we", pady=(16, 0))
        ttk.Label(push, text="Thema:").pack(side="left")
        self.ntfy = tk.StringVar(value=self.cfg.get("ntfy", ""))
        ttk.Entry(push, textvariable=self.ntfy, width=28).pack(side="left", padx=4)
        ttk.Button(push, text="Speichern + Test", command=self.test_push).pack(side="left")
        ttk.Label(push, foreground="#666", wraplength=520, text=(
            "App 'ntfy' aufs Handy, ein langes zufälliges Thema ausdenken (wer es kennt, liest mit) und dort abonnieren. "
            "Gepusht werden Fehler und Alarme, höchstens 1x pro Minute.")).pack(side="left", padx=10)

    # ---------- Ereignisse aus Threads ----------
    def emit(self, level, payload):
        self.q.put((level, payload))

    def pump(self):
        while not self.q.empty():
            level, p = self.q.get()
            if level == "status":
                self.show_status(p)
            elif level == "ask_update":
                self.offer_update(*p)
            elif level == "update_done":
                if p:
                    self.append("alarm", f"Update fehlgeschlagen: {p}")
                else:
                    self.close()
            elif level == "ask":
                title, text, kind, done, box = p
                fn = {"yesno": messagebox.askyesno, "ok": messagebox.showinfo}[kind]
                box["answer"] = fn(title, text, parent=self.root)
                done.set()
            else:
                self.append(level, p)
        self.root.after(100, self.pump)

    def tick(self):  # 1x pro Sekunde: Diagramm, Werteliste, Verbindung
        p = self.printer
        if p:
            self.conn.config(text="● verbunden" if p.connected and not p.in_gap else "● keine Daten",
                             foreground="#2b8a3e" if p.connected and not p.in_gap else "#c00000")
            self.vals["rate"].config(text=str(p.data_rate()))
            self.vals["mr"].config(text="ja" if p.moonraker else "nein")
            st = p.state
            self.speed_info.config(text=f"Drucker meldet: Tempo {st.get('curFeedratePct', '–')} %, Beschleunigung "
                                        f"{st.get('accelerationLimits', '–')} mm/s², Bauteillüfter "
                                        f"{st.get('modelFanPct', '–')} %, Licht {'an' if st.get('lightSw') == 1 else 'aus'}")
            self.mms_info.config(text=f"Kopf gerade: {num_txt(st.get('realTimeSpeed'))} mm/s  ·  Fluss "
                                      f"{num_txt(st.get('realTimeFlow'), 1)} mm³/s  ·  Höchstgrenze "
                                      f"{num_txt(st.get('velocityLimits'))} mm/s")
            mode = "an" if p.night_on else "aus"
            how = {None: "nach Uhrzeit", True: "von Hand an", False: "von Hand aus"}[p.night_manual]
            self.night_info.config(text=f"Nachtmodus gerade {mode} ({how})"
                                        + ("" if st.get("state") == 1 else " – wirkt nur während eines Drucks"))
            self.update_values()
        self.draw_chart()
        self.root.after(1000, self.tick)

    def show_status(self, s):
        def t(a, b):
            cur, tgt = num(s.get(a)), num(s.get(b))
            return "–" if cur is None else f"{cur:.1f} / {tgt or 0:.0f} °C"
        left = num(s.get("printLeftTime"))
        err = s.get("err", {})
        code = (err.get("key") or err.get("errcode", 0)) if isinstance(err, dict) else err
        fan = s.get("modelFanPct", s.get("fan"))
        values = {
            "state": state_text(s.get("state", "–")),
            "pos": "X{:g} Y{:g} Z{:g}".format(*parse_pos(s.get("curPosition"))) if parse_pos(s.get("curPosition")) else "–",
            "home": home_text(s.get("autohome")), "ready": self.ready_text(s), "nozzle": t("nozzleTemp", "targetNozzleTemp"),
            "bed": t("bedTemp0", "targetBedTemp0"),
            "printProgress": f"{s['printProgress']} %" if "printProgress" in s else "–",
            "printFileName": Path(str(s.get("printFileName") or "–")).name[:18],
            "printLeftTime": f"{int(left // 3600)} h {int(left % 3600 // 60)} min" if left else "–",
            "err": code or "keiner", "fan": "–" if fan is None else f"{fan} %" if "modelFanPct" in s else fan,
        }
        for k, v in values.items():
            color = "#c00000" if (k == "err" and code) or (k == "ready" and v.startswith("nein")) else \
                    "#2b8a3e" if k == "ready" and v.startswith("ja") else ""
            self.vals[k].config(text=v, foreground=color)

    def ready_text(self, s):
        lim, d = warm_limit(), num(s.get("nozzleTemp"))
        if not lim or d is None:
            return "? (Wärme-Test)"
        return "ja" if d <= lim["duese"] else f"nein ({d:.0f}>{lim['duese']:.0f}°C)"

    def append(self, level, text):
        line = f"{datetime.now():%H:%M:%S}  {text}"
        self.logfile.write(f"{line}  [{level}]\n")
        self.logfile.flush()
        if level in ("alarm", "error", "push") and self.ntfy.get().strip() and time.time() - self.last_push > 60:
            self.last_push = time.time()
            topic = self.ntfy.get().strip()
            threading.Thread(target=lambda: self._push(topic, text), daemon=True).start()
        if level in ("alarm", "push"):
            self.root.bell()
        if self.only_problems.get() and level in ("info", "dim"):
            return
        self.log.config(state="normal")
        self.log.insert("end", line + "\n", level)
        if int(self.log.index("end-1c").split(".")[0]) > 5000:
            self.log.delete("1.0", "1000.0")
        self.log.see("end")
        self.log.config(state="disabled")

    def _push(self, topic, text):
        try:
            send_push(topic, text)
        except Exception as e:
            self.emit("dim", f"Push fehlgeschlagen: {e}")

    # ---------- Diagramm & Werte ----------
    def draw_chart(self):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        p = self.printer
        now, span = time.time(), 600
        pts = [x for x in list(p.history) if now - x[0] <= span] if p else []
        if len(pts) < 2 or w < 100:
            c.create_text(w / 2, h / 2, text="Temperaturverlauf erscheint nach dem Verbinden", fill="#999")
            return
        vals = [v for x in pts for v in x[1:5] if v is not None]
        ymax = max(60, max(vals) + 15)
        left, right, top, bottom = 44, 10, 10, 22
        X = lambda t: left + (w - left - right) * (1 - (now - t) / span)
        Y = lambda v: h - bottom - (h - top - bottom) * v / ymax
        step = 50 if ymax > 150 else 20
        for v in range(0, int(ymax) + 1, step):
            c.create_line(left, Y(v), w - right, Y(v), fill="#eee")
            c.create_text(left - 6, Y(v), text=f"{v}°", anchor="e", fill="#888", font=("Segoe UI", 8))
        for m in range(0, 11, 2):
            x = X(now - m * 60)
            c.create_text(x, h - 8, text="jetzt" if m == 0 else f"-{m} min", fill="#888", font=("Segoe UI", 8),
                          anchor="e" if m == 0 else "center")
        for idx, name, dash in ((1, "Düse", None), (2, "Düse", (4, 3)), (3, "Bett", None), (4, "Bett", (4, 3))):
            line = [v for x in pts if x[idx] is not None for v in (X(x[0]), Y(x[idx]))]
            if len(line) >= 4:
                c.create_line(*line, fill=COLORS[name], width=1 if dash else 2, dash=dash)
        last = pts[-1]
        c.create_text(left + 8, top + 6, anchor="nw", fill=COLORS["Düse"], font=("Segoe UI", 9, "bold"),
                      text=f"Düse {last[1] or 0:.1f} °C (Soll gestrichelt)")
        c.create_text(left + 230, top + 6, anchor="nw", fill=COLORS["Bett"], font=("Segoe UI", 9, "bold"),
                      text=f"Bett {last[3] or 0:.1f} °C")

    def update_values(self):
        p, now = self.printer, time.time()
        for k in sorted(p.state):
            v = p.state[k]
            text = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
            ct = p.changed.get(k)
            when = datetime.fromtimestamp(ct).strftime("%H:%M:%S") if ct else ""
            tags = ("new",) if ct and now - ct <= 5 else ()
            if self.tree.exists(k):
                self.tree.item(k, values=(text[:200], when), tags=tags)
            else:
                self.tree.insert("", "end", iid=k, text=k, values=(text[:200], when), tags=tags)

    # ---------- Aktionen ----------
    def toggle(self):
        if self.printer:
            self.abort_test()
            self.printer.stop()
            self.printer = self.diag = None
            self.btn.config(text="Verbinden")
            self.conn.config(text="● getrennt", foreground="#888")
            self.append("info", "Getrennt")
            return
        ip = self.ip.get().strip()
        self.cfg["ip"] = ip
        save_json(CONFIG, self.cfg)
        self.printer = Printer(ip, self.emit)
        self.diag = Diagnostics(self.printer, self.emit, self.ask)
        self.printer.error_hook = self.on_printer_error
        self.printer.z_default = float(self.cfg.get("z_default", 0.0))
        self.printer.runout_pause = bool(self.cfg.get("runout_pause", False))
        self.printer.night_cfg = dict(self.cfg.get("nacht", NIGHT_DEFAULT))
        if self.layers.get().strip():
            self.set_layer_plan()
        self.printer.start()
        self.tree.delete(*self.tree.get_children())
        self.btn.config(text="Trennen")
        self.append("info", f"Verbinde mit {ip} …")

    def send(self):
        cmd = self.cmd.get().strip()
        if cmd and self.printer:
            self.printer.send_gcode(cmd)
            self.cmd.set("")
            if not self.printer.moonraker:
                self.append("dim", "(Antworten sind ohne Moonraker nicht sichtbar)")

    def ask(self, title, text, kind="yesno"):  # aus Test-Threads: Dialog im GUI-Thread, wartet auf Antwort
        done, box = threading.Event(), {}
        self.q.put(("ask", (title, text, kind, done, box)))
        done.wait()
        return box.get("answer")

    def emergency(self):
        if self.printer:
            (self.diag or Diagnostics(self.printer, self.emit)).emergency_stop()

    def run_test(self, name, fn, warn=""):
        if not self.printer:
            return self.append("warn", "Erst verbinden")
        if getattr(self, "test_thread", None) and self.test_thread.is_alive():
            return self.append("warn", "Es läuft schon ein Test")
        if getattr(self.printer, "printing", False):
            return self.append("warn", "Es läuft gerade ein Druck – Tests erst danach")
        if self.printer.state.get("state") == 1:
            return self.append("warn", "Der Drucker meldet einen laufenden Druck – Tests erst danach")
        if warn is not None and not messagebox.askyesno(name, f"{name.strip('1234 ')} starten?\n\n{warn}".strip()):
            return
        self.diag.abort.clear()
        self.test_thread = threading.Thread(target=fn, daemon=True)
        self.test_thread.start()

    def diag_probe(self):
        self.diag.probe_test()

    def abort_test(self):
        if self.diag and getattr(self, "test_thread", None) and self.test_thread.is_alive():
            self.diag.heaters_off()  # direkt, falls der Test-Thread nicht mehr dazu kommt
            self.append("warn", "Test abgebrochen – Heizung aus")

    def report(self, name, text):  # aus Threads aufrufbar
        self.emit("info", f"===== Analyse: {name} =====")
        lines = analyze_log_text(text)
        self.analysis = [f"{name}: {line.strip()}" for lvl, line in lines if lvl != "info" or "Sondenmessungen" in line]
        for level, line in lines:
            self.emit(level, line)
        self.emit("info", "===== Ende der Analyse =====")

    def analyze_file(self):
        path = filedialog.askopenfilename(title="Log-Datei oder Log-Export (.zip/.tar.gz) wählen", filetypes=[
            ("Logs und Archive", "*.log *.txt *.zip *.tar *.tar.gz *.tgz"), ("Alle Dateien", "*.*")])
        if not path:
            return

        def work():
            try:
                self.report(Path(path).name, read_log_file(path))
            except Exception as e:
                self.emit("warn", f"Datei nicht lesbar: {e}")
        threading.Thread(target=work, daemon=True).start()

    def save_klippy(self):
        if not self.printer:
            return self.append("warn", "Erst verbinden")

        def work():
            data = self.printer.download_klippy_log()
            if data is None:
                return self.emit("warn", "klippy.log nicht abrufbar – Moonraker (Port 7125) nicht erreichbar")
            path = LOGDIR / f"klippy_{datetime.now():%Y%m%d_%H%M%S}.log"
            path.write_bytes(data)
            self.emit("info", f"klippy.log gespeichert: {path.resolve()}")
            self.report(path.name, data.decode("utf-8", "replace"))
        threading.Thread(target=work, daemon=True).start()

    def show_stats(self):
        stats = load_json(STATSFILE, {})
        if not stats:
            return self.append("info", "Noch keine Fehler aufgezeichnet.")
        self.append("info", "===== Fehlerstatistik (alle Sitzungen) =====")
        for code, times in sorted(stats.items(), key=lambda kv: -len(kv[1])):
            self.append("warn", f"{len(times)}x  {explain_code(int(code))[0]}   (zuletzt {times[-1]})")

    def make_report(self):
        if not self.printer:
            return self.append("warn", "Erst verbinden – der Bericht braucht die Druckerdaten")
        path = LOGDIR / f"pruefbericht_{datetime.now():%Y%m%d_%H%M%S}.html"
        path.write_text(build_report(self.printer, self.analysis), encoding="utf-8")
        self.append("info", f"Prüfbericht: {path.resolve()}")
        webbrowser.open(path.resolve().as_uri())

    def test_push(self):
        self.cfg["ntfy"] = self.ntfy.get().strip()
        save_json(CONFIG, self.cfg)
        if self.cfg["ntfy"]:
            threading.Thread(target=lambda: self._push(self.cfg["ntfy"], "Test vom Ender 3 V3 KE Monitor"),
                             daemon=True).start()
            self.append("info", "Test-Push gesendet")

    def check_update(self, manual):
        def work():
            try:
                version, assets, notes = latest_release()
            except Exception as e:
                if manual:
                    self.emit("warn", f"Update-Prüfung fehlgeschlagen: {e}")
                return
            if version_tuple(version) <= version_tuple(VERSION):
                if manual:
                    self.emit("info", f"Du hast die neueste Version ({VERSION}).")
                return
            self.emit("ask_update", (version, assets, notes))
        threading.Thread(target=work, daemon=True).start()

    def offer_update(self, version, assets, notes):
        text = f"Version {version} ist verfügbar (installiert: {VERSION}).\n\n{notes[:600]}\n\nJetzt installieren? Die App startet danach neu."
        if not messagebox.askyesno("Update verfügbar", text, parent=self.root):
            return
        if getattr(self, "test_thread", None) and self.test_thread.is_alive():
            return self.append("warn", "Erst den laufenden Test beenden, dann updaten")
        self.append("info", f"Lade Version {version} …")

        def work():
            try:
                err = install_update(assets)
            except Exception as e:
                err = str(e)
            self.emit("update_done", err)
        threading.Thread(target=work, daemon=True).start()

    def close(self):
        if self.printer:
            self.abort_test()
            self.printer.stop()
        self.logfile.close()
        self.root.destroy()


if __name__ == "__main__":
    try:
        root = tk.Tk()
        App(root)
        root.mainloop()
    except Exception:  # ohne Konsole (pythonw) sonst unsichtbar
        import traceback
        Path("startfehler.txt").write_text(traceback.format_exc(), encoding="utf-8")
        try:
            messagebox.showerror("Ender 3 V3 KE Monitor", "Startfehler – Details in startfehler.txt")
        except Exception:
            pass
        raise
