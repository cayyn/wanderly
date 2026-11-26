"""Wanderly backend: serves the website, stores enquiries/subscribers, and powers the admin panel.
Pure Python 3.8+ standard library, no installs needed.  Run:  python3 server.py
"""
import os, re, json, sqlite3, secrets, time, hmac, mimetypes, gzip, tempfile, smtplib, threading
from email.message import EmailMessage
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, unquote
from pathlib import Path

ROOT = Path(__file__).parent.resolve()
PUB = (ROOT / "public").resolve()
DB = Path(os.environ.get("DB_PATH", ROOT / "data.db"))
PORT = int(os.environ.get("PORT", 8000))
HOST = os.environ.get("HOST", "127.0.0.1")  # use 0.0.0.0 when deploying
TRUST_PROXY = os.environ.get("TRUST_PROXY") == "1"  # set to 1 only when behind your own reverse proxy
PASSWORD = os.environ.get("ADMIN_PASSWORD")
GENERATED = not PASSWORD
if GENERATED:
    PASSWORD = secrets.token_urlsafe(9)
SMTP_HOST, NOTIFY = os.environ.get("SMTP_HOST"), os.environ.get("NOTIFY_EMAIL")

IMAGES = ["oia", "symi", "eiffel_n", "eiffel_d", "ct_street", "ct_lion", "zan_beach",
          "zan_signs", "dubai", "istanbul", "bali", "kyoto", "banff"]
STATUS = ("new", "contacted", "closed")
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")
TOKENS, HITS, GZ = {}, {}, {}

SEED_D = [("Santorini, Greece", "Europe", "oia", 1450, "7 days"), ("Paris, France", "Europe", "eiffel_n", 1380, "6 days"),
          ("Cape Town, South Africa", "Africa", "ct_street", 990, "6 days"), ("Zanzibar, Tanzania", "Africa", "zan_beach", 1120, "5 days"),
          ("Dubai, UAE", "Middle East", "dubai", 1250, "5 days"), ("Istanbul, Türkiye", "Middle East", "istanbul", 1050, "5 days"),
          ("Bali, Indonesia", "Asia", "bali", 1600, "8 days"), ("Kyoto, Japan", "Asia", "kyoto", 1900, "8 days"),
          ("Banff, Canada", "Americas", "banff", 1750, "7 days")]
SEED_P = [("Paris Weekend", "3 days · Eiffel Tower and Seine cruise", "eiffel_d", 620),
          ("Greek Islands", "10 days · Santorini and Symi", "symi", 2450),
          ("Safari & Beach", "8 days · Cape Town and Zanzibar", "zan_signs", 2100),
          ("Asia Explorer", "12 days · Bali and Kyoto", "kyoto", 3200),
          ("Honeymoon Bliss", "7 days · Santorini", "oia", 1900), ("Gulf Luxury", "5 days · Dubai", "dubai", 1700)]
FIELDS = {"destinations": ("name", "region", "image", "price", "days", "active"),
          "packages": ("name", "description", "image", "price", "active"),
          "enquiries": ("status", "notes"), "subscribers": ()}
LIM = {"name": 120, "region": 40, "days": 30, "description": 160, "notes": 1000}
SEC = (("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "same-origin"), ("X-Frame-Options", "DENY"),
       ("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"))


class Bad(Exception):
    pass


def line(s, n):  # single-line text: control characters become spaces
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(s)).strip()[:n]


def text(s, n):  # multi-line text: keep newlines/tabs, drop other control characters
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(s)).strip()[:n]


def db():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def init():
    c = db()
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript("""
    CREATE TABLE IF NOT EXISTS enquiries(id INTEGER PRIMARY KEY, name TEXT, email TEXT, destination TEXT, message TEXT,
        status TEXT DEFAULT 'new', created TEXT DEFAULT CURRENT_TIMESTAMP, notes TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS subscribers(id INTEGER PRIMARY KEY, email TEXT UNIQUE, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS destinations(id INTEGER PRIMARY KEY, name TEXT, region TEXT, image TEXT, price INTEGER, days TEXT, active INTEGER DEFAULT 1);
    CREATE TABLE IF NOT EXISTS packages(id INTEGER PRIMARY KEY, name TEXT, description TEXT, image TEXT, price INTEGER, active INTEGER DEFAULT 1);
    """)
    if "notes" not in [r[1] for r in c.execute("PRAGMA table_info(enquiries)")]:  # upgrade databases from v1
        c.execute("ALTER TABLE enquiries ADD COLUMN notes TEXT DEFAULT ''")
    if not c.execute("SELECT 1 FROM destinations").fetchone():
        c.executemany("INSERT INTO destinations(name,region,image,price,days) VALUES(?,?,?,?,?)", SEED_D)
        c.executemany("INSERT INTO packages(name,description,image,price) VALUES(?,?,?,?)", SEED_P)
    c.commit()
    c.close()


