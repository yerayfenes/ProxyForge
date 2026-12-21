"""Owner-scoped progress snapshots and bounded-lifetime job results."""
from threading import RLock
import re
import time


class ProgressRegistry:
    def __init__(self):
        self.lock = RLock()
        self.jobs = {}

    def begin(self, owner, identifier, label):
        if identifier is None:
            return lambda *args: None
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{32}", identifier):
            raise ValueError("Identificador de operación no válido.")
        key = (owner, identifier)
        with self.lock:
            now = time.monotonic()
            self.jobs = {k: v for k, v in self.jobs.items() if not v["finished"] or now-v["updated"] < (3600 if v.get("background") else 600)}
            if key in self.jobs or len(self.jobs) >= 128:
                raise ValueError("Operación duplicada o demasiadas operaciones.")
            self.jobs[key] = {"label": label, "stage": "En cola", "done": 0, "total": 0,
                              "finished": False, "updated": now}
        def update(stage, done=0, total=0):
            with self.lock:
                self.jobs[key].update(stage=stage, done=done, total=total, updated=time.monotonic())
        return update

    def get(self, owner, identifier):
        with self.lock:
            value = self.jobs.get((owner, identifier))
            if value is None:
                return None
            return {k: v for k, v in value.items() if k != "updated"}

    def complete(self, owner, identifier, *, result=None, error=None):
        """Publish the result and completion together so polling cannot race."""
        with self.lock:
            value = self.jobs.get((owner, identifier))
            if value:
                value.update(finished=True, background=True, result=result,
                             error=error, updated=time.monotonic())

    def finish(self, owner, identifier):
        with self.lock:
            value = self.jobs.get((owner, identifier))
            if value:
                value.update(finished=True, updated=time.monotonic())
