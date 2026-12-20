/* Ender 3 V3 KE Monitor – Android-Oberfläche (läuft in der WebView der App, zum Testen auch im Browser).
   Logik entspricht desktop/ender3ke_monitor.py. Verbindung: ws://<IP>:9999 (Creality-Schnittstelle ab Werk). */
"use strict";

const REPO = "nphjfvp/ender3ke-monitor";
const Bridge = window.Android || null;              // von MainActivity bereitgestellt
const APP_VERSION = Bridge ? Bridge.version() : "dev";

// ---------------------------------------------------------------------------
// Konstanten (aus der Creality-Stock-Konfiguration des KE abgeleitet)
// ---------------------------------------------------------------------------
const TEMPS = [["nozzleTemp", "targetNozzleTemp", "Düse"], ["bedTemp0", "targetBedTemp0", "Bett"]];
// shortcut: Bedeutung aus echten Logs abgeleitet (0/1/3), andere Werte roh anzeigen, bis sie beobachtet sind
const STATE_NAMES = { 0: "bereit", 1: "Druck/Start läuft", 3: "abgebrochen (Fehler)" };
const PHASES = [[[110, 83], "Z-Referenzfahrt mit dem CR-Touch (Sonde über Bettmitte)"],
                [[110, 110], "Bettmitte – nach Z-Referenz bzw. Kalibrierung/Z-Offset mit Dehnungsmessstreifen"]];
const Z_HOMED = [110, 110, 5];
const NOISY = /temp|time|progress|position|speed|flow|layer|length|pct|fan/i;
const WATCH = /err|state|status|warn|fault|abnormal|fail|home|level|selftest/i;
const GCODE_DIR = "/usr/data/printer_data/gcodes/";   // virtual_sdcard-Pfad laut KE-Konfiguration
const Z_LIMIT = 0.5;                                   // mm – mehr ist fast sicher ein Tippfehler
// Nachtmodus: leiser durch weniger Tempo, sanftere Beschleunigung, gedeckelten Bauteillüfter, Licht aus
const NIGHT_DEFAULT = { auto: true, von: "22:00", bis: "07:00", tempo: 70, beschl: 2000, luefter: 70, licht_aus: true };
const inWindow = (hm, a, b) => (a <= b ? a <= hm && hm < b : hm >= a || hm < b);   // Fenster über Mitternacht erlaubt
const WIKI = c => `https://wiki.creality.com/en/ender-series/ender-3-v3-ke/troubleshooting/${c}-error-trouble-shooting`;

// ---------------------------------------------------------------------------
// Hilfsfunktionen
// ---------------------------------------------------------------------------
const $ = id => document.getElementById(id);
const nowS = () => Date.now() / 1000;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const hms = t => new Date((t || nowS()) * 1000).toLocaleTimeString("de-DE");
const stamp = () => new Date().toLocaleString("de-DE");
function num(v) { const n = parseFloat(v); return Number.isFinite(n) ? n : null; }
function parsePos(t) {
  const m = /X:\s*(-?[\d.]+)\s*Y:\s*(-?[\d.]+)\s*Z:\s*(-?[\d.]+)/.exec(String(t || ""));
  return m ? [+m[1], +m[2], +m[3]] : null;
}
const fmtPos = p => p ? `X${+p[0].toFixed(2)} Y${+p[1].toFixed(2)} Z${+p[2].toFixed(2)}` : "–";
function near(a, b, tol = 1.5) { return !!a && b.every((v, i) => Math.abs(a[i] - v) <= tol); }
function phaseOf(p) {
  if (!p) return null;
  for (const [xy, name] of PHASES) if (near(p.slice(0, 2), xy)) return name;
  if (p[0] < 0) return "X-Referenzfahrt (Endstopp links)";
  if (p[1] < 0) return "Y-Referenzfahrt (Endstopp vorne)";
  return null;
}
function axesOf(v) { const o = {}; for (const m of String(v || "").matchAll(/([XYZ]):\s*(\d)/g)) o[m[1]] = m[2]; return o; }
function homeText(v) {
  const a = axesOf(v);
  return ["X", "Y", "Z"].filter(k => k in a).map(k => `${k} ${a[k] === "1" ? "ja" : "nein"}`).join(", ") || "–";
}
const stateText = v => (v in STATE_NAMES ? `${v} ${STATE_NAMES[v]}` : String(v ?? "–"));
function pstdev(a) { const m = a.reduce((s, x) => s + x, 0) / a.length; return Math.sqrt(a.reduce((s, x) => s + (x - m) ** 2, 0) / a.length); }

function load(key, def) { try { const v = localStorage.getItem(key); return v === null ? def : JSON.parse(v); } catch (e) { return def; } }
function save(key, val) { try { localStorage.setItem(key, JSON.stringify(val)); } catch (e) { /* Speicher voll/gesperrt */ } }

function explainCode(code) {
  const [title, steps] = (window.ERROR_CODES || {})[code] || ["Unbekannter Code – nicht in der Tabelle", []];
  return [`key ${code}: ${title}`, ...steps.map(s => `   → ${s}`), `   Wiki: ${WIKI(code)}`];
}
function warmLimit() {
  const runs = (load("diag", {})["Wärme-Test"] || []);
  for (let i = runs.length - 1; i >= 0; i--) if (runs[i].grenze) return runs[i].grenze;
  return null;
}

// ---------------------------------------------------------------------------
// Live-Anomalieerkennung
// ---------------------------------------------------------------------------
class Detector {
  constructor() { this.samples = { nozzleTemp: [], bedTemp0: [] }; this.reached = {}; this.reachedAt = {}; this.last = {}; this.anomalies = []; }
  once(kind, key, t, every) { const k = kind + key; if (t - (this.last[k] ?? -1e9) < every) return false; this.last[k] = t; return true; }
  feed(t, data, state) {
    const out = [];
    for (const [key, tkey, name] of TEMPS) {
      if (!(key in data)) continue;
      const cur = num(data[key]); if (cur === null) continue;
      const target = num(state[tkey]) || 0;
      const s = this.samples[key]; const prev = s[s.length - 1];
      s.push([t, cur, target]); if (s.length > 1200) s.shift();
      if ((cur < -5 || cur > 320) && this.once("unpl", key, t, 60))
        out.push(["alarm", `${name}: unplausibler Messwert ${cur.toFixed(1)} °C – Thermistor offen/Kurzschluss, Kabel prüfen`]);
      if (prev && t - prev[0] < 5 && Math.abs(cur - prev[1]) > 10 && this.once("jump", key, t, 30))
        out.push(["warn", `${name}: Sprung ${prev[1].toFixed(1)} → ${cur.toFixed(1)} °C in ${(t - prev[0]).toFixed(1)} s – typisch für Wackelkontakt am Thermistor`]);
      if (target <= 0 || this.reached[key] !== target) delete this.reached[key];
      if (target > 0 && Math.abs(cur - target) < 3 && !(key in this.reached)) { this.reached[key] = target; this.reachedAt[key] = t; }
      const reached = key in this.reached;
      if (reached && cur < target - 10 && this.once("drop", key, t, 60))
        out.push(["alarm", `${name}: ${cur.toFixed(1)} °C bei Soll ${target} °C – fällt ab! Vorstufe zu Thermal Runaway (Lüfter, Silikonsocke, Heizpatrone, Thermistor)`]);
      if (reached && cur > target + 8 && this.once("over", key, t, 120))
        out.push(["warn", `${name}: Überschwingen auf ${cur.toFixed(1)} °C (Soll ${target}) – PID-Tuning empfohlen`]);
      if (!reached && target > 0 && cur < target - 15) {
        const w = s.filter(x => t - x[0] <= 45);
        if (w.length && t - w[0][0] >= 40 && w.every(x => x[2] === target)) {
          const rise = cur - w[0][1];
          if (rise < 2 && this.once("stall", key, t, 120))
            out.push(["alarm", `${name}: heizt kaum (${rise >= 0 ? "+" : ""}${rise.toFixed(1)} °C in 45 s, Soll ${target} °C) – Heizpatrone/Heizbett, Stecker, MOSFET prüfen`]);
        }
      }
      if (reached && t - this.reachedAt[key] >= 60) {
        const hold = s.filter(x => t - x[0] <= 60).map(x => x[1]);
        if (hold.length >= 10) {
          const sd = pstdev(hold);
          if (sd > 1.5 && this.once("osc", key, t, 600))
            out.push(["warn", `${name}: Temperatur unruhig (σ ${sd.toFixed(1)} °C über 60 s) – PID-Tuning oder Thermistor locker`]);
        }
      }
    }
    for (const [, text] of out) this.anomalies.push([stamp(), text]);
    return out;
  }
  tick(t, state) {
    const stale = {};
    for (const [key] of TEMPS) { const s = this.samples[key]; if (key in state && (!s.length || t - s[s.length - 1][0] >= 2)) stale[key] = state[key]; }
    return Object.keys(stale).length ? this.feed(t, stale, state) : [];
  }
}

