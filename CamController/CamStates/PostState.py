# This software-file was created by Pär Sundbäck and is part of the PyRpiCamController project
# The complete project is available at: https://github.com/teddycool/PyRpiCamController
# The project is licensed under GNU GPLv3, check the LICENSE file for details.

__author__ = 'teddycool'

import time
from CamStates import BaseState
from Cam import CamBase
import cv2
#from Vision import MotionDetector
import logging
import sys
# Import vision pipeline components
from Vision.pipeline.ImageProcessor import ImageProcessor
from Vision.pipeline.processors.MotionDetectionProcessor import MotionDetectionProcessor

logger = logging.getLogger("cam.state.poststate")

class PostState(BaseState.BaseState):
    def __init__(self):
        super(PostState, self).__init__()
        self._cam = None
        self._image_processor = None
        self._publishers = []
        self._lastsent = 0
        self._stage_ms = {
            "camera_capture": 0.0,
            "vision_processing": 0.0,
            "jpeg_encode": 0.0,
            "publisher_total": 0.0,
            "total_capture": 0.0,
            "capture_attempts": 0,
        }
        return

    def initialize(self, settings):
        super().initialize(settings)
        logger.debug ("PostState initialize..")
         #Setup Cam
        self._lastsent = 0 #Force first image
        self._cam = CamBase.get_cam(settings["CamChip"])
        logger.debug ("CamType: " + str(self._cam))
        self._cam.start(settings)
        # Initialize vision pipeline
        self._image_processor = ImageProcessor()
        
        # Configure motion detection processor if enabled
        motion_config = settings.get("Cam", {}).get("MotionDetector", {})
        if motion_config.get("active"):
            motion_processor = MotionDetectionProcessor()
            motion_settings = {
                'enabled': True,
                'motion_threshold': motion_config.get("motioncount"),
                'history': motion_config.get("history"),
                'detect_motion_areas': True,
                'min_motion_area': 100
            }
            motion_processor.initialize(motion_settings)
            self._image_processor.add_processor(motion_processor)
            logger.info("Motion detection processor added to pipeline")
        
        #create the publishers using the settings from the config ["Cam"]["publishers"]
        self._publishers = []
        for pub_type, pub_settings in settings["Cam"]["publishers"].items():
            if pub_type == "url" and pub_settings.get("publish", True):
                from Publishers.HttpPublisher import HttpPublisher
                location = pub_settings.get("location", "")
                if isinstance(location, dict):
                    location = location.get("value", "")
                publisher = HttpPublisher(location if isinstance(location, str) else "")
                publisher.initialize(settings)
                self._publishers.append(publisher)
            elif pub_type == "file" and pub_settings.get("publish", True):
                from Publishers.FilePublisher import FilePublisher
                publisher = FilePublisher()
                publisher.initialize(settings)
                self._publishers.append(publisher)
            else:
                logger.warning(f"Unsupported or disabled publisher type: {pub_type}")
        
        logger.info(f"Vision pipeline configured with {len(self._image_processor)} processors")
        return

    def update(self, context):        
        #Don't care about motion detection right now...
        #TODO: add support for schedule
        if time.time() - self._lastsent > self._settings.get("Cam", {}).get("timeslot", 60):
            logger.debug ("PostState will try to update and send new image..")       
            currentImage = None
            camupdated = False
            capture_started = time.perf_counter()
            try:
                context._display.image_post()
                camera_started = time.perf_counter()
                self._cam.update()
                camupdated = True
                self._stage_ms["camera_capture"] = (time.perf_counter() - camera_started) * 1000.0
            except Exception as e:
                logger.error(f"PostState update failed. Cam will try to continue. Exception: {e}", exc_info=True)

            try:
                if camupdated:
                    current_image = self._cam.current_image
                    current_metadata = self._cam.current_metadata

                    if current_image is None:
                        logger.error("Camera returned no image, skipping processing and upload.")
                    else:
                        vision_started = time.perf_counter()
                        processed_image, enriched_metadata = self._image_processor.process(
                            current_image,
                            current_metadata
                        )
                        self._stage_ms["vision_processing"] = (time.perf_counter() - vision_started) * 1000.0
                        currentImage = processed_image

                        # Encode and publish the processed image
                        try:
                            final_metadata = current_metadata.copy() if current_metadata else {}
                            if enriched_metadata:
                                final_metadata.update(enriched_metadata)

                            encode_started = time.perf_counter()
                            encode_ext = ".jpg"
                            ok, encoded_image = cv2.imencode(encode_ext, currentImage)
                            self._stage_ms["jpeg_encode"] = (time.perf_counter() - encode_started) * 1000.0
                            if not ok:
                                raise RuntimeError(f"Open-cv imencode failed for format {encode_ext}")

                            publisher_started = time.perf_counter()
                            for publisher in self._publishers:
                                if publisher.publish(encoded_image, final_metadata):
                                    logger.debug(
                                        "Posted %s image-data to %s",
                                        encode_ext,
                                        type(publisher).__name__,
                                    )
                                else:
                                    logger.error(
                                        "Publisher %s failed to publish image",
                                        type(publisher).__name__,
                                    )
                            self._stage_ms["publisher_total"] = (time.perf_counter() - publisher_started) * 1000.0
                        except Exception as e:
                            logger.error(f"Open-cv imencode failed. Cam will try to continue. Exception: {e}", exc_info=True)
                else:
                    logger.error("currentImage is None, skipping processing and upload.")
            except:
                logger.warning ("PostState update catched an exception but will continue. %s" % str(sys.exc_info()))
            finally:
                self._stage_ms["total_capture"] = (time.perf_counter() - capture_started) * 1000.0
                self._stage_ms["capture_attempts"] += 1
                self._lastsent = time.time()
                context._display.off()
        return

    def get_metrics(self):
        """Return publisher metrics for the still-image pipeline."""
        publisher_metrics = {}
        for publisher in getattr(self, "_publishers", []):
            try:
                metrics = publisher.get_metrics() if hasattr(publisher, "get_metrics") else {}
            except Exception as e:
                logger.debug("Failed to collect metrics from %s: %s", type(publisher).__name__, e)
                metrics = {}

            publisher_metrics[type(publisher).__name__] = metrics

        camera_metrics = None
        if self._cam is not None and hasattr(self._cam, "get_metrics"):
            try:
                camera_metrics = self._cam.get_metrics()
            except Exception as e:
                logger.debug("Failed to collect camera metrics from PostState camera: %s", e)

        return {
            "camera_type": type(self._cam).__name__ if self._cam is not None else None,
            "publisher_count": len(getattr(self, "_publishers", [])),
            "camera": camera_metrics,
            "publishers": publisher_metrics,
            "stages_ms": dict(getattr(self, "_stage_ms", {})),
        }
    
   
    def cleanup(self):
        """Clean up resources for settings reload"""
        logger.info("PostState cleanup for settings reload...")
        try:
            # Temporarily stop the camera for settings reload
            if hasattr(self, '_cam') and self._cam:
                logger.info("Stopping camera for settings reload")
                self._cam.stop()
                self._cam = None
            for publisher in getattr(self, "_publishers", []):
                publisher.cleanup()
            self._publishers = []
        except Exception as e:
            logger.error(f"Error during PostState cleanup: {e}")

    def dispose(self):
        """Release all resources during final shutdown."""
        self.cleanup()
