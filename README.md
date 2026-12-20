# Ender 3 V3 KE Monitor

Live-Fehlersuche und Diagnose für den **Creality Ender 3 V3 KE** über WLAN – als Windows-App und als Android-App.
Beide Apps aktualisieren sich selbst über die Releases dieses Repos.

## Download

Neueste Version: **[Releases](https://github.com/nphjfvp/ender3ke-monitor/releases/latest)**

| Datei | Für |
|---|---|
| `Ender3KE-Monitor.exe` | Windows – einfach starten, keine Installation, kein Python nötig |
| `Ender3KE-Monitor.apk` | Android 8 oder neuer |
| `ender3ke_monitor.py` | Quellcode-Version für Windows/Linux mit eigenem Python (`pip install websocket-client`) |

**Windows:** SmartScreen warnt beim ersten Start („Unbekannter Herausgeber“), weil die EXE nicht signiert ist →
„Weitere Informationen“ → „Trotzdem ausführen“. Die App legt `logs\` neben der EXE an – also z. B. in einen Ordner
unter *Dokumente* legen, nicht unter *Programme*.

**Android:** APK auf dem Handy öffnen und „Aus dieser Quelle installieren“ erlauben. Handy und Drucker im selben WLAN.

## Selbst-Update

* **Windows:** prüft beim Start auf eine neuere Version (oder *Analyse & Bericht → Nach Updates suchen*),
  lädt sie und startet neu.
* **Android:** zeigt oben einen Hinweis „Update verfügbar“ → *Jetzt installieren*.
  Beim ersten Mal fragt Android, ob die App Updates installieren darf.

## Was die App kann

* **Live:** Temperaturkurve, Status mit Kopfposition und Referenzstatus, Protokoll aller Zustandswechsel,
  WLAN-Aussetzer, Erkennung von Heizproblemen *bevor* der Drucker abbricht
* **Kamera-Tab (Android):** Livebild eines Kamera-Handys am Drucker (MJPEG, z. B. App „IP Webcam“),
  sparsamer Einzelframe-Modus mit einstellbarem Intervall für unterwegs, Taschenlampe fernschalten,
  Vollbild mit wach gehaltenem Bildschirm
* **Verbindungsprofile (Android):** beliebig viele Profile aus Drucker-IP + Kamera-URL, Wechsel per Dropdown
  im Kopf der App – die App verbindet sich automatisch neu. Typisch: „Lokal“ (Heimnetz) und „Unterwegs“
  (Tailscale, siehe Abschnitt weiter unten)
* **Fehler:** Übersetzung der Creality-Codes (`key:2194` usw.), Wiederholungen erkennen, Ablauf seit Druckstart,
  Phase aus der Kopfposition (z. B. *Z-Referenzfahrt mit dem CR-Touch* bei X110 Y83), Vergleich mit dem letzten Fehler
* **Diagnose-Tests:** CR-Touch-Selbsttest, Referenzfahrt einzeln, Finger-Test, Homing-Serie,
  CR-Touch zurücksetzen, Wärme-Test (findet die Temperatur, ab der wieder gedruckt werden kann), Schnell abkühlen,
  Heiztests Düse/Bett mit Trendvergleich
* **Selbstcheck & Selbstheilung (laufen allein):** Befehlsweg, Temperaturfühler, Heizungen kurz, CR-Touch,
  Referenzfahrt; bei 2194 Heil-Leiter Reset → Abkühlen → Motoren aus + warten mit Probe-Referenzfahrt nach jeder Stufe,
  auf Wunsch automatisch bei jedem 2194
* **Filament per Fernsteuerung:** Entladen/Laden (Creality-Makros `QUIT_MATERIAL`/`LOAD_MATERIAL`), Wechsel im Druck
  (`M600`), Pause/Weiter, mehrfarbig nach Schichtplan, Meldung bei leerem Filament
* **Druck:** Pause/Weiter/Stopp, letzte Datei neu starten, Vorheiz-Presets (PLA/PETG/ABS),
  G-Code-Konsole mit Befehlsverlauf, Benachrichtigung wenn ein Druck beendet ist,
  Z-Offset der ersten Schicht live in 0,02-mm-Schritten
  korrigieren und merken, Verlauf der Auto-Kalibrierung (`autoLevelResult`) mit Ausreißer-Warnung,
  optional Pause bei Filamentsensor-Meldung
* **Tempo & Nachtmodus:** Druckgeschwindigkeit genau in Prozent setzen (`M220`, 10–300 %), Kopfgeschwindigkeit live in mm/s
  (`realTimeSpeed`), Fluss in mm³/s, Höchstgeschwindigkeit in mm/s begrenzen; Nachtmodus von Hand oder
  nach Uhrzeit (z. B. 22–7 Uhr) mit weniger Tempo, sanfterer Beschleunigung (`SET_VELOCITY_LIMIT`), gedeckeltem
  Bauteillüfter und Licht aus – Slicer-Werte pro Schicht werden alle paar Sekunden wieder heruntergesetzt
* **Android im Hintergrund:** Vordergrunddienst hält die Verbindung, Fehler kommen als Benachrichtigung
* **Nur Windows:** Log-Export/klippy.log analysieren, HTML-Prüfbericht, Moonraker-Funktionen (nach Root)

Verbindung: `ws://<Drucker-IP>:9999` – die Schnittstelle, die der KE ab Werk für Creality Print anbietet.
Kein Root nötig. Die Drucker-IP steht am Display in den Netzwerkeinstellungen.

## Kamera-Handy am Drucker + Fernzugriff unterwegs (z. B. Redmi Note 8 mit LineageOS als Kamera und Access Point)

Mit einem alten Handy als Kamera am Drucker und einem Access Point direkt daneben lässt sich der Drucker
von überall aus sehen und steuern. Beispielaufbau:

1. **Kamera-Handy (Redmi Note 8):** App **IP Webcam** installieren, im Menü unter „Video preferences“
   Auflösung/FPS sinnvoll begrenzen (1280×720 @ 15 fps reicht und spart Akku/Daten), ggf. Benutzer/Passwort setzen,
   dann „Start server“. Die App streamt unter `http://<IP-des-Handys>:8080/video` (MJPEG),
   Einzelbilder unter `…/shot.jpg`. Akku-Optimierung für IP Webcam und die Kamera-Berechtigungen ausnehmen,
   damit der Stream dauerhaft läuft.
2. **Access Point:** Das Redmi spannt seinen Hotspot auf (Einstellungen → Netzwerk → Hotspot). Der Drucker
   wird mit diesem Hotspot verbunden; die Drucker-IP steht dann am Druckerdisplay. Das Pixel ist zu Hause
   ebenfalls im Hotspot-WLAN – alles läuft lokal.
3. **App einrichten:** In der App unter *Mehr → Verbindungen* das Profil **„Lokal“** eintragen:
   Drucker-IP (z. B. `192.168.43.85`) und Kamera-Stream-URL `http://192.168.43.1:8080/video`
   (`.1` ist der Hotspot selbst; sonst die in IP Webcam angezeigte Adresse).
4. **Unterwegs (Tailscale):** Auf **beiden** Handys Tailscale installieren und mit demselben Konto anmelden.
   Das Pixel erreicht das Redmi so über dessen Tailscale-IP (`100.x.y.z`, in der Tailscale-App zu sehen) –
   verschlüsselt, auch hinter Mobilfunk-CGNAT. Damit der Drucker hinter dem Hotspot ebenfalls erreichbar ist,
   läuft auf dem Redmi eine kleine Weiterleitung (Termux, kein Root nötig):

   ```sh
   pkg install socat
   socat tcp-listen:9999,bind=100.x.y.z,fork,reuseaddr tcp:192.168.43.85:9999 &
   ```

   (`100.x.y.z` = Tailscale-IP des Redmi, `192.168.43.85` = Drucker-IP im Hotspot.)
   In der Tailscale-App beider Handys „Key expiry“ deaktivieren und die Akku-Optimierung für Tailscale ausnehmen.

   Dann in der App das zweite Profil **„Unterwegs“** anlegen:
   Drucker-IP `100.x.y.z` (Port 9999 wird durch socat zum Drucker durchgereicht),
   Kamera-URL `http://100.x.y.z:8080/video`. Unterwegs im Kamera-Tab auf **„Einzelframes“** stellen –
   dann wird nur alle paar Sekunden ein Standbild geladen, der Datenverbrauch sinkt deutlich.

Ab jetzt reicht der Wechsel im Dropdown im Kopf der App: Lokal im Heimnetz, Unterwegs von überall per Tailscale –
Kamera und Druckersteuerung laufen in beiden Profilen.

## Aufbau

```
desktop/ender3ke_monitor.py    Windows-App (Python/tkinter), Quelle der Fehlercode-Tabelle
android/                       Android-App: WebView-Hülle (Java) + Oberfläche in assets/ (HTML/JS)
tools/gen_codes.py             überträgt die Fehlercodes aus der Desktop-App nach android/.../codes.js
.github/workflows/release.yml  baut EXE + APK und veröffentlicht das Release
```

## Neue Version veröffentlichen

`VERSION` oben in `desktop/ender3ke_monitor.py` erhöhen (z. B. `"2.5"`) und auf `main` pushen.
GitHub Actions merkt, dass es `v2.5` noch nicht gibt, baut EXE und APK und legt das Release an –
die installierten Apps finden es von selbst. Pushes ohne neue Version bauen nichts.

**Signaturschlüssel:** `android/release.keystore` liegt bewusst im Repo, damit jede Version mit demselben
Schlüssel signiert ist (sonst lässt Android kein Update über eine alte Version zu). Nachteil: Jeder könnte eine
APK mit diesem Schlüssel bauen. Für ein privates Werkzeug, das nur aus diesem Repo aktualisiert wird, ist das
in Ordnung; wer es strenger will, legt den Schlüssel als GitHub-Secret ab.

## Hinweise

* Tests nur ohne laufenden Druck starten. Bei Fehler 2194 gibt es absichtlich keinen „trotzdem drucken“-Knopf:
  ohne Z-Referenz kennt der Drucker die Betthöhe nicht.
* Inoffizielles Projekt, nicht von Creality. Nutzung auf eigene Verantwortung.
