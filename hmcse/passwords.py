"""Password Profiles: the password rules assigned to user IDs.

After the HMC Operations Guide's task of that name: the access
administrator creates, customizes or verifies password rules; three are
predefined (basic, standard and strict), and each user ID is assigned one
in User Profiles.  The guide does not give the predefined rules' values;
the ones here are HERC-SE's.  The five default user IDs (OPERATOR,
ADVANCED, SYSPROG, ACSADMIN, SERVICE) are exempt from the rules.
"""

import json
import re
import time

from aiohttp import web

SPECIAL = "@\\<+:#'=\"&*();-/,%_>.?!$[]{}|~^`"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,31}$")

# (field, label, low, high): the numbers a rule holds
FIELDS = [
    ("min_length", "Minimum length", 1, 64),
    ("max_length", "Maximum length", 1, 256),
    ("min_digits", "Digits at least", 0, 8),
    ("min_special", "Special characters at least", 0, 8),
    ("min_upper", "Uppercase letters at least", 0, 8),
    ("min_lower", "Lowercase letters at least", 0, 8),
    ("max_repeat", "Most repeated characters in a row (0: any)", 0, 9),
    ("history", "Previous passwords not to reuse", 0, 16),
    ("expiration", "Expiration in days (0: never)", 0, 999),
]

BUILTIN = {
    "basic": {"description": "Six characters or more; does not expire.",
              "min_length": 6, "max_length": 64, "min_digits": 0, "min_special": 0, "min_upper": 0, "min_lower": 0,
              "max_repeat": 0, "history": 0, "expiration": 0},
    "standard": {"description": "Eight characters or more with a digit; expires after 180 days; not the last 4.",
                 "min_length": 8, "max_length": 64, "min_digits": 1, "min_special": 0, "min_upper": 0, "min_lower": 0,
                 "max_repeat": 3, "history": 4, "expiration": 180},
    "strict": {"description": "Eight characters or more with a digit, a special character and both cases; "
                              "expires after 90 days; not the last 8.",
               "min_length": 8, "max_length": 64, "min_digits": 1, "min_special": 1, "min_upper": 1, "min_lower": 1,
               "max_repeat": 2, "history": 8, "expiration": 90},
}
DEFAULT_RULE = "basic"


def exempt(name: str) -> bool:
    from .common import DEFAULT_USERS
    return name in DEFAULT_USERS


def rules(config) -> dict:
    out = {k: dict(v, builtin=True) for k, v in BUILTIN.items()}
    for k, v in (config.data.get("password_rules") or {}).items():
        out[k] = dict(v, builtin=False)
    return out


def rule_of(config, name: str) -> tuple[str, dict] | tuple[None, None]:
    """A user ID's rule, or (None, None) for the exempt default user IDs."""
    if exempt(name):
        return None, None
    u = config.data.get("users", {}).get(name, {})
    all_rules = rules(config)
    key = u.get("password_rule") if u.get("password_rule") in all_rules else DEFAULT_RULE
    return key, all_rules[key]


def problems(rule: dict, password: str) -> list[str]:
    """What a password lacks for a rule."""
    out = []
    n = len(password)
    if n < rule["min_length"]:
        out.append(f"at least {rule['min_length']} characters")
    if n > rule["max_length"]:
        out.append(f"at most {rule['max_length']} characters")
    for key, test, what in (("min_digits", str.isdigit, "digit"), ("min_special", lambda ch: ch in SPECIAL, "special character"),
                            ("min_upper", str.isupper, "uppercase letter"), ("min_lower", str.islower, "lowercase letter")):
        if rule[key] and sum(1 for ch in password if test(ch)) < rule[key]:
            out.append(f"at least {rule[key]} {what}{'s' if rule[key] > 1 else ''}")
    if rule["max_repeat"] and re.search(r"(.)\1{%d}" % rule["max_repeat"], password):
        out.append(f"no character more than {rule['max_repeat']} times in a row")
    return out


def check_new(config, name: str, password: str, own_change: bool) -> str | None:
    """None if the password may be set for the user ID, else why not."""
    from .common import check_password
    key, rule = rule_of(config, name)
    if rule is None:
        return None if len(password) >= 6 else "Use a password of at least 6 characters"
    missing = problems(rule, password)
    if missing:
        return f"The password rule {key} needs " + ", ".join(missing) + "."
    if own_change and rule["history"]:
        u = config.data.get("users", {}).get(name, {})
        old = [u.get("password", "")] + list(u.get("password_history") or [])
        if any(h and check_password(password, h) for h in old[:rule["history"]]):
            return f"The password rule {key} does not allow any of your last {rule['history']} passwords."
    return None


def set_password(config, name: str, password: str):
    """Store a new password, keeping the history the rules need."""
    from .common import hash_password
    u = config.data["users"][name]
    if u.get("password"):
        u["password_history"] = ([u["password"]] + list(u.get("password_history") or []))[:16]
    u["password"] = hash_password(password)
    u["password_changed"] = time.time()
    u.pop("caseless", None)


