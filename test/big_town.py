"""A 26-place town built from the real content packs (diner + village + rpg), no Neo4j: test_hierarchy uses it."""
import json

LINKS = [("Square", "Diner"), ("Square", "Market"), ("Market", "Garden"), ("Square", "Lodgings"),
         ("Square", "Road1"), ("Road1", "Road2"), ("Road2", "Road3"), ("Road3", "Forest"), ("Forest", "Grove"),
         ("Road2", "Sawmill"), ("Sawmill", "Shed"), ("Road1", "Riverbank"), ("Riverbank", "Pier"),
         ("Garden", "Field1"), ("Field1", "Field2"), ("Field2", "Field3"), ("Field3", "Field4"), ("Field2", "Field5"),
         ("Field5", "Field6"), ("Lodgings", "Alley1"), ("Alley1", "Alley2"), ("Alley2", "Alley3"),
         ("Square", "Hall"), ("Market", "Chapel")]
LOCKED = [("Hall", "Vault")]


def town(need_log=4, logs=None, tree=3):
    from compiler import Snapshot
    from test_pddl_compiler import _item

    logs = logs if logs is not None else {"Sawmill": 2, "Forest": 4}
    s = Snapshot()
    places = {p for l in LINKS + LOCKED for p in l}
    for p in places:
        s.objects[p] = ("Location", {})
    people = {"Kai": "Square", "Ren": "Diner", "Ada": "Lodgings", "Marta": "Diner", "Bo": "Market", "Oskar": "Square"}
    for who, at in people.items():
        s.objects[who] = ("Person", {"hp": 100})
        s.location[who] = at

    def put(name, arch, at, **extra):
        s.objects[name] = _item(arch, **extra)
        if at in people:
            s.holder[name] = at
        elif at in s.objects and s.objects[at][0] == "Item":
            s.edges.setdefault("CONTAINS", set()).add((at, name))
        else:
            s.location[name] = at

    put("Counter", "diner_counter", "Diner")
    put("Stove", "stove", "Diner")
    put("Pantry", "chest", "Diner")
    put("P1", "produce", "Pantry")
    put("Patch", "produce_patch", "Garden")
    put("Site", "house_site", "Square", need_log=need_log)
    put("Workshop", "workbench", "Sawmill")
    put("Axe1", "axe", "Shed")
    i = 0
    for where, n in logs.items():
        for _ in range(n):
            i += 1
            put(f"Log{i}", "log", where)
    if tree:
        s.objects["Oak"] = ("Item", {"item_kind": "tree", "portable": False, "logs": tree, "value": 0})
        s.location["Oak"] = "Grove"
    put("Spot", "fishing_spot", "Pier")
    put("Rod", "fishing_rod", "Alley3")
    # vault: locked door in Hall, key at the Pier
    effect = {"target": "VaultDoor", "consume": False,
              "preconditions": [{"op": "prop_eq", "entity": "VaultDoor", "label": "Item", "prop": "locked", "value": True},
                                {"op": "has_item", "person": "@actor", "item": "@tool"}],
              "ops": [{"op": "set_prop", "entity": "VaultDoor", "label": "Item", "prop": "locked", "value": False},
                      {"op": "link", "a": "Hall", "a_label": "Location", "b": "Vault", "b_label": "Location",
                       "rel": "ADJACENT_TO", "bidirectional": True}]}
    s.objects["Key1"] = ("Item", {"portable": True, "item_kind": "key", "value": 1, "effects_on": json.dumps([effect])})
    s.objects["VaultDoor"] = ("Item", {"portable": False, "item_kind": "door", "locked": True, "connects_to": "Vault",
                                       "accepts_from": json.dumps(["Key1"])})
    s.objects["Gold"] = ("Item", {"portable": True, "item_kind": "gold", "value": 50})
    s.location.update(Key1="Pier", VaultDoor="Hall", Gold="Vault")
    s.edges["ADJACENT_TO"] = {(a, b) for a, b in LINKS} | {(b, a) for a, b in LINKS}
    s.edges["LOCKED_ADJACENT_TO"] = {(a, b) for a, b in LOCKED} | {(b, a) for a, b in LOCKED}
    return s


def need(n):
    return [{"op": "prop_lte", "entity": "Site", "prop": "need_log", "value": 0}], n


SCENARIOS = [
    # name, actor, goal, town kwargs
    ("plank (logs + bench at Sawmill)", "Kai", [{"op": "has_item", "person": "@self", "item": "kind:plank"}], {}),
    ("site needs 4 logs", "Kai", need(4)[0], {"need_log": 4}),
    ("site needs 6 (2 Sawmill+4 Forest)", "Kai", need(6)[0], {"need_log": 6}),
    ("site needs 10 (3 places, 12 logs)", "Kai", need(10)[0], {"need_log": 10, "logs": {"Sawmill": 3, "Forest": 5, "Field4": 4}}),
    ("site needs 8 (only 6 + tree)", "Kai", need(8)[0], {"need_log": 8}),
    ("stew pot (pantry + garden)", "Ren", [{"op": "has_item", "person": "@self", "item": "kind:dish"}], {}),
    ("gold in locked vault (key at Pier)", "Ada", [{"op": "has_item", "person": "Ada", "item": "Gold"}], {}),
    ("a fish (rod in Alley3, Pier)", "Oskar", [{"op": "has_item", "person": "@self", "item": "kind:fish"}], {}),
]
