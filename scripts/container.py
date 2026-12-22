"""Initialize the persistent mount, then leave root before loading platform code."""

import os
import sys

if os.getuid() == 0:
    os.chown("/app/storage", 10001, 10001)
    os.setgroups([])
    os.setgid(10001)
    os.setuid(10001)
os.execv(sys.executable, [sys.executable, "run.py"])
