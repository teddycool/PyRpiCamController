import queue
from unittest.mock import MagicMock

from Publishers.RecorderPublisher import RecorderPublisher


class TestRecorderPublisherLifecycle:
    def test_cleanup_stops_ffmpeg_before_joining_writer(self):
        publisher = RecorderPublisher()

        stop_calls = []

        def fake_stop_ffmpeg(wait_timeout=5.0):
            stop_calls.append("ffmpeg_stopped")

        writer_thread = MagicMock()
        writer_thread.is_alive.return_value = True

        def join_side_effect(timeout=None):
            assert stop_calls == ["ffmpeg_stopped"]

        writer_thread.join.side_effect = join_side_effect

        publisher._writer_thread = writer_thread
        publisher._stop_ffmpeg_process = fake_stop_ffmpeg
        publisher.enabled = True

        publisher.cleanup()

        writer_thread.join.assert_called_once()
        assert publisher.enabled is False
        assert publisher._writer_thread is None

    def test_cleanup_tolerates_full_queue(self):
        publisher = RecorderPublisher()
        publisher._queue = MagicMock()
        publisher._queue.put.side_effect = queue.Full
        publisher._stop_ffmpeg_process = MagicMock()

        publisher.cleanup()

        publisher._stop_ffmpeg_process.assert_called_once()
        assert publisher._writer_thread is None
        assert publisher.enabled is False
