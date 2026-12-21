"""不启动产品进程、不写证据的 LIFE-03 假绿回归。"""
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_process_lifecycle_e2e.py"
spec = importlib.util.spec_from_file_location("lifecycle_guard_subject", SCRIPT)
subject = importlib.util.module_from_spec(spec)
spec.loader.exec_module(subject)


class GuardTests(unittest.TestCase):
    def test_terminal_events_must_exist_and_match(self):
        self.assertFalse(subject.terminal_events_match([], "succeeded"))
        self.assertFalse(subject.terminal_events_match(["cancelled"], "succeeded"))
        self.assertFalse(subject.terminal_events_match(["succeeded", "cancelled"], "succeeded"))
        self.assertTrue(subject.terminal_events_match(["succeeded", "succeeded"], "succeeded"))

    def test_ffmpeg_not_ffprobe_and_query_errors_propagate(self):
        with patch.object(subject, "process_tree_ffmpeg", return_value=[{"pid": 4, "name": "ffprobe.exe"}]):
            self.assertEqual(subject.wait_ffmpeg_child(1, 0.001), [])
        with patch.object(subject, "process_tree_ffmpeg", return_value=[{"pid": 7, "name": "ffmpeg.exe"}]):
            self.assertEqual(subject.wait_ffmpeg_child(1, 1)[0]["pid"], 7)
        with patch.object(subject, "process_tree_ffmpeg", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                subject.wait_ffmpeg_child(1, 1)

    def test_process_lookup_unavailable_is_not_empty(self):
        with patch.dict(sys.modules, {"psutil": None}):
            with self.assertRaises(ImportError):
                subject.process_tree_ffmpeg(123)
        fake = Mock()
        fake.Process.side_effect = PermissionError("denied")
        with patch.dict(sys.modules, {"psutil": fake}):
            with self.assertRaises(PermissionError):
                subject.process_tree_ffmpeg(123)

    def test_success_requires_real_probe(self):
        final = {"result": {"output_files": ["output.mp4"]}}
        with patch.object(subject.Path, "is_file", return_value=True), patch.object(subject, "probe_duration", return_value=0.0) as probe:
            self.assertFalse(subject.validate_success_output(final, 1, "ffprobe")[0])
            probe.assert_called_once()
        with patch.object(subject.Path, "is_file", return_value=True), patch.object(subject, "probe_duration", return_value=3.0):
            self.assertTrue(subject.validate_success_output(final, 1, "ffprobe")[0])
            self.assertFalse(subject.validate_success_output(final, 1, None)[0])
            self.assertFalse(subject.validate_success_output(final, 0, "ffprobe")[0])
        with patch.object(subject.Path, "is_file", return_value=True), patch.object(subject, "probe_duration", return_value=float("inf")):
            self.assertFalse(subject.validate_success_output(final, 1, "ffprobe")[0])


if __name__ == "__main__":
    unittest.main()
