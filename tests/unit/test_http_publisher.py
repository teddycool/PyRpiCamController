"""Tests for the HttpPublisher lifecycle contract."""

import time
from threading import Event
from unittest.mock import Mock, patch

from Publishers.HttpPublisher import HttpPublisher


def test_publish_queues_successful_response():
    publisher = HttpPublisher("https://example.invalid/upload")
    delivered = Event()

    def post(*args, **kwargs):
        delivered.set()
        return Mock(status_code=204)

    with patch("Publishers.HttpPublisher.requests.post", side_effect=post) as post_mock:
        result = publisher.publish(Mock(tobytes=lambda: b"jpeg"), {"frame": 1})
        assert result is True
        assert delivered.wait(timeout=2.0)

        post_mock.assert_called_once()
        assert post_mock.call_args.kwargs["timeout"] == 30
        assert publisher.get_metrics()["publish_successes"] == 1

    publisher.cleanup()


def test_publish_queues_failure_without_blocking_capture():
    publisher = HttpPublisher("https://example.invalid/upload")
    release = Event()

    def slow_post(*args, **kwargs):
        release.wait(timeout=2.0)
        return Mock(status_code=503)

    with patch("Publishers.HttpPublisher.requests.post", side_effect=slow_post):
        started = time.perf_counter()
        result = publisher.publish(Mock(tobytes=lambda: b"jpeg"))
        elapsed = time.perf_counter() - started

        assert result is True
        assert elapsed < 0.25

    release.set()
    publisher.cleanup()


def test_publish_returns_false_for_failed_response():
    publisher = HttpPublisher("https://example.invalid/upload")
    delivered = Event()

    def post(*args, **kwargs):
        delivered.set()
        return Mock(status_code=503)

    with patch("Publishers.HttpPublisher.requests.post", side_effect=post):
        assert publisher.publish(Mock(tobytes=lambda: b"jpeg")) is True
        assert delivered.wait(timeout=2.0)
        time.sleep(0.05)
        metrics = publisher.get_metrics()

    assert metrics["publish_failures"] == 1
    assert metrics["last_status_code"] == 503
    publisher.cleanup()


def test_queue_overflow_keeps_latest_frame():
    publisher = HttpPublisher("https://example.invalid/upload")

    for index in range(publisher._publish_queue.maxsize):
        publisher._publish_queue.put((f"old-{index}".encode(), publisher.url))

    with patch.object(publisher, "_ensure_worker"):
        result = publisher.publish(bytearray(b"latest"))

    assert result is False
    assert publisher.get_metrics()["publish_dropped"] == publisher._publish_queue.maxsize
    assert publisher._publish_queue.qsize() == 1


def test_cleanup_is_safe():
    publisher = HttpPublisher()
    assert publisher.cleanup() is None