// ---------------------------------------------------------------------------
// Verbindung zum Drucker
// ---------------------------------------------------------------------------
class Printer {
  constructor(ip, emit) {
    Object.assign(this, { ip, emit, state: {}, changed: {}, history: [], events: [], positions: [],
      detector: new Detector(), lastErr: [0, 0], errState: null, attemptStart: null, sessionErrors: [],
      running: true, connected: false, lastMsg: 0, msgTimes: [], inGap: false, gaps: [], ws: null,
      errorHook: null, layerPlan: [], layerDone: new Set(), zDefault: 0, zApplied: false, runoutPause: false,
      nightCfg: { ...NIGHT_DEFAULT }, nightManual: null, nightOn: null, day: null, lightWasOn: false, lastEnforce: 0 });
    this.timer = setInterval(() => this.watchdog(), 2000);
  }
  connect() {
    if (!this.running) return;
    let ws;
    try { ws = new WebSocket(`ws://${this.ip}:9999`); } catch (e) { this.emit("warn", `Verbindung: ${e.message}`); return; }
    this.ws = ws;
    ws.onopen = () => { this.connected = true; this.lastMsg = nowS(); this.emit("info", `Verbunden mit ${this.ip}:9999`); };
    ws.onmessage = ev => this.handle(String(ev.data));
    ws.onerror = () => { if (!this.connected) this.emit("warn", "Drucker nicht erreichbar – IP und WLAN prüfen"); };
    ws.onclose = () => {
      if (this.connected && this.running) this.emit("warn", "Verbindung getrennt – neuer Versuch in 5 s");
      this.connected = false;
      if (this.running) setTimeout(() => this.connect(), 5000);
    };
  }
  stop() { this.running = false; clearInterval(this.timer); try { this.ws && this.ws.close(); } catch (e) { /* egal */ } }
  watchdog() {
    for (const [l, x] of this.detector.tick(nowS(), this.state)) this.emit(l, x);
    try { this.nightTick(); } catch (e) { this.emit("warn", `Nachtmodus: ${e.message}`); }
    if (this.connected && nowS() - this.lastMsg > 30 && !this.inGap) {
      this.inGap = true; this.emit("alarm", "Seit 30 s keine Daten vom Drucker – WLAN-Aussetzer oder Drucker hängt");
    }
  }
  // ---------- Geschwindigkeit & Nachtmodus ----------
  setSpeed(pct) { pct = Math.max(10, Math.min(300, Math.round(pct))); this.send(`M220 S${pct}`); return pct; }
  setMaxSpeed(mms) { mms = Math.max(20, Math.min(500, Math.round(mms))); this.send(`SET_VELOCITY_LIMIT VELOCITY=${mms}`); return mms; }   // gilt bis zum Neustart
  setLight(on) { if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify({ method: "set", params: { lightSw: on ? 1 : 0 } })); }
  nightWanted() {
    if (this.nightManual !== null) return this.nightManual;
    const c = this.nightCfg, hm = new Date().toTimeString().slice(0, 5);
    return !!c.auto && inWindow(hm, c.von, c.bis);
  }
  applyMode(night) {
    const c = this.nightCfg;
    if (night) {
      if (!this.day) this.day = { tempo: Math.round(num(this.state.curFeedratePct) || 100), beschl: Math.round(num(this.state.accelerationLimits) || 5000) };
      this.send(`M220 S${c.tempo}`, true); this.send(`SET_VELOCITY_LIMIT ACCEL=${c.beschl}`, true);
      if (c.licht_aus && this.state.lightSw === 1) { this.lightWasOn = true; this.setLight(false); }
      this.emit("push", `Nachtmodus an: Tempo ${c.tempo} %, Beschleunigung ${c.beschl} mm/s², Bauteillüfter max. ${c.luefter} %${c.licht_aus ? ", Licht aus" : ""}`);
    } else {
      const d = this.day || { tempo: 100, beschl: 5000 };
      this.send(`M220 S${d.tempo}`, true); this.send(`SET_VELOCITY_LIMIT ACCEL=${d.beschl}`, true);
      if (this.lightWasOn) { this.setLight(true); this.lightWasOn = false; }
      if (this.nightOn) this.emit("push", `Nachtmodus aus: wieder Tempo ${d.tempo} %, Beschleunigung ${d.beschl} mm/s²`);
      this.day = null;
    }
    this.nightOn = night;
  }
  nightTick() {   // setzt den Modus und drückt Slicer-Werte (Lüfter/Beschleunigung pro Schicht) wieder herunter
    if (this.state.state !== 1) return;
    const want = this.nightWanted();
    if (want !== this.nightOn && (want || this.nightOn !== null)) this.applyMode(want);
    if (!this.nightOn || nowS() - this.lastEnforce < 5) return;
    const c = this.nightCfg, fan = num(this.state.modelFanPct), accel = num(this.state.accelerationLimits);
    if (fan !== null && fan > c.luefter + 1) { this.send(`M106 S${Math.round(c.luefter * 2.55)}`, true); this.lastEnforce = nowS(); }
    if (accel !== null && accel > c.beschl) { this.send(`SET_VELOCITY_LIMIT ACCEL=${c.beschl}`, true); this.lastEnforce = nowS(); }
  }
  dataRate() { const t = nowS(); this.msgTimes = this.msgTimes.filter(x => t - x <= 60); return this.msgTimes.length; }
  send(cmd, quiet = false) {
    if (!quiet) this.emit("info", `> ${cmd}`);
    if (this.ws && this.ws.readyState === 1) { this.ws.send(JSON.stringify({ method: "set", params: { gcodeCmd: cmd } })); return true; }
    this.emit("warn", "Nicht verbunden – Befehl nicht gesendet"); return false;
  }
  handle(msg) {
    const t = nowS();
    if (this.inGap) { this.inGap = false; this.gaps.push([stamp(), Math.round(t - this.lastMsg)]); this.emit("info", `Daten wieder da nach ${(t - this.lastMsg).toFixed(0)} s`); }
    this.lastMsg = t; this.msgTimes.push(t);
    if (msg.includes("heart_beat")) { this.ws && this.ws.send("ok"); return; }   // sonst trennt der Drucker
    let data; try { data = JSON.parse(msg); } catch (e) { return; }
    if (!data || typeof data !== "object" || Array.isArray(data)) return;
    const first = Object.keys(this.state).length === 0, oldState = this.state.state;
    for (const [k, v] of Object.entries(data)) {
      const old = this.state[k];
      if (!(k in this.state) || JSON.stringify(old) === JSON.stringify(v)) continue;   // erstes Paket ist kein Wechsel
      this.changed[k] = t;
      if (!NOISY.test(k) && k !== "err") { this.events.push([t, k, old, v]); if (this.events.length > 500) this.events.shift(); }
      if (k === "autoLevelResult") this.recordZ(v);
      if (k === "autohome") this.emit("dim", `Referenzfahrt: ${homeText(v)}  (${v})`);
      else if (k === "state") this.emit("dim", `Zustand: ${stateText(old)} → ${stateText(v)}`);
      else if (k !== "err" && WATCH.test(k) && typeof v !== "object") this.emit("dim", `${k}: ${old} → ${v}`);
    }
    const pos = parsePos(data.curPosition);
    if (pos && !(this.positions.length && near(this.positions[this.positions.length - 1][1], pos, 0.001))) {
      this.positions.push([t, pos]); if (this.positions.length > 600) this.positions.shift();
    }
    Object.assign(this.state, data);
    const s = this.state;
    this.history.push([t, num(s.nozzleTemp), num(s.targetNozzleTemp), num(s.bedTemp0), num(s.targetBedTemp0), s.state]);
    if (this.history.length > 6000) this.history.shift();
    const newState = s.state;
    if (oldState === 1 && newState !== 1 && newState !== undefined && newState !== 3 && !reported
        && load("cfg", {}).notifyDone !== false)
      this.emit("push", `Druck beendet (${stateText(newState)}): ${String(s.printFileName || "").split("/").pop() || "ohne Datei"} – ${s.printProgress ?? "?"} %`);
    if (newState === 1 && oldState !== undefined && oldState !== 1) {
      this.attemptStart = t; this.zApplied = false; this.nightOn = null; this.emit("info", "Druckstart erkannt – Ablauf wird mitgeschnitten");
      const lim = warmLimit(), cur = num(s.nozzleTemp);
      if (lim && cur !== null && cur > lim.duese)
        this.emit("alarm", `Druckstart mit warmem Kopf: Düse ${cur.toFixed(0)} °C – im Wärme-Test ging die Z-Referenz erst unter ${lim.duese.toFixed(0)} °C wieder. 2194 ist wahrscheinlich.`);
    }
    let reported = false;
    const err = data.err;
    if (err && typeof err === "object") {
      const ident = [err.errcode || 0, err.key || 0];
      const any = ident.some(Boolean), sameAsLast = ident[0] === this.lastErr[0] && ident[1] === this.lastErr[1];
      if (any && !sameAsLast) { this.onError(ident, first, false); reported = true; }
      else if (!any && this.lastErr.some(Boolean)) this.emit("info", "Fehler am Drucker quittiert");
      this.lastErr = ident;
    }
    // gleicher Code bleibt stehen -> Wiederholung am Zustandswechsel erkennen
    if (!reported && this.lastErr.some(Boolean) && newState !== oldState && newState === this.errState && oldState !== undefined)
      this.onError(this.lastErr, false, true);
    for (const [l, x] of this.detector.feed(t, data, s)) this.emit(l, x);
    this.watchPrint(data, oldState, t);
    this.emit("status", s);
  }
  recordZ(value) {   // autoLevelResult ('2:0.04') = Messwert der Auto-Kalibrierung
    const m = /^\s*(\d+)\s*:\s*(-?[\d.]+)/.exec(String(value || "")); if (!m) return;
    const z = +m[2], hist = load("zlog", []), prev = hist.slice(-10).map(h => h.wert);
    hist.push({ zeit: stamp(), nr: +m[1], wert: z, datei: String(this.state.printFileName || "").split("/").pop() });
    save("zlog", hist.slice(-500));
    if (prev.length >= 3) {
      const sorted = [...prev].sort((a, b) => a - b), mid = sorted.length >> 1;
      const med = sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
      if (Math.abs(z - med) > 0.05)
        this.emit("warn", `Z-Kalibrierung misst ${z >= 0 ? "+" : ""}${z.toFixed(3)} mm, sonst um ${med.toFixed(3)} mm – Abweichung ${(z - med >= 0 ? "+" : "")}${(z - med).toFixed(3)} mm. Düse sauber? Bett/PEI-Platte plan? Erste Schicht beobachten.`);
    }
  }
  watchPrint(data, oldState, t) {   // Schichtplan, gemerkter Z-Offset, Filamentsensor
    if (data.layer === 1 && this.state.state === 1 && this.zDefault && !this.zApplied) {
      this.zApplied = true; this.send(`SET_GCODE_OFFSET Z=${this.zDefault.toFixed(3)}`);
      this.emit("info", `Gemerkten Z-Offset ${this.zDefault >= 0 ? "+" : ""}${this.zDefault.toFixed(3)} mm für diesen Druck gesetzt`);
    }
    if (Number.isInteger(data.layer) && this.state.state === 1) {
      for (const target of this.layerPlan) {
        if (data.layer >= target && !this.layerDone.has(target)) {
          this.layerDone.add(target); this.send("M600");
          this.emit("push", `Schicht ${target}: Filamentwechsel – Drucker pausiert. Filament wechseln, dann 'Weiter'.`);
        }
      }
    }
    for (const k of ["materialStatus", "materialDetect"])
      if (k in data && this.changed[k] === t && oldState === 1) {
        if (this.runoutPause) this.send("PAUSE");
        this.emit("alarm", `Filamentsensor meldet ${k} = ${data[k]} – Filament leer oder gerissen? ${this.runoutPause ? "Druck pausiert. " : ""}Im Tab 'Druck' wechseln, dann 'Weiter'.`);
      }
  }
  onError(ident, atConnect, again) {
    const [errcode, key] = ident, code = key || errcode, t = nowS();
    this.errState = this.state.state;
    const lines = explainCode(code);
    this.sessionErrors.push([stamp(), code, lines[0]]);
    this.emit("error", `Druckerfehler${again ? " ERNEUT" : ""}: key=${key}, errcode=${errcode}`);
    lines.forEach(l => this.emit("warn", l));
    const stats = load("stats", {});
    if (atConnect) this.emit("info", "   Der Fehler stand beim Verbinden schon an – neuen Versuch starten, dann wird der Ablauf aufgezeichnet.");
    else {
      const earlier = stats[code] || [];
      if (earlier.length) this.emit("warn", `   Schon ${earlier.length}x aufgetreten, zuletzt ${earlier[earlier.length - 1]}`);
      stats[code] = [...earlier, stamp()].slice(-200); save("stats", stats);
    }
    const a = this.failureAnalysis(t, atConnect);
    a.text.forEach(l => this.emit("info", "   " + l));
    const snaps = load("snaps", []);
    const prev = [...snaps].reverse().find(x => x.code === code && x.position);
    if (prev && a.position) {
      const same = near(a.position, prev.position, 2);
      this.emit("warn", `   Letzter Fehler ${code} (${prev.zeit}): Kopf bei ${fmtPos(prev.position)}` +
        (prev.dauer_s ? `, nach ${prev.dauer_s} s` : "") +
        (same ? " → GLEICHE Stelle: reproduzierbar, eher Sensor/Mechanik" : " → andere Stelle: eher Wackelkontakt/Kabel"));
    }
    snaps.push({ code, zeit: stamp(), position: a.position || null, dauer_s: a.dauer_s || null, phase: a.phase || null,
                 text: [lines[0], ...a.text], status: { ...this.state } });
    save("snaps", snaps.slice(-15));
    if (this.errorHook && !atConnect) this.errorHook(code);
  }
  failureAnalysis(now, atConnect) {
    const out = [], res = {};
    const start = this.attemptStart && now - this.attemptStart < 900 ? this.attemptStart : null;
    if (start && !atConnect) { res.dauer_s = Math.round(now - start); out.push(`Abbruch ${res.dauer_s} s nach dem Druckstart`); }
    const pos = parsePos(this.state.curPosition);
    if (pos) {
      res.position = pos; out.push(`Kopfposition beim Fehler: ${fmtPos(pos)}`);
      const ph = phaseOf(pos); if (ph) { res.phase = ph; out.push(`→ Phase laut KE-Konfiguration: ${ph}`); }
    }
    const homes = this.events.filter(e => e[1] === "autohome" && (!start || e[0] >= start)).map(e => e[3]);
    out.push(`Referenzfahrt beim Fehler: ${homeText(this.state.autohome)}`);
    const best = homes.reduce((b, v) => (String(v).split(":1").length > String(b).split(":1").length ? v : b), this.state.autohome);
    const ax = axesOf(best);
    if (ax.X === "1" && ax.Y === "1" && ax.Z !== "1") out.push("→ X und Y wurden referenziert, Z nie: die Z-Referenzfahrt mit dem CR-Touch ist gescheitert");
    else if (homes.length && ax.Z === "1") out.push("→ Alle Achsen waren referenziert – Fehler danach (Kalibrierung/Z-Offset/Leveling)");
    if (this.state.autoLevelResult) out.push(`autoLevelResult: ${this.state.autoLevelResult}`);
    const moves = this.positions.filter(p => !start || p[0] >= start).slice(-6).map(p => p[1]);
    if (moves.length >= 2) {
      out.push("Letzte Kopfpositionen: " + moves.map(fmtPos).join(" → "));
      const z0 = moves[0][2], z1 = moves[moves.length - 1][2];
      if (z1 < z0 - 0.5) out.push(`→ Z-Anzeige sank von ${z0} auf ${z1} mm und blieb stehen (ohne Z-Referenz nur relativ aussagekräftig)`);
    }
    const steps = this.events.filter(e => (!start || e[0] >= start - 2) && now - e[0] <= 600).slice(-12);
    if (steps.length) { out.push("Ablauf:"); steps.forEach(e => out.push(`   ${hms(e[0])}  ${e[1]}: ${e[2]} → ${e[3]}`)); }
    res.text = out; return res;
  }
}

