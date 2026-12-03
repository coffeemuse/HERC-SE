"""Pieces shared by the SE and HMC servers: configuration file, users and
logon sessions, role checks, the console event log and the event hub."""

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import deque

from aiohttp import web

from . import __version__

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")

ROLES = ["operator", "sysprog", "admin"]

# Which role a console action needs.
ACTION_ROLE = {
    "activate": "operator", "deactivate": "operator", "load": "operator",
    "start_all": "operator", "stop_all": "operator",
    "reset_normal": "operator", "reset_clear": "operator",
    "psw_restart": "operator", "interrupt": "operator", "store_status": "sysprog",
    "os_command": "operator", "hercules_command": "sysprog",
    "display": "sysprog",
    "start_cp": "operator", "stop_cp": "operator",
}


def role_at_least(role: str, needed: str) -> bool:
    if role == "machine":  # an HMC talking to an SE with the SE's API token
        return needed != "admin"
    return role in ROLES and ROLES.index(role) >= ROLES.index(needed)


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000).hex()
    return f"{salt}${digest}"


def check_password(password: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, salt), stored)


class ConfigFile:
    def __init__(self, path: str, default: dict):
        self.path = path
        if os.path.exists(path):
            with open(path) as f:
                self.data = json.load(f)
        else:
            self.data = default

    def save(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)


class Hub:
    """Fans events out to the browser sessions that are connected."""

    def __init__(self):
        self.clients: set[web.WebSocketResponse] = set()

    async def publish(self, event: dict):
        dead = []
        data = json.dumps(event)
        for ws in self.clients:
            try:
                await ws.send_str(data)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)


class _ProfileSettings:
    """Mapping view of the settings kept in user profiles."""

    def __init__(self, users: dict):
        self.users = users

    def get(self, user, default=None):
        return self.users[user].get("settings", default)

    def __setitem__(self, user, value):
        self.users[user]["settings"] = value


