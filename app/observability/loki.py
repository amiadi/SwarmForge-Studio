"""Ships log lines to Loki's push API, in the background.

Each record becomes the same JSON line that goes to stdout
(app/observability/logs.py), labelled only with the service name and the
level, so LogQL's `| json` gives every field and a line's `trace_id`
links to its trace. Lines are batched and sent from one daemon thread, so
logging never waits on the network; if Loki is down or slow the queue
fills up and new lines are dropped (and counted), never blocking the app.
stdout keeps every line either way.

Enabled by SWARMFORGE_LOKI_URL (e.g. http://loki:3100). Loki is reached
directly, never through an HTTP proxy from the environment.
"""

from __future__ import annotations

import json
import logging
import queue
import sys
import threading
import time
import urllib.request
from typing import Any

from app.observability.logs import JsonFormatter

PUSH_PATH = "/loki/api/v1/push"
_TICK = object()  # "no new line; check whether it's time to send"


class LokiHandler(logging.Handler):
    def __init__(
        self,
        url: str,
        service: str,
        *,
        batch_size: int = 200,
        flush_interval: float = 1.0,
        max_queue: int = 10_000,
        timeout: float = 5.0,
    ) -> None:
        super().__init__()
        self.push_url = url.rstrip("/") + PUSH_PATH
        self.service = service
        self.batch_size = batch_size
        self.flush_interval = flush_interval
        self.timeout = timeout
        self.dropped = 0
        self.setFormatter(JsonFormatter(service))
        self._queue: queue.Queue[tuple[str, str, str] | None] = queue.Queue(max_queue)
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._warned = False
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="swarmforge-loki", daemon=True)
        self._thread.start()

    # -- producer side ------------------------------------------------------
    def emit(self, record: logging.LogRecord) -> None:
        if self._closed:
            return
        try:
            line = self.format(record)
            item = (str(time.time_ns()), record.levelname.lower(), line)
            self._queue.put_nowait(item)
        except queue.Full:
            self.dropped += 1
        except Exception:  # never let logging break the caller
            self.handleError(record)

    # -- consumer side ------------------------------------------------------
    def _run(self) -> None:
        batch: list[tuple[str, str, str]] = []
        deadline = time.monotonic() + self.flush_interval
        while True:
            timeout = max(0.0, deadline - time.monotonic())
            item: Any
            try:
                item = self._queue.get(timeout=timeout)
            except queue.Empty:
                item = _TICK
            if item is None:  # close()
                self._send(batch)
                return
            if item is not _TICK:
                batch.append(item)
            if len(batch) >= self.batch_size or time.monotonic() >= deadline:
                self._send(batch)
                batch = []
                deadline = time.monotonic() + self.flush_interval

    def payload(self, batch: list[tuple[str, str, str]]) -> dict[str, Any]:
        streams: dict[str, list[list[str]]] = {}
        for ts, level, line in batch:
            streams.setdefault(level, []).append([ts, line])
        return {
            "streams": [
                {"stream": {"service_name": self.service, "level": level}, "values": values}
                for level, values in streams.items()
            ]
        }

    def _send(self, batch: list[tuple[str, str, str]]) -> None:
        if not batch:
            return
        body = json.dumps(self.payload(batch)).encode("utf-8")
        request = urllib.request.Request(
            self.push_url, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        for attempt in range(2):
            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    response.read()
                self._warned = False
                return
            except Exception as exc:  # noqa: BLE001 - reported once, below
                if attempt == 1:
                    self.dropped += len(batch)
                    if not self._warned:
                        # Not through `logging`: that would loop back here.
                        print(
                            f"swarmforge: can't send logs to Loki ({type(exc).__name__}); "
                            "they're still on stdout",
                            file=sys.stderr,
                        )
                        self._warned = True
                else:
                    time.sleep(0.5)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._queue.put(None, timeout=1)
            except queue.Full:
                pass
            self._thread.join(self.timeout + 2)
        super().close()
