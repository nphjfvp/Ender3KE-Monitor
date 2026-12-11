// automatisch erzeugt aus desktop/ender3ke_monitor.py – nicht von Hand ändern (tools/gen_codes.py)
window.ERROR_CODES = {
 "2194": [
  "Z-Referenzfahrt / CR-Touch fehlgeschlagen",
  [
   "CR-Touch beim Einschalten beobachten: Stift muss 2x aus- und einfahren; rote LED blinkt = Sondenfehler",
   "Flachbandkabel am Adapterboard im Druckkopf abziehen und fest neu stecken (häufigste Ursache)",
   "Stift von Hand antippen – läuft er leicht? Kein Filament/Schmutz im Sensor",
   "Kabel auf Knick/Quetschung entlang der X-Achse prüfen",
   "Diagnose-Tab: CR-Touch-Selbsttest → Finger-Test → Homing-Serie grenzt die Ursache ein"
  ]
 ],
 "2022": [
  "Referenzfahrt X/Y/Z gescheitert oder Achse ruckelt (Motor/Endschalter)",
  [
   "Motorkabel X und Y am Mainboard: fest, nicht verdreht, nicht vertauscht?",
   "Endschalter: Fremdkörper am Y-Endschalter, der zu früh auslöst?",
   "Pins der Motor- und Endschalterkabel auf Verbiegen prüfen",
   "Diagnose-Tab: 'Referenzfahrt einzeln' zeigt, welche Achse scheitert"
  ]
 ],
 "2401": [
  "Höhenanomalie – Dehnungsmessstreifen unter dem Bett",
  [
   "Düse von Filamentresten befreien (Rest auf der Düse verfälscht die Berührungsmessung)",
   "PEI-Platte abnehmen: nichts darunter, Magnetfläche sauber und plan",
   "Stecker Höhenmodul-Adapterplatine <-> Mainboard prüfen",
   "Kabel des Sensors am Bett auf Zug/Bruch durch die Y-Bewegung prüfen",
   "Wenn alles ok: Dehnungsmessstreifen-Modul tauschen (Ersatzteil)"
  ]
 ],
 "2111": [
  "Druckstart: Start-G-Code passt nicht",
  [
   "Im Slicer das Profil 'Ender-3 V3 KE' wählen (kein Fremdprofil)",
   "Bei Orca/Cura den Start-G-Code aus dem Creality-Profil übernehmen"
  ]
 ],
 "2171": [
  "Druckdatei passt nicht zum Drucker",
  [
   "Im Slicer 'Ender-3 V3 KE' als Drucker wählen und neu slicen"
  ]
 ],
 "2529": [
  "Höhensensor-Chip abnormal (Sensor oder Umgebung) – von V3/V3 Plus bekannt",
  [
   "Vibrationen/Zugluft am Drucker vermeiden, Drucker steht stabil?",
   "Stecker der Höhensensor-Platine prüfen, sonst Sensor tauschen"
  ]
 ],
 "2564": [
  "Düse heizt nicht wie erwartet (TE2564)",
  [
   "Stecker der Heizpatrone und des Thermistors am Druckkopf-Board prüfen",
   "Heizpatrone messen (Widerstand) und Thermistor (≈100 kΩ bei 25 °C)",
   "Bauteillüfter bläst auf die Düse? Silikonsocke drauf?"
  ]
 ],
 "2565": [
  "Heizbett heizt nicht wie erwartet (CB2565)",
  [
   "Bettkabel am Bett auf Scheuerstellen/Bruch prüfen (bewegt sich mit Y)",
   "Stecker am Mainboard und am Bett prüfen, Netzteil unter Last messen"
  ]
 ]
};
