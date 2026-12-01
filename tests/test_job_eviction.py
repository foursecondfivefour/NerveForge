import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nerveforge import bridge


class CommandEvictionTests(unittest.TestCase):
    def setUp(self):
        self.saved_commands = dict(bridge.commands)
        self.saved_active = bridge.active_id

    def tearDown(self):
        bridge.commands.clear()
        bridge.commands.update(self.saved_commands)
        bridge.active_id = self.saved_active

    def test_prune_keeps_pending_and_bounds_history(self):
        bridge.commands.clear()
        for index in range(150):
            cid = f"old-{index}"
            bridge.commands[cid] = {"id": cid, "status": "done", "created_at": float(index)}
        pending_id = "pending-1"
        bridge.commands[pending_id] = {"id": pending_id, "status": "pending", "created_at": 9999.0}
        bridge.prune_commands(keep=100)
        self.assertIn(pending_id, bridge.commands)
        self.assertLessEqual(len(bridge.commands), 101)

    def test_register_pending_prunes_history(self):
        bridge.commands.clear()
        bridge.active_id = None
        for index in range(150):
            cid = f"old-{index}"
            bridge.commands[cid] = {"id": cid, "status": "done", "created_at": float(index)}
        item, error = bridge.register_pending({"kind": "command", "command": "true"})
        self.assertIsNone(error)
        self.assertIn(item["id"], bridge.commands)
        self.assertLessEqual(len(bridge.commands), 101)


if __name__ == "__main__":
    unittest.main()