class Console:
    """Users, sessions and console event log for one console (SE or HMC)."""

    def __init__(self, config: ConfigFile, mode: str, background: str = "auto"):
        self.config = config
        self.mode = mode
        self.background = background
        self.sessions: dict[str, dict] = {}
        self.events = deque(maxlen=1000)
        self.hub = Hub()
        # Hardware messages about the console itself (for example a lost link
        # to a Support Element).  Like the real message log, it keeps 500.
        self.hw_messages = deque(maxlen=500)
        self._msg_seq = 0

    @property
    def configured(self) -> bool:
        return bool(self.config.data.get("users"))

    def log_event(self, user: str, text: str):
        self.events.append({"time": time.time(), "user": user, "text": text})

    async def console_message(self, msgid: str, text: str):
        """Log a hardware message for this console and tell the browsers."""
        self._msg_seq += 1
        msg = {"seq": self._msg_seq, "time": time.time(), "id": msgid, "text": text,
               "severity": msgid[-1] if msgid else "I"}
        self.hw_messages.append(msg)
        await self.hub.publish({"type": "conmsg", "msg": msg})

    # -------------------------------------------------------------- requests

    def identify(self, request: web.Request):
        """Return (user, role) for the request, or (None, None)."""
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer ") and self.mode == "se":
            token = self.config.data.get("api_token", "")
            if token and hmac.compare_digest(auth[7:].strip(), token):
                hmc = request.headers.get("X-HMC-User", "hmc")
                # Single Object Operations: an HMC user working on this SE's
                # workplace, with the role that user has on the HMC.
                soo = request.headers.get("X-SOO-Role", "")
                if soo in ROLES:
                    return f"{hmc}"[:64], soo
                return f"HMC:{hmc}"[:64], "machine"
        sid = request.cookies.get("session")
        s = self.sessions.get(sid or "")
        if s and s["expires"] > time.time():
            s["expires"] = time.time() + 8 * 3600
            return s["user"], s["role"]
        return None, None

    def require(self, request: web.Request, needed: str = "operator"):
        user, role = self.identify(request)
        if not user:
            raise web.HTTPUnauthorized(text=json.dumps({"error": "Not logged on"}),
                                       content_type="application/json")
        if not role_at_least(role, needed):
            raise web.HTTPForbidden(text=json.dumps({"error": f"This task needs the {needed} role"}),
                                    content_type="application/json")
        return user, role

    def _settings_store(self, user: str) -> dict:
        """Where a user's workplace settings are kept: {user: settings}.  Users
        of this console keep them in their profile; HMC users working here
        through Single Object Operations keep them under their HMC name."""
        users = self.config.data.get("users", {})
        if user in users:
            return _ProfileSettings(users)
        return self.config.data.setdefault("remote_user_settings", {})

    # ----------------------------------------------------------------- routes

    def add_routes(self, app: web.Application, extra_session_info=None):
        async def session_info(request):
            user, role = self.identify(request)
            info = {
                "mode": self.mode,
                "configured": self.configured,
                "console_name": self.config.data.get("console_name", ""),
                "user": user, "role": role,
                "background": self.background,
                "version": __version__,
                "books": bool(hercules_docs()),
                "soo": bool(user) and self.mode == "se" and bool(request.headers.get("X-SOO-Role")),
            }
            if extra_session_info:
                info.update(extra_session_info())
            return web.json_response(info)

        async def logon(request):
            body = await request.json()
            name = str(body.get("user", "")).upper()
            u = self.config.data.get("users", {}).get(name)
            if not u or not check_password(str(body.get("password", "")), u["password"]):
                self.log_event(name or "?", "Logon failed")
                return web.json_response({"error": "The user ID or password is not correct"}, status=401)
            sid = secrets.token_urlsafe(32)
            self.sessions[sid] = {"user": name, "role": u["role"], "expires": time.time() + 8 * 3600}
            self.log_event(name, "Logged on")
            resp = web.json_response({"user": name, "role": u["role"]})
            resp.set_cookie("session", sid, httponly=True, samesite="Strict")
            return resp

        async def logoff(request):
            sid = request.cookies.get("session")
            s = self.sessions.pop(sid or "", None)
            if s:
                self.log_event(s["user"], "Logged off")
            resp = web.json_response({"ok": True})
            resp.del_cookie("session")
            return resp

        async def list_users(request):
            self.require(request, "admin")
            return web.json_response([{"user": k, "role": v["role"]}
                                      for k, v in sorted(self.config.data.get("users", {}).items())])

        async def put_user(request):
            admin, _ = self.require(request, "admin")
            body = await request.json()
            name = str(body.get("user", "")).upper().strip()
            role = body.get("role", "operator")
            if not name or len(name) > 16 or not name.replace("_", "").isalnum() or role not in ROLES:
                return web.json_response({"error": "User ID must be 1-16 letters or digits; role must be operator, sysprog or admin"}, status=400)
            users = self.config.data.setdefault("users", {})
            entry = users.get(name, {})
            if body.get("password"):
                entry["password"] = hash_password(body["password"])
            elif name not in users:
                return web.json_response({"error": "A password is needed for a new user"}, status=400)
            entry["role"] = role
            users[name] = entry
            self.config.save()
            self.log_event(admin, f"User {name} defined with role {role}")
            return web.json_response({"ok": True})

        async def delete_user(request):
            admin, _ = self.require(request, "admin")
            name = request.match_info["user"].upper()
            users = self.config.data.get("users", {})
            if name == admin:
                return web.json_response({"error": "You cannot remove the user you are logged on as"}, status=400)
            users.pop(name, None)
            self.config.save()
            for sid in [k for k, v in self.sessions.items() if v["user"] == name]:
                del self.sessions[sid]
            self.log_event(admin, f"User {name} removed")
            return web.json_response({"ok": True})

        async def get_acceptable(request):
            self.require(request, "operator")
            return web.json_response(self.config.data.get("acceptable_status", {}))

        async def put_acceptable(request):
            """Acceptable status settings, per object key, kept by this console."""
            user, _ = self.require(request, "operator")
            body = await request.json()
            key = str(body.get("object", ""))[:200]
            statuses = [str(s)[:40] for s in body.get("statuses", [])][:20]
            if not key:
                return web.json_response({"error": "No object"}, status=400)
            store = self.config.data.setdefault("acceptable_status", {})
            if statuses == ["Operating"]:
                store.pop(key, None)          # the default
            else:
                store[key] = statuses
            self.config.save()
            self.log_event(user, f"Acceptable status of {body.get('name', key)} set to {', '.join(statuses) or 'none'}")
            return web.json_response({"ok": True})

        async def get_user_settings(request):
            """Each user's own workplace settings (selection, hover help, colours,
            object locks), as the classic workplace keeps them per user."""
            user, _ = self.require(request, "operator")
            return web.json_response(self._settings_store(user).get(user, {}))

        async def put_user_settings(request):
            user, _ = self.require(request, "operator")
            body = await request.json()
            if not isinstance(body, dict) or len(json.dumps(body)) > 64000:
                return web.json_response({"error": "Settings are not valid"}, status=400)
            self._settings_store(user)[user] = body
            self.config.save()
            return web.json_response({"ok": True})

        async def get_groups(request):
            self.require(request, "operator")
            return web.json_response(self.config.data.get("groups", {}))

        async def put_groups(request):
            """User-defined groups (Grouping task): name -> object keys."""
            user, _ = self.require(request, "operator")
            body = await request.json()
            groups = {}
            for name, keys in (body or {}).items():
                name = str(name).strip()[:32]
                if name and isinstance(keys, list):
                    groups[name] = [str(k)[:200] for k in keys][:500]
            self.config.data["groups"] = groups
            self.config.save()
            self.log_event(user, "Groups changed: " + (", ".join(sorted(groups)) or "none"))
            await self.hub.publish({"type": "groups"})
            return web.json_response({"ok": True})

        async def get_console_messages(request):
            self.require(request, "operator")
            return web.json_response(list(self.hw_messages))

        async def delete_console_messages(request):
            user, _ = self.require(request, "operator")
            seqs = set((await request.json()).get("seq", []))
            keep = [m for m in self.hw_messages if m["seq"] not in seqs]
            self.hw_messages.clear()
            self.hw_messages.extend(keep)
            return web.json_response({"ok": True})

        async def console_events(request):
            self.require(request, "operator")
            return web.json_response(list(self.events))

        async def events_ws(request):
            self.require(request, "operator")
            ws = web.WebSocketResponse(heartbeat=30)
            await ws.prepare(request)
            self.hub.clients.add(ws)
            try:
                async for _ in ws:
                    pass
            finally:
                self.hub.clients.discard(ws)
            return ws

        async def index(request):
            return web.FileResponse(os.path.join(WEB_DIR, "index.html"))

        app.router.add_get("/api/session", session_info)
        app.router.add_post("/api/logon", logon)
        app.router.add_post("/api/logoff", logoff)
        app.router.add_get("/api/users", list_users)
        app.router.add_post("/api/users", put_user)
        app.router.add_delete("/api/users/{user}", delete_user)
        app.router.add_get("/api/console-events", console_events)
        app.router.add_get("/api/acceptable-status", get_acceptable)
        app.router.add_put("/api/acceptable-status", put_acceptable)
        app.router.add_get("/api/user-settings", get_user_settings)
        app.router.add_put("/api/user-settings", put_user_settings)
        app.router.add_get("/api/groups", get_groups)
        app.router.add_put("/api/groups", put_groups)
        app.router.add_get("/api/console/messages", get_console_messages)
        app.router.add_post("/api/console/messages/delete", delete_console_messages)
        app.router.add_get("/api/events", events_ws)
        app.router.add_get("/", index)
        async def console_guide(request):
            readme = os.path.join(os.path.dirname(WEB_DIR), "README.md")
            return web.FileResponse(readme, headers={"Content-Type": "text/plain; charset=utf-8"})

        app.router.add_get("/books/console-guide", console_guide)
        docs = hercules_docs()
        if docs:
            app.router.add_static("/books/hercules/", docs)
        app.router.add_static("/static/", WEB_DIR)


