"""Regression tests for persisted alarm state."""
import tempfile
import unittest
from pathlib import Path

from alarm_mcp.models import Alarm, Store


class TestStore(unittest.TestCase):
    def test_done_alarm_survives_restart(self):
        with tempfile.TemporaryDirectory(prefix="alarm-mcp-model-test-") as tmpdir:
            state_file = Path(tmpdir) / "state.json"
            store = Store(state_file)
            alarm = Alarm(condition="demo condition", label="Codex demo")
            alarm.status = "done"
            store.put(alarm)

            reloaded = Store(state_file)

            self.assertEqual(len(reloaded.all()), 1)
            self.assertEqual(reloaded.get(alarm.id).status, "done")


if __name__ == "__main__":
    unittest.main()
