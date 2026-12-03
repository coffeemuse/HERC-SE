#!/usr/bin/env python3
"""Make a Hercules .ins file for an s390x kernel + initrd (for Load from a file).

usage: make-ubuntu-ins.py DIR KERNEL INITRD [kernel parameters]
"""
import os, struct, sys
d, kernel, initrd = sys.argv[1:4]
parm = " ".join(sys.argv[4:]) or "console=ttysclp0"
size = os.path.getsize(os.path.join(d, initrd))
open(os.path.join(d, "initrd.off"), "wb").write(struct.pack(">Q", 0x02000000))
open(os.path.join(d, "initrd.siz"), "wb").write(struct.pack(">Q", size))
open(os.path.join(d, "parmfile"), "w").write(parm + "\n")
with open(os.path.join(d, "boot.ins"), "w") as f:
    f.write(f"{kernel} 0x00000000\n{initrd} 0x02000000\nparmfile 0x00010480\n"
            "initrd.off 0x00010408\ninitrd.siz 0x00010410\n")
print(os.path.join(d, "boot.ins"))