// ---------------------------------------------------------------------------
// Diagnose-Tests (gleicher Ablauf wie in der Windows-App)
// ---------------------------------------------------------------------------
class Diag {
  constructor(p, emit, ask) { Object.assign(this, { p, emit, ask, abort: false, pathOk: false }); }
  saveResult(test, result) {
    const all = load("diag", {}); const prev = (all[test] || []).slice(-1)[0] || null;
    (all[test] = all[test] || []).push(result); all[test] = all[test].slice(-30); save("diag", all); return prev;
  }
  async wait(sec) { const end = Date.now() + sec * 1000; while (Date.now() < end) { if (this.abort) return true; await sleep(Math.min(250, end - Date.now())); } return this.abort; }
  async waitUntil(cond, sec) {
    const end = Date.now() + sec * 1000;
    while (Date.now() < end) { if (this.abort) return "abbruch"; const r = cond(); if (r) return r; await sleep(250); }
    return "timeout";
  }
  axes() { return axesOf(this.p.state.autohome); }
  temps() { return [num(this.p.state.nozzleTemp), num(this.p.state.bedTemp0)]; }
  async checkPath() {
    if (this.pathOk) return true;
    const t0 = nowS(); this.p.send("M140 S30", true);
    const r = await this.waitUntil(() => num(this.p.state.targetBedTemp0) === 30 || null, 8);
    this.p.send("M140 S0", true);
    if (r === true) { this.pathOk = true; this.emit("dim", `Befehlsweg ok (${(nowS() - t0).toFixed(1)} s)`); return true; }
    this.emit("alarm", "Befehle über WLAN kommen nicht an (Bett-Sollwert änderte sich nicht) – Test abgebrochen"); return false;
  }
  failed(t0) {
    const c = this.p.changed;
    if ((c.err || 0) > t0 || ((c.state || 0) > t0 && this.p.state.state === 3)) return true;
    const ax = this.axes();
    return (c.autohome || 0) > t0 && Object.keys(ax).length > 0 && Object.values(ax).every(v => v === "0");
  }
  async homeResultAfter(t0, sec) {
    const r = await this.waitUntil(() => {
      if (this.failed(t0)) return "fehler";
      if ((this.p.changed.curPosition || 0) > t0 && near(parsePos(this.p.state.curPosition), Z_HOMED)) return "ok";
      return null;
    }, sec);
    return [r, nowS() - t0];
  }
  async homeAxis(axis, sec) {
    const t0 = nowS(); if (!this.p.send(`G28 ${axis}`)) return ["fehler", 0];
    const r = await this.waitUntil(() => ((this.p.changed.err || 0) > t0 ? "fehler" :
      ((this.p.changed.autohome || 0) > t0 && this.axes()[axis] === "1" ? "ok" : null)), sec);
    return [r, nowS() - t0];
  }
  async g28(label) {
    const t0 = nowS(); if (!this.p.send("G28")) return ["fehler", 0];
    const [r, dt] = await this.homeResultAfter(t0, 150); const [d, b] = this.temps();
    this.emit(r === "ok" ? "info" : "warn", `   ${label}: Referenzfahrt ${r} (${dt.toFixed(0)} s) bei Düse ${(d || 0).toFixed(0)} °C, Bett ${(b || 0).toFixed(0)} °C`);
    return [r, dt];
  }
  async crtouchTest() {
    this.emit("info", "===== CR-Touch-Selbsttest (keine Achsbewegung) ====="); if (!await this.checkPath()) return;
    const ans = {};
    const steps = [["BLTOUCH_DEBUG COMMAND=pin_down", 2, "down", "Ist der Stift des CR-Touch jetzt AUSGEFAHREN (ragt nach unten)?"],
                   ["BLTOUCH_DEBUG COMMAND=pin_up", 2, "up", "Ist der Stift jetzt wieder EINGEFAHREN?"],
                   ["BLTOUCH_DEBUG COMMAND=self_test", 8, "self", "Ist der Stift beim Selbsttest mehrmals aus- und eingefahren?\n(Nein, wenn die LED rot blinkt)"]];
    for (const [cmd, w, key, q] of steps) {
      if (key === "down") { this.p.send("BLTOUCH_DEBUG COMMAND=reset"); if (await this.wait(1)) return; }
      this.p.send(cmd); if (await this.wait(w)) return;
      ans[key] = await this.ask("CR-Touch-Selbsttest", q);
    }
    this.p.send("BLTOUCH_DEBUG COMMAND=reset");
    let v;
    if (ans.down && ans.up && ans.self) v = ["info", "Mechanik und Ansteuerung ok → als Nächstes Finger-Test (prüft die Signalleitung zurück)"];
    else if (!ans.down && !ans.up) v = ["alarm", "Stift reagiert gar nicht → Ansteuerung kommt nicht an: Flachbandkabel, CR-Touch-Stecker am Düsenboard, sonst Sensor defekt"];
    else if (ans.down && !ans.up) v = ["alarm", "Stift fährt aus, aber nicht ein → klemmt/verschmutzt oder Sensor defekt"];
    else v = ["alarm", "Selbsttest gescheitert → CR-Touch defekt oder Versorgung instabil (Stecker prüfen)"];
    this.emit(...v); this.saveResult("CR-Touch-Selbsttest", { zeit: stamp(), ...ans, ergebnis: v[1] });
  }
  async homingSteps() {
    this.emit("info", "===== Referenzfahrt Schritt für Schritt ====="); if (!await this.checkPath()) return;
    this.p.send("M84"); if (await this.wait(2)) return;
    for (const [axis, sec] of [["X", 40], ["Y", 40], ["Z", 120]]) {
      this.emit("info", `   G28 ${axis} …`);
      let r, dt;
      if (axis === "Z") { const t0 = nowS(); this.p.send("G28 Z"); [r, dt] = await this.homeResultAfter(t0, sec); }
      else [r, dt] = await this.homeAxis(axis, sec);
      const where = fmtPos(parsePos(this.p.state.curPosition));
      if (r !== "ok") {
        let hint = { X: "X-Endschalter/Kabel, Riemen, Hindernis links", Y: "Y-Endschalter/Kabel, Riemen, Hindernis vorne", Z: "CR-Touch: Selbsttest + Finger-Test machen" }[axis];
        if (r === "timeout" && axis !== "Z") hint += " (oder der Drucker meldet 'autohome' nicht – Ergebnis am Drucker prüfen)";
        this.emit("alarm", `   G28 ${axis}: ${r} nach ${dt.toFixed(0)} s bei ${where} → ${hint}`);
        this.saveResult("Referenzfahrt", { zeit: stamp(), gescheitert: axis, ergebnis: r }); return;
      }
      this.emit("info", `   G28 ${axis}: ok in ${dt.toFixed(0)} s (${where})`);
    }
    this.emit("info", "   Alle Achsen referenziert – Referenzfahrt ist NICHT das Problem → Fehler liegt später (Kalibrierung/Z-Offset)");
    this.saveResult("Referenzfahrt", { zeit: stamp(), gescheitert: null });
  }
  async fingerTest() {
    this.emit("info", "===== Finger-Test: Löst das CR-Touch-Signal die Z-Referenz aus? ====="); if (!await this.checkPath()) return;
    const xy = this.axes(); const t0 = nowS();
    if (!this.p.send(xy.X === "1" && xy.Y === "1" ? "G28 Z" : "G28")) return;
    const park = await this.waitUntil(() => ((this.p.changed.curPosition || 0) > t0 && near((parsePos(this.p.state.curPosition) || [0, 0]).slice(0, 2), [110, 83])) || null, 90);
    if (park !== true) { this.emit("warn", `Kopf kam nicht an der Z-Parkposition X110 Y83 an (${park}) – erst 'Referenzfahrt einzeln' machen`); return; }
    this.emit("alarm", "JETZT: Sobald Z nach unten fährt, den ausgefahrenen Stift von unten hochdrücken!");
    if (Bridge) Bridge.vibrate();
    const [r] = await this.homeResultAfter(t0, 90);
    const pressed = await this.ask("Finger-Test", "Hast du den Stift hochgedrückt, während Z nach unten fuhr?");
    let v;
    if (r === "ok") v = ["info", "Z hat auf deinen Finger reagiert → Signalleitung und Elektronik ok. Ursache eher: Stift löst am Bett nicht aus (verbogen/verschmutzt, Halter locker, Bett zu tief) → als Nächstes Homing-Serie"];
    else if (pressed) v = ["alarm", "Z hat NICHT reagiert, obwohl du gedrückt hast → Signal kommt nicht zurück: Flachbandkabel, CR-Touch-Stecker am Düsenboard oder Sensor defekt"];
    else v = ["warn", "Ohne Drücken nicht aussagekräftig – Test wiederholen"];
    this.emit(...v);
    this.emit("warn", "Achtung: Die Z-Höhe ist jetzt vom Finger gesetzt und falsch – der nächste Druck macht ohnehin eine neue Referenzfahrt.");
    this.saveResult("Finger-Test", { zeit: stamp(), ergebnis: r, gedrueckt: pressed, befund: v[1] });
  }
  async homingSeries(runs = 5) {
    this.emit("info", `===== Homing-Serie: ${runs}x komplette Referenzfahrt =====`); if (!await this.checkPath()) return;
    let ok = 0;
    for (let i = 0; i < runs; i++) {
      const t0 = nowS(); if (!this.p.send("G28")) return;
      const [r, dt] = await this.homeResultAfter(t0, 150);
      if (r === "abbruch") { this.emit("warn", "Homing-Serie abgebrochen"); return; }
      if (r === "ok") ok++;
      this.emit(r === "ok" ? "info" : "warn", `   Lauf ${i + 1}/${runs}: ${r} (${dt.toFixed(0)} s)`);
      if (await this.wait(2)) return;
    }
    const v = ok === runs ? ["info", `${ok}/${runs} ok → Referenzfahrt stabil. Fehler beim Druckstart liegt danach (Kalibrierung/Z-Offset): Auto-Kalibrierung vor dem Druck testweise aus`]
      : ok === 0 ? ["alarm", `0/${runs} ok → dauerhaft defekt: Selbsttest + Finger-Test zeigen, ob Sensor oder Kabel`]
      : ["alarm", `${ok}/${runs} ok → SPORADISCH: typisch Wackelkontakt. Serie nochmal laufen lassen und dabei das Flachbandkabel am Druckkopf leicht bewegen`];
    this.emit(...v); this.saveResult("Homing-Serie", { zeit: stamp(), ok, laeufe: runs });
  }
  async resetRetry() {
    this.emit("info", "===== CR-Touch zurücksetzen + Referenzfahrt ====="); if (!await this.checkPath()) return;
    this.p.send("BLTOUCH_DEBUG COMMAND=reset"); if (await this.wait(2)) return;
    const [r] = await this.g28("Nach Reset");
    if (r === "ok") this.emit("info", "Klappt nach Reset → der CR-Touch blieb im Fehlerzustand hängen. Umgehung: nach jedem Druck diesen Test statt aus/an + warten.");
    else this.emit("warn", "Reset hilft nicht → eher Wärme/Wackelkontakt: Wärme-Test machen");
    this.saveResult("Reset-Test", { zeit: stamp(), ergebnis: r });
  }
  async thermalTest({ heatMin = 15, nozzle = 220, bed = 60, everyMin = 4, maxMin = 120 } = {}) {
    this.emit("info", `===== Wärme-Test: kalt testen, ${heatMin} min heizen, dann alle ${everyMin} min testen =====`);
    if (!await this.checkPath()) return;
    const [cold] = await this.g28("Kalt"); if (cold === "abbruch") return;
    if (cold !== "ok") { this.emit("alarm", "Scheitert schon kalt → nicht temperaturabhängig: Selbsttest/Finger-Test/Homing-Serie"); this.saveResult("Wärme-Test", { zeit: stamp(), kalt: cold }); return; }
    const result = { zeit: stamp(), kalt: "ok", heizen_min: heatMin, versuche: [] };
    this.p.send(`M104 S${nozzle}`); this.p.send(`M140 S${bed}`);
    this.emit("info", `   Heize ${heatMin} min (Düse ${nozzle} °C, Bett ${bed} °C, Kopf über der Bettmitte) …`);
    const aborted = await this.wait(heatMin * 60);
    this.p.send("M104 S0"); this.p.send("M140 S0");
    if (aborted) { this.emit("warn", "Wärme-Test abgebrochen"); return; }
    const tOff = nowS();
    while (nowS() - tOff < maxMin * 60) {
      const minute = (nowS() - tOff) / 60;
      const [r] = await this.g28(`${minute.toFixed(0)} min nach Heizende`); if (r === "abbruch") return;
      const [d, b] = this.temps(); result.versuche.push({ min: Math.round(minute), ergebnis: r, duese: d, bett: b });
      if (r === "ok") break;
      this.p.send("BLTOUCH_DEBUG COMMAND=reset", true);
      if (await this.wait(everyMin * 60)) { this.emit("warn", "Wärme-Test abgebrochen"); return; }
    }
    const tr = result.versuche; let v;
    if (tr.length && tr[0].ergebnis === "ok") v = ["info", "Klappt auch direkt nach dem Heizen → Wärme allein ist es nicht. Nach einem echten Druck 'CR-Touch zurücksetzen' testen."];
    else if (tr.length && tr[tr.length - 1].ergebnis === "ok") {
      const fail = tr[tr.length - 2] || tr[0], ok = tr[tr.length - 1];
      result.grenze = { duese: Math.max(ok.duese || 0, 35), bett: ok.bett, minuten: ok.min };
      v = ["alarm", `TEMPERATURABHÄNGIG bestätigt: warm gescheitert (Düse ${(fail.duese || 0).toFixed(0)} °C, Bett ${(fail.bett || 0).toFixed(0)} °C), nach ${ok.min} min wieder ok (Düse ${(ok.duese || 0).toFixed(0)} °C, Bett ${(ok.bett || 0).toFixed(0)} °C). 'Druckbereit' wird jetzt angezeigt. Ursache: Stecker/Kabel am Druckkopf öffnet bei Wärme oder CR-Touch verträgt Wärme nicht.`];
    } else v = ["alarm", `Nach ${maxMin} min immer noch Fehler → Homing-Serie machen`];
    this.emit(...v); result.befund = v[1]; this.saveResult("Wärme-Test", result);
  }
  async cooldown() {
    const lim = warmLimit(), target = lim ? lim.duese : 40;
    this.emit("info", `===== Schnell abkühlen bis Düse ≤ ${target.toFixed(0)} °C${lim ? "" : " (Standardwert – Wärme-Test liefert den echten)"} =====`);
    if (!await this.checkPath()) return;
    ["M104 S0", "M140 S0", "M106 S255"].forEach(c => this.p.send(c));
    const t0 = nowS();
    const r = await this.waitUntil(() => (this.temps()[0] ?? 999) <= target || null, 3 * 3600);
    this.p.send("M107");
    if (r === true) { const [d, b] = this.temps(); this.emit("alarm", `Druckbereit: Düse ${d.toFixed(0)} °C, Bett ${(b || 0).toFixed(0)} °C nach ${((nowS() - t0) / 60).toFixed(0)} min`); }
  }
  async heatTest(which) {
    const [key, cmd, target, timeout] = which === "duese" ? ["nozzleTemp", "M104", 200, 300] : ["bedTemp0", "M140", 60, 600];
    const name = which === "duese" ? "Düse" : "Bett";
    const start = num(this.p.state[key]);
    if (start === null) { this.emit("warn", "Noch keine Temperaturdaten – erst verbinden"); return; }
    if (start > target - 20) { this.emit("warn", `${name} ist noch ${start.toFixed(0)} °C warm – erst abkühlen lassen`); return; }
    this.emit("info", `===== Heiztest ${name}: ${start.toFixed(0)} → ${target} °C =====`);
    const t0 = nowS(); if (!this.p.send(`${cmd} S${target}`)) return;
    const samples = []; let tReach = null;
    try {
      while (nowS() - t0 < timeout) {
        if (await this.wait(0.5)) { this.emit("warn", "Heiztest abgebrochen"); return; }
        const cur = num(this.p.state[key]); if (cur !== null) samples.push([nowS(), cur]);
        if (cur !== null && cur >= target - 2) { tReach = nowS() - t0; break; }
      }
      if (tReach !== null) {
        this.emit("info", `   Ziel nach ${tReach.toFixed(0)} s erreicht – halte 60 s …`);
        const end = nowS() + 60;
        while (nowS() < end) { if (await this.wait(0.5)) { this.emit("warn", "Heiztest abgebrochen"); return; } samples.push([nowS(), num(this.p.state[key])]); }
      }
    } finally { this.p.send(`${cmd} S0`); }
    const r = { zeit: stamp(), start, ziel: target };
    if (tReach === null) { r.erreicht = false; this.emit("alarm", `   Ziel in ${timeout} s nicht erreicht – Heizung defekt/schwach`); }
    else {
      const hold = samples.filter(s => s[0] >= t0 + tReach).map(s => s[1]).filter(x => x !== null);
      const over = Math.max(...hold) - target, sd = hold.length > 1 ? pstdev(hold) : 0;
      Object.assign(r, { erreicht: true, sekunden: Math.round(tReach), ueberschwingen: +over.toFixed(1), sigma: +sd.toFixed(2) });
      this.emit("info", `   Aufheizzeit ${r.sekunden} s`);
      this.emit(over > 8 ? "warn" : "info", `   Überschwingen ${over >= 0 ? "+" : ""}${over.toFixed(1)} °C${over > 8 ? " – PID-Tuning empfohlen" : " – ok"}`);
      this.emit(sd > 1 ? "warn" : "info", `   Stabilität σ ${sd.toFixed(2)} °C${sd > 1 ? " – unruhig: PID oder Thermistor-Kontakt" : " – ok"}`);
    }
    const prev = this.saveResult(`Heiztest ${name}`, r);
    if (prev && prev.erreicht && r.erreicht && Math.abs(prev.start - r.start) < 8) {
      const msg = `Vergleich mit ${prev.zeit}: ${prev.sekunden} s → ${r.sekunden} s`;
      this.emit(r.sekunden / Math.max(prev.sekunden, 1) > 1.25 ? "warn" : "info", "   " + msg + (r.sekunden / Math.max(prev.sekunden, 1) > 1.25 ? " – deutlich langsamer! Heizung/Stecker/Netzteil prüfen" : ""));
    }
  }
  // ---------- Selbstcheck & Selbstheilung (laufen allein) ----------
  async heal2194(source) {
    this.emit("info", `===== Selbstheilung 2194 (${source}) =====`);
    if (!await this.checkPath()) return "kein Befehlsweg";
    const lim = (warmLimit() || {}).duese || 35;
    const stages = [["Reset", null], ["Abkühlen", lim], ["Motoren aus + 5 min", 300]];
    const steps = []; let cooled = false, result = null;
    for (let i = 0; i < stages.length; i++) {
      const [name, arg] = stages[i], nr = `${i + 1}/3`;
      if (name === "Abkühlen") {
        const d = this.temps()[0];
        if (d !== null && d > arg) {
          cooled = true; this.emit("info", `   Stufe ${nr}: abkühlen bis Düse ≤ ${arg.toFixed(0)} °C (Lüfter voll) …`);
          ["M104 S0", "M140 S0", "M106 S255"].forEach(c => this.p.send(c, true));
          const r = await this.waitUntil(() => (this.temps()[0] ?? 999) <= arg || null, 3600);
          this.p.send("M107", true); if (r === "abbruch") return "abgebrochen";
        } else this.emit("info", `   Stufe ${nr}: Kopf ist schon kalt (${(d || 0).toFixed(0)} °C) – Test kalt`);
      } else if (name.startsWith("Motoren")) {
        this.emit("info", `   Stufe ${nr}: Motoren aus, ${arg / 60} min Pause …`);
        this.p.send("M84", true); if (await this.wait(arg)) return "abgebrochen";
      }
      this.p.send("BLTOUCH_DEBUG COMMAND=reset", true); if (await this.wait(2)) return "abgebrochen";
      const [r] = await this.g28(`Stufe ${nr} (${name})`); const [d, b] = this.temps();
      steps.push({ stufe: name, ergebnis: r, duese: d, bett: b });
      if (r === "abbruch") return "abgebrochen";
      if (r === "ok") {
        const meaning = { "Reset": "der CR-Touch hing im Fehlerzustand",
          "Abkühlen": cooled ? "der Fehler hängt an der Wärme" : "zweiter Versuch klappte – sporadisch, eher Wackelkontakt",
          "Motoren aus + 5 min": "ein Zustand im Drucker hing, Wärme war es nicht" }[name];
        result = `geheilt durch '${name}' – ${meaning}`; this.emit("push", `Wieder druckbereit (${result}).`); break;
      }
    }
    if (!result) {
      result = "nicht heilbar per Software – Hardware: CR-Touch-Stecker/Flachbandkabel prüfen, Finger-Test machen";
      this.emit("alarm", `Selbstheilung gescheitert: ${result}`);
    }
    this.saveResult("Selbstheilung", { zeit: stamp(), anlass: source, stufen: steps, ergebnis: result, befund: result });
    return result;
  }
  async selfCheck() {
    this.emit("info", "===== Selbstcheck (läuft allein, ca. 3–5 min) =====");
    const rep = { zeit: stamp() };
    if (!await this.checkPath()) { this.saveResult("Selbstcheck", { ...rep, befehlsweg: false }); return; }
    rep.befehlsweg = true;
    const [d, b] = this.temps();
    if (d !== null && b !== null && d < 40 && b < 40) {
      rep.fuehler = Math.abs(d - b) < 6;
      this.emit(rep.fuehler ? "info" : "warn", `   Temperaturfühler in Ruhe: Düse ${d.toFixed(1)} °C, Bett ${b.toFixed(1)} °C – ${rep.fuehler ? "plausibel" : "weichen stark ab → Fühler/Kabel prüfen"}`);
    }
    for (const [key, cmd, target, name, sec, minRise] of [["nozzleTemp", "M104", 80, "Düse", 60, 15], ["bedTemp0", "M140", 40, "Bett", 90, 3]]) {
      const start = num(this.p.state[key]);
      if (start === null || start > target - 10) { this.emit("info", `   Heizung ${name}: übersprungen (schon ${(start || 0).toFixed(0)} °C warm)`); continue; }
      this.p.send(`${cmd} S${target}`, true); const ab = await this.wait(sec); this.p.send(`${cmd} S0`, true);
      if (ab) { this.emit("warn", "Selbstcheck abgebrochen"); return; }
      const rise = (num(this.p.state[key]) ?? start) - start; rep["heizung_" + name] = +rise.toFixed(1);
      this.emit(rise >= minRise ? "info" : "alarm", `   Heizung ${name}: +${rise.toFixed(1)} °C in ${sec} s – ${rise >= minRise ? "ok" : "zu wenig → Heizelement, Stecker oder MOSFET prüfen"}`);
      if (rise < minRise) rep["heizung_" + name + "_ok"] = false;
    }
    this.p.send("BLTOUCH_DEBUG COMMAND=reset", true); if (await this.wait(2)) return;
    const [r] = await this.g28("Referenzfahrt"); rep.referenz = r; if (r === "abbruch") return;
    if (r !== "ok") rep.heilung = await this.heal2194("Selbstcheck");
    const bad = Object.entries(rep).filter(([k, v]) => v === false).map(([k]) => k);
    this.emit("push", "Selbstcheck fertig: " + (!bad.length && r === "ok" ? "alles ok"
      : `Probleme bei ${bad.join(", ") || "Referenzfahrt"}${rep.heilung ? " – " + rep.heilung : ""}`));
    rep.befund = !bad.length && r === "ok" ? "alles ok" : (rep.heilung || bad.join(", "));
    this.saveResult("Selbstcheck", rep);
  }
  // ---------- Filament (Creality-Makros des KE) ----------
  async filament(action) {
    const [macro, waitS, done] = action === "entladen"
      ? ["QUIT_MATERIAL", 30, "Filament ist zurückgezogen – jetzt herausziehen."]
      : ["LOAD_MATERIAL", 60, "Geladen – kommt sauber Material aus der Düse? Sonst 'Laden' noch einmal."];
    this.emit("info", `===== Filament ${action} =====`); if (!await this.checkPath()) return;
    const t0 = nowS(); this.p.send(macro);
    let r = await this.waitUntil(() => ((this.p.changed.targetNozzleTemp || 0) > t0 && (num(this.p.state.targetNozzleTemp) || 0) >= 200) || null, 15);
    if (r !== true) { this.emit("alarm", `Drucker reagiert nicht auf ${macro} (Düse wird nicht geheizt) – über das Druckerdisplay wechseln`); return; }
    this.emit("info", "   Düse heizt …");
    r = await this.waitUntil(() => (num(this.p.state.nozzleTemp) || 0) >= 215 || null, 300);
    if (r !== true) { this.emit("warn", `Filament ${action}: Düse wurde nicht heiß (${r})`); return; }
    if (await this.wait(waitS)) return;
    this.p.send("M104 S0", true); this.emit("push", done);
  }
  async restartPrint() {
    const path = String(this.p.state.printFileName || "");
    if (!path) { this.emit("warn", "Der Drucker meldet keine letzte Druckdatei"); return; }
    const rel = path.startsWith(GCODE_DIR) ? path.slice(GCODE_DIR.length) : path.split("/").pop();
    const t0 = nowS(); this.p.send(`SDCARD_PRINT_FILE FILENAME="${rel}"`);
    const r = await this.waitUntil(() => ((this.p.changed.state || 0) > t0 && this.p.state.state === 1) || null, 30);
    this.emit(r === true ? "info" : "alarm", `Neustart von ${rel}: ${r === true ? "läuft" : "Drucker hat nicht gestartet – über das Display oder Creality Print starten"}`);
  }
  emergencyStop() {
    this.abort = true; this.p.send("M112");
    this.emit("alarm", "NOT-HALT gesendet. Wirkt nur, wenn der Drucker den Befehl annimmt – sicher ist der Netzschalter. Danach Drucker neu starten.");
  }
  heatersOff() { this.abort = true; this.p.send("M104 S0", true); this.p.send("M140 S0", true); }
}

