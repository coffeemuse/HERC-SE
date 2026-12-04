"""Shared OSA-Express ports: an OSD or OSE channel that more than one
partition can use (IOCP Mode: CHPID ... SHARED,TYPE=OSD or OSE).

On a real CPC the partitions sharing an OSA channel share its port: each
reaches the LAN through it, and the card passes traffic between them without
it leaving the card.  Each partition here is its own Hercules process, with
its own host interface (a tap, or for a layer-3 QDIO interface a tun), so the
SE joins them on the host:

* each partition's QETH interface gets a fixed name, hso<cpc><css><chpid><mif>
  (the SE writes it into the device statement as ifname), and the host
  options of the statement (ipaddr, netmask, hwaddr) move to the port; an
  LCS card's tap is named by Hercules (a named one, -x, rules out the MAC
  address and OAT options), and the SE finds the name in HHC00901I;
* the port is a Linux bridge, hsb<cpc><css><chpid>, made while at least one
  sharing partition is active with the channel online, and removed after;
* a tap (layer 2: LCS, and QETH when the guest chooses layer 2) joins the
  bridge; a tun (QETH layer 3) cannot, so the SE routes the IP addresses the
  guest registers on the card to it, and answers ARP for them on the bridge
  (with IP forwarding on in the host, as a router between the two);
* the port's own settings (Shared port settings): the host's IP address on
  the bridge, and a host interface to join to it as the uplink to a LAN;
* an OSE channel has one OSA/SF configuration (OAT) for all its partitions,
  as an OSA-ICC channel does (osa.py).

Changing the host's network needs the CAP_NET_ADMIN capability (the
container gives it to the SE as an ambient capability; the SE drops it for
the Hercules processes it starts).  Without it the interfaces are left as
they are, unconnected, and the SE says so (SE0083W).
"""

import asyncio
import hashlib
import ipaddress
import os
import re

from .media import IP_RE, LCS_OPTS, lcs_options, option

SHARED_TYPES = ("OSD", "OSE")
QETH_HOST_OPTS = {"ifname", "ipaddr", "netmask", "ipaddr6", "hwaddr"}
IFF_TUN, IFF_TAP = 0x0001, 0x0002
INTERVAL = 2.0
IFNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,14}$")


def has_net_admin() -> bool:
    """Whether this process may change the host's network (CAP_NET_ADMIN)."""
    try:
        for line in open("/proc/self/status"):
            if line.startswith("CapEff:"):
                return bool(int(line.split()[1], 16) & (1 << 12))
    except (OSError, ValueError):
        pass
    return False


def sysfs(name: str, item: str) -> str:
    try:
        with open(f"/sys/class/net/{name}/{item}") as f:
            return f.read().strip()
    except OSError:
        return ""


def exists(name: str) -> bool:
    return bool(name) and os.path.isdir(f"/sys/class/net/{name}")


def master(name: str) -> str:
    try:
        return os.path.basename(os.readlink(f"/sys/class/net/{name}/master"))
    except OSError:
        return ""


def kind(name: str) -> str:
    """tap, tun or "" (not a tun/tap interface)."""
    flags = sysfs(name, "tun_flags")
    if not flags:
        return ""
    v = int(flags, 16)
    return "tap" if v & IFF_TAP else "tun" if v & IFF_TUN else ""


def check_cidr(text: str) -> str:
    """'' if text is empty or an IPv4 address with prefix length (a.b.c.d/n), else why not."""
    if not text:
        return ""
    try:
        i = ipaddress.IPv4Interface(text)
    except ValueError:
        return f"{text} is not an IPv4 address with a prefix length, such as 192.168.200.1/24"
    if "/" not in text or i.ip in (i.network.network_address, i.network.broadcast_address) and i.network.prefixlen < 31:
        return f"{text}: give the host's own address and the prefix length, such as 192.168.200.1/24"
    return ""