def expired(config, name: str) -> bool:
    key, rule = rule_of(config, name)
    if rule is None or not rule["expiration"]:
        return False
    changed = config.data.get("users", {}).get(name, {}).get("password_changed")
    return bool(changed) and time.time() > changed + rule["expiration"] * 86400


def expires(config, name: str) -> float | None:
    key, rule = rule_of(config, name)
    changed = config.data.get("users", {}).get(name, {}).get("password_changed")
    if rule is None or not rule["expiration"] or not changed:
        return None
    return changed + rule["expiration"] * 86400


def parse_rule(body: dict) -> dict:
    rule = {"description": str(body.get("description") or "").strip()[:200]}
    for key, label, low, high in FIELDS:
        try:
            v = int(body.get(key, 0))
        except (TypeError, ValueError):
            raise ValueError(f"{label}: enter a number")
        if not low <= v <= high:
            raise ValueError(f"{label}: {low}-{high}")
        rule[key] = v
    if rule["max_length"] < rule["min_length"]:
        raise ValueError("The maximum length is less than the minimum length")
    if rule["min_digits"] + rule["min_special"] + rule["min_upper"] + rule["min_lower"] > rule["max_length"]:
        raise ValueError("The characters required do not fit in the maximum length")
    return rule


def routes_for(console, r):
    """Routes of the Password Profiles task."""

    def bad(status, text):
        return web.json_response({"error": text}, status=status)

    async def get_rules(request):
        console.require(request, "password_profiles")
        return web.json_response({"rules": rules(console.config), "fields": FIELDS, "special": SPECIAL,
                                  "used": {k: sorted(n for n, u in console.config.data.get("users", {}).items()
                                                     if not exempt(n) and (u.get("password_rule") or DEFAULT_RULE) == k)
                                           for k in rules(console.config)}})

    async def put_rule(request):
        user, _ = console.require(request, "password_profiles")
        name = request.match_info["name"].strip().lower()
        if name in BUILTIN:
            return bad(400, f"The predefined rule {name} cannot be changed; copy it to a new rule")
        if not NAME_RE.match(name):
            return bad(400, "A rule name is 1-32 letters, digits, blanks, - or _")
        try:
            rule = parse_rule(await request.json())
        except ValueError as e:
            return bad(400, str(e))
        store = console.config.data.setdefault("password_rules", {})
        new = name not in store
        store[name] = rule
        console.config.save()
        console.log_security(user, "setting", f"Password rule {name} {'created' if new else 'changed'}", request)
        return web.json_response({"ok": True})

    async def delete_rule(request):
        user, _ = console.require(request, "password_profiles")
        name = request.match_info["name"].strip().lower()
        store = console.config.data.get("password_rules") or {}
        if name not in store:
            return bad(400 if name in BUILTIN else 404, f"The predefined rule {name} cannot be deleted" if name in BUILTIN else "No such rule")
        users = sorted(n for n, u in console.config.data.get("users", {}).items() if u.get("password_rule") == name)
        if users:
            return bad(409, f"The rule {name} is assigned to {', '.join(users)}. Assign them another rule first.")
        del store[name]
        console.config.save()
        console.log_security(user, "setting", f"Password rule {name} deleted", request)
        return web.json_response({"ok": True})

    async def verify(request):
        """Verify: check a password against a rule (nothing is stored)."""
        console.require(request, "password_profiles")
        body = await request.json()
        all_rules = rules(console.config)
        try:
            rule = parse_rule(body["rule"]) if isinstance(body.get("rule"), dict) else all_rules[str(body.get("name", ""))]
        except KeyError:
            return bad(404, "No such rule")
        except ValueError as e:
            return bad(400, str(e))
        missing = problems(rule, str(body.get("password", "")))
        return web.json_response({"ok": not missing, "missing": missing})

    async def change_expired(request):
        """Change an expired password before logging on."""
        from .common import check_password
        body = await request.json()
        name = str(body.get("user", "")).upper()
        u = console.config.data.get("users", {}).get(name)
        old = str(body.get("old", ""))
        if not u or not check_password(old.upper() if u.get("caseless") else old, u["password"]):
            console.log_security(name or "?", "logon_failed", "Expired password not changed: the user ID or password is not correct", request)
            return bad(401, "The user ID or password is not correct")
        new = str(body.get("new", ""))
        why = check_new(console.config, name, new, True)
        if why:
            return bad(400, why)
        set_password(console.config, name, new)
        console.config.save()
        console.log_security(name, "password", "Expired password changed at logon", request)
        return web.json_response({"ok": True})

    r.add_get("/api/password-rules", get_rules)
    r.add_put("/api/password-rules/{name}", put_rule)
    r.add_delete("/api/password-rules/{name}", delete_rule)
    r.add_post("/api/password-rules/verify", verify)
    r.add_post("/api/password/expired", change_expired)
