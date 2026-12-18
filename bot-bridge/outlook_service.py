import argparse, asyncio, hmac, json, logging, os, secrets, sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
from aiohttp import web
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
DB_PATH = ROOT / "outlooks.db"
PORT = int(os.getenv("NSS_OUTLOOK_PORT", "8765"))
API_URL = os.getenv("BASE44_API_URL", "").strip()
API_KEY = os.getenv("BASE44_API_KEY", "").strip()
BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN", "").strip()
DASHBOARD_TOKEN = os.getenv("NSS_OUTLOOK_DASHBOARD_TOKEN", "").strip()
DISCORD_API = "https://discord.com/api/v10"
ALLOWED_ORIGINS = {
    "https://noah-s-weather-alerting-team.github.io",
    "http://127.0.0.1:8765",
    "http://localhost:8765",
}
logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [NSS OUTLOOK] %(levelname)s: %(message)s")
log = logging.getLogger("nss_outlook")

def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def connect_db():
    db = sqlite3.connect(DB_PATH, timeout=20)
    db.row_factory = sqlite3.Row
    return db

def init_db():
    with connect_db() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS outlooks(
            outlook_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, payload TEXT NOT NULL,
            status TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS deliveries(
            outlook_id TEXT NOT NULL, server_id TEXT NOT NULL, server_name TEXT NOT NULL,
            channel_id TEXT NOT NULL, status TEXT NOT NULL, message_id TEXT, error TEXT,
            delivered_at TEXT, PRIMARY KEY(outlook_id,server_id))""")

@web.middleware
async def cors(request, handler):
    if request.method == "OPTIONS":
        response = web.Response(status=204)
    else:
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            response = exc
    origin = request.headers.get("Origin", "")
    response.headers["Vary"] = "Origin"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-NSS-Token"
    if origin in ALLOWED_ORIGINS:
        response.headers["Access-Control-Allow-Origin"] = origin
    return response

def authenticate(request):
    supplied = request.headers.get("X-NSS-Token", "")
    if not DASHBOARD_TOKEN or not supplied or not hmac.compare_digest(supplied, DASHBOARD_TOKEN):
        raise web.HTTPUnauthorized(text=json.dumps({"ok":False,"error":"Authentication failed."}), content_type="application/json")

async def get_servers(session):
    if not API_URL or not API_KEY:
        raise RuntimeError("Base44 API settings are missing in the bot .env file.")
    async with session.post(API_URL, headers={"X-API-Key":API_KEY,"Content-Type":"application/json"},
                            json={"action":"list_servers"}, timeout=aiohttp.ClientTimeout(total=20)) as resp:
        data = await resp.json(content_type=None)
        if resp.status != 200 or not data.get("ok"):
            raise RuntimeError(data.get("error", f"Base44 returned HTTP {resp.status}"))
        return data.get("servers", [])

def eligible_servers(servers):
    eligible, seen = [], set()
    for s in servers:
        sid = str(s.get("discord_server_id") or s.get("server_id") or s.get("id") or "").strip()
        channel = str(s.get("notification_channel_id") or s.get("channel_id") or "").strip()
        if not sid or not channel.isdigit() or s.get("enabled") is False or sid in seen:
            continue
        seen.add(sid)
        eligible.append({"id":sid,"name":str(s.get("server_name") or s.get("name") or sid)[:100],"channel":channel})
    return eligible

def validate(raw):
    if not isinstance(raw, dict):
        raise ValueError("Outlook data must be an object.")
    required = ["title","outlook_type","affected_area","valid_from","valid_to","confidence","summary"]
    data = {}
    limits = {"title":180,"outlook_type":60,"affected_area":1000,"valid_from":40,"valid_to":40,
              "confidence":20,"summary":3500,"details":3500,"notes":1200,"source_url":500}
    for key in required:
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ValueError(f"{key.replace('_',' ').capitalize()} is required.")
    for key, limit in limits.items():
        value = raw.get(key, "")
        if not isinstance(value, str):
            raise ValueError(f"{key.replace('_',' ').capitalize()} must be text.")
        data[key] = value.strip()
        if len(data[key]) > limit:
            raise ValueError(f"{key.replace('_',' ').capitalize()} is too long.")
    if data["confidence"].lower() not in {"low","low to moderate","moderate","moderate to high","high"}:
        raise ValueError("Invalid confidence level.")
    if raw.get("confirmed") is not True:
        raise ValueError("Final confirmation is required.")
    try:
        start = datetime.fromisoformat(data["valid_from"].replace("Z","+00:00"))
        end = datetime.fromisoformat(data["valid_to"].replace("Z","+00:00"))
    except ValueError as exc:
        raise ValueError("Enter valid start and end dates.") from exc
    if end <= start:
        raise ValueError("Outlook end time must be later than start time.")
    if data["source_url"]:
        u = urlparse(data["source_url"])
        if u.scheme != "https" or not u.netloc:
            raise ValueError("Source link must be a valid HTTPS URL.")
    return data

def make_embed(oid, d):
    def field(name, value):
        return {"name":name,"value":str(value)[:1024] or "Not specified","inline":False}
    fields = [
        field("Outlook Type",d["outlook_type"]), field("Affected Area",d["affected_area"]),
        field("Valid Period",f'{d["valid_from"]} to {d["valid_to"]}'), field("Confidence",d["confidence"])
    ]
    if d["details"]: fields.append(field("Forecast Discussion",d["details"]))
    if d["notes"]: fields.append(field("Additional Notes",d["notes"]))
    if d["source_url"]: fields.append(field("Source / Reference",d["source_url"]))
    fields.append(field("Outlook ID",oid))
    return {"title":f'🌦️ NSS OUTLOOK: {d["title"]}'[:256],"description":d["summary"][:4000],
            "color":0x3B82F6,"fields":fields,
            "footer":{"text":"NOAH'S WEATHER SERVICE • INDEPENDENT OUTLOOK • NOT AN OFFICIAL ECCC WATCH OR WARNING"},
            "timestamp":now_utc()}

async def send_discord(session, channel, embed):
    headers = {"Authorization":f"Bot {BOT_TOKEN}","Content-Type":"application/json"}
    async with session.post(f"{DISCORD_API}/channels/{channel}/messages", headers=headers,
            json={"embeds":[embed],"allowed_mentions":{"parse":[]}},
            timeout=aiohttp.ClientTimeout(total=25)) as resp:
        result = await resp.json(content_type=None)
        if resp.status not in (200,201):
            raise RuntimeError(str(result.get("message", f"Discord HTTP {resp.status}"))[:250])
        return str(result.get("id",""))

async def issue(data):
    if not BOT_TOKEN:
        raise RuntimeError("Discord bot token is missing in .env.")
    oid = "NSS-OUTLOOK-" + datetime.now(timezone.utc).strftime("%Y%m%d") + "-" + secrets.token_hex(3).upper()
    async with aiohttp.ClientSession() as session:
        servers = eligible_servers(await get_servers(session))
        if not servers:
            raise RuntimeError("No eligible registered servers were found. Nothing was sent.")
        with connect_db() as db:
            db.execute("INSERT INTO outlooks VALUES(?,?,?,'sending',0,0)", (oid,now_utc(),json.dumps(data,ensure_ascii=False)))
            for s in servers:
                db.execute("INSERT INTO deliveries(outlook_id,server_id,server_name,channel_id,status) VALUES(?,?,?,?, 'pending')",
                           (oid,s["id"],s["name"],s["channel"]))
        sent = failed = 0
        embed = make_embed(oid,data)
        for s in servers:
            try:
                message_id = await send_discord(session,s["channel"],embed)
                with connect_db() as db:
                    db.execute("UPDATE deliveries SET status='sent',message_id=?,delivered_at=? WHERE outlook_id=? AND server_id=?",
                               (message_id,now_utc(),oid,s["id"]))
                sent += 1
            except Exception as exc:
                with connect_db() as db:
                    db.execute("UPDATE deliveries SET status='failed',error=? WHERE outlook_id=? AND server_id=?",
                               (str(exc)[:250],oid,s["id"]))
                failed += 1
                log.exception("Delivery failed for server %s", s["id"])
        status = "sent" if not failed else ("partial" if sent else "failed")
        with connect_db() as db:
            db.execute("UPDATE outlooks SET status=?,sent=?,failed=? WHERE outlook_id=?",(status,sent,failed,oid))
        return {"ok":True,"outlook_id":oid,"status":status,"sent":sent,"failed":failed,"targeted":len(servers)}

async def status(request):
    authenticate(request)
    base44, discord, count = "offline", "offline", 0
    async with aiohttp.ClientSession() as session:
        try:
            count = len(eligible_servers(await get_servers(session)))
            base44 = "online"
        except Exception as exc:
            log.warning("Base44 status unavailable: %s", exc)
        try:
            async with session.get(f"{DISCORD_API}/users/@me",
                    headers={"Authorization":f"Bot {BOT_TOKEN}"},timeout=aiohttp.ClientTimeout(total=10)) as resp:
                discord = "online" if resp.status == 200 else "offline"
        except Exception:
            pass
    return web.json_response({"ok":True,"base44":base44,"discord":discord,"eligible_servers":count})

async def history(request):
    authenticate(request)
    with connect_db() as db:
        rows = db.execute("SELECT * FROM outlooks ORDER BY created_at DESC LIMIT 20").fetchall()
        items = []
        for row in rows:
            x = dict(row)
            x["payload"] = json.loads(x.pop("payload"))
            x["sent_count"] = x.pop("sent")
            x["failed_count"] = x.pop("failed")
            items.append(x)
    return web.json_response({"ok":True,"items":items})

async def issue_route(request):
    authenticate(request)
    try:
        data = validate(await request.json())
        return web.json_response(await issue(data))
    except ValueError as exc:
        return web.json_response({"ok":False,"error":str(exc)},status=400)
    except Exception as exc:
        log.exception("Outlook request failed")
        return web.json_response({"ok":False,"error":str(exc)[:300]},status=502)

def app():
    a = web.Application(middlewares=[cors],client_max_size=64*1024)
    a.router.add_route("OPTIONS","/{tail:.*}",lambda req:web.Response(status=204))
    a.router.add_get("/api/status",status)
    a.router.add_get("/api/outlooks",history)
    a.router.add_post("/api/issue",issue_route)
    return a

def self_test():
    init_db()
    test = {"title":"Self-test","outlook_type":"Snowfall","affected_area":"Test only",
            "valid_from":"2026-12-18T12:00","valid_to":"2026-12-19T12:00","confidence":"Moderate",
            "summary":"Not sent.","details":"","notes":"","source_url":"","confirmed":True}
    assert make_embed("TEST",validate(test))["title"].startswith("🌦️ NSS OUTLOOK:")
    print("PASS: separate Outlook database and embed validation; no Discord message sent.")

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--self-test",action="store_true")
    args=parser.parse_args()
    init_db()
    if args.self_test:
        self_test()
    else:
        if not DASHBOARD_TOKEN:
            raise SystemExit("Set NSS_OUTLOOK_DASHBOARD_TOKEN in the bot .env first.")
        if not (API_URL and API_KEY and BOT_TOKEN):
            raise SystemExit("Existing Base44 and Discord settings must be present in .env.")
        log.info("Starting Outlook bridge on 127.0.0.1:%s",PORT)
        web.run_app(app(),host="127.0.0.1",port=PORT,print=None)
