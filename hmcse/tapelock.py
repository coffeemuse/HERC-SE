"""Serially shared tape: a tape file is used by one partition at a time.

On a real machine a tape drive on a shared channel is assigned to one
partition at a time.  Hercules' ASSIGN works only inside one process, and two
Hercules processes that open the same tape file damage it, so the SE keeps the
rule itself: a tape file that one image's tape drive holds is not given to
another.  Hercules clears a drive's file name when the tape is unloaded (by
Mount Media, or by the operating system rewinding and unloading it), so the
SE asks each active image which files its tape drives hold now.

* Activation, and Configure Channel Path On, attach a tape drive whose file
  another image holds with no tape mounted (SE0084W).  In IOCP Mode the
  device map gives every partition of a shared tape channel the same file:
  the first partition activated gets it, and the others can mount it once it
  is unloaded there.
* Mount Media refuses a tape file another image holds, and names it.

The SE holds a lock while it checks and attaches, so two activations cannot
both take the same file.
"""
import asyncio
import os

from .media import device_class, parse_devlist, profile_devices


def norm(path: str) -> str:
    return os.path.realpath(path) if path else ""


class TapeLock:
    def __init__(self, se):
        self.se = se
        self.lock = asyncio.Lock()

    async def held(self, skip=None) -> dict:
        """realpath -> (image, devnum) for the tape files the active images'
        drives hold now.  skip: an image name to leave out."""
        out = {}
        imgs = []
        for name, img in self.se.images.items():
            if name == skip or not img.running or img.state == "deactivating":
                continue
            tapes = {d["devnum"] for d in self.se.image_devices(name) if device_class(d["type"]) == "tape"}
            if tapes:
                imgs.append((name, img, tapes))

        async def one(name, img, tapes):
            try:
                live = [d for d in parse_devlist(await img.query("devlist")) if d["devnum"] in tapes]
            except Exception:       # noqa: BLE001 - fall back on what the SE attached
                live = None
            if live is None or not live:
                files = self.se.device_files(name)
                live = [{"devnum": n, "file": files.get(n, "")} for n in tapes]
            return [(norm(d["file"]), name, d["devnum"]) for d in live if d["file"]]

        for rows in await asyncio.gather(*(one(*i) for i in imgs)):
            for path, name, devnum in rows:
                out.setdefault(path, (name, devnum))
        return out

    async def holder(self, path: str, img_name: str, devnum: str):
        """Who else holds a tape file: (image, devnum), or None."""
        h = (await self.held()).get(norm(path))
        if h and h != (img_name, devnum):
            return h
        return None

    async def activation_lines(self, name: str, lines: list) -> tuple[list, list, dict]:
        """An image's device statements with the tape files other images hold
        (or that one of its own drives already names) replaced by no tape.
        Returns the lines, the problems (SE0084W) and devnum -> "" for the
        drives attached empty."""
        tapes = [d for d in profile_devices(lines) if device_class(d["type"]) == "tape" and d["file"]]
        if not tapes:
            return lines, [], {}
        held = await self.held(skip=name)
        empty, problems, mine = {}, [], {}
        for d in tapes:
            p = norm(d["file"])
            if p in held:
                other, odev = held[p]
                problems.append(f"Tape device {d['devnum']}: {os.path.basename(d['file'])} is mounted on {other} {odev}; "
                                f"the device is attached with no tape. Mount it with Mount Media once {other} unloads it")
                empty[d["devnum"]] = ""
            elif p in mine:
                problems.append(f"Tape device {d['devnum']}: {os.path.basename(d['file'])} is already on device {mine[p]}; "
                                "the device is attached with no tape")
                empty[d["devnum"]] = ""
            else:
                mine[p] = d["devnum"]
        if not empty:
            return lines, [], {}
        out = []
        for line in lines:
            parts = line.split()
            if len(parts) > 2 and parts[0].upper().zfill(4) in empty and parts[2].startswith("/"):
                line = " ".join([parts[0], parts[1], "*", *parts[3:]])
            out.append(line)
        return out, problems, empty
