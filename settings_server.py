import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import webbrowser

ROOT = Path(__file__).resolve().parent
SETTINGS = ROOT / "settings.json"

class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data, content_type="application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            self.reply(200, (ROOT / "settings.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/settings":
            data = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
            catalog = ROOT / "data" / "products" / "field_catalog.json"
            if catalog.exists():
                known = {c["key"] for c in data["columns"]}
                for key in json.loads(catalog.read_text(encoding="utf-8-sig")):
                    if key not in known:
                        data["columns"].append({"key": key, "label": key.split(".", 1)[-1], "enabled": False})
                        known.add(key)
            self.reply(200, json.dumps(data, ensure_ascii=False).encode("utf-8"))
        else:
            self.reply(404, b"{}")

    def do_POST(self):
        if self.path != "/settings":
            self.reply(404, b"{}")
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 100000:
                raise ValueError("Dimensione non valida")
            data = json.loads(self.rfile.read(size))
            columns = data["columns"]
            if not isinstance(columns, list) or not columns:
                raise ValueError("Colonne mancanti")
            keys = set()
            for col in columns:
                if not isinstance(col["key"], str) or not col["key"].strip() or col["key"] in keys:
                    raise ValueError("Chiavi vuote o duplicate")
                if not isinstance(col["label"], str) or not col["label"].strip() or not isinstance(col["enabled"], bool):
                    raise ValueError("Colonna non valida")
                keys.add(col["key"])
            if not any(c["enabled"] for c in columns):
                raise ValueError("Selezionare almeno una colonna")
            query = data.get("single_query", "")
            if not isinstance(query, str) or len(query) > 100:
                raise ValueError("Codice non valido")
            include_discontinued = data.get("include_discontinued", False)
            if not isinstance(include_discontinued, bool):
                raise ValueError("Filtro stato non valido")
            result = {"columns": columns, "single_query": query.strip(),
                      "include_discontinued": include_discontinued}
            SETTINGS.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            self.reply(200, b'{"ok":true}')
        except (ValueError, KeyError, TypeError) as exc:
            self.reply(400, json.dumps({"error": str(exc)}).encode())

if __name__ == "__main__":
    server = HTTPServer(("127.0.0.1", 8765), Handler)
    print("Pannello OMRON_2: http://127.0.0.1:8765 — Ctrl+C per chiudere")
    webbrowser.open("http://127.0.0.1:8765")
    server.serve_forever()
