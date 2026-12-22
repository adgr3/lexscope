"""Renames that survive a short Windows file lock.

On Windows a directory cannot be renamed while any program has a file in it open. The
antivirus and the search indexer open every newly written file for a moment, so the
rename right after a large install step failed with "[WinError 5] Odmowa dostępu" and
passed on the next run. Elsewhere this is os.replace."""

import os
import time

WAIT_FILE, WAIT_DIR = 10.0, 60.0  # seconds; a directory holds files of up to 2 GB
BUSY = (5, 32, 33)  # access denied, sharing violation, lock violation


def replace(src, dst, windows=None, sleep=time.sleep, clock=time.monotonic):
    if not (os.name == "nt" if windows is None else windows):
        return os.replace(src, dst)
    end = clock() + (WAIT_DIR if os.path.isdir(src) else WAIT_FILE)
    pause = 0.05
    while True:
        try:
            return os.replace(src, dst)
        except PermissionError as e:
            if getattr(e, "winerror", None) not in BUSY or clock() >= end:
                raise
        sleep(pause)
        pause = min(pause * 2, 1.0)
