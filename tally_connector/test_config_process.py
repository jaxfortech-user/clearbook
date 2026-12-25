import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import config


class SetupIsolationTests(unittest.TestCase):
    def test_frozen_wizard_gets_independent_pyinstaller_environment(self):
        with patch.object(sys, "frozen", True, create=True), patch.object(
            config.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)
        ) as run:
            self.assertTrue(config._run_setup_process())
        self.assertEqual(run.call_args.args[0], [sys.executable, "--configure"])
        self.assertEqual(run.call_args.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")

    def test_existing_config_never_opens_wizard(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            config, "get_config_dir", return_value=Path(directory)
        ), patch.object(config, "_import_setup_file"), patch.object(config, "_run_setup_process") as wizard:
            (Path(directory) / "config.json").write_text(json.dumps({"api_key": "cb_test"}))
            self.assertEqual(config.load_config()["api_key"], "cb_test")
            wizard.assert_not_called()

    def test_first_run_reads_config_written_by_child(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            config, "get_config_dir", return_value=Path(directory)
        ), patch.object(config, "_import_setup_file"):
            def save_in_child():
                (Path(directory) / "config.json").write_text(json.dumps({"api_key": "cb_test"}))
                return True
            with patch.object(config, "_run_setup_process", side_effect=save_in_child), patch.object(
                config, "_show_setup_wizard"
            ) as direct:
                self.assertEqual(config.load_config()["api_key"], "cb_test")
                direct.assert_not_called()

    def test_cancel_and_missing_saved_key_stop_startup(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            config, "get_config_dir", return_value=Path(directory)
        ), patch.object(config, "_import_setup_file"):
            with patch.object(config, "_run_setup_process", return_value=False):
                with self.assertRaises(SystemExit):
                    config.load_config()
            with patch.object(config, "_run_setup_process", return_value=True):
                with self.assertRaises(RuntimeError):
                    config.load_config()

    def test_direct_wizard_rejects_background_thread(self):
        errors = []
        def invoke():
            try:
                config._show_setup_wizard(Path("unused"))
            except RuntimeError as exc:
                errors.append(str(exc))
        thread = threading.Thread(target=invoke)
        thread.start()
        thread.join()
        self.assertEqual(len(errors), 1)


if __name__ == "__main__":
    unittest.main()
