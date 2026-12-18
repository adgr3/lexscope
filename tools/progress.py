"""Progress on stderr for long steps (B06, SETUP.md): few lines, never on stdout.

Meter: downloaded MB of one file, at most one line every EVERY_BYTES seconds and the last
line when the file is complete. heartbeat: one "still working" line every BEAT seconds
while a step without its own progress runs (package unpacking, the FTS5 build). An agent
reads the lines as they come and shows the user only the stage names, so both are short
and Polish, and the machine result stays alone on stdout.
"""

import contextlib
import sys
import threading
import time

EVERY_BYTES = 10.0  # seconds between two download lines
BEAT = 15.0  # seconds between two "still working" lines


def stderr(message):
    print(message, file=sys.stderr, flush=True)


def mb(n):
    return f"{n / 1e6:.1f}".replace(".", ",") + " MB"


class Meter:
    """meter = Meter("acts-….tar.xz", total, have); meter.add(len(chunk)); meter.done()"""

    def __init__(self, label, total, have=0, log=stderr, every=EVERY_BYTES):
        self.label, self.total, self.have = label, total, have
        self.log, self.every = log, every
        self.start = self.last = time.monotonic()
        self.first = have

    def add(self, n):
        self.have += n
        now = time.monotonic()
        if now - self.last >= self.every:
            self.last = now
            self.log(self.line(now))

    def line(self, now=None):
        now = now or time.monotonic()
        pct = 100 * self.have / self.total if self.total else 100
        rate = (self.have - self.first) / max(now - self.start, 1e-6)
        eta = (self.total - self.have) / rate if rate > 0 else None
        tail = f", ok. {int(eta)} s do końca" if eta is not None and eta >= 1 else ""
        return (
            f"  pobrano {mb(self.have)} z {mb(self.total)} ({pct:.0f}%) "
            f"{self.label}{tail}"
        )

    def done(self):
        took = time.monotonic() - self.start
        self.log(f"  pobrano {mb(self.have)} {self.label} w {took:.0f} s")


_LABELS = []  # labels of the running heartbeats, innermost last (one thread prints)


@contextlib.contextmanager
def heartbeat(label, log=stderr, every=BEAT):
    """'<label>: nadal pracuję (N s)' every `every` seconds until the block ends. Inside
    another heartbeat only the label changes, so a nested step never doubles the lines."""
    if _LABELS:
        _LABELS.append(label)
        try:
            yield
        finally:
            _LABELS.pop()
        return
    _LABELS.append(label)
    stop = threading.Event()
    start = time.monotonic()

    def beat():
        while not stop.wait(every):
            current = _LABELS[-1] if _LABELS else label
            log(f"  {current}: nadal pracuję ({time.monotonic() - start:.0f} s)")

    thread = threading.Thread(target=beat, name="lexscope-heartbeat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1)
        _LABELS.clear()