// ---------------------------------------------------------------------------
// Oberfläche
// ---------------------------------------------------------------------------
const UI = {
  printer: null, diag: null, running: null, logLines: [], lastNotify: 0, statusQueued: false,
  camState: { still: false, torch: false, timer: null, objUrl: null }, gcodeHist: [],
  init() {
    this.initProfiles();
    $("ver").textContent = APP_VERSION;
    $("connect").onclick = () => this.toggle();
    document.querySelectorAll("nav button").forEach(b => b.onclick = () => this.showTab(b.dataset.tab));
    $("abort").onclick = () => this.abortTest();
    $("estop").onclick = () => this.printer && (this.diag || new Diag(this.printer, this.emit, this.ask)).emergencyStop();
    $("checkUpdate").onclick = () => checkUpdate(true);
    $("copyLog").onclick = () => this.copyLog();
    $("clearData").onclick = async () => {
      if (await this.ask("Daten löschen", "Statistik, Fehler-Analysen und Diagnose-Ergebnisse löschen?")) { ["stats", "snaps", "diag", "zlog"].forEach(k => localStorage.removeItem(k)); this.renderMore(); }
    };
    this.buildTests(); this.renderStatus({}); this.renderMore(); this.renderProfiles();
    // Kamera
    const cfg0 = load("cfg", {});
    this.camState.still = !!cfg0.camStill;
    $("camStill").textContent = $("camBigStill").textContent = this.camState.still ? "Stream" : "Einzelframes";
    if (cfg0.camEvery) $("camEvery").value = String(cfg0.camEvery);
    $("camReload").onclick = () => this.applyCam();
    $("camStill").onclick = () => this.toggleStill();
    $("camBigStill").onclick = () => this.toggleStill();
    $("camTorch").onclick = () => this.camTorch();
    $("camBigTorch").onclick = () => this.camTorch();
    $("camFS").onclick = () => this.camFullscreen(true);
    $("camBigClose").onclick = () => this.camFullscreen(false);
    $("camEvery").onchange = () => { save("cfg", { ...load("cfg", {}), camEvery: parseInt($("camEvery").value, 10) }); if (this.camState.still) { this.stopStillTimer(); this.camStillTick(); } };
    this.applyCam();
    // Optionen
    $("notifyDone").checked = load("cfg", {}).notifyDone !== false;
    $("notifyDone").onchange = () => save("cfg", { ...load("cfg", {}), notifyDone: $("notifyDone").checked });
    $("keepOn").checked = !!load("cfg", {}).keepOn;
    $("keepOn").onchange = () => { save("cfg", { ...load("cfg", {}), keepOn: $("keepOn").checked }); if (Bridge && Bridge.keepScreenOn) Bridge.keepScreenOn($("keepOn").checked); };
    if (load("cfg", {}).keepOn && Bridge && Bridge.keepScreenOn) Bridge.keepScreenOn(true);
    // G-Code-Konsole
    this.gcodeHist = load("cfg", {}).gcodeHist || [];
    this.renderGcodeHist();
    $("gcodeSend").onclick = () => this.sendGcode();
    $("gcode").addEventListener("keydown", e => { if (e.key === "Enter") this.sendGcode(); });
    // Vorheizen
    for (const [id, cmds] of Object.entries({ ph_pla: ["M140 S60", "M104 S200"], ph_petg: ["M140 S70", "M104 S240"],
                                             ph_abs: ["M140 S100", "M104 S240"], ph_off: ["M104 S0", "M140 S0"] }))
      $(id).onclick = () => { if (!this.printer) return this.emit("warn", "Erst verbinden"); cmds.forEach(c => this.printer.send(c)); };
    $("autoHeal").checked = !!load("cfg", {}).autoHeal;
    $("autoHeal").onchange = () => save("cfg", { ...load("cfg", {}), autoHeal: $("autoHeal").checked });
    $("unload").onclick = () => this.runTest("Filament entladen", d => d.filament("entladen"), null);
    $("load").onclick = () => this.runTest("Filament laden", d => d.filament("laden"), null);
    this.zNow = load("cfg", {}).zDefault || 0; this.zLabel();
    const speedStep = d => {
      if (!this.printer) return this.emit("warn", "Erst verbinden");
      const v = parseInt($("speed").value, 10); if (!Number.isFinite(v)) return this.emit("warn", "Geschwindigkeit: bitte eine Zahl eingeben");
      $("speed").value = this.printer.setSpeed(v + d);
    };
    $("vset").onclick = () => {
      if (!this.printer) return this.emit("warn", "Erst verbinden");
      const v = parseInt($("vmax").value, 10); if (!Number.isFinite(v)) return this.emit("warn", "Höchstgeschwindigkeit: bitte eine Zahl eingeben");
      $("vmax").value = this.printer.setMaxSpeed(v);
    };
    for (const [id, d] of [["sm10", -10], ["sm5", -5], ["sp5", 5], ["sp10", 10], ["sset", 0]]) $(id).onclick = () => speedStep(d);
    const n = { ...NIGHT_DEFAULT, ...(load("cfg", {}).nacht || {}) };
    for (const k of ["von", "bis", "tempo", "beschl", "luefter"]) $("n_" + k).value = n[k];
    $("n_auto").checked = n.auto; $("n_licht").checked = n.licht_aus;
    $("n_save").onclick = () => {
      const v = { auto: $("n_auto").checked, licht_aus: $("n_licht").checked, von: $("n_von").value.trim(), bis: $("n_bis").value.trim(),
        tempo: Math.max(10, Math.min(100, parseInt($("n_tempo").value, 10))), beschl: Math.max(500, Math.min(5000, parseInt($("n_beschl").value, 10))),
        luefter: Math.max(0, Math.min(100, parseInt($("n_luefter").value, 10))) };
      if (![v.tempo, v.beschl, v.luefter].every(Number.isFinite)) return this.emit("warn", "Nachtmodus: Tempo, Beschleunigung und Lüfter als ganze Zahlen eingeben");
      if (![v.von, v.bis].every(x => /^[0-2]\d:[0-5]\d$/.test(x))) return this.emit("warn", "Nachtmodus: Uhrzeiten als HH:MM, z. B. 22:00");
      save("cfg", { ...load("cfg", {}), nacht: v });
      if (this.printer) { this.printer.nightCfg = { ...v }; if (this.printer.nightOn) this.printer.nightOn = null; }
      this.emit("info", "Nachtmodus gespeichert");
    };
    for (const [id, val, txt] of [["n_on", true, "Nachtmodus von Hand an"], ["n_off", false, "Nachtmodus von Hand aus"], ["n_clock", null, "Nachtmodus wieder nach Uhrzeit"]])
      $(id).onclick = () => {
        if (!this.printer) return this.emit("warn", "Erst verbinden");
        this.printer.nightManual = val; this.emit("info", txt + (this.printer.state.state === 1 ? "" : " – greift beim nächsten Druck"));
      };
    $("zUp").onclick = () => this.babystep(+0.02); $("zDown").onclick = () => this.babystep(-0.02);
    $("zSave").onclick = () => {
      save("cfg", { ...load("cfg", {}), zDefault: this.zNow }); if (this.printer) this.printer.zDefault = this.zNow;
      this.emit("info", this.zNow ? `Z-Offset ${this.zNow.toFixed(3)} mm gemerkt – wird bei Schicht 1 jedes Drucks gesetzt` : "Gemerkter Z-Offset gelöscht"); this.zLabel();
    };
    $("runout").checked = !!load("cfg", {}).runoutPause;
    $("runout").onchange = () => { save("cfg", { ...load("cfg", {}), runoutPause: $("runout").checked }); if (this.printer) this.printer.runoutPause = $("runout").checked; };
    $("stop").onclick = async () => { if (this.printer && await this.ask("Stopp", "Druck wirklich abbrechen?")) this.printer.send("CANCEL_PRINT"); };
    $("restart").onclick = async () => { if (this.printer && await this.ask("Neu starten", "Die letzte Druckdatei noch einmal drucken? Bett frei?")) this.diag.restartPrint(); };
    for (const [id, cmd] of [["m600", "M600"], ["pause", "PAUSE"], ["resume", "RESUME"]])
      $(id).onclick = () => this.printer ? this.printer.send(cmd) : this.emit("warn", "Erst verbinden");
    $("setLayers").onclick = () => {
      const plan = this.layerPlan();
      if (this.printer) { this.printer.layerPlan = plan; this.printer.layerDone = new Set(); }
      this.emit("info", `Schichtplan: ${plan.join(", ") || "keiner"}${this.printer ? "" : " – gilt ab dem Verbinden"}`);
    };
    setInterval(() => this.tick(), 1000);
    this.emit("info", `Ender 3 V3 KE Monitor ${APP_VERSION} – IP eingeben und verbinden`);
    checkUpdate(false);
    window.addEventListener("resize", () => this.drawChart());
  },
  emit: (level, payload) => UI.onEvent(level, payload),
  onEvent(level, p) {
    if (level === "status") { if (!this.statusQueued) { this.statusQueued = true; requestAnimationFrame(() => { this.statusQueued = false; this.renderStatus(this.printer ? this.printer.state : {}); }); } return; }
    const line = `${hms()}  ${p}`;
    this.logLines.push(`${line}  [${level}]`); if (this.logLines.length > 3000) this.logLines.shift();
    if ((level === "alarm" || level === "error" || level === "push") && (level === "push" || Date.now() - this.lastNotify > 30000)) {
      this.lastNotify = Date.now();
      if (Bridge) { Bridge.notify({ error: "Druckerfehler", alarm: "Achtung", push: "KE Monitor" }[level], String(p)); Bridge.vibrate(); }
    }
    if ($("onlyProblems").checked && (level === "info" || level === "dim")) return;
    const log = $("log"), div = document.createElement("div");
    div.className = "l-" + level; div.textContent = line;
    const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
    log.appendChild(div); while (log.childNodes.length > 600) log.removeChild(log.firstChild);
    if (atBottom) log.scrollTop = log.scrollHeight;
  },
  ask(title, text) {
    return new Promise(resolve => {
      $("mTitle").textContent = title; $("mText").textContent = text; $("modal").style.display = "flex";
      const done = v => { $("modal").style.display = "none"; resolve(v); };
      $("mYes").onclick = () => done(true); $("mNo").onclick = () => done(false);
    });
  },
  showTab(name) {
    document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + name));
    document.querySelectorAll("nav button").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
    if (name === "more") { this.renderMore(); this.renderProfiles(); }
    if (name === "live") this.drawChart();
    if (name === "cam") this.applyCam();
  },
  toggle() {
    if (this.printer) {
      this.abortTest(); this.printer.stop(); this.printer = this.diag = null;
      $("connect").textContent = "Verbinden"; this.setDot("getrennt", ""); this.emit("info", "Getrennt");
      if (Bridge && Bridge.monitor) Bridge.monitor(false); return;
    }
    const ip = $("ip").value.trim(); if (!ip) return;
    save("cfg", { ...load("cfg", {}), ip });
    this.printer = new Printer(ip, this.emit); this.diag = new Diag(this.printer, this.emit, (t, x) => this.ask(t, x));
    this.printer.errorHook = code => this.autoHeal(code);
    const cfg = load("cfg", {}); this.printer.zDefault = cfg.zDefault || 0; this.printer.runoutPause = !!cfg.runoutPause;
    this.printer.nightCfg = { ...NIGHT_DEFAULT, ...(cfg.nacht || {}) };
    this.printer.layerPlan = this.layerPlan();
    this.printer.connect(); $("connect").textContent = "Trennen"; this.emit("info", `Verbinde mit ${ip} …`);
    if (Bridge && Bridge.monitor) Bridge.monitor(true);   // Hintergrunddienst: Überwachung läuft weiter, wenn die App zu ist
  },
  setDot(text, cls) { const d = $("dot"); d.textContent = "● " + text; d.className = cls; },
  tick() {
    const p = this.printer;
    if (p) {
      const live = p.connected && !p.inGap; this.setDot(live ? "verbunden" : "keine Daten", live ? "on" : "off");
      if ($("tab-values").classList.contains("active")) this.renderValues();
      const st = p.state;
      $("speedInfo").textContent = `Drucker meldet: Tempo ${st.curFeedratePct ?? "–"} %, Beschleunigung ${st.accelerationLimits ?? "–"} mm/s², Lüfter ${st.modelFanPct ?? "–"} %, Licht ${st.lightSw === 1 ? "an" : "aus"}`;
      const f = (v, nd = 0) => (Number.isFinite(parseFloat(v)) ? parseFloat(v).toFixed(nd) : "–");
      $("mmsInfo").textContent = `Kopf gerade: ${f(st.realTimeSpeed)} mm/s`;
      $("mmsMore").textContent = `Fluss ${f(st.realTimeFlow, 1)} mm³/s · Höchstgrenze ${f(st.velocityLimits)} mm/s`;
      $("nightInfo").textContent = `Nachtmodus gerade ${p.nightOn ? "an" : "aus"} (${p.nightManual === null ? "nach Uhrzeit" : p.nightManual ? "von Hand an" : "von Hand aus"})${st.state === 1 ? "" : " – wirkt nur während eines Drucks"}`;
    }
    if ($("tab-live").classList.contains("active")) this.drawChart();
  },
  renderStatus(s) {
    const t = (a, b) => { const c = num(s[a]); return c === null ? "–" : `${c.toFixed(1)} / ${(num(s[b]) || 0).toFixed(0)} °C`; };
    const err = s.err && typeof s.err === "object" ? (s.err.key || s.err.errcode) : 0;
    const left = num(s.printLeftTime), lim = warmLimit(), d = num(s.nozzleTemp);
    const ready = !lim || d === null ? ["? (Wärme-Test)", ""] : d <= lim.duese ? ["ja", "ok"] : [`nein (${d.toFixed(0)} > ${lim.duese.toFixed(0)} °C)`, "bad"];
    const cards = [["Zustand", stateText(s.state)], ["Fehlercode", err || "keiner", err ? "bad" : ""],
      ["Düse", t("nozzleTemp", "targetNozzleTemp")], ["Bett", t("bedTemp0", "targetBedTemp0")],
      ["Position", fmtPos(parsePos(s.curPosition))], ["Referenziert", homeText(s.autohome)],
      ["Druckbereit", ready[0], ready[1]], ["Fortschritt", s.printProgress !== undefined ? `${s.printProgress} %` : "–"],
      ["Restzeit", left ? `${Math.floor(left / 3600)} h ${Math.floor(left % 3600 / 60)} min` : "–"],
      ["Datei", String(s.printFileName || "–").split("/").pop()],
      ["Daten/min", this.printer ? this.printer.dataRate() : "–"], ["Bauteillüfter", s.modelFanPct !== undefined ? `${s.modelFanPct} %` : "–"]];
    $("status").innerHTML = "";
    for (const [k, v, cls] of cards) {
      const c = document.createElement("div"); c.className = "card";
      c.innerHTML = `<div class="k"></div><div class="v ${cls || ""}"></div>`;
      c.firstChild.textContent = k; c.lastChild.textContent = v; $("status").appendChild(c);
    }
  },
  drawChart() {
    const cv = $("chart"), dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight;
    if (!w) return;
    cv.width = w * dpr; cv.height = h * dpr; const c = cv.getContext("2d"); c.scale(dpr, dpr); c.clearRect(0, 0, w, h);
    const now = nowS(), span = 600, pts = this.printer ? this.printer.history.filter(x => now - x[0] <= span) : [];
    c.font = "11px system-ui"; c.fillStyle = "#8b98a5";
    if (pts.length < 2) { c.textAlign = "center"; c.fillText("Temperaturverlauf erscheint nach dem Verbinden", w / 2, h / 2); return; }
    const vals = pts.flatMap(x => x.slice(1, 5)).filter(v => v !== null), ymax = Math.max(60, Math.max(...vals) + 15);
    const L = 34, R = 8, T = 8, B = 18, X = t => L + (w - L - R) * (1 - (now - t) / span), Y = v => h - B - (h - T - B) * v / ymax;
    c.textAlign = "right"; c.strokeStyle = "#2b3440"; c.lineWidth = 1;
    for (let v = 0; v <= ymax; v += ymax > 150 ? 50 : 20) { c.beginPath(); c.moveTo(L, Y(v)); c.lineTo(w - R, Y(v)); c.stroke(); c.fillText(v + "°", L - 4, Y(v) + 4); }
    c.textAlign = "center"; for (let m = 0; m <= 10; m += 5) c.fillText(m ? `-${m} min` : "jetzt", Math.min(X(now - m * 60), w - 16), h - 4);
    for (const [idx, color, dash] of [[1, "#ff7a45", false], [2, "#ff7a45", true], [3, "#4dabf7", false], [4, "#4dabf7", true]]) {
      c.beginPath(); c.setLineDash(dash ? [4, 3] : []); c.strokeStyle = color; c.lineWidth = dash ? 1 : 2; let started = false;
      for (const x of pts) { if (x[idx] === null) continue; const px = X(x[0]), py = Y(x[idx]); started ? c.lineTo(px, py) : c.moveTo(px, py); started = true; }
      c.stroke();
    }
    c.setLineDash([]); const last = pts[pts.length - 1]; c.textAlign = "left"; c.font = "bold 12px system-ui";
    c.fillStyle = "#ff7a45"; c.fillText(`Düse ${(last[1] || 0).toFixed(1)} °C`, L + 6, T + 12);
    c.fillStyle = "#4dabf7"; c.fillText(`Bett ${(last[3] || 0).toFixed(1)} °C`, L + 120, T + 12);
  },
  renderValues() {
    const p = this.printer, now = nowS(), tb = $("values"); tb.innerHTML = "";
    for (const k of Object.keys(p.state).sort()) {
      const v = p.state[k], tr = document.createElement("tr");
      if (p.changed[k] && now - p.changed[k] <= 5) tr.className = "new";
      tr.innerHTML = "<td></td><td></td>"; tr.firstChild.textContent = k;
      tr.lastChild.textContent = typeof v === "object" ? JSON.stringify(v) : String(v); tb.appendChild(tr);
    }
  },
  buildTests() {
    const moves = "Der Kopf fährt! Bett frei räumen, Hand in der Nähe des Netzschalters.";
    const groups = [
      ["Selbstcheck & Selbstheilung – laufen allein", [
        ["S", "Selbstcheck", "Befehlsweg, Temperaturfühler, Heizungen kurz (Düse 80 °C, Bett 40 °C), CR-Touch, Referenzfahrt – bei Fehler automatisch Selbstheilung.", d => d.selfCheck(), null],
        ["H", "Selbstheilung 2194", "Reset → kalt werden lassen → Motoren aus + warten, jeweils Probe-Referenzfahrt; meldet, welche Stufe geholfen hat.", d => d.heal2194("von Hand"), null]]],
      ["Fehler nur nach einem Druck (warm)", [
        ["A", "CR-Touch zurücksetzen", "Reset + Referenzfahrt – direkt nach einem Druck. Klappt das, ersetzt es Aus/An + Warten.", d => d.resetRetry(), "Der Kopf fährt! Bett frei räumen."],
        ["B", "Wärme-Test (1–2 h)", "Kalt testen, 15 min heizen, dann alle 4 min testen bis es wieder geht – findet die Temperatur für 'Druckbereit'.", d => d.thermalTest(), "Kopf fährt, Düse 220 °C, Bett 60 °C. Nicht unbeaufsichtigt lassen, App offen lassen."],
        ["C", "Schnell abkühlen", "Heizung aus, Lüfter voll, Meldung sobald druckbereit.", d => d.cooldown(), "Heizungen gehen aus, Bauteillüfter 100 %."]]],
      ["Referenzfahrt / CR-Touch (Fehler 2194)", [
        ["1", "CR-Touch-Selbsttest", "Stift aus/ein + Selbsttest, du bestätigst was du siehst – keine Achsbewegung.", d => d.crtouchTest(), "Achte auf den Stift unter dem Druckkopf."],
        ["2", "Referenzfahrt einzeln", "Motoren aus, dann G28 X, Y, Z einzeln – zeigt welche Achse scheitert.", d => d.homingSteps(), moves],
        ["3", "Finger-Test", "Z-Referenz starten, du drückst den Stift von Hand hoch – prüft die Signalleitung.", d => d.fingerTest(), moves + "\n\nSobald 'JETZT' kommt (Handy vibriert) und Z nach unten fährt: Stift von unten hochdrücken – bevor die Düse das Bett erreicht."],
        ["4", "Homing-Serie (5x)", "Dauerhaft oder sporadisch? 5 komplette Referenzfahrten.", d => d.homingSeries(5), moves]]],
      ["Heizung", [
        ["D", "Heiztest Düse", "200 °C: Aufheizzeit, Überschwingen, Stabilität, Vergleich.", d => d.heatTest("duese"), "Die Düse wird 200 °C heiß."],
        ["E", "Heiztest Bett", "60 °C: findet schwaches Heizbett oder Kabelbruch.", d => d.heatTest("bett"), "Das Bett wird 60 °C heiß."]]],
    ];
    const box = $("tests");
    for (const [title, tests] of groups) {
      const h = document.createElement("h3"); h.textContent = title; box.appendChild(h);
      for (const [nr, name, desc, fn, warn] of tests) {
        const el = document.createElement("div"); el.className = "test";
        el.innerHTML = `<button></button><div><b></b><p></p></div>`;
        el.querySelector("button").textContent = nr; el.querySelector("b").textContent = name; el.querySelector("p").textContent = desc;
        el.querySelector("button").onclick = () => this.runTest(name, fn, warn);
        box.appendChild(el);
      }
    }
  },
  async runTest(name, fn, warn) {
    if (!this.printer) return this.emit("warn", "Erst verbinden");
    if (this.running) return this.emit("warn", "Es läuft schon ein Test");
    if (this.printer.state.state === 1) return this.emit("warn", "Der Drucker meldet einen laufenden Druck – Tests erst danach");
    if (warn !== null && !await this.ask(name, `${name} starten?\n\n${warn}`)) return;
    this.showTab("live"); this.diag.abort = false; this.running = name;
    try { await fn(this.diag); } catch (e) { this.emit("error", `Test-Fehler: ${e.message}`); }
    finally { this.running = null; this.renderMore(); }
  },
  babystep(dz) {
    if (!this.printer || this.printer.state.state !== 1) return this.emit("warn", "Z-Korrektur nur während eines Drucks");
    if (Math.abs(this.zNow + dz) > Z_LIMIT) return this.emit("warn", `Mehr als ±${Z_LIMIT} mm Korrektur – da stimmt etwas anderes nicht`);
    this.zNow = Math.round((this.zNow + dz) * 1000) / 1000;
    this.printer.send(`SET_GCODE_OFFSET Z_ADJUST=${dz > 0 ? "+" : ""}${dz.toFixed(3)} MOVE=1`); this.zLabel();
  },
  zLabel() { $("zState").textContent = `aktuell ${this.zNow.toFixed(3)} mm · gemerkt ${(load("cfg", {}).zDefault || 0).toFixed(3)} mm`; },
  autoHeal(code) {
    if (code !== 2194 || !load("cfg", {}).autoHeal || this.running) return;
    this.emit("info", "Selbstheilung startet automatisch …");
    this.diag.abort = false; this.running = "Selbstheilung";
    this.diag.heal2194("automatisch nach Fehler").catch(e => this.emit("error", e.message)).finally(() => { this.running = null; });
  },
  layerPlan() { return [...new Set(($("layers").value.match(/\d+/g) || []).map(Number))].sort((a, b) => a - b); },
  abortTest() { if (this.diag && this.running) { this.diag.heatersOff(); this.emit("warn", "Test abgebrochen – Heizung aus"); } },
  renderMore() {
    const fill = (id, items) => {
      const el = $(id); el.innerHTML = "";
      if (!items.length) { el.innerHTML = '<div class="card">noch keine</div>'; return; }
      for (const t of items) { const c = document.createElement("div"); c.className = "card"; c.textContent = t; el.appendChild(c); }
    };
    fill("stats", Object.entries(load("stats", {})).sort((a, b) => b[1].length - a[1].length)
      .map(([c, v]) => `${v.length}x ${explainCode(c)[0]}\nzuletzt ${v[v.length - 1]}`));
    fill("snaps", load("snaps", []).slice().reverse().map(s => `${s.zeit}\n${s.text.join("\n")}`));
    const zl = load("zlog", []);
    fill("zlog", zl.length ? [`${zl.length} Messungen, Spanne ${Math.min(...zl.map(h => h.wert)).toFixed(3)} … ${Math.max(...zl.map(h => h.wert)).toFixed(3)} mm\n` +
      zl.slice(-12).reverse().map(h => `${h.zeit}  ${h.wert.toFixed(3)} mm  ${h.datei}`).join("\n")] : []);
    fill("diagres", Object.entries(load("diag", {})).map(([k, runs]) => {
      const r = runs[runs.length - 1]; return `${k} (${runs.length} Läufe) – ${r.zeit}\n${r.befund || r.ergebnis || JSON.stringify(r)}`;
    }));
  },
  // -------------------------------------------------------------------------
  // Verbindungsprofile (Drucker-IP + Kamera pro Profil: Lokal / Unterwegs …)
  // -------------------------------------------------------------------------
  curProfile() { const c = load("cfg", {}); return (c.profiles || [])[c.activeIdx || 0] || null; },
  initProfiles() {
    let c = load("cfg", {});
    if (!Array.isArray(c.profiles) || !c.profiles.length) {
      c.profiles = [{ name: "Lokal", ip: c.ip || "", cam: c.cam || "" }];
      c.activeIdx = 0; save("cfg", c);
    }
    if (!Number.isInteger(c.activeIdx) || c.activeIdx >= c.profiles.length) { c.activeIdx = 0; save("cfg", c); }
    this.fillProfileSelect();
    $("ip").value = this.curProfile().ip || "";
  },
  fillProfileSelect() {
    const c = load("cfg", {}), sel = $("profile");
    sel.innerHTML = "";
    (c.profiles || []).forEach((p, i) => {
      const o = document.createElement("option");
      o.value = i; o.textContent = p.name || `Profil ${i + 1}`;
      sel.appendChild(o);
    });
    sel.value = c.activeIdx || 0;
    sel.onchange = () => this.switchProfile(+sel.value);
  },
  switchProfile(i) {
    const c = load("cfg", {}); c.activeIdx = i; save("cfg", c);
    const p = this.curProfile() || {};
    $("ip").value = p.ip || "";
    const wasOn = !!this.printer, ip = (p.ip || "").trim();
    if (wasOn) {   // mit dem neuen Profil automatisch neu verbinden
      this.abortTest(); this.printer.stop(); this.printer = this.diag = null;
      $("connect").textContent = "Verbinden"; this.setDot("getrennt", "");
      if (ip) this.toggle();
    }
    this.applyCam();
  },
  renderProfiles() {
    const c = load("cfg", {}), box = $("profList"); box.innerHTML = "";
    (c.profiles || []).forEach((p, i) => {
      const d = document.createElement("div"); d.className = "prof";
      d.innerHTML = `<div class="top"><input placeholder="Name, z. B. Lokal" autocapitalize="off"><button class="sec" style="margin-left:auto">✕</button></div>
        <div class="fields">
          <input placeholder="Drucker-IP" inputmode="decimal" autocapitalize="off">
          <input placeholder="Kamera-Stream-URL" autocapitalize="off">
          <input placeholder="Kamera-Benutzer (optional)" autocapitalize="off">
          <input placeholder="Kamera-Passwort (optional)" autocapitalize="off">
          <input placeholder="Einzelbild-URL (optional, sonst …/shot.jpg)" autocapitalize="off" style="grid-column:1/-1">
        </div>`;
      d.querySelector(".top input").value = p.name || "";
      const f = d.querySelectorAll(".fields input");
      f[0].value = p.ip || ""; f[1].value = p.cam || ""; f[2].value = p.camUser || ""; f[3].value = p.camPass || ""; f[4].value = p.shot || "";
      d.querySelector(".top button").onclick = () => {
        const c2 = load("cfg", {});
        c2.profiles.splice(i, 1);
        if (!c2.profiles.length) c2.profiles.push({ name: "Lokal", ip: "", cam: "" });
        if (c2.activeIdx >= c2.profiles.length) c2.activeIdx = 0;
        save("cfg", c2); this.fillProfileSelect(); this.renderProfiles(); this.applyCam();
      };
      box.appendChild(d);
    });
    $("profAdd").onclick = () => {
      const c2 = load("cfg", {});
      c2.profiles.push({ name: "Unterwegs", ip: "", cam: "" }); save("cfg", c2);
      this.fillProfileSelect(); this.renderProfiles();
    };
    $("profSave").onclick = () => {
      const c2 = load("cfg", {});
      c2.profiles = [...document.querySelectorAll("#profList .prof")].map(d => {
        const f = d.querySelectorAll(".fields input");
        return { name: d.querySelector(".top input").value.trim() || "Profil",
          ip: f[0].value.trim(), cam: f[1].value.trim(), camUser: f[2].value.trim(),
          camPass: f[3].value.trim(), shot: f[4].value.trim() };
      });
      if (!c2.profiles.length) c2.profiles.push({ name: "Lokal", ip: "", cam: "" });
      if (c2.activeIdx >= c2.profiles.length) c2.activeIdx = 0;
      save("cfg", c2); this.fillProfileSelect();
      $("ip").value = this.curProfile().ip || "";
      this.applyCam(); this.emit("info", "Verbindungen gespeichert – aktiv: " + (this.curProfile().name || ""));
    };
  },
  // -------------------------------------------------------------------------
  // Kamera (MJPEG-Stream oder sparsame Einzelframes, Taschenlampe, Vollbild)
  // -------------------------------------------------------------------------
  camAuthHeaders(prof) {
    const h = {};
    if (prof.camUser) h["Authorization"] = "Basic " + btoa(unescape(encodeURIComponent(`${prof.camUser}:${prof.camPass || ""}`)));
    return h;
  },
  camBase(prof) { try { return new URL(prof.cam).origin; } catch (e) { return null; } },
  camStreamUrl(prof) {   // Zugangsdaten in die URL – ein <img> kann keine Header senden
    if (!prof.cam) return "";
    try { const u = new URL(prof.cam); if (prof.camUser) { u.username = prof.camUser; u.password = prof.camPass || ""; } return u.href; }
    catch (e) { return prof.cam; }
  },
  camShotUrl(prof) {   // Einzelbild: eigene URL oder Standard pfad der Kamera-App
    try {
      const u = new URL(prof.shot || prof.cam);
      u.username = u.password = ""; u.search = "";
      if (!prof.shot) u.pathname = "/shot.jpg";
      return u.href;
    } catch (e) { return prof.shot || prof.cam; }
  },
  applyCam() {
    const prof = this.curProfile();
    this.stopStillTimer();
    const img = $("camImg"), st = $("camStatus");
    this.camState.torch = false; this.torchLabel();
    const has = !!(prof && prof.cam);
    $("camTorch").style.display = $("camBigTorch").style.display = has ? "" : "none";
    if (!has) { img.removeAttribute("src"); st.textContent = "keine Kamera eingetragen – unter „Mehr → Verbindungen“ einrichten"; return; }
    const host = (this.camBase(prof) || prof.cam).replace(/^https?:\/\//, "");
    if (this.camState.still) { st.textContent = `Einzelbild: ${host}`; this.camStillTick(); }
    else { st.textContent = `Stream: ${host}`; img.src = this.camStreamUrl(prof); }
  },
  stopStillTimer() {
    if (this.camState.timer) { clearTimeout(this.camState.timer); this.camState.timer = null; }
    if (this.camState.objUrl) { URL.revokeObjectURL(this.camState.objUrl); this.camState.objUrl = null; }
  },
  async camStillTick() {
    const prof = this.curProfile();
    if (!prof || !prof.cam || !this.camState.still) return;
    try {
      const u = new URL(this.camShotUrl(prof)); u.searchParams.set("_", Date.now());
      const r = await fetch(u.href, { headers: this.camAuthHeaders(prof), cache: "no-store" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      const b = await r.blob();
      if (this.camState.objUrl) URL.revokeObjectURL(this.camState.objUrl);
      this.camState.objUrl = URL.createObjectURL(b);
      $("camImg").src = this.camState.objUrl;
    } catch (e) {
      $("camStatus").textContent = `Einzelbild fehlgeschlagen: ${e.message} – Kamera-URL/Benutzer prüfen (funktioniert die URL im Browser?)`;
    }
    const every = Math.max(1, parseInt($("camEvery").value, 10) || 2);
    this.camState.timer = setTimeout(() => this.camStillTick(), every * 1000);
  },
  toggleStill() {
    this.camState.still = !this.camState.still;
    const label = this.camState.still ? "Stream" : "Einzelframes";
    $("camStill").textContent = label; $("camBigStill").textContent = label;
    save("cfg", { ...load("cfg", {}), camStill: this.camState.still });
    this.applyCam();
  },
  torchLabel() { const t = this.camState.torch ? "Taschenlampe aus" : "Taschenlampe"; $("camTorch").textContent = t; $("camBigTorch").textContent = t; },
  async camTorch() {
    const prof = this.curProfile(), base = prof && this.camBase(prof);
    if (!base) return;
    this.camState.torch = !this.camState.torch; this.torchLabel();
    try { await fetch(base + (this.camState.torch ? "/enabletorch" : "/disabletorch"), { headers: this.camAuthHeaders(prof) }); }
    catch (e) { this.emit("warn", `Taschenlampe: ${e.message} – die Steuerung geht nur mit der App „IP Webcam“ auf dem Kamera-Handy`); }
  },
  camFullscreen(on) {
    const big = $("camBig");
    if (on) { big.insertBefore($("camImg"), big.firstChild); big.style.display = "flex"; if (Bridge && Bridge.keepScreenOn) Bridge.keepScreenOn(true); }
    else { $("camWrap").insertBefore($("camImg"), $("camStatus")); big.style.display = "none";
           if (Bridge && Bridge.keepScreenOn) Bridge.keepScreenOn(!!load("cfg", {}).keepOn); }
  },
  sendGcode() {
    const v = $("gcode").value.trim();
    if (!v) return;
    if (!this.printer) return this.emit("warn", "Erst verbinden");
    this.printer.send(v);
    this.gcodeHist = [v, ...this.gcodeHist.filter(x => x !== v)].slice(0, 8);
    save("cfg", { ...load("cfg", {}), gcodeHist: this.gcodeHist });
    this.renderGcodeHist(); $("gcode").value = "";
  },
  renderGcodeHist() {
    const box = $("gcodeHist"); box.innerHTML = "";
    for (const cmd of this.gcodeHist) {
      const b = document.createElement("button"); b.className = "sec"; b.textContent = cmd;
      b.onclick = () => { $("gcode").value = cmd; this.sendGcode(); };
      box.appendChild(b);
    }
  },
  copyLog() {
    const text = this.logLines.join("\n");
    if (Bridge) Bridge.share(text);
    else if (navigator.clipboard) navigator.clipboard.writeText(text);
  },
};

// ---------------------------------------------------------------------------
// Selbst-Update über GitHub Releases
// ---------------------------------------------------------------------------
function versionTuple(v) { const p = (String(v).match(/\d+/g) || []).slice(0, 3).map(Number); while (p.length < 3) p.push(0); return p; }
function newer(a, b) { const x = versionTuple(a), y = versionTuple(b); for (let i = 0; i < 3; i++) if (x[i] !== y[i]) return x[i] > y[i]; return false; }
async function checkUpdate(manual) {
  const st = $("updState");
  try {
    const r = await fetch(`https://api.github.com/repos/${REPO}/releases/latest`, { headers: { Accept: "application/vnd.github+json" } });
    if (!r.ok) throw new Error(`GitHub antwortet ${r.status}`);
    const rel = await r.json(), version = String(rel.tag_name || "").replace(/^v/, "");
    const apk = (rel.assets || []).find(a => a.name.endsWith(".apk"));
    if (APP_VERSION === "dev" || !newer(version, APP_VERSION)) { if (manual) st.textContent = `Neueste Version installiert (${APP_VERSION}, GitHub: ${version}).`; return; }
    const b = $("banner"); b.style.display = "block"; b.innerHTML = "";
    const txt = document.createElement("div"); txt.textContent = `Update ${version} verfügbar (installiert: ${APP_VERSION}).`;
    const btn = document.createElement("button"); btn.textContent = "Jetzt installieren"; btn.style.marginTop = "8px";
    btn.onclick = () => {
      if (!apk) { txt.textContent = "Im Release fehlt die APK."; return; }
      btn.disabled = true; txt.textContent = "Lade Update …"; Bridge.installUpdate(apk.browser_download_url);
    };
    b.append(txt, btn); st.textContent = `Update ${version} verfügbar.`;
  } catch (e) { if (manual) st.textContent = `Update-Prüfung fehlgeschlagen: ${e.message}`; }
}
// Rückmeldungen aus MainActivity
window.onUpdateProgress = pct => { const b = $("banner"); if (b.firstChild) b.firstChild.textContent = `Lade Update … ${pct} %`; };
window.onUpdateError = msg => { const b = $("banner"); if (b.firstChild) b.firstChild.textContent = `Update fehlgeschlagen: ${msg}`; const btn = b.querySelector("button"); if (btn) btn.disabled = false; };

window.KE = { Printer, Diag, Detector, UI, parsePos, phaseOf, homeText, newer, warmLimit };   // für Tests
document.addEventListener("DOMContentLoaded", () => UI.init());
