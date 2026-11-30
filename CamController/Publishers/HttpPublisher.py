# This software-file was created by Pär Sundbäck and is part of the PyRpiCamController project
# The complete project is available at: https://github.com/teddycool/PyRpiCamController
# The project is licensed under GNU GPLv3, check the LICENSE file for details.

__author__ = 'teddycool'

import time
import requests
import logging
import queue
import threading

from Connectivity import cpuserial

from .PublisherBase import PublisherBase

logger = logging.getLogger("cam.publisher.http")


class HttpPublisher(PublisherBase):
    def __init__(self, url=""):
        self.url = url
        self.cpuid = cpuserial.getserial()
        self._publish_attempts = 0
        self._publish_successes = 0
        self._publish_failures = 0
        self._publish_queued = 0
        self._publish_dropped = 0
        self._publish_queue = queue.Queue(maxsize=10)
        self._publish_thread_stop = False
        self._publish_thread = None
        self._stats_lock = threading.Lock()
        self._last_status_code = None
        self._last_error = None
        self._last_publish_at = None
        logger.info(f"HttpPublisher initialized with URL: {self.url} and CPU ID: {self.cpuid}")

    def initialize(self, settings):
        try:
            dotted_location = settings.get("Cam.publishers.url.location", None)
            if dotted_location:
                self.url = str(dotted_location)
        except Exception:
            pass

        publishers = settings.get("Cam", {}).get("publishers", {})
        url_settings = publishers.get("url", {})

        if isinstance(url_settings, dict):
            location = url_settings.get("location", self.url)
            if isinstance(location, dict):
                location = location.get("value", "")
            if isinstance(location, str):
                self.url = location
        elif isinstance(url_settings, str):
            self.url = url_settings

        if self.url:
            self._ensure_worker()

    def _ensure_worker(self):
        if self._publish_thread is not None and self._publish_thread.is_alive():
            return
        self._publish_thread_stop = False
        self._publish_thread = threading.Thread(
            target=self._publish_worker,
            name="HttpPublishWorker",
            daemon=False,
        )
        self._publish_thread.start()

    def _publish_worker(self):
        while not self._publish_thread_stop:
            try:
                payload = self._publish_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if payload is None:
                break

            data, url = payload
            try:
                response = requests.post(url, files={"media": data}, timeout=30)
                with self._stats_lock:
                    self._last_status_code = response.status_code
                    self._last_publish_at = time.time()
                logger.debug("Received http-status: %s", response.status_code)
                if 200 <= response.status_code < 300:
                    with self._stats_lock:
                        self._publish_successes += 1
                        self._last_error = None
                else:
                    with self._stats_lock:
                        self._publish_failures += 1
                        self._last_error = f"HTTP {response.status_code}"
            except Exception as e:
                logger.error("HttpPublisher failed. Exception: %s", e, exc_info=True)
                with self._stats_lock:
                    self._publish_failures += 1
                    self._last_error = str(e)

    def publish(self, jpgimagedata, metadata=None) -> bool:
        with self._stats_lock:
            self._publish_attempts += 1

        if not self.url:
            with self._stats_lock:
                self._publish_failures += 1
                self._last_error = "URL not configured"
            logger.error("HttpPublisher URL is not configured")
            return False

        try:
            if hasattr(jpgimagedata, "tobytes"):
                data = jpgimagedata.tobytes()
            elif isinstance(jpgimagedata, (bytes, bytearray, memoryview)):
                data = bytes(jpgimagedata)
            else:
                raise TypeError("Unsupported image data")

            self._ensure_worker()
            url = self.url + "?cpu=" + self.cpuid
            try:
                self._publish_queue.put((data, url), block=False)
            except queue.Full:
                drained = 0
                while True:
                    try:
                        self._publish_queue.get_nowait()
                        drained += 1
                    except queue.Empty:
                        break
                try:
                    self._publish_queue.put((data, url), block=False)
                except queue.Full:
                    drained += 1
                with self._stats_lock:
                    self._publish_dropped += drained
                    self._publish_failures += drained
                    self._last_error = f"queue_drained_{drained}"
                logger.warning("HTTP publish queue backed up; drained %d stale frame(s)", drained)
                return False

            with self._stats_lock:
                self._publish_queued += 1
            return True
        except Exception as e:
            logger.error("HttpPublisher failed to queue image. Exception: %s", e, exc_info=True)
            with self._stats_lock:
                self._publish_failures += 1
                self._last_error = str(e)
            return False

    def get_metrics(self) -> dict[str, object]:
        with self._stats_lock:
            return {
                "configured": bool(self.url),
                "publish_attempts": self._publish_attempts,
                "publish_queued": self._publish_queued,
                "publish_successes": self._publish_successes,
                "publish_failures": self._publish_failures,
                "publish_dropped": self._publish_dropped,
                "queue_size": self._publish_queue.qsize(),
                "worker_alive": self._publish_thread is not None and self._publish_thread.is_alive(),
                "last_status_code": self._last_status_code,
                "last_publish_at": self._last_publish_at,
                "last_error": self._last_error,
            }

    def cleanup(self) -> None:
        self._publish_thread_stop = True
        if self._publish_thread is not None:
            try:
                self._publish_queue.put_nowait(None)
            except queue.Full:
                pass
            self._publish_thread.join(timeout=2.0)
            if self._publish_thread.is_alive():
                logger.warning("HTTP publish worker did not stop within 2 seconds")
            self._publish_thread = None