def hercules_docs() -> str:
    """The Hercules HTML manuals installed with Hercules, shown in the Books view."""
    for d in (os.environ.get("HERCULES_DOCS", ""), "/opt/hercules/share/hercules",
              "/usr/local/share/hercules", "/usr/share/hercules"):
        if d and os.path.isfile(os.path.join(d, "hercconf.html")):
            return d
    return ""


SETUP_KEY = secrets.token_hex(4).upper()


def check_setup_key(body: dict):
    """First-run setup needs the key printed on the server's terminal, so
    whoever reaches the port first cannot claim the console."""
    if str(body.get("setup_key", "")).strip().upper() != SETUP_KEY:
        raise web.HTTPForbidden(text=json.dumps({"error": "The setup key is not correct; it is shown where the server was started"}),
                                content_type="application/json")


def announce_setup(console: "Console"):
    if not console.configured:
        print(f"\n  First-run setup: open the console in a browser and enter setup key  {SETUP_KEY}\n", flush=True)


def first_admin(config: ConfigFile, user: str, password: str):
    user = (user or "").upper().strip()
    if not user or not password:
        raise web.HTTPBadRequest(text=json.dumps({"error": "An administrator user ID and password are needed"}),
                                 content_type="application/json")
    config.data["users"] = {user: {"password": hash_password(password), "role": "admin"}}


@web.middleware
async def error_middleware(request, handler):
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except (RuntimeError, ValueError, KeyError) as e:
        return web.json_response({"error": str(e)}, status=400)


BACKGROUNDS = ["auto", "zseries", "s390", "s370", "none"]


def add_background_arg(ap):
    ap.add_argument("--background", choices=BACKGROUNDS, default="auto",
                    help="work area watermark: auto follows the images' architecture mode")


def run(app: web.Application, host: str, port: int):
    web.run_app(app, host=host, port=port, access_log=None)


async def wait_forever():
    await asyncio.Event().wait()
