from __future__ import annotations

import io
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app_logging


class AppLoggingTests(unittest.TestCase):
    def test_console_and_rotating_file_are_configured_once(self) -> None:
        logger = logging.Logger("test-app-logging")
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(app_logging, "logger", logger), \
                patch.object(app_logging, "LOG_DIR", Path(directory)), \
                patch("sys.stderr", new_callable=io.StringIO) as console:
            try:
                app_logging.configure_logging()
                app_logging.configure_logging()
                self.assertEqual(len(logger.handlers), 2)
                app_logging.log_event(logging.INFO, "batch.failed", job_id="test-job", stage="grading")
                content = (Path(directory) / "app.log").read_text(encoding="utf-8")
                self.assertIn('"event": "batch.failed"', content)
                self.assertEqual(console.getvalue(), content)
                file_handler = next(handler for handler in logger.handlers
                                    if isinstance(handler, logging.handlers.RotatingFileHandler))
                self.assertEqual(file_handler.maxBytes, 5 * 1024 * 1024)
                self.assertEqual(file_handler.backupCount, 3)
            finally:
                for handler in logger.handlers:
                    handler.close()
