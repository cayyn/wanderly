# Wanderly: website + backend

Pure Python 3.8+ (standard library only) with SQLite. Nothing to install.

## Run it
```
python3 server.py
```
- Website: http://localhost:8000
- Admin panel: http://localhost:8000/admin

Set your own admin password (recommended):
```
ADMIN_PASSWORD="a-long-secret" python3 server.py        # macOS / Linux
$env:ADMIN_PASSWORD="a-long-secret"; python server.py   # Windows PowerShell
```
If you don't set one, a random password is printed in the terminal on each start.

## What it does
- **Contact form** saves enquiries to the database (`data.db`) and can email you (see below).
- **Newsletter box** saves subscriber emails (duplicates ignored).
- **Destinations and packages** load from the database. Edit prices and names, hide or add items in the admin panel and the site updates instantly.
- **Admin panel** (`/admin`): filter enquiries by status, mark them new / contacted / closed, add private notes, export subscribers to CSV, manage destinations and packages, download a database **Backup**, and log out (which ends the session on the server).

## Email notifications (optional)
Set these before starting and every new enquiry is emailed to you, with Reply-To set to the customer:
```
SMTP_HOST=smtp.yourprovider.com  SMTP_PORT=587  SMTP_USER=...  SMTP_PASS=...  NOTIFY_EMAIL=you@yourdomain.com
```
Optional: `SMTP_FROM`, and `SMTP_SECURITY` = `starttls` (default), `ssl` (use with port 465) or `none`.
A failed email is logged and never stops the enquiry from being saved.

## Other settings
`PORT` (default 8000), `HOST` (use `0.0.0.0` when deploying), `DB_PATH` (database location),
`TRUST_PROXY=1` (only when behind your own reverse proxy, so rate limits use the real visitor IP).
Health check for uptime monitors: `GET /healthz`.

## API
Public: `GET /api/destinations`, `GET /api/packages`, `POST /api/enquiries`, `POST /api/subscribe`.
Admin (Bearer token from `POST /api/admin/login`): `GET/POST/PATCH/DELETE /api/admin/<enquiries|subscribers|destinations|packages>[/id]`, `GET /api/admin/backup`, `POST /api/admin/logout`.

## Security built in
Parameterized SQL, input validation and length limits, control-character stripping (blocks email header injection), hidden spam-trap field, rate limiting (enquiries, newsletter, login), constant-time password check, 8-hour sessions that can be ended, request timeouts, security headers, no directory traversal.

## Going live
1. Host on any server that runs Python (a VPS, Render, Railway, etc.) with `HOST=0.0.0.0` and your `ADMIN_PASSWORD`.
2. Put it behind HTTPS (Caddy, Nginx or your host's built-in TLS). Never use the admin panel over plain HTTP on the internet.
3. Keep `data.db` on persistent storage and back it up (the Backup button in the admin panel does this).
4. Admin sessions are held in memory, so a restart logs you out.

## Upgrading from the first version
Copy your existing `data.db` next to the new `server.py`; it upgrades itself automatically.

## Files
- `server.py`: backend
- `public/index.html`: the website (calls the API)
- `public/admin.html`: admin dashboard
