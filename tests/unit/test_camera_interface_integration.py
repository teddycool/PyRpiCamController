# Unit tests for camera interface integration after refactor
# This software-file was created by Pär Sundbäck and is part of the PyRpiCamController project

import os
import socket
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


# Add project paths
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(project_root, 'CamController'))

# Ensure imports succeed in environments without OpenCV.
if 'cv2' not in sys.modules:
    fake_cv2 = types.SimpleNamespace(
        imencode=lambda ext, img: (True, b'jpeg-bytes'),
    )
    sys.modules['cv2'] = fake_cv2

from CamStates.PostState import PostState
from StreamingServer import ModernStreamingServer as streaming_server_module


class _DummyDisplay:
    def image_post(self):
        return None

    def off(self):
        return None


class _DummyCam:
    def __init__(self, image, metadata):
        self.current_image = image
        self.current_metadata = metadata
        self.update_called = 0

    def update(self):
        self.update_called += 1


class _DummyPublisher:
    def __init__(self):
        self.calls = []

    def publish(self, image, metadata):
        self.calls.append((image, metadata))
        return True

    def cleanup(self):
        return None


class _DummyEncodedImage:
    pass


class TestPostStateCameraInterface:
    def test_constructor_initializes_safe_resource_defaults(self):
        state = PostState()

        assert state._cam is None
        assert state._image_processor is None
        assert state._publishers == []
        assert state._stage_ms["capture_attempts"] == 0

    def test_update_uses_camera_interface_properties(self, monkeypatch):
        state = PostState()
        state._lastsent = 0
        state._settings = {"Cam": {"timeslot": 0}}

        image_object = object()
        camera_metadata = {"ExposureTime": 100}
        state._cam = _DummyCam(image=image_object, metadata=camera_metadata)

        enriched_metadata = {"processors": {"mock": {"motion_analysis": {"motion_detected": False, "changed_pixels": 0}}}}
        state._image_processor = SimpleNamespace(process=lambda img, meta: (img, enriched_metadata))

        publisher = _DummyPublisher()
        state._publishers = [publisher]

        monkeypatch.setattr('CamStates.PostState.cv2.imencode', lambda ext, img: (True, _DummyEncodedImage()))

        context = SimpleNamespace(_display=_DummyDisplay())

        state.update(context)

        assert state._cam.update_called == 1
        assert len(publisher.calls) == 1

        _, published_metadata = publisher.calls[0]
        assert published_metadata["ExposureTime"] == 100
        assert "processors" in published_metadata

    def test_update_skips_publish_when_no_image(self, monkeypatch):
        state = PostState()
        state._lastsent = 0
        state._settings = {"Cam": {"timeslot": 0}}
        state._cam = _DummyCam(image=None, metadata={"ExposureTime": 200})
        state._image_processor = SimpleNamespace(process=lambda img, meta: (img, {}))

        publisher = _DummyPublisher()
        state._publishers = [publisher]

        context = SimpleNamespace(_display=_DummyDisplay())

        state.update(context)

        assert state._cam.update_called == 1
        assert len(publisher.calls) == 0

    def test_update_exposes_stage_timing_metrics(self, monkeypatch):
        state = PostState()
        state._lastsent = 0
        state._settings = {"Cam": {"timeslot": 0}}
        state._cam = _DummyCam(image=object(), metadata={"ExposureTime": 100})
        state._image_processor = SimpleNamespace(process=lambda img, meta: (img, {}))
        state._publishers = [_DummyPublisher()]

        monkeypatch.setattr('CamStates.PostState.cv2.imencode', lambda ext, img: (True, _DummyEncodedImage()))

        state.update(SimpleNamespace(_display=_DummyDisplay()))

        metrics = state.get_metrics()
        assert metrics["stages_ms"]["capture_attempts"] == 1
        assert metrics["stages_ms"]["camera_capture"] >= 0.0
        assert metrics["stages_ms"]["vision_processing"] >= 0.0
        assert metrics["stages_ms"]["jpeg_encode"] >= 0.0
        assert metrics["stages_ms"]["publisher_total"] >= 0.0
        assert metrics["stages_ms"]["total_capture"] >= 0.0


