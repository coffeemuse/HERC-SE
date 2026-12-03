"""Network Diagnostic Information: the console's network as its host sees it.

After the HMC Operations Guide's task of that name: ping another host, and
show the interfaces, their addresses, the routing table, the ARP cache and
the TCP connections.  Everything is read from Linux's /proc/net, so no
network tool needs to be installed.  Ping runs the host's ping command when
there is one (a fixed count and time-out, the host name checked first);
without one, it times TCP connections to a port instead, and says so.
"""

import asyncio
import fcntl
import ipaddress
import os
import re
import shutil
import socket
import struct
import time

from aiohttp import web

HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)*\.?$")
TCP_STATES = {"01": "ESTABLISHED", "02": "SYN_SENT", "03": "SYN_RECV", "04": "FIN_WAIT1", "05": "FIN_WAIT2",
              "06": "TIME_WAIT", "07": "CLOSE", "08": "CLOSE_WAIT", "09": "LAST_ACK", "0A": "LISTEN", "0B": "CLOSING"}


def _read(path) -> list[str]:
    try:
        with open(path) as f:
            return f.read().splitlines()
    except OSError:
        return []


def _ip4(hexle: str) -> str:
    return socket.inet_ntoa(struct.pack("<I", int(hexle, 16)))


def _ip6(hexs: str) -> str:
    # /proc/net/tcp6 holds four 32-bit words, each in host (little-endian) order
    words = [struct.pack("<I", int(hexs[i:i + 8], 16)) for i in range(0, 32, 8)]
    return str(ipaddress.IPv6Address(b"".join(words)))


def interfaces() -> list[dict]:
    out = []
    for line in _read("/proc/net/dev")[2:]:
        name, _, rest = line.partition(":")
        v = rest.split()
        if len(v) < 16:
            continue
        name = name.strip()
        state = "".join(_read(f"/sys/class/net/{name}/operstate")) or "unknown"
        mac = "".join(_read(f"/sys/class/net/{name}/address"))
        mtu = "".join(_read(f"/sys/class/net/{name}/mtu"))
        out.append({"name": name, "state": state, "mac": mac, "mtu": mtu,
                    "rx_bytes": int(v[0]), "rx_packets": int(v[1]), "rx_errors": int(v[2]),
                    "tx_bytes": int(v[8]), "tx_packets": int(v[9]), "tx_errors": int(v[10])})
    return out


def addresses() -> list[dict]:
    out = []
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _, name in socket.if_nameindex():
            try:
                req = struct.pack("256s", name.encode()[:15])
                addr = socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, req)[20:24])        # SIOCGIFADDR
                mask = socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x891B, req)[20:24])        # SIOCGIFNETMASK
                bits = ipaddress.IPv4Network(f"0.0.0.0/{mask}").prefixlen
                out.append({"interface": name, "family": "IPv4", "address": f"{addr}/{bits}"})
            except OSError:
                pass
    finally:
        s.close()
    for line in _read("/proc/net/if_inet6"):
        v = line.split()
        if len(v) >= 6:
            addr = str(ipaddress.IPv6Address(bytes.fromhex(v[0])))
            out.append({"interface": v[5], "family": "IPv6", "address": f"{addr}/{int(v[2], 16)}"})
    return out


def routes() -> list[dict]:
    out = []
    for line in _read("/proc/net/route")[1:]:
        v = line.split()
        if len(v) < 8:
            continue
        dest, gw, mask = _ip4(v[1]), _ip4(v[2]), _ip4(v[7])
        bits = ipaddress.IPv4Network(f"0.0.0.0/{mask}").prefixlen
        out.append({"destination": "default" if dest == "0.0.0.0" and bits == 0 else f"{dest}/{bits}",
                    "gateway": gw if gw != "0.0.0.0" else "-", "interface": v[0], "metric": int(v[6])})
    return out


def arp() -> list[dict]:
    out = []
    for line in _read("/proc/net/arp")[1:]:
        v = line.split()
        if len(v) >= 6:
            out.append({"address": v[0], "mac": v[3], "interface": v[5],
                        "state": "complete" if int(v[2], 16) & 2 else "incomplete"})
    return out


def tcp() -> list[dict]:
    out = []
    for path, ip in (("/proc/net/tcp", _ip4), ("/proc/net/tcp6", _ip6)):
        for line in _read(path)[1:]:
            v = line.split()
            if len(v) < 4:
                continue
            (la, lp), (ra, rp) = v[1].split(":"), v[2].split(":")
            out.append({"local": f"{ip(la)}:{int(lp, 16)}", "remote": f"{ip(ra)}:{int(rp, 16)}",
                        "state": TCP_STATES.get(v[3], v[3])})
    order = {"LISTEN": 0, "ESTABLISHED": 1}
    return sorted(out, key=lambda r: (order.get(r["state"], 2), r["local"]))


async def ping(host: str, port: int | None) -> dict:
    """Ping a host: the ping command (4 packets), or without one, or with a
    port, 4 timed TCP connections."""
    if not HOST_RE.match(host):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise ValueError("Enter a host name or an IP address")
    binary = shutil.which("ping")
    if binary and port is None:
        proc = await asyncio.create_subprocess_exec(binary, "-c", "4", "-W", "2", "--", host,
                                                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 20)
        except asyncio.TimeoutError:
            proc.kill()
            out = b"ping did not end within 20 seconds"
        return {"method": "ping", "output": out.decode(errors="replace")}
    lines = [] if port else ["The ping command is not installed on this console's host; "
                             "timing TCP connections to port 80 instead.", ""]
    port = port or 80
    ok = 0
    for n in range(4):
        t0 = time.monotonic()
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(host, port), 3)
            ms = (time.monotonic() - t0) * 1000
            w.close()
            ok += 1
            lines.append(f"Connected to {host} port {port}: seq={n + 1} time={ms:.1f} ms")
        except (OSError, asyncio.TimeoutError) as e:
            lines.append(f"No connection to {host} port {port}: seq={n + 1} {type(e).__name__}: {e}".rstrip(": "))
        await asyncio.sleep(0.5)
    lines += ["", f"4 attempts, {ok} connected, {(4 - ok) * 25}% failed"]
    return {"method": "tcp", "output": "\n".join(lines)}


def routes_for(console, r):
    """Routes of the Network Diagnostic Information task on a console."""
    async def info(request):
        console.require(request, "network_diag")
        if not os.path.isdir("/proc/net"):
            return web.json_response({"error": "Network information is available on Linux hosts only"}, status=501)
        return web.json_response({"host": socket.gethostname(), "interfaces": interfaces(), "addresses": addresses(),
                                  "routes": routes(), "arp": arp(), "tcp": tcp()})

    async def do_ping(request):
        user, _ = console.require(request, "network_diag")
        body = await request.json()
        host = str(body.get("host") or "").strip()
        try:
            port = int(body["port"]) if str(body.get("port") or "").strip() else None
            if port is not None and not 1 <= port <= 65535:
                raise ValueError
        except (TypeError, ValueError):
            return web.json_response({"error": "A port is 1-65535"}, status=400)
        try:
            result = await ping(host, port)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        console.log_event(user, f"Network diagnostics: ping {host}" + (f" port {port}" if port else ""))
        return web.json_response(result)

    r.add_get("/api/network-diag", info)
    r.add_post("/api/network-diag/ping", do_ping)
