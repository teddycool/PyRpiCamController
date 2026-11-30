# This software-file was created by Pär Sundbäck and is part of the PyRpiCamController project
# The complete project is available at: https://github.com/teddycool/PyRpiCamController
# The project is licensed under GNU GPLv3, check the LICENSE file for details.

__author__ = 'teddycool'

"""
Modern Streaming Server for PyRpiCamController

Features:
- Support for Picamera2 (Pi Camera modules)
- Integrated with unified settings system
- Thread-safe operation
- Proper resource cleanup
- Configurable from web GUI
- MJPEG streaming with modern web interface
"""

import io
import logging
import socketserver
from http import server
from threading import Condition, Thread, Lock
import time
import socket
from typing import Optional, Dict, Any
import json

# Add project root to path for settings manager
import sys
import os
from Settings.settings_manager import settings_manager

logger = logging.getLogger("cam.streaming")


class StreamingOutput(io.BufferedIOBase):
    """Thread-safe frame buffer for MJPEG streaming"""
    
    def __init__(self):
        self.frame = None
        self.condition = Condition()
        self.clients = 0
        
        # FPS tracking
        self.frame_count = 0
        self.last_fps_time = time.time()
        self.fps_history = []
        self.current_fps = 0.0
        self.last_frame_time = 0.0
    
    def write(self, buf):
        current_time = time.time()
        
        with self.condition:
            self.frame = buf
            self.condition.notify_all()
            
            # Update FPS tracking
            self.frame_count += 1
            
            # Calculate instantaneous frame interval
            if self.last_frame_time > 0:
                frame_interval = current_time - self.last_frame_time
                if frame_interval > 0:
                    instantaneous_fps = 1.0 / frame_interval
                    self.fps_history.append(instantaneous_fps)
                    
                    # Keep only last 30 frames for rolling average
                    if len(self.fps_history) > 30:
                        self.fps_history.pop(0)
            
            self.last_frame_time = current_time
            
            # Update average FPS every second
            if current_time - self.last_fps_time >= 1.0:
                if self.fps_history:
                    self.current_fps = sum(self.fps_history) / len(self.fps_history)
                self.last_fps_time = current_time
                
        return len(buf)
    
    def get_frame(self, timeout=5.0):
        """Get the latest frame with timeout"""
        with self.condition:
            if self.condition.wait(timeout):
                return self.frame
        return None
    
    def get_fps(self):
        """Get current actual FPS"""
        return round(self.current_fps, 1)