class TestModernStreamingServerCameraInterface:
    def test_initialize_uses_get_cam_and_start_stream(self, monkeypatch):
        streamer = streaming_server_module.CameraStreamer()

        fake_cam = MagicMock()

        def fake_settings_get(key, default=None):
            values = {
                'Stream.resolution': (1280, 720),
                'Stream.framerate': 20,
                'Stream.port': 8081,
                'Stream.idle_framerate': 2,
            }
            return values.get(key, default)

        monkeypatch.setattr(streaming_server_module.settings_manager, 'get', fake_settings_get)
        monkeypatch.setattr('Cam.CamBase.get_cam', lambda cam_chip: fake_cam)
        fake_cam.start_stream_encoded.return_value = True
        monkeypatch.setattr(streamer, '_start_server', lambda port: None)
        monkeypatch.setattr(streamer, '_start_framerate_monitor', lambda: None)

        ok = streamer.initialize({'CamChip': 'PiCam3'})

        assert ok is True
        fake_cam.start_stream_encoded.assert_called_once()

        stream_settings = fake_cam.start_stream_encoded.call_args[0][0]
        assert stream_settings['Stream']['resolution'] == (1280, 720)
        assert stream_settings['Stream']['framerate'] == 20

    def test_serve_stream_keeps_legacy_best_effort_local_streaming(self):
        handler = streaming_server_module.StreamingHandler.__new__(streaming_server_module.StreamingHandler)
        output = streaming_server_module.StreamingOutput()
        output.frame = b'frame-bytes'

        def fake_get_frame(timeout=5.0):
            if not hasattr(fake_get_frame, 'called'):
                fake_get_frame.called = True
                return b'frame-bytes'
            return None

        output.get_frame = fake_get_frame
        output.clients = 1
        output.condition = MagicMock()
        output.condition.__enter__ = MagicMock(return_value=None)
        output.condition.__exit__ = MagicMock(return_value=False)

        handler.server = SimpleNamespace(streaming_server=SimpleNamespace(output=output))
        handler.connection = MagicMock()
        handler.wfile = MagicMock()
        handler.send_response = MagicMock()
        handler.send_header = MagicMock()
        handler.end_headers = MagicMock()
        handler.send_error = MagicMock()

        handler._serve_stream()

        handler.connection.settimeout.assert_not_called()
        handler.connection.setsockopt.assert_not_called()
        assert handler.wfile.write.call_count >= 3
        handler.wfile.flush.assert_called()

    def test_serve_stream_disconnects_slow_client_when_protection_enabled(self, monkeypatch):
        handler = streaming_server_module.StreamingHandler.__new__(streaming_server_module.StreamingHandler)
        output = streaming_server_module.StreamingOutput()
        output.frame = b'frame-bytes'

        def fake_get_frame(timeout=5.0):
            if not hasattr(fake_get_frame, 'called'):
                fake_get_frame.called = True
                return b'frame-bytes'
            return None

        output.get_frame = fake_get_frame
        output.clients = 0
        output.condition = MagicMock()
        output.condition.__enter__ = MagicMock(return_value=None)
        output.condition.__exit__ = MagicMock(return_value=False)

        streaming_server = SimpleNamespace(
            output=output,
            record_slow_client_timeout=MagicMock(),
            record_stream_write_error=MagicMock(),
            record_client_disconnect=MagicMock(),
        )

        handler.server = SimpleNamespace(streaming_server=streaming_server)
        handler.connection = MagicMock()
        handler.wfile = MagicMock()
        handler.wfile.write.side_effect = socket.timeout("slow-client")
        handler.send_response = MagicMock()
        handler.send_header = MagicMock()
        handler.end_headers = MagicMock()
        handler.send_error = MagicMock()

        def fake_settings_get(key, default=None):
            values = {
                'Stream.slow_client_protection_enabled': True,
                'Stream.slow_client_write_timeout_ms': 250,
                'Stream.slow_client_max_consecutive_timeouts': 1,
            }
            return values.get(key, default)

        monkeypatch.setattr(streaming_server_module.settings_manager, 'get', fake_settings_get)

        handler._serve_stream()

        handler.connection.settimeout.assert_called_once()
        streaming_server.record_slow_client_timeout.assert_called_once()
        streaming_server.record_stream_write_error.assert_not_called()
        streaming_server.record_client_disconnect.assert_called_once()

    def test_stop_calls_cam_stop(self):
        streamer = streaming_server_module.CameraStreamer()
        fake_cam = MagicMock()

        streamer.cam = fake_cam
        streamer.running = True
        streamer.server = None
        streamer.output = SimpleNamespace(condition=MagicMock())

        streamer.stop()

        fake_cam.stop.assert_called_once()
        assert streamer.cam is None
        assert streamer.output is None

    def test_stop_shuts_down_server_and_joins_threads(self):
        streamer = streaming_server_module.CameraStreamer()
        fake_server = MagicMock()
        fake_cam = MagicMock()
        fake_server_thread = MagicMock()
        fake_server_thread.is_alive.return_value = True
        fake_monitor_thread = MagicMock()
        fake_monitor_thread.is_alive.return_value = True

        condition = MagicMock()
        condition.__enter__ = MagicMock(return_value=None)
        condition.__exit__ = MagicMock(return_value=False)

        streamer.running = True
        streamer._encoded_stream = True
        streamer.server = fake_server
        streamer.cam = fake_cam
        streamer.server_thread = fake_server_thread
        streamer._framerate_monitor_thread = fake_monitor_thread
        streamer.output = SimpleNamespace(condition=condition)

        streamer.stop()

        fake_server.shutdown.assert_called_once()
        fake_server.server_close.assert_called_once()
        fake_server_thread.join.assert_called_once()
        fake_monitor_thread.join.assert_called_once()
        fake_cam.stop.assert_called_once()
        condition.notify_all.assert_called_once()
        assert streamer.server is None
        assert streamer.server_thread is None
        assert streamer._framerate_monitor_thread is None
        assert streamer.cam is None
        assert streamer.output is None

    def test_get_metrics_exposes_slow_client_counters(self, monkeypatch):
        streamer = streaming_server_module.CameraStreamer()
        streamer.running = True
        streamer.server = object()
        streamer._encoded_stream = True
        streamer.slow_client_disconnects = 2
        streamer.slow_client_write_timeouts = 5
        streamer.stream_write_errors = 1
        streamer.output = SimpleNamespace(get_fps=lambda: 12.5, clients=3)

        def fake_settings_get(key, default=None):
            values = {
                'Stream.resolution': [1920, 1080],
                'Stream.framerate': 20,
                'Stream.idle_framerate': 2,
                'Stream.port': 8554,
                'Stream.slow_client_protection_enabled': True,
            }
            return values.get(key, default)

        monkeypatch.setattr(streaming_server_module.settings_manager, 'get', fake_settings_get)

        metrics = streamer.get_metrics()

        assert metrics['slow_client_protection_enabled'] is True
        assert metrics['slow_client_disconnects'] == 2
        assert metrics['slow_client_write_timeouts'] == 5
        assert metrics['stream_write_errors'] == 1
