#!/usr/bin/env python3
"""One-shot setup of the test containers, run by the "setup" service.

For each SE in SES ("se1=NAME:TYPE:MODEL:SERIAL,..."; a blank name is the
serial number, as in setup): first-run setup with the key from
its console log (/setup/<name>/console.log), and a test image profile LINUX01
(created as SYSPROG).  Then the HMC: first-run setup, and an object definition
for each SE (added as ACSADMIN).  Setup creates the guides' default user IDs:
OPERATOR, ADVANCED, SYSPROG, ACSADMIN (PASSWORD) and SERVICE (SERVMODE), or
all with DEFAULT_PASSWORD when that is set.
Consoles that are already set up are left as they are, so this can run again.
"""
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar

PASSWORD = os.environ.get("DEFAULT_PASSWORD", "")      # blank: the guides' defaults


def pw(user):
    return PASSWORD or ("SERVMODE" if user == "SERVICE" else "PASSWORD")


def se_entry(x):
    """"se1=NAME:TYPE:MODEL:SERIAL" (the last three optional) as (host, cpc dict).
    Serials shorter than six hex digits are padded with leading zeros."""
    host, _, spec = x.partition("=")
    name, type_, model, serial = (spec.split(":") + ["", "", "", ""])[:4]
    return host.strip(), {"name": name.strip().upper(), "type": type_.strip() or "2964",
                          "model": model.strip() or "N30", "serial": serial.strip().upper().zfill(6) if serial.strip() else ""}


SES = [se_entry(x) for x in os.environ.get("SES", "se1=CPC1").split(",") if x.strip()]
HMC = os.environ.get("HMC_NAME", "hmc")
GUEST = "/opt/guest/ubuntu/boot.ins"


def say(*a):
    print("autosetup:", *a, flush=True)


