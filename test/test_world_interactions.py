"""世界临时交互编译（无需 Neo4j）。"""

from __future__ import annotations

import os
import sys
import unittest

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
for sub in ("actions", "director"):
    p = os.path.join(_ROOT, sub)
    if p not in sys.path:
        sys.path.insert(0, p)


class TestWorldInteractionsCompile(unittest.TestCase):

    def test_accepts_from_required(self):
        from blueprint import ItemSpec, EventBlueprint, LocationSpec
        from world_interactions import compile_interactions_from_blueprint

        bp = EventBlueprint(
            title="t",
            premise="p",
            locations=[LocationSpec(name="Hall")],
            items=[
                ItemSpec(
                    name="KeyA",
                    effects_on=[{"target": "DoorA", "ops": [{"op": "set_prop", "entity": "DoorA", "label": "Item", "prop": "locked", "value": False}]}],
                ),
                ItemSpec(name="DoorA", item_kind="door", locked=True, accepts_from=[]),
            ],
        ).normalized()
        self.assertEqual(compile_interactions_from_blueprint(bp), [])

        bp2 = EventBlueprint(
            title="t",
            premise="p",
            locations=[LocationSpec(name="Hall")],
            items=[
                ItemSpec(
                    name="KeyA",
                    effects_on=[{"target": "DoorA", "ops": []}],
                ),
                ItemSpec(name="DoorA", item_kind="door", locked=True, accepts_from=["KeyA"]),
            ],
        ).normalized()
        self.assertEqual(len(compile_interactions_from_blueprint(bp2)), 1)

if __name__ == "__main__":
    unittest.main()