class StreamingHandler(server.BaseHTTPRequestHandler):
    """HTTP request handler for streaming server"""
    
    def log_message(self, format, *args):
        """Suppress default HTTP logging to avoid spam"""
        logger.debug(f"HTTP: {format % args}")
    
    def do_GET(self):
        """Handle GET requests"""
        try:
            if self.path == '/':
                self._serve_index()
            elif self.path == '/index.html':
                self._serve_index()
            elif self.path == '/stream.mjpg':
                self._serve_stream()
            elif self.path == '/api/info':
                self._serve_api_info()
            elif self.path == '/api/settings':
                self._serve_api_settings()
            else:
                self.send_error(404)
        except Exception as e:
            logger.error(f"Error handling request {self.path}: {e}")
            self.send_error(500)
    
    def _serve_index(self):
        """Serve the main streaming page"""
        try:
            # Get settings for page customization
            title = settings_manager.get('Stream.pagetitle')
            headline = settings_manager.get('Stream.h1title')
            resolution = settings_manager.get('Stream.resolution')
            width, height = resolution[0], resolution[1]
            
            # Get network info
            hostname = socket.gethostname()
            port = settings_manager.get('Stream.port')
            
            # Generate modern HTML page
            page_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{title}</title>
    <style>
        /* Sensorwebben Brand Streaming Interface */
        :root {{
            --primary-color: #2c5aa0;
            --secondary-color: #4a90c2;
            --accent-color: #27ae60;
            --success-color: #27ae60;
            --warning-color: #f39c12;
            --danger-color: #e74c3c;
            --dark-text: #2c3e50;
            --light-text: #7f8c8d;
            --background-light: #f8f9fa;
            --background-white: #ffffff;
            --shadow-light: rgba(44, 90, 160, 0.15);
        }}
        
        body {{
            font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
            background: linear-gradient(135deg, #f5f7fa 0%, #c3cfe2 100%);
            margin: 0;
            padding: 20px;
            min-height: 100vh;
            color: var(--dark-text);
            line-height: 1.6;
        }}
        .container {{
            max-width: 1400px;
            margin: 0 auto;
            text-align: center;
        }}
        h1 {{
            color: var(--primary-color);
            margin-bottom: 40px;
            font-size: 2.5rem;
            font-weight: 600;
            text-shadow: 0 2px 4px rgba(44, 90, 160, 0.1);
            display: flex;
            align-items: center;
            justify-content: center;
            gap: 15px;
        }}
        .stream-container {{
            background: var(--background-white);
            border-radius: 16px;
            padding: 30px;
            backdrop-filter: blur(10px);
            box-shadow: 0 12px 40px var(--shadow-light);
            margin-bottom: 30px;
            border: 1px solid rgba(255,255,255,0.3);
        }}
        .stream-image {{
            max-width: 100%;
            height: auto;
            border-radius: 12px;
            box-shadow: 0 8px 32px rgba(44, 90, 160, 0.2);
            border: 2px solid var(--secondary-color);
            transition: all 0.3s ease;
        }}
        .stream-image:hover {{
            transform: scale(1.02);
            box-shadow: 0 12px 40px rgba(44, 90, 160, 0.3);
        }}
        .info-panel {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 20px;
            margin-top: 30px;
        }}
        .info-card {{
            background: linear-gradient(135deg, var(--background-white) 0%, rgba(74, 144, 194, 0.05) 100%);
            padding: 20px;
            border-radius: 12px;
            backdrop-filter: blur(10px);
            box-shadow: 0 4px 16px var(--shadow-light);
            border: 1px solid rgba(74, 144, 194, 0.1);
            transition: all 0.3s ease;
        }}
        .info-card:hover {{
            transform: translateY(-4px);
            box-shadow: 0 8px 24px var(--shadow-light);
        }}
        .info-card strong {{
            color: var(--primary-color);
            font-size: 0.9rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.5px;
            display: block;
            margin-bottom: 8px;
        }}
        .info-card-value {{
            font-size: 1.4rem;
            font-weight: 600;
            color: var(--dark-text);
        }}
        .status-indicator {{
            display: inline-block;
            width: 16px;
            height: 16px;
            background: var(--success-color);
            border-radius: 50%;
            margin-right: 10px;
            animation: pulse 2s infinite;
            box-shadow: 0 0 16px rgba(39, 174, 96, 0.4);
        }}
        @keyframes pulse {{
            0% {{ opacity: 1; transform: scale(1); }}
            50% {{ opacity: 0.7; transform: scale(1.1); }}
            100% {{ opacity: 1; transform: scale(1); }}
        }}
        .footer {{
            margin-top: 40px;
            padding: 20px;
            background: var(--background-white);
            border-radius: 12px;
            box-shadow: 0 4px 16px var(--shadow-light);
            color: var(--light-text);
            font-size: 14px;
        }}
        .error-message {{
            background: linear-gradient(135deg, var(--danger-color) 0%, #c0392b 100%);
            color: white;
            padding: 30px;
            border-radius: 12px;
            box-shadow: 0 8px 32px rgba(231, 76, 60, 0.3);
        }}
        .error-message h3 {{
            margin-top: 0;
            font-size: 1.5rem;
        }}
        
        .stream-button {{
            background: linear-gradient(135deg, var(--primary-color) 0%, var(--secondary-color) 100%);
            color: white;
            border: none;
            padding: 12px 24px;
            border-radius: 8px;
            font-size: 14px;
            font-weight: 600;
            cursor: pointer;
            transition: all 0.3s ease;
            box-shadow: 0 4px 16px rgba(44, 90, 160, 0.3);
            text-transform: uppercase;
            letter-spacing: 0.5px;
            margin: 15px 0;
        }}
        .stream-button:hover {{
            transform: translateY(-2px);
            box-shadow: 0 8px 24px rgba(44, 90, 160, 0.4);
        }}
        .stream-button:active {{
            transform: translateY(0);
        }}
        
        /* Responsive Design */
        @media (max-width: 768px) {{
            .container {{
                padding: 0 10px;
            }}
            h1 {{
                font-size: 2rem;
                flex-direction: column;
                gap: 10px;
            }}
            .stream-container {{
                padding: 20px;
            }}
            .info-panel {{
                grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
                gap: 15px;
            }}
        }}
    </style>
</head>
<body>
    <div class="container">
        <h1>
            <span class="status-indicator"></span>
            {headline}
        </h1>
        
        <div class="stream-container">
            <img src="/stream.mjpg" 
                 class="stream-image"
                 alt="Live Camera Stream" 
                 onerror="this.style.display='none'; document.getElementById('error-msg').style.display='block';">
            <div id="error-msg" class="error-message" style="display: none;">
                <h3>📷 Stream Unavailable</h3>
                <p>Camera stream is not available. Please check camera connection and settings.</p>
            </div>
        </div>
        
        <div class="info-panel">
            <div class="info-card">
                <strong>📏 Resolution</strong>
                <div class="info-card-value">{width} × {height}</div>
            </div>
            <div class="info-card">
                <strong>🎯 Target FPS</strong>
                <div class="info-card-value">
                    <span id="targetFps">{settings_manager.get('Stream.framerate')}</span>
                </div>
            </div>
            <div class="info-card">
                <strong>📊 Actual FPS</strong>
                <div class="info-card-value">
                    <span id="actualFps" style="font-weight: bold; color: var(--secondary-color);">--</span>
                </div>
            </div>
            <div class="info-card">
                <strong>🌐 Server</strong>
                <div class="info-card-value" style="font-size: 1.1rem;">{hostname}:{port}</div>
            </div>
            <div class="info-card" style="display: flex; align-items: center; justify-content: center;">
                <button class="stream-button" onclick="openStreamOnly()">
                    🎥 Open Raw Stream
                </button>
            </div>
        </div>
        
        <div class="footer">
            <p><strong>🏠 Sensorwebben PyRpiCamController</strong><br>
            Live Camera Stream Interface</p>
        </div>
    </div>
    
    <script>
        // Open raw stream in new tab
        function openStreamOnly() {{
            const streamUrl = window.location.origin + '/stream.mjpg';
            window.open(streamUrl, '_blank', 'width=800,height=600,scrollbars=yes,resizable=yes');
        }}
        
        // Auto-refresh stream on error
        document.querySelector('.stream-image').addEventListener('error', function() {{
            setTimeout(() => {{
                this.src = '/stream.mjpg?' + Date.now();
            }}, 5000);
        }});
        
        // Update info periodically
        setInterval(() => {{
            fetch('/api/info')
                .then(response => response.json())
                .then(data => {{
                    const actualFpsElement = document.getElementById('actualFps');
                    if (actualFpsElement && data.actual_fps !== undefined) {{
                        const actualFps = data.actual_fps;
                        const targetFps = parseInt(document.getElementById('targetFps').textContent);
                        
                        actualFpsElement.textContent = actualFps.toFixed(1);
                        
                        // Color code based on performance vs target
                        if (actualFps >= targetFps * 0.9) {{
                            actualFpsElement.style.color = 'var(--success-color)'; // Green
                        }} else if (actualFps >= targetFps * 0.7) {{
                            actualFpsElement.style.color = 'var(--warning-color)'; // Orange
                        }} else {{
                            actualFpsElement.style.color = 'var(--danger-color)'; // Red
                        }}
                    }}
                }})
                .catch(err => console.log('Info update failed:', err));
        }}, 2000); // Update every 2 seconds
    </script>
</body>
</html>"""
            
            content = page_content.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', len(content))
            self.send_header('Cache-Control', 'no-cache, private')
            self.end_headers()
            self.wfile.write(content)
            
        except Exception as e:
            logger.error(f"Error serving index: {e}")
            self.send_error(500)
    
    def _serve_stream(self):
        """Serve MJPEG stream"""
        try:
            streaming_server = self.server.streaming_server
            output = streaming_server.output
            
            if not output:
                self.send_error(503, "Stream not available")
                return
            
            with output.condition:
                output.clients += 1
            logger.info(f"Client connected for streaming. Total clients: {output.clients}")
            
            self.send_response(200)
            self.send_header('Age', '0')
            self.send_header('Cache-Control', 'no-cache, private')
            self.send_header('Pragma', 'no-cache')
            self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=FRAME')
            self.end_headers()

            slow_client_protection = bool(settings_manager.get('Stream.slow_client_protection_enabled', False))
            write_timeout_ms = int(settings_manager.get('Stream.slow_client_write_timeout_ms', 1500))
            max_consecutive_timeouts = int(settings_manager.get('Stream.slow_client_max_consecutive_timeouts', 3))
            write_timeout_s = max(0.2, write_timeout_ms / 1000.0)

            if slow_client_protection and hasattr(self.connection, "settimeout"):
                self.connection.settimeout(write_timeout_s)

            # Keep the legacy local-stream behavior: browsers can be slow, and
            # aggressively disconnecting a client here causes the visible lag
            # that reappears on Pi5 even while external publishers continue to
            # run normally. Use the same best-effort MJPEG delivery pattern as the
            # 1.6.1 stream path instead of applying a per-frame write budget.
            try:
                loop_count = 0
                consecutive_timeouts = 0
                while True:
                    frame = output.get_frame(timeout=5.0)
                    if frame is None:
                        logger.warning("Local MJPEG stream: frame timeout, client may disconnect")
                        break

                    loop_count += 1
                    frame_start = time.monotonic()
                    try:
                        self.wfile.write(b'--FRAME\r\n')
                        self.send_header('Content-Type', 'image/jpeg')
                        self.send_header('Content-Length', str(len(frame)))
                        self.end_headers()
                        self.wfile.write(frame)
                        self.wfile.write(b'\r\n')
                        self.wfile.flush()
                        consecutive_timeouts = 0
                    except socket.timeout as e:
                        consecutive_timeouts += 1
                        if hasattr(streaming_server, "record_slow_client_timeout"):
                            streaming_server.record_slow_client_timeout()
                        logger.warning(
                            "Local MJPEG stream: write timeout after %.3fs for frame #%s (%s bytes), "
                            "consecutive=%s/%s",
                            time.monotonic() - frame_start,
                            loop_count,
                            len(frame),
                            consecutive_timeouts,
                            max_consecutive_timeouts,
                        )
                        if not slow_client_protection or consecutive_timeouts < max_consecutive_timeouts:
                            continue
                        logger.warning("Local MJPEG stream: disconnecting slow client after repeated write timeouts")
                        break
                    except Exception as e:
                        if hasattr(streaming_server, "record_stream_write_error"):
                            streaming_server.record_stream_write_error()
                        logger.warning(
                            "Local MJPEG stream: write failed after %.3fs for frame #%s (%s bytes): %s",
                            time.monotonic() - frame_start,
                            loop_count,
                            len(frame),
                            e,
                        )
                        break

                    if loop_count % 30 == 0:
                        logger.debug(
                            "Local MJPEG stream: delivered frame #%s (%s bytes) to client in %.3fs",
                            loop_count,
                            len(frame),
                            time.monotonic() - frame_start,
                        )

            except Exception as e:
                logger.info(f"Local MJPEG stream: client disconnected: {e}")
            finally:
                with output.condition:
                    output.clients -= 1
                if hasattr(streaming_server, "record_client_disconnect"):
                    streaming_server.record_client_disconnect()
                logger.info(f"Local MJPEG stream: client disconnected. Remaining clients: {output.clients}")
                
        except Exception as e:
            logger.error(f"Error serving stream: {e}")
            self.send_error(500)
    
    def _serve_api_info(self):
        """Serve streaming info API"""
        try:
            streaming_server = self.server.streaming_server
            actual_fps = 0.0
            
            if streaming_server and streaming_server.output:
                actual_fps = streaming_server.output.get_fps()
            
            info = {
                'status': 'running',
                'resolution': settings_manager.get('Stream.resolution'),
                'framerate': settings_manager.get('Stream.framerate'),
                'actual_fps': actual_fps,
                'port': settings_manager.get('Stream.port'),
                'clients': getattr(streaming_server.output, 'clients', 0) if streaming_server and streaming_server.output else 0,
                'slow_client_protection_enabled': bool(settings_manager.get('Stream.slow_client_protection_enabled', False)),
                'slow_client_disconnects': getattr(streaming_server, 'slow_client_disconnects', 0) if streaming_server else 0,
                'slow_client_write_timeouts': getattr(streaming_server, 'slow_client_write_timeouts', 0) if streaming_server else 0,
                'stream_write_errors': getattr(streaming_server, 'stream_write_errors', 0) if streaming_server else 0,
                'timestamp': time.time()
            }
            
            content = json.dumps(info).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', len(content))
            self.end_headers()
            self.wfile.write(content)
            
        except Exception as e:
            logger.error(f"Error serving API info: {e}")
            self.send_error(500)
    
    def _serve_api_settings(self):
        """Serve current stream settings"""
        try:
            stream_settings = {
                'resolution': settings_manager.get('Stream.resolution'),
                'framerate': settings_manager.get('Stream.framerate'),
                'idle_framerate': settings_manager.get('Stream.idle_framerate', 2),
                'jpeg_quality': settings_manager.get('Stream.jpeg_quality', 80),
                'port': settings_manager.get('Stream.port'),
                'pagetitle': settings_manager.get('Stream.pagetitle'),
                'h1title': settings_manager.get('Stream.h1title')
            }
            
            content = json.dumps(stream_settings).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', len(content))
            self.end_headers()
            self.wfile.write(content)
            
        except Exception as e:
            logger.error(f"Error serving API settings: {e}")
            self.send_error(500)


class ModernStreamingServer(socketserver.ThreadingMixIn, server.HTTPServer):
    """Modern streaming server with camera support"""
    
    allow_reuse_address = True
    daemon_threads = True
    
    def __init__(self, server_address, handler_class, streaming_server):
        self.streaming_server = streaming_server
        super().__init__(server_address, handler_class)


class CameraStreamer:
    """Main camera streaming class"""
    
    def __init__(self):
        self.cam = None
        self.output = None
        self.server = None
        self.server_thread = None
        self.running = False
        self._encoded_stream = False
        self._active_framerate = 20
        self._idle_framerate = 2
        self._current_stream_framerate = None
        self._framerate_monitor_thread = None
        self._force_active_framerate = False
        self._stream_metrics_lock = Lock()
        self.slow_client_disconnects = 0
        self.slow_client_write_timeouts = 0
        self.stream_write_errors = 0

    def _wake_output_waiters(self) -> None:
        """Wake any threads blocked waiting for the next encoded frame."""
        try:
            if self.output is None:
                return
            condition = getattr(self.output, "condition", None)
            if condition is None or not hasattr(condition, "__enter__") or not hasattr(condition, "notify_all"):
                return
            with condition:
                condition.notify_all()
        except Exception as e:
            logger.debug("Failed to wake output waiters during shutdown: %s", e)

    def set_force_active_framerate(self, enabled: bool) -> None:
        """Force active stream framerate regardless of local client count."""
        self._force_active_framerate = bool(enabled)

    def record_slow_client_timeout(self) -> None:
        with self._stream_metrics_lock:
            self.slow_client_write_timeouts += 1

    def record_stream_write_error(self) -> None:
        with self._stream_metrics_lock:
            self.stream_write_errors += 1

    def record_client_disconnect(self) -> None:
        with self._stream_metrics_lock:
            self.slow_client_disconnects += 1
        
    def initialize(self, settings: Dict[str, Any]) -> bool:
        """Initialize camera and streaming server with settings"""
        try:
            logger.info("Initializing camera streamer...")

            with self._stream_metrics_lock:
                self.slow_client_disconnects = 0
                self.slow_client_write_timeouts = 0
                self.stream_write_errors = 0
            
            # Get camera type from hardware config
            cam_chip = settings.get('CamChip', 'PiCam3')
            resolution = settings_manager.get('Stream.resolution')
            framerate = settings_manager.get('Stream.framerate')
            idle_framerate = max(1, int(settings_manager.get('Stream.idle_framerate', 2)))
            jpeg_quality = int(settings_manager.get('Stream.jpeg_quality', 80))
            mjpeg_bitrate_mbps = int(settings_manager.get('Stream.mjpeg_bitrate_mbps', 0))
            port = settings_manager.get('Stream.port')
            
            logger.info(f"Camera type: {cam_chip}, Resolution: {resolution}, FPS: {framerate}, Port: {port}")

            # Build stream settings expected by camera implementations.
            stream_base = settings.get('Stream', {}) if isinstance(settings, dict) else {}
            stream_settings = dict(settings)
            stream_settings['Stream'] = dict(stream_base) if isinstance(stream_base, dict) else {}
            stream_settings['Stream'].update({
                'resolution': resolution,
                'framerate': framerate,
                'idle_framerate': idle_framerate,
                'jpeg_quality': jpeg_quality,
                'mjpeg_bitrate_mbps': mjpeg_bitrate_mbps,
            })

            active_framerate = max(1, int(framerate))

            rpi_board = str(settings.get('RpiBoard', 'Unknown'))
            if rpi_board in {'Rpi3B', 'Rpi3B+'} and (
                (int(resolution[0]) * int(resolution[1])) > (1280 * 720) or active_framerate > 15
            ):
                logger.warning(
                    "%s with %s at %sx%s@%sfps may produce poor MJPEG quality/latency. "
                    "Recommended baseline for dual local+YouTube is 1280x720 @ 10-15fps.",
                    rpi_board,
                    cam_chip,
                    int(resolution[0]),
                    int(resolution[1]),
                    active_framerate,
                )

            success = self._init_camera_interface(
                cam_chip,
                stream_settings,
                active_framerate,
                idle_framerate,
            )
            
            if not success:
                logger.error("Camera initialization failed")
                return False
            
            # Start streaming server
            logger.info("Starting streaming server...")
            self._start_server(port)
            
            logger.info("Camera streamer initialized successfully")
            return True
            
        except Exception as e:
            logger.error(f"Error initializing camera streamer: {e}", exc_info=True)
            return False

    def _init_camera_interface(
        self,
        cam_chip: str,
        stream_settings: Dict[str, Any],
        active_framerate: int,
        idle_framerate: int,
    ) -> bool:
        """Initialize streaming camera through CamBase encoded-stream interface."""
        try:
            from Cam import CamBase

            self.cam = CamBase.get_cam(cam_chip)
            logger.info("Camera interface instance created: %s", type(self.cam).__name__)
            self.output = StreamingOutput()

            # Require camera-native encoded MJPEG path.
            if self.cam.start_stream_encoded(stream_settings, self.output):
                self.running = True
                self._encoded_stream = True
                self._active_framerate = active_framerate
                self._idle_framerate = idle_framerate
                self._current_stream_framerate = active_framerate
                self._start_framerate_monitor()
                logger.info("Using camera native encoded stream path")
            else:
                logger.error("Camera does not support encoded stream path; fallback is disabled")
                return False

            logger.info("Camera interface streaming started")
            return True
        except Exception as e:
            logger.error(f"Camera interface initialization failed: {e}", exc_info=True)
            return False

    def _start_framerate_monitor(self) -> None:
        """Adjust encoded stream framerate based on connected clients."""
        def monitor_framerate():
            while self.running and self._encoded_stream:
                try:
                    has_clients = bool(self.output and self.output.clients > 0)
                    force_active = bool(self._force_active_framerate)
                    target_fps = self._active_framerate if (has_clients or force_active) else self._idle_framerate

                    if target_fps != self._current_stream_framerate and self.cam is not None:
                        if self.cam.set_stream_framerate(target_fps):
                            logger.info(
                                "Encoded stream framerate updated to %s fps (clients=%s, force_active=%s)",
                                target_fps,
                                int(has_clients),
                                int(force_active),
                            )
                            self._current_stream_framerate = target_fps
                        else:
                            logger.warning("Failed to update encoded stream framerate to %s", target_fps)
                except Exception as e:
                    logger.warning("Framerate monitor error: %s", e)

                time.sleep(1.0)

        self._framerate_monitor_thread = Thread(target=monitor_framerate, daemon=True)
        self._framerate_monitor_thread.start()
    
    def _start_server(self, port):
        """Start HTTP streaming server"""
        try:
            logger.info(f"Starting streaming server on port {port}...")
            
            address = ('', port)
            self.server = ModernStreamingServer(address, StreamingHandler, self)
            
            # Start server in separate thread
            self.server_thread = Thread(target=self.server.serve_forever, daemon=True)
            self.server_thread.start()
            
            hostname = socket.gethostname()
            logger.info(f"Streaming server running on http://{hostname}:{port}")
            
        except Exception as e:
            logger.error(f"Failed to start streaming server: {e}")
            raise

    def get_metrics(self) -> dict[str, Any]:
        """Return structured metrics for the live streaming subsystem."""
        actual_fps = None
        clients = 0

        if self.output is not None:
            try:
                actual_fps = self.output.get_fps()
            except Exception:
                actual_fps = None
            clients = getattr(self.output, "clients", 0)

        with self._stream_metrics_lock:
            slow_disconnects = self.slow_client_disconnects
            slow_timeouts = self.slow_client_write_timeouts
            write_errors = self.stream_write_errors

        return {
            "active": bool(self.running and self.server is not None),
            "encoded_stream": bool(self._encoded_stream),
            "camera_type": type(self.cam).__name__ if self.cam is not None else None,
            "resolution": settings_manager.get('Stream.resolution'),
            "target_fps": settings_manager.get('Stream.framerate'),
            "idle_fps": settings_manager.get('Stream.idle_framerate', 2),
            "current_fps": self._current_stream_framerate,
            "actual_fps": actual_fps,
            "clients": clients,
            "port": settings_manager.get('Stream.port'),
            "slow_client_protection_enabled": bool(settings_manager.get('Stream.slow_client_protection_enabled', False)),
            "slow_client_disconnects": slow_disconnects,
            "slow_client_write_timeouts": slow_timeouts,
            "stream_write_errors": write_errors,
        }
    
    def stop(self):
        """Stop streaming and cleanup resources"""
        logger.info("Stopping camera streamer...")

        self.running = False
        self._encoded_stream = False
        self._wake_output_waiters()

        try:
            if self.server:
                self.server.shutdown()
                self.server.server_close()
        except Exception as e:
            logger.warning("Error while shutting down streaming server: %s", e)
        finally:
            self.server = None

        try:
            if self.server_thread and self.server_thread.is_alive():
                self.server_thread.join(timeout=3.0)
                if self.server_thread.is_alive():
                    logger.warning("Streaming server thread did not exit within timeout")
        except Exception as e:
            logger.warning("Error while joining streaming server thread: %s", e)
        finally:
            self.server_thread = None

        try:
            if self._framerate_monitor_thread and self._framerate_monitor_thread.is_alive():
                self._framerate_monitor_thread.join(timeout=2.0)
                if self._framerate_monitor_thread.is_alive():
                    logger.warning("Framerate monitor thread did not exit within timeout")
        except Exception as e:
            logger.warning("Error while joining framerate monitor thread: %s", e)
        finally:
            self._framerate_monitor_thread = None

        try:
            if self.cam:
                self.cam.stop()
        except Exception as e:
            logger.warning("Error while stopping camera interface: %s", e)
        finally:
            self.cam = None
            self.output = None
            self._current_stream_framerate = None

        logger.info("Camera streamer stopped")
    
    def is_running(self) -> bool:
        """Check if streaming is active"""
        return self.running and self.server is not None


# Singleton instance for use by other modules
streaming_instance = None


def start_streaming(settings: Dict[str, Any]) -> bool:
    """Start streaming with given settings"""
    global streaming_instance
    
    if streaming_instance and streaming_instance.is_running():
        logger.warning("Streaming already running")
        return True
    
    streaming_instance = CameraStreamer()
    return streaming_instance.initialize(settings)


def stop_streaming():
    """Stop active streaming"""
    global streaming_instance
    
    if streaming_instance:
        streaming_instance.stop()
        streaming_instance = None


def is_streaming() -> bool:
    """Check if streaming is active"""
    return streaming_instance and streaming_instance.is_running()


if __name__ == "__main__":
    """Test streaming server standalone"""
    print("Testing Modern Streaming Server...")
    
    # Test with mock settings
    test_settings = {
        'CamChip': 'WebCam',  # Change to PiCam3 for Pi camera
    }
    
    streamer = CameraStreamer()
    
    if streamer.initialize(test_settings):
        print("Streaming server started successfully!")
        print(f"Open http://localhost:{settings_manager.get('Stream.port')} in your browser")
        
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\nStopping streaming server...")
            streamer.stop()
            print("Streaming server stopped.")
    else:
        print("Failed to start streaming server!")