class Client:
    def __init__(self, base):
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def call(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with self.opener.open(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    def wait(self):
        for _ in range(120):
            try:
                return self.call("GET", "/api/session")[1]
            except OSError:
                time.sleep(1)
        sys.exit(f"autosetup: {self.base} did not answer")


def setup_key(name):
    """The latest setup key printed in a console's log."""
    for _ in range(30):
        try:
            keys = re.findall(r"setup key\s+([0-9A-F]{8})", open(f"/setup/{name}/console.log").read())
            if keys:
                return keys[-1]
        except FileNotFoundError:
            pass
        time.sleep(1)
    sys.exit(f"autosetup: no setup key in /setup/{name}/console.log")


def osc(se, host, cpc):
    """An OSA-ICC configuration for LINUX01's channel 07: the SE listens for
    TN3270E clients on its container address, port 3270 (published by
    compose.yaml), with sessions for LU names LNXCONS (0700, operator
    console), LNXTERM (0701) and LNXPRT (0702, printer)."""
    path = f"/api/cpcs/{cpc}/images/LINUX01/osa/07"
    st, cfg = se.call("GET", path + "/config")
    if st != 200 or cfg.get("active"):
        return
    server = {"ports": {"0": {"name": "OSC_PORT_0", "host_ip": socket.gethostbyname(host), "port": 3270,
                              "subnet": "255.255.0.0", "frame": "DIX", "mtu": 1492}}, "gateway": "0.0.0.0"}
    sessions = [{"index": 1, "css": 0, "iid": 1, "device": "0700", "lu": "LNXCONS", "type": 2, "dhd": 60},
                {"index": 2, "css": 0, "iid": 1, "device": "0701", "lu": "LNXTERM", "type": 1},
                {"index": 3, "css": 0, "iid": 1, "device": "0702", "lu": "LNXPRT", "type": 3}]
    st, r = se.call("PUT", path + "/config", {"server": server, "sessions": sessions, "validate": True})
    if st == 200 and r.get("ok"):
        st, r = se.call("POST", "/api/cpcs/{}/images/LINUX01/actions/osa_activate".format(cpc), {"chpid": "07"})
    say(f"{host}: OSA-ICC configuration of LINUX01 channel 07", "activated" if st == 200 and "errors" in r
        else f"not activated: {r.get('messages') or r}")


def osc3215(se, host, cpc):
    """An OSA-ICC 3215 configuration for LINUX01's channel 0D (3215s 0D00 and
    0D01): the SE listens for telnet clients on port 3215 (published by
    compose.yaml), session names TPFCON (0D00) and TPFCON2 (0D01)."""
    path = f"/api/cpcs/{cpc}/images/LINUX01/osa/0D"
    st, cfg = se.call("GET", path + "/config")
    if st != 200 or cfg.get("active"):
        return
    server = {"name": "OSC3215", "host_ip": socket.gethostbyname(host), "port": 3215, "gateway": "0.0.0.0",
              "subnet": "255.255.0.0", "frame": "DIX", "mtu": 576, "reconnect": 180, "noop": 180}
    sessions = [{"index": 1, "css": 0, "iid": 1, "device": "0D00", "name": "TPFCON", "attn": 3},
                {"index": 2, "css": 0, "iid": 1, "device": "0D01", "name": "TPFCON2", "attn": 3}]
    st, r = se.call("PUT", path + "/config", {"server": server, "sessions": sessions, "validate": True})
    if st == 200 and r.get("ok"):
        st, r = se.call("POST", "/api/cpcs/{}/images/LINUX01/actions/osa_activate".format(cpc), {"chpid": "0D"})
    say(f"{host}: OSA-ICC 3215 configuration of LINUX01 channel 0D", "activated" if st == 200 and "errors" in r
        else f"not activated: {r.get('messages') or r}")


tokens, names = {}, {}
for host, spec in SES:
    se = Client(f"http://{host}:9950")
    new = not se.wait()["configured"]
    if new:
        st, r = se.call("POST", "/api/setup", {"setup_key": setup_key(host), "cpc": spec, "password": PASSWORD})
        if st != 200:
            sys.exit(f"autosetup: {host}: {r}")
    saved = json.load(open(f"/setup/{host}/se_config.json"))
    tokens[host], cpc = saved["api_token"], saved["cpc"]["name"]
    names[host] = cpc
    if new:
        say(f"{host}: Support Element set up for CPC {cpc} ({saved['cpc']['type']}-{saved['cpc']['model']}, "
            f"serial {saved['cpc']['serial']})")
    st, r = se.call("POST", "/api/logon", {"user": "SYSPROG", "password": pw("SYSPROG")})
    if st != 200:
        say(f"{host}: cannot log on as SYSPROG to create LINUX01: {r}")
    if st == 200 and se.call("GET", f"/api/cpcs/{cpc}/images/LINUX01/profile")[0] != 200:
        prof = {"description": "Ubuntu 20.04 installer (test)", "archmode": "z/Arch", "mainsize": 1024, "numcpu": 2,
                # two OSA channels: a QDIO one (QETH, channel type OSD) for the
                # installer's network, whose tap interface has 192.168.200.1 at
                # the container end, and a non-QDIO one (LCS, channel type OSE)
                # with guest address 192.168.201.2, for OSA/SF and its OAT; and
                # 3270 devices 0700-0701 and a 3287 printer 0702 on channel 07,
                # an OSC (OSA-ICC) channel; and 3215s 0D00-0D01 on channel 0D,
                # an OSC channel in 3215 mode (named in osc3215)
                "devices": ["0009 3215", "0700.2 3270", "0702 3287", "0FFF SYSG", "0D00.2 3215",
                            "0400.3 QETH chpid F0 ifname qeth0 ipaddr 192.168.200.1 netmask 255.255.255.0",
                            "0E20.2 LCS -n /dev/net/tun 192.168.201.2"],
                "osc3215": ["0D"], "console_ascii": "0009",
                "load": {"address": GUEST if os.path.exists(GUEST) else "", "loadparm": "", "parm": "", "clear": True}}
        st, r = se.call("PUT", f"/api/cpcs/{cpc}/images/LINUX01/profile", prof)
        say(f"{host}: image profile LINUX01", "created" if st == 200 else f"not created: {r}")
    if st == 200:
        osc(se, host, cpc)
        osc3215(se, host, cpc)

hmc = Client(f"http://{HMC}:9960")
if not hmc.wait()["configured"]:
    st, r = hmc.call("POST", "/api/setup", {"setup_key": setup_key(HMC), "console_name": "HMC1", "password": PASSWORD})
    if st != 200:
        sys.exit(f"autosetup: hmc: {r}")
    say("hmc: Hardware Management Console set up")
st, r = hmc.call("POST", "/api/logon", {"user": "ACSADMIN", "password": pw("ACSADMIN")})
if st != 200:
    sys.exit(f"autosetup: cannot log on to the HMC as ACSADMIN: {r}")
defined = {d["url"] for d in hmc.call("GET", "/api/se-definitions")[1]}
for host, _ in SES:
    cpc = names[host]
    url = f"http://{host}:9950"
    if url in defined:
        continue
    st, r = hmc.call("POST", "/api/se-definitions", {"url": url, "token": tokens[host], "name": cpc})
    say(f"hmc: object definition for {cpc}", "added" if st == 200 else f"failed: {r}")

# The HMC's Shared DASD Server (Hercules extension): volume SHR100 as device
# 0C00 of LINUX01 on both CPCs, which get it when they are next activated.
st, r = hmc.call("POST", "/api/logon", {"user": "SYSPROG", "password": pw("SYSPROG")})
if st == 200:
    for _ in range(50):
        cpcs = hmc.call("GET", "/api/cpcs")[1]
        if len([c for c in cpcs if c.get("se", {}).get("reachable")]) == len(SES):
            break
        time.sleep(0.3)
    st, r = hmc.call("GET", "/api/shared-dasd")
    if st == 200 and not r["devices"]:
        if not any(v["name"] == "shr100.cckd" for v in r["volumes"]):
            st, r = hmc.call("POST", "/api/shared-dasd/volumes", {"name": "shr100.cckd", "devtype": "3390", "model": "3", "volser": "SHR100"})
            say("hmc: shared volume SHR100", "created" if st == 200 else f"not created: {r}")
        st, r = hmc.call("PUT", "/api/shared-dasd", {"autostart": True, "devices": [
            {"devnum": "0C00", "type": "3390", "file": "shr100.cckd", "description": "Shared by both CPCs",
             "partitions": [f"{names[host]}.LINUX01" for host, _ in SES]}]})
        if st == 200:
            st, r = hmc.call("POST", "/api/shared-dasd/start")
        say("hmc: Shared DASD Server with device 0C00 for LINUX01 of each CPC", "started" if st == 200 else f"not started: {r}")
say("done. Log on as SYSPROG or OPERATOR to operate, ACSADMIN for users and definitions.")
