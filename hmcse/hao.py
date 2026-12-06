"""Automatic Operator: a Hercules extension, with no task in the operations
guides.

Hercules' Automatic Operator (hao) watches every message of an image's log,
operating system console output included, and runs a command when a message
matches a rule's target (a POSIX extended regular expression; $1-$9 in the
command stand for its capturing groups).  Here each rule's command is one of:

  reply     text sent to the operating system (Hercules' "." SCP command,
            or the integrated console's prefix when the image uses one:
            see os_console.py),
  priority  a priority message to the operating system ("!"; ordinary
            input on an integrated console, which has no priority),
  command   a Hercules command (System Programmer and Service only, who can
            enter Hercules commands anyway).

The rules are kept in the image profile ("hao"), so Export/Import Profile
Data and Backup Critical Data keep them; the SE gives them to Hercules when
the image is activated, and again whenever they are changed while it is
active.  Hercules reports each match (HHC00081I), which the image counts.
"""

import re

from aiohttp import web

MAX_RULES = 64          # Hercules' HAO_MAXRULE
MAX_LEN = 200           # under Hercules' HAO_WKLEN (256) with the prefix
ACTIONS = {"reply": ".", "priority": "!", "command": ""}


def check_rules(rules) -> list:
    """The rules of a profile, checked; ValueError says what is wrong."""
    if not isinstance(rules, list):
        raise ValueError("Automatic Operator rules must be a list")
    if len(rules) > MAX_RULES:
        raise ValueError(f"At most {MAX_RULES} Automatic Operator rules")
    out = []
    for n, r in enumerate(rules, 1):
        if not isinstance(r, dict):
            raise ValueError(f"Rule {n} is not readable")
        target, text = str(r.get("target", "")), str(r.get("text", ""))
        action = r.get("action", "reply")
        if action not in ACTIONS:
            raise ValueError(f"Rule {n}: the action must be reply, priority or command")
        if not target.strip() or len(target) > MAX_LEN or "\n" in target:
            raise ValueError(f"Rule {n}: the message to match must be one line of 1-{MAX_LEN} characters")
        if not text.strip() or len(text) > MAX_LEN or "\n" in text:
            raise ValueError(f"Rule {n}: the {'command' if action == 'command' else 'reply'} must be one line of 1-{MAX_LEN} characters")
        try:
            groups = re.compile(target).groups
        except re.error as e:
            raise ValueError(f"Rule {n}: the message to match is not a valid regular expression ({e})")
        used = [int(x) for x in re.findall(r"\$(\d)", text)]
        if any(g > groups or g == 0 for g in used):
            raise ValueError(f"Rule {n}: ${max(used)} names a group the message to match does not have ({groups})")
        if action == "command" and re.match(r"^\s*(herc\s+)?hao\b", text, re.I):
            raise ValueError(f"Rule {n}: a rule cannot change the Automatic Operator")
        out.append({"target": target, "action": action, "text": text.strip() if action == "command" else text,
                    "enabled": bool(r.get("enabled", True)), "description": str(r.get("description", ""))[:64]})
    return out


def _ere_literal(text: str) -> str:
    return "".join("\\" + c if c in ".[]()*+?{}|^$\\" else c for c in text)


def to_posix(target: str, prefix: str = "") -> str:
    """A target for Hercules, which uses POSIX extended expressions (glibc):
    \\w \\s and their capitals work there, \\d and \\D do not, so they become
    [0-9] and [^0-9] (0-9 inside a bracket expression).

    prefix: the command prefix of the image's integrated console.  Hercules
    logs that console's output with the prefix in front ("/ IEE102I ..."),
    and Operating System Messages shows it without, so an anchor (^) also
    takes the prefix and the blanks after it.  Two anchors stay as they are:
    one on a Hercules message ("^HHC..."), which has no prefix, and one the
    prefix already follows ("^/ *IEA101A", as a rule had to be written
    before the SE added it)."""
    literal = _ere_literal(prefix)
    anchor = "^" + literal + " *" if prefix else "^"
    out, i, bracket = [], 0, False
    while i < len(target):
        c = target[i]
        if c == "\\" and i + 1 < len(target):
            nxt = target[i + 1]
            if nxt in "dD":
                out.append(("0-9" if nxt == "d" else "") if bracket else ("[0-9]" if nxt == "d" else "[^0-9]"))
            else:
                out.append(c + nxt)
            i += 2
            continue
        if c == "[" and not bracket:
            bracket = True
        elif c == "]" and bracket and out and out[-1] not in ("[", "[^"):
            bracket = False
        elif c == "^" and not bracket:
            own = prefix and target.startswith(("HHC", prefix, literal), i + 1)
            out.append("^" if own else anchor)
            i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def command(rule: dict, prefix: str = "") -> str:
    """The Hercules command for a rule.  prefix: the command prefix of the
    image's integrated console, which replies go to instead of SCLP; it has
    no priority messages, so a priority message is ordinary input there."""
    if prefix and rule["action"] in ("reply", "priority"):
        return prefix + rule["text"]
    return ACTIONS[rule["action"]] + rule["text"]


class AutomaticOperator:
    def __init__(self, se):
        self.se = se

    def rules(self, name: str) -> list:
        return self.se.config.data["images"].get(name, {}).get("hao", [])

    async def apply(self, img) -> list:
        """Give an active image's Hercules its rules; the errors it reports."""
        if not img.running:
            return []
        errors = []
        prefix = img.os_console["prefix"] if img.os_console else ""     # integrated console (S/370)
        lines = await img.query("hao clear", quiet=0.2, limit=2)
        img.hao_index = []
        for i, rule in enumerate(self.rules(img.name)):
            if not rule.get("enabled", True):
                continue
            out = await img.query(f"hao tgt {to_posix(rule['target'], prefix)}", quiet=0.2, limit=2)
            out += await img.query(f"hao cmd {command(rule, prefix)}", quiet=0.2, limit=2)
            bad = [l for l in out if re.match(r"^HHC\d{5}E", l)]
            if bad:
                errors.append(f"Rule {i + 1}: {bad[0].split(' ', 1)[-1]}")
                await img.query("hao del %d" % len(img.hao_index), quiet=0.2, limit=2)
            else:
                img.hao_index.append(i)
        img.hao_hits = {}
        for e in errors:
            await img._hw("SE0070W", f"Automatic Operator: {e}")
        return errors

    # ------------------------------------------------------------- routes
    def routes(self, r):
        r.add_get("/api/cpcs/{cpc}/images/{image}/hao", self.get)
        r.add_put("/api/cpcs/{cpc}/images/{image}/hao", self.put)

    def info(self, img) -> dict:
        hits = getattr(img, "hao_hits", {})
        index = getattr(img, "hao_index", [])
        counts = {index[k]: v for k, v in hits.items() if k < len(index)}
        return {"image": img.name, "active": img.running,
                "rules": [dict(r, hits=counts.get(i, 0) if img.running else None) for i, r in enumerate(self.rules(img.name))]}

    async def get(self, request):
        self.se.console.require(request, "osmsg")
        return web.json_response(self.info(self.se.image(request)))

    async def put(self, request):
        user, _ = self.se.console.require(request, "automatic_operator")
        img = self.se.image(request)
        try:
            rules = check_rules((await request.json()).get("rules"))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        self.se.config.data["images"][img.name]["hao"] = rules
        self.se.config.save()
        self.se.console.log_event(user, f"Changed the Automatic Operator rules of image {img.name} ({len(rules)} rules)")
        errors = await self.apply(img) if img.running else []
        return web.json_response(dict(self.info(img), errors=errors))