class OsaPorts:
    """The SE's shared OSD and OSE ports."""

    def __init__(self, se):
        self.se = se
        self.task = None
        self.kick = asyncio.Event()
        self.rlock = asyncio.Lock()
        self.state = {}            # key -> what reconcile last found (status())
        self.routes = {}           # tun name -> set of guest IP addresses routed to it
        self.uplinks = {}          # bridge -> uplink joined to it
        self.warned = {}           # key -> problems already sent to the Hardware Messages
        self._orig = {}            # (image, first devnum) -> the host options member_lines took out

    # ------------------------------------------------------------ the channel
    def tag(self) -> str:
        return hashlib.sha1(str(self.se.cpc.get("name", "")).encode()).hexdigest()[:4]

    def channels(self) -> list:
        """Every shared OSD and OSE channel of the active IOCDS."""
        cfg = self.se.io_config.active()
        if cfg is None:
            return []
        out = []
        for key, c in sorted(cfg["chpids"].items()):
            if c["type"] in SHARED_TYPES:
                sh = self._share(cfg, c)
                if sh:
                    out.append(sh)
        return out

    def share(self, name, chpid):
        """The shared OSD or OSE channel an image's channel path is, or None:
        {key, css, chpid, type, parts {partition: MIF ID}, bridge, taps
        {partition: interface}}."""
        cfg = self.se.io_config.active()
        if cfg is None or name not in cfg["partitions"] or not chpid:
            return None
        css = cfg["partitions"][name]["css"]
        c = cfg["chpids"].get(f"{css}.{str(chpid).upper()}")
        if not c or c["type"] not in SHARED_TYPES:
            return None
        sh = self._share(cfg, c)
        return sh if sh and name in sh["parts"] else None

    def _share(self, cfg, c):
        css = c["css"]
        names = sorted(n for n in set(c["access"]) | set(c["candidate"]) if cfg["partitions"].get(n, {}).get("css") == css)
        if len(names) < 2:
            return None
        parts = {}
        for n in names:
            mif = cfg["partitions"][n].get("mif")
            parts[n] = int(mif, 16) if mif else self.se.osa.osc.lparnum(n)
        t = self.tag()
        base = f"{t}{css:x}{c['chpid'].lower()}"
        return {"key": f"{css}.{c['chpid']}", "css": css, "chpid": c["chpid"], "type": c["type"], "parts": parts,
                "bridge": f"hsb{base}", "taps": {n: f"hso{base}{m:02x}" for n, m in parts.items()}}

    def iface(self, sh, name, img=None) -> str:
        """The host interface of a partition on the port: the name the SE
        gives a QETH device, or the tap Hercules opened for an LCS card."""
        if sh["type"] == "OSD":
            return sh["taps"][name]
        img = img or self.se.images.get(name)
        if img is None or not img.running:
            return ""
        for d in self.se.image_devices(name):
            if d["chpid"] == sh["chpid"] and d["devnum"] in img.ifaces:
                return img.ifaces[d["devnum"]]
        return ""

    def settings(self, key) -> dict:
        return self.se.config.data.setdefault("osa_shared", {}).setdefault(key, {})

    def host_ip(self, sh) -> str:
        """The port's host address (a.b.c.d/n): Shared port settings, else the
        first host address a member's device statement gives (QETH ipaddr
        and netmask, as Hercules would have put on its own interface)."""
        st = self.se.config.data.get("osa_shared", {}).get(sh["key"], {})
        if "ip" in st:
            return st["ip"]
        for n in sh["parts"]:
            for d in self.se.image_devices(n) if n in self.se.images else []:
                if d["chpid"] == sh["chpid"] and d["type"].upper() == "QETH":
                    o = self._orig.get((n, d["devnum"]), {})
                    ip, mask = o.get("ipaddr", ""), o.get("netmask", "")
                    if ip and IP_RE.match(ip.split("/")[0]):
                        try:
                            return str(ipaddress.IPv4Interface(ip if "/" in ip else f"{ip}/{mask or '255.255.255.0'}"))
                        except ValueError:
                            pass
                    break
        return ""

    # --------------------------------------------------- device statements
    def member_lines(self, name, lines: list) -> list:
        """An image's device statements, with the OSA statements of its
        shared OSD and OSE channels changed for the shared port: the
        interface name the SE gives the partition, no host address (the port
        has it), the partition's own MAC address and OAT file."""
        cfg = self.se.io_config.active()
        if cfg is None or name not in cfg["partitions"]:
            return lines
        css = cfg["partitions"][name]["css"]
        chpid_of = {d["devnum"]: d["partitions"][name] for d in cfg["devices"] if name in d["partitions"]}
        out = []
        for line in lines:
            parts = line.split()
            if len(parts) < 2 or parts[1].upper() not in ("QETH", "LCS"):
                out.append(line)
                continue
            first = parts[0].split(".")[0].split("-")[0].upper().zfill(4)
            sh = self.share(name, chpid_of.get(first, ""))
            if not sh:
                out.append(line)
                continue
            args = parts[2:]
            st = self.settings(sh["key"])
            mac = st.get("macs", {}).get(name, "")
            oat = st.get("oats", {}).get(name, "")
            if parts[1].upper() == "QETH":
                low = [a.lower() for a in args]
                kept, keep_orig, i = [], {}, 0
                while i < len(args):
                    if low[i] in QETH_HOST_OPTS and i + 1 < len(args):
                        keep_orig[low[i]] = args[i + 1]
                        i += 2
                        continue
                    kept.append(args[i])
                    i += 1
                kept += ["ifname", sh["taps"][name]] + (["hwaddr", mac] if mac else [])
            else:
                # Hercules names an LCS card's tap itself: a named one (-x) is
                # "preconfigured", which rules out the MAC address and OAT
                # options.  The SE finds the name in HHC00901I.
                o = lcs_options(args)
                keep_orig = {"ip": o.get("ip", ""), "mac": o.get("mac", ""), "oat": o.get("oat", "")}
                drop = {"if", "mac"} | ({"oat"} if oat else set())
                kept, i = [], 0
                while i < len(args):
                    a = args[i]
                    if a in LCS_OPTS and i + 1 < len(args):
                        if LCS_OPTS[a] not in drop:
                            kept += [a, args[i + 1]]
                        i += 2
                        continue
                    if a.startswith("-") or not (mac or oat or o.get("oat")):
                        kept.append(a)    # a positional operand is the guest's IP address, not with -m or -o
                    i += 1
                kept += (["-m", mac] if mac else []) + (["-o", oat] if oat else [])
            self._orig[(name, first)] = keep_orig
            out.append(" ".join(parts[:2] + kept))
        return out

    # ------------------------------------------------------------- the host
    async def ip(self, *args):
        try:
            proc = await asyncio.create_subprocess_exec("ip", *args, stdin=asyncio.subprocess.DEVNULL,
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, _ = await asyncio.wait_for(proc.communicate(), 10)
            return proc.returncode, out.decode(errors="replace").strip()
        except (OSError, asyncio.TimeoutError) as e:
            return 127, str(e)

    async def addresses(self, name) -> list:
        rc, out = await self.ip("-o", "-4", "addr", "show", "dev", name)
        return re.findall(r"inet (\S+)", out) if rc == 0 else []

    @staticmethod
    def forwarding() -> bool:
        try:
            return open("/proc/sys/net/ipv4/ip_forward").read().strip() == "1"
        except OSError:
            return False

    def members(self, sh) -> dict:
        """name -> image of the sharing partitions whose port is in use: the
        image active, the channel online and the port enabled in it."""
        out = {}
        for n in sh["parts"]:
            img = self.se.images.get(n)
            if img is not None and img.running and sh["chpid"] not in img.offline_chpids \
                    and sh["chpid"] not in getattr(img, "osa_disabled", set()):
                out[n] = img
        return out

    async def registered(self, img, sh) -> list:
        devs = [d for d in self.se.image_devices(img.name) if d["chpid"] == sh["chpid"] and d["type"].upper() == "QETH"]
        if not devs:
            return []
        try:
            lines = await img.query(f"qeth addr {devs[0]['devnum']}")
        except Exception:
            return []
        return [m.group(1) for line in lines for m in [re.search(r"registered IP address (\d+\.\d+\.\d+\.\d+)", line)] if m]

    async def reconcile(self):
        """Make the host's bridges, and the interfaces on them, what the
        shared channels and their partitions' states call for.  One at a
        time: the loop and a Shared port settings window can both ask."""
        async with self.rlock:
            await self._reconcile()

    async def _reconcile(self):
        chans = self.channels()
        wanted = {sh["bridge"] for sh in chans}
        can = has_net_admin()
        seen = {}
        for sh in chans:
            mem = self.members(sh)
            br = sh["bridge"]
            st = self.settings(sh["key"]) if sh["key"] in self.se.config.data.get("osa_shared", {}) else {}
            problems, rows = [], []
            if not mem:
                if exists(br) and can:
                    await self.teardown(br)
                self.warned.pop(sh["key"], None)
                seen[sh["key"]] = {"bridge": br, "up": False, "problems": [], "ip": self.host_ip(sh),
                                   "rows": [dict(self.absent(sh, n), partition=n, mif=f"{m:X}", iface="", layer="", ips=[])
                                            for n, m in sorted(sh["parts"].items())], "uplink": st.get("uplink", "")}
                continue
            if not can:
                problems.append("The console cannot change the host's network (it needs the CAP_NET_ADMIN capability), "
                                "so the partitions' interfaces are not joined: each partition has its own, unconnected.")
            else:
                if not exists(br):
                    rc, out = await self.ip("link", "add", br, "type", "bridge")
                    if rc:
                        problems.append(f"The bridge {br} could not be made: {out}")
                if exists(br):
                    if sysfs(br, "operstate") == "down" or not int(sysfs(br, "flags") or "0", 16) & 1:
                        await self.ip("link", "set", br, "up")
                    want = self.host_ip(sh)
                    have = await self.addresses(br)
                    if (want and have != [want]) or (not want and have):
                        await self.ip("addr", "flush", "dev", br)
                        if want:
                            rc, out = await self.ip("addr", "add", want, "dev", br)
                            if rc:
                                problems.append(f"The port's host address {want} could not be set: {out}")
                    problems += await self.uplink(br, st.get("uplink", ""))
            l3 = False
            for n in sorted(sh["parts"]):
                tap = self.iface(sh, n, mem.get(n)) if n in mem else (sh["taps"][n] if sh["type"] == "OSD" else "")
                row = {"partition": n, "mif": f"{sh['parts'][n]:X}", "iface": tap, "state": "", "layer": "", "ips": []}
                if n not in mem:
                    row.update(self.absent(sh, n))
                    rows.append(row)
                    continue
                k = kind(tap)
                if not k:
                    row["state"] = "Not started" if sh["type"] == "OSD" else "No interface"
                    rows.append(row)
                    continue
                row["layer"] = "2" if k == "tap" else "3"
                if k == "tap":
                    # Hercules brings it up and down as the guest starts and stops the LAN
                    if can and exists(br) and master(tap) != br:
                        rc, out = await self.ip("link", "set", tap, "master", br)
                        if rc:
                            problems.append(f"The interface {tap} of {n} could not join the port: {out}")
                    if can and master(tap) == br:
                        # LCS routes the guest's addresses to its own tap; on a
                        # bridge port they would not resolve: the port has them
                        rc, out = await self.ip("-4", "route", "show", "dev", tap)
                        for r in out.splitlines() if rc == 0 else []:
                            await self.ip("route", "del", *r.split(), "dev", tap)
                    row["state"] = "Joined" if master(tap) == br else "Not joined"
                else:
                    l3 = True
                    ips = await self.registered(mem[n], sh)
                    row["ips"] = ips
                    if can:
                        await self.route(br, tap, ips)
                    row["state"] = "Routed" if can else "Not routed"
                rows.append(row)
            if l3 and not self.forwarding():
                problems.append("IP forwarding is off on this host, so layer-3 (tun) partitions are reached only from "
                                "the host, not from the other partitions or the uplink (set net.ipv4.ip_forward=1).")
            seen[sh["key"]] = {"bridge": br, "up": exists(br), "problems": problems, "rows": rows,
                               "ip": self.host_ip(sh), "uplink": st.get("uplink", "")}
            new = [p for p in problems if p not in self.warned.get(sh["key"], [])]
            for p in new:
                for img in mem.values():
                    await img._hw("SE0083W", f"Shared OSA port of channel {sh['chpid']}: {p}")
            self.warned[sh["key"]] = problems
        # bridges of channels no longer shared (another IOCDS)
        if can:
            prefix = f"hsb{self.tag()}"
            try:
                names = os.listdir("/sys/class/net")
            except OSError:
                names = []
            for name in names:
                if name.startswith(prefix) and name not in wanted:
                    await self.teardown(name)
        self.state = seen

    def absent(self, sh, n) -> dict:
        img = self.se.images.get(n)
        return {"state": "Not activated" if img is None or not img.running else
                         "Channel offline" if sh["chpid"] in img.offline_chpids else "Port disabled"}

    async def uplink(self, br, want) -> list:
        have = self.uplinks.get(br, "")
        if have and have != want and master(have) == br:
            await self.ip("link", "set", have, "nomaster")
        self.uplinks.pop(br, None)
        if not want:
            return []
        if not exists(want):
            return [f"The uplink interface {want} does not exist on this host."]
        if master(want) not in ("", br):
            return [f"The uplink interface {want} is already joined to {master(want)}."]
        if master(want) != br:
            rc, out = await self.ip("link", "set", want, "master", br)
            if rc:
                return [f"The uplink interface {want} could not join the port: {out}"]
            await self.ip("link", "set", want, "up")
        self.uplinks[br] = want
        return []

    async def route(self, br, tun, ips):
        have = self.routes.get(tun, set())
        for ip in have - set(ips):
            await self.ip("route", "del", f"{ip}/32", "dev", tun)
            await self.ip("neigh", "del", "proxy", ip, "dev", br)
        if sysfs(tun, "operstate") == "down" and not int(sysfs(tun, "flags") or "0", 16) & 1:
            return
        for ip in ips:
            await self.ip("route", "replace", f"{ip}/32", "dev", tun)
            # layer-2 partitions and the uplink ask for it by ARP on the bridge
            await self.ip("neigh", "replace", "proxy", ip, "dev", br)
        self.routes[tun] = set(ips)

    async def teardown(self, br):
        up = self.uplinks.pop(br, "")
        if up and master(up) == br:
            await self.ip("link", "set", up, "nomaster")
        await self.ip("link", "del", br)

    # ------------------------------------------------------------ the loop
    def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self._loop())

    def poke(self):
        self.kick.set()

    async def _loop(self):
        while True:
            try:
                await self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception as e:      # keep the loop alive; say why once
                print(f"Shared OSA ports: {e!r}", flush=True)
            self.kick.clear()
            try:
                await asyncio.wait_for(self.kick.wait(), INTERVAL)
            except asyncio.TimeoutError:
                pass

    async def stop(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except BaseException:
                pass
            self.task = None
        if has_net_admin():
            for sh in self.channels():
                if exists(sh["bridge"]):
                    await self.teardown(sh["bridge"])

    # ------------------------------------------------------------ the views
    async def status(self, sh) -> dict:
        """Shared port settings: the port, its settings and each partition."""
        await self.reconcile()
        st = self.state.get(sh["key"], {})
        sets = self.se.config.data.get("osa_shared", {}).get(sh["key"], {})
        return {"key": sh["key"], "css": sh["css"], "chpid": sh["chpid"], "type": sh["type"], "bridge": sh["bridge"],
                "up": st.get("up", False), "ip": self.host_ip(sh), "ip_set": "ip" in sets, "uplink": sets.get("uplink", ""),
                "rows": st.get("rows", []), "problems": st.get("problems", []), "net_admin": has_net_admin(),
                "forwarding": self.forwarding(), "stats": {k: sysfs(sh["bridge"], f"statistics/{k}") or None
                                                           for k in ("rx_packets", "tx_packets", "rx_bytes", "tx_bytes")}}

    def set_settings(self, sh, ip=None, uplink=None):
        """Change the port's host address and uplink (a ValueError says what is wrong)."""
        st = self.settings(sh["key"])
        if ip is not None:
            ip = str(ip).strip()
            err = check_cidr(ip)
            if err:
                raise ValueError(err)
            st["ip"] = str(ipaddress.IPv4Interface(ip)) if ip else ""
        if uplink is not None:
            uplink = str(uplink).strip()
            if uplink and not IFNAME_RE.match(uplink):
                raise ValueError(f"{uplink} is not an interface name")
            if uplink.startswith(("hso", "hsb")):
                raise ValueError("The uplink is a host interface outside the console's own (hso, hsb) interfaces")
            if uplink and uplink == self.default_route_iface():
                raise ValueError(f"{uplink} carries this host's default route; joining it to the port would cut the host "
                                 "off. Use a second interface (or a veth or macvlan made for this).")
            st["uplink"] = uplink
        self.se.config.save()
        self.poke()

    @staticmethod
    def default_route_iface() -> str:
        try:
            for line in open("/proc/net/route").read().splitlines()[1:]:
                f = line.split()
                if len(f) > 2 and f[1] == "00000000":
                    return f[0]
        except OSError:
            pass
        return ""