def limited(ip, key, n, per):
    now = time.time()
    if len(HITS) > 5000:
        for k in [k for k, v in HITS.items() if not v or now - v[-1] > 3600]:
            del HITS[k]
    hits = [t for t in HITS.get((ip, key), []) if now - t < per]
    if len(hits) >= n:
        HITS[(ip, key)] = hits
        return True
    HITS[(ip, key)] = hits + [now]
    return False


def notify(name, email, dest, msg):
    """Email the owner about a new enquiry (only if SMTP_HOST and NOTIFY_EMAIL are set). Never blocks or breaks the request."""
    if not (SMTP_HOST and NOTIFY):
        return

    def go():
        try:
            m = EmailMessage()
            m["Subject"] = "New enquiry from " + name
            m["From"] = os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER") or NOTIFY
            m["To"], m["Reply-To"] = NOTIFY, email
            m.set_content(f"Name: {name}\nEmail: {email}\nDestination: {dest or '-'}\n\n{msg or '(no message)'}")
            mode, port = os.environ.get("SMTP_SECURITY", "starttls"), int(os.environ.get("SMTP_PORT", 587))
            s = smtplib.SMTP_SSL(SMTP_HOST, port, timeout=15) if mode == "ssl" else smtplib.SMTP(SMTP_HOST, port, timeout=15)
            with s:
                if mode == "starttls":
                    s.starttls()
                if os.environ.get("SMTP_USER"):
                    s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASS", ""))
                s.send_message(m)
        except Exception as e:
            print("Email notification failed:", repr(e))
    threading.Thread(target=go, daemon=True).start()


def clean(table, d, full):
    out = {}
    for f in FIELDS[table]:
        if f not in d:
            if full and f != "active":
                raise Bad(f"{f} is required")
            continue
        v = d[f]
        if f == "price":
            v = int(v)
            if not 0 <= v <= 1000000:
                raise Bad("Price out of range")
        elif f == "active":
            v = 1 if v else 0
        elif f == "image":
            if v not in IMAGES:
                raise Bad("Unknown image")
        elif f == "status":
            if v not in STATUS:
                raise Bad("Unknown status")
        elif f == "notes":
            v = text(v, LIM[f])
        else:
            v = line(v, LIM.get(f, 120))
            if full and not v:
                raise Bad(f"{f} is required")
        out[f] = v
    return out


