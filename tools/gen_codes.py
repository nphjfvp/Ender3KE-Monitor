"""Schreibt die Fehlercode-Tabelle aus der Desktop-App als codes.js für die Android-App (eine Quelle)."""
import ast
import json
from pathlib import Path

root = Path(__file__).resolve().parent.parent
src = (root / "desktop" / "ender3ke_monitor.py").read_text(encoding="utf-8")
tree = ast.parse(src)
codes = next(ast.literal_eval(n.value) for n in tree.body
             if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "ERROR_CODES")
out = root / "android" / "app" / "src" / "main" / "assets" / "codes.js"
out.write_text("// automatisch erzeugt aus desktop/ender3ke_monitor.py – nicht von Hand ändern (tools/gen_codes.py)\n"
               "window.ERROR_CODES = " + json.dumps({str(k): v for k, v in codes.items()}, ensure_ascii=False, indent=1)
               + ";\n", encoding="utf-8")
print(f"{len(codes)} Codes -> {out}")