class H(BaseHTTPRequestHandler):
    server_version = "Wanderly"
    timeout = 15  # drop slow or stalled connections

    def log_message(self, fmt, *a):
        print(self.client_address[0], fmt % a)

    def ip(self):
        if TRUST_PROXY and self.headers.get("X-Forwarded-For"):
            return self.headers["X-Forwarded-For"].split(",")[-1].strip()[:64]
        return self.client_address[0]

    def send(self, code, body, ctype, extra=None):
        self.send_response(code)
        if ctype.startswith("text/") or ctype == "application/json":
            ctype += "; charset=utf-8"
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if ctype.startswith("application/json"):
            self.send_header("Cache-Control", "no-store")
        for k, v in list(SEC) + list((extra or {}).items()):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def js(self, code, obj):
        self.send(code, json.dumps(obj).encode(), "application/json")

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0 or n > 20000:
            raise Bad("Invalid request size")
        d = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(d, dict):
            raise Bad("Invalid JSON")
        return d

    def token(self):
        a = self.headers.get("Authorization") or ""
        return a[7:] if a.startswith("Bearer ") else ""

    def authed(self):
        return TOKENS.get(self.token(), 0) > time.time()

    def dispatch(self, method):
        path = urlparse(self.path).path
        try:
            if path.startswith("/api/"):
                return self.api(method, path[5:].rstrip("/"))
            if method != "GET":
                return self.js(405, {"error": "Method not allowed"})
            if path == "/healthz":
                return self.js(200, {"ok": True})
            self.static(unquote(path))
        except Bad as e:
            self.js(400, {"error": str(e)})
        except (ValueError, TypeError):
            self.js(400, {"error": "Invalid input"})
        except Exception as e:
            print("ERROR", repr(e))
            self.js(500, {"error": "Server error"})

    def do_GET(self): self.dispatch("GET")
    def do_POST(self): self.dispatch("POST")
    def do_PATCH(self): self.dispatch("PATCH")
    def do_DELETE(self): self.dispatch("DELETE")

    def static(self, path):
        path = {"/": "/index.html", "/admin": "/admin.html"}.get(path, path)
        f = (PUB / path.lstrip("/")).resolve()
        if PUB not in f.parents or not f.is_file():
            return self.js(404, {"error": "Not found"})
        data, ct = f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        extra = {"Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
        if "gzip" in (self.headers.get("Accept-Encoding") or "") and ct.startswith("text/") and len(data) > 1500:
            key = (str(f), f.stat().st_mtime)
            if key not in GZ:
                GZ.clear()
                GZ[key] = gzip.compress(data, 6)
            data, extra["Content-Encoding"] = GZ[key], "gzip"
        self.send(200, data, ct, extra)

    def backup(self, c):
        fd, tmp = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            d = sqlite3.connect(tmp)
            c.backup(d)
            d.close()
            data = Path(tmp).read_bytes()
        finally:
            os.unlink(tmp)
        self.send(200, data, "application/octet-stream", {"Content-Disposition": 'attachment; filename="wanderly-backup.db"'})

    def api(self, m, p):
        ip = self.ip()
        c = db()
        try:
            if m == "GET" and p in ("destinations", "packages"):
                rows = c.execute(f"SELECT * FROM {p} WHERE active=1 ORDER BY id").fetchall()
                return self.js(200, [dict(r) for r in rows])
            if m == "POST" and p == "enquiries":
                if limited(ip, "enq", 5, 3600):
                    return self.js(429, {"error": "Too many requests. Please try again later."})
                d = self.body()
                if d.get("website"):  # honeypot: real visitors never fill this hidden field
                    return self.js(201, {"ok": True})
                name, email = line(d.get("name", ""), 100), line(d.get("email", ""), 254)
                if not name or not EMAIL.match(email):
                    raise Bad("Please enter a valid name and email.")
                dest, msg = line(d.get("destination", ""), 120), text(d.get("message", ""), 2000)
                c.execute("INSERT INTO enquiries(name,email,destination,message) VALUES(?,?,?,?)", (name, email, dest, msg))
                c.commit()
                notify(name, email, dest, msg)
                return self.js(201, {"ok": True})
            if m == "POST" and p == "subscribe":
                if limited(ip, "sub", 10, 3600):
                    return self.js(429, {"error": "Too many requests. Please try again later."})
                email = line(self.body().get("email", ""), 254)
                if not EMAIL.match(email):
                    raise Bad("Please enter a valid email.")
                c.execute("INSERT OR IGNORE INTO subscribers(email) VALUES(?)", (email,))
                c.commit()
                return self.js(201, {"ok": True})
            if m == "POST" and p == "admin/login":
                if limited(ip, "login", 8, 300):
                    return self.js(429, {"error": "Too many attempts. Wait a few minutes."})
                if not hmac.compare_digest(str(self.body().get("password", "")).encode(), PASSWORD.encode()):
                    return self.js(401, {"error": "Wrong password"})
                now = time.time()
                for t in [t for t, e in TOKENS.items() if e < now]:
                    del TOKENS[t]
                tok = secrets.token_hex(24)
                TOKENS[tok] = now + 8 * 3600
                return self.js(200, {"token": tok})
            if p.startswith("admin/"):
                if not self.authed():
                    return self.js(401, {"error": "Unauthorized"})
                if m == "POST" and p == "admin/logout":
                    TOKENS.pop(self.token(), None)
                    return self.js(200, {"ok": True})
                if m == "GET" and p == "admin/backup":
                    return self.backup(c)
                r = re.fullmatch(r"admin/(enquiries|subscribers|destinations|packages)(?:/(\d+))?", p)
                if not r:
                    return self.js(404, {"error": "Not found"})
                t, i = r.group(1), r.group(2)
                if m == "GET" and not i:
                    order = "DESC" if t in ("enquiries", "subscribers") else "ASC"
                    return self.js(200, [dict(x) for x in c.execute(f"SELECT * FROM {t} ORDER BY id {order} LIMIT 2000")])
                if m == "POST" and not i and t in ("destinations", "packages"):
                    d = clean(t, self.body(), True)
                    d.setdefault("active", 1)
                    c.execute(f"INSERT INTO {t}({','.join(d)}) VALUES({','.join('?' * len(d))})", list(d.values()))
                    c.commit()
                    return self.js(201, {"ok": True})
                if m == "PATCH" and i and t != "subscribers":
                    d = clean(t, self.body(), False)
                    if not d:
                        raise Bad("Nothing to update")
                    cur = c.execute(f"UPDATE {t} SET {','.join(k + '=?' for k in d)} WHERE id=?", list(d.values()) + [int(i)])
                    c.commit()
                    return self.js(200 if cur.rowcount else 404, {"ok": bool(cur.rowcount)})
                if m == "DELETE" and i:
                    cur = c.execute(f"DELETE FROM {t} WHERE id=?", (int(i),))
                    c.commit()
                    return self.js(200 if cur.rowcount else 404, {"ok": bool(cur.rowcount)})
                return self.js(405, {"error": "Method not allowed"})
            return self.js(404, {"error": "Not found"})
        finally:
            c.close()


if __name__ == "__main__":
    init()
    print(f"Wanderly running at http://{HOST}:{PORT}   (admin panel: /admin)")
    if GENERATED:
        print(f"No ADMIN_PASSWORD set. Temporary admin password for this run: {PASSWORD}")
    if SMTP_HOST and NOTIFY:
        print("Email notifications on ->", NOTIFY)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
