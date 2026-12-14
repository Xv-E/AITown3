# AITown3

A small open-world play sandbox: locations, people, and items live in **Neo4j**; NPCs plan and talk with an LLM; you play in a browser client.

## What you get

- **Playable web UI** — map, people/things at a location, actions, simulation, character dossiers
- **Template worlds** — JSON scenarios under `worlds/`
- **Director** — sketch an event; AI places people, items, quests and factions on a hand-configured map
- **Living factions** — families, gangs and guilds hold territory, feud, split and rise on their own
- **NPC loop** — goals → PDDL/rule plans → timed actions; dialogue + long-term memory (`:Memory` nodes in Neo4j)
- **LLM inspect** — `/inspect` shows Qwen / local GBNF / PDDL traces

## Requirements

- Python 3.11+ (3.13 works)
- [Neo4j](https://neo4j.com/) 5.18+ reachable over Bolt (default `bolt://localhost:7687`) — NPC memory uses its vector functions
- [SWI-Prolog](https://www.swi-prolog.org/Download.html) 9+ — content packs carry rules as `content/<pack>/rules/*.pl` (e.g. who is hostile and why, what counts as theft)
  - Windows: `winget install SWI-Prolog.SWI-Prolog` (or the installer; let it add `swipl` to `PATH`)
  - macOS: `brew install swi-prolog` · Debian/Ubuntu: `apt install swi-prolog-nox`
- A planning engine for NPC plans: `pip install up-fast-downward` (in requirements.txt; no Java needed)
- Optional: DashScope / OpenAI-compatible key for Qwen (primary LLM)
- Optional: local GGUF + `llama-cpp-python` for GBNF JSON repair

## Setup

```bash
cd AITown3
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

Create a `.env` in the project root (run everything from this directory so `load_dotenv` finds it):

```env
NEO4J_URI=bolt://localhost:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=your_password

# Primary LLM (DashScope OpenAI-compatible)
LLM_PRIMARY=qwen
DASHSCOPE_API_KEY=your_key
OPENAI_BASE_URL=https://dashscope-intl.aliyuncs.com/compatible-mode/v1
OPENAI_MODEL=qwen-flash            # NPC decisions and dialogue: frequent calls, cheap and fast
OPENAI_CREATIVE_MODEL=qwen-plus    # Director / Storyteller / object actions: rare calls, need quality

# Optional local LlamaCpp (GBNF repair only)
# DEFAULT_MODEL_PATH=Models/your-model.gguf

# NPC memory lives in the same Neo4j DB as :Memory nodes (vectors computed locally)
DEFAULT_EMBEDDING_MODEL_PATH=sentence-transformers/all-MiniLM-L6-v2

# Which unread books / known facts make it into prompts once an NPC knows many (agent/recall.py):
# keyword (default) matches words; semantic also uses the embedding model above
# AITOWN_RECALL=semantic
# AITOWN_RECALL_MIN_SIM=0.3
```

Password must match your Neo4j instance or you will get `Unauthorized`.

## Run the play client

One step (Windows): double-click `play.cmd`, or from the project root

```powershell
.\scripts\play.ps1            # server on 8765 in its own window + Bevy client
.\scripts\play.ps1 -Port 8766 -Release -StopServer
```

It reuses a server that already answers on the port, waits for it, builds and starts the client.
Neo4j settings come from `.env` (in a git worktree without one, the main checkout's `.env`).

Or by hand, from the project root:

```bash
python web/server.py --host 127.0.0.1 --port 8765
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765).

The world is the **NPC Lab** (`worlds/lab.json`, the NPC herself in `worlds/lab/npc.json`). If the database is empty when the server starts, it is built automatically; an existing world is left as it is. Load it again any time with `POST /api/worlds/lab/load` (this resets the world and NPC memories).

Useful flags:

| Flag | Meaning |
|------|---------|
| `--reload` | Hot-reload `web/` only (avoid with debugpy breakpoints) |

VS Code / Cursor: launch configs under `.vscode/launch.json` (`AITown3: Web 服务`).

### In the UI

1. **Template worlds** — load a preset from `worlds/*.json` (clears world + memory)
2. **New event** — pick a hand-configured map, then the Director drafts / expands a custom blueprint on it
3. Click exits or map rooms to move; click people/things to act
4. **Simulation** — NPCs (optionally the player) auto-plan with rules or LLM
5. **LLM log** — `/inspect` for decision and dialogue traces

## Template worlds

| Id | Title |
|----|--------|
| `lab` | NPC Lab — one NPC (`worlds/lab/npc.json`) on a tiny homestead, for trying out characters |

Add a new world by placing a JSON file in `worlds/` (filename stem = world id). Any entry of a list in a world file
(a person, an item, a place…) can instead be a path to a JSON file, relative to the world file:
`"persons": [{"name": "Keeper", ...}, "lab/npc.json"]`. The file holds one object or a list of them.

### NPC lab: debug a character by editing its file

An NPC is just text. `worlds/lab.json` has one NPC whose whole definition is `worlds/lab/npc.json`
(personality, background, goal, desire, fear, secret, speech style, and rule properties such as `work`, `hobby`,
`skills`, `hunger`). Edit the file and run:

```bash
python scripts/npc_lab.py                  # 4 game hours from 6:00: every decision (why, the candidates, the plan),
                                           # every action, how her needs move, and what changes in the world
python scripts/npc_lab.py --prompt         # also: the rule lines she gets, what she wants, the full LLM prompt
python scripts/npc_lab.py --watch          # re-run whenever the NPC, world or content rules change
python scripts/npc_lab.py --npc other.json --hours 24 --at 18
python scripts/npc_lab.py --say "How's the field?" --llm   # talk to her / LLM decisions (needs a configured LLM)
python scripts/npc_lab.py --world homestead --who Wren     # any world, any NPC
python scripts/npc_lab.py --world lab_survival         # survival on: she drinks at the tap, eats from the chest
```

In the lab, ask Ada for something in conversation, say a kale stew or a cabbage soup. If she promises (the reply's
`promise` field), the engine posts a request that she has taken on (`content/base/rules/promises.pl`), and her goal
becomes `Fulfil request`. Nothing says how: the planner works it out from the actions and recipes, e.g. pick up two
kale in the yard → walk to the cottage → `craft_kale_stew` at the hearth → walk back → give it to you. The same goes
for anything she could fetch, gather, make or buy. From the lab script: `python scripts/npc_lab.py --say "Could you
make me a kale stew?" --hours 6` (needs an LLM for her reply). Planning needs a planning engine:
`pip install up-fast-downward` (no Java; see Requirements). Small whole-number counters (logs a site still needs, logs left on a tree) are unrolled into levels so those problems stay classical too; numeric problems (and, by default, counts of alike items: planning.json `count_as: "numbers"`) need `up-enhsp` + Java. They go to one resident ENHSP JVM (`planner/enhsp_service/`, started on first use; each solve reloads ENHSP's own classes because it keeps static state); if it can't start, planning fails with "the ENHSP service failed to start: ..." and the error is logged. `AITOWN3_ENHSP_SERVICE=0` goes back to one JVM per solve (`AITOWN3_ENHSP_CDS=0` turns off the class archive kept in `~/.cache/aitown3` for that).

Without an LLM the decisions are the rule-based ones (reproducible, free); the prompt an LLM would get is still printed.
The script rebuilds the Neo4j database.

### Character inner life

Persons may carry optional fields that drive emotional dialogue and motivated requests:

```json
{
  "name": "Ash",
  "desire": "To get through one night without waking in a panic.",
  "fear": "The dark — the fire went out the night the old camp burned.",
  "secret": "Sometimes burns tomorrow's wood just to keep the light high.",
  "bonds": { "Rowan": "owes him their life; hates begging him for wood" }
}
```

- Dialogue prompts include desire / fear and the speaker's **relationship dossier** on the listener (an LLM-written summary, up to five key events, recent dealings and counts; see `content/README.md`). The secret is only confided to family or someone the NPC feels warmly about (warmth ≥ 6).
- `bonds` and `FRIENDS_WITH` / `LIKES` / `RIVALS_WITH` in a world file are history before the game starts: the builder writes them into both people's dossiers.
- When an NPC genuinely asks for help, the reply may carry a `favor` → a `Quest` (`kind=favor`) whose description is the personal reason. It completes when the asker holds the item; helping as the player is remembered in their dossier.
- Dialogue may also update the speaker's `mood`.
- Social relations also accept `RIVALS_WITH` and `FAMILY_OF` (`FAMILY_OF` and `KNOWS` stay graph edges).

### Factions

Worlds may declare factions of any size — a family, a gang, a guild, the town watch, the whole town:

```json
"factions": [
  { "name": "Axemen", "kind": "gang", "scale": "small", "parent": "EmberCamp",
    "goal": "Wood comes first — whoever hauls the logs eats first",
    "members": [{ "name": "Rowan", "role": "boss", "loyalty": 9 }],
    "relations": [{ "with": "BerryCircle", "stance": "rival", "reason": "who eats first" }],
    "standing": { "Traveler": 0 } }
]
```

- `kind` is any word; content rules give each kind its default traits (`content/base/rules/groups.pl`: family, town, guild, crew, gang, order, authority, band, beast, …), so a new kind of group is one line of data. `scale`: small | medium | large; `stance`: allied | friendly | neutral | rival | hostile.
- Families, towns, gangs, friends who banded together and monster packs are all the same kind of thing (a group); a person's `"faction": "beast"` that names no group becomes a group of that kind.
- Membership is inherited up `parent` (at half loyalty), so a town's feud reaches every family in it.
- **Attitude**: when two people meet, shared factions, the stances between their factions, and the other person's standing with your factions give a score (loyal / friendly / neutral / wary / hostile). It goes into dialogue and NPC decision prompts, and counts toward whether a secret is confided.
- **Standing ripples**: giving (+2), attacking (−6), talk outcomes and kept favors change the actor's standing with every faction of the target, and with that faction's allies (same way) and rivals / enemies (opposite way). Small factions react hardest; hurting your own faction counts 1.5×.
- Facts may set `"faction"`: that faction's private business, shared with members, maybe with allies, never with rivals.
- The play UI shows your standing with each faction; dossiers list memberships.

#### Territory and traits

- `territory`: `{"Place": strength 0-10}`. A place is **held** by the faction with the highest strength (≥ 1); the map shows a coloured dot and the tooltip names the holder.
- `traits`: `[{"id": "...", "why": "..."}]`, picked from `expansionist`, `insular`, `welcoming`, `militant`, `pacifist`, `vengeful`, `mercantile`, `zealous`, `secretive`. Each one needs a story reason (`why`) and has a mechanical effect:

| trait | effect |
|-------|--------|
| expansionist | claims ground 1.5× faster |
| insular | claims 0.7×, join threshold +2 |
| welcoming | join threshold −2, good deeds ripple 1.25×, recruits less loyal people |
| militant | wears rivals down 1.5× in contested places, escalates faster |
| pacifist | escalates at half speed, condemns any attack (−1 standing for the attacker) |
| vengeful | wrongs ripple 1.5×, escalates 1.5× |
| mercantile | gifts and favours ripple 1.5×, escalates slower |
| zealous | members' loyalty +0.2 per round, escalates faster |
| secretive | join threshold +1 |

- On a faction's own ground it sees everything: standing changes there count 1.25×. Meeting someone from a rival faction on your ground makes you warier of them (−1 attitude); on their ground, −0.5.

#### Factions evolve on their own

Every `group_tick_hours` (default 6) game hours, the content rules in `content/base/rules/group_life.pl` run a round. After skipping time the engine catches up period by period (at most 8).

1. **Territory**: members standing in a place raise their faction's hold (more loyalty, faster). Unwatched ground loses 0.3 per round. Rival or hostile factions in the same place wear each other down.
2. **Tension**: factions sharing ground build tension (allies ease it). At ±6 (about a game day and a half of friction) the stance moves one step along hostile ↔ rival ↔ neutral ↔ friendly ↔ allied. Parent and child factions never clash.
3. **Loyalty**: rises on your own ground; falls away from it, on hostile ground, when your faction loses ground, or when you dislike its leader.
4. **New factions**, at most one per game day:
   - **splinter**: a member whose loyalty falls to 3 or below walks out with like-minded members (towns don't split);
   - **coalition**: two people from different sides, both barely loyal and close to each other, found their own;
   - **arrival**: newcomers settle an unheld place (`arrival_chance`, default 0.15 per round). They keep unnamed members there until driven out.

   The LLM writes the new faction's name, goal, origin and traits (`agent/rule_extensions.py`), grounded in the founders' lives, the parent faction's history and recent events. Each trait must cite the story. Without an LLM (or with `FACTION_STORY_LLM=0`), the rules' own story is used.
5. **Recruiting, growth, decline**: a faction takes in people on its ground whose loyalty elsewhere has faded. It grows small → medium → large with members plus ground, and dissolves with neither.

Every event goes into the chronicle (`:FactionEvent`, shown in the play UI). Members remember it, and it is announced as news, so NPCs reconsider their plans. Dialogue and decision prompts show each faction's traits, territory and latest history.

Knobs are rule constants in `group_life.pl` (`group_tick_hours`, `max_groups`, `arrival_chance`, …). `POST /api/factions/tick?ticks=N` pushes history forward right away.

#### Joining factions

Each faction has a joining rule (`join_policy`, `join_standing`, `trial`; defaults come from its kind's traits):

| policy | defaults | what it takes |
|--------|----------|---------------|
| `open` | town | standing ≥ threshold, and a member here to ask |
| `sponsor` | guild, crew, other | as `open`, plus a member here who leans ≥ 3 toward you (attitude + warmth from their dossier) |
| `trial` | gang, order, authority | as `open`, then a `Quest(kind=trial)`: hand the leader `trial.item` yourself |
| `closed` | family | outsiders cannot join |

- Being in a faction it is hostile to blocks joining; being in a rival adds +2 to the threshold.
- Joining makes you a `recruit`, raises your standing with the faction by 1, shifts allies (+) and rivals / enemies (−1 / −2), and teaches you the faction's facts. At standing ≥ 7 you become a full `member`.
- Leaving costs −3 standing.
- NPCs who are members are told the real rules when they talk to you, so they don't promise what the game won't allow.
- API: `POST /api/factions/{name}/join` (`{"via": "Rowan"}` optional), `POST /api/factions/{name}/leave`. The play UI shows a join / leave button per faction, with the reason in the tooltip when it is disabled.

## Street economy (`content/streets`, rules in `content/streets/rules/street.pl`)

Money is `cash` items: one note is one dollar. Money never appears or disappears; every transaction moves notes from one pocket to another.

| flow | how |
|------|-----|
| buy food / drink | use a note on a shop (`noodle_stall`, `fishball_cart`, `tea_house`, `bar_counter`, `herbal_counter`): stock −1, the note goes to the shop's `owner`, you get the food |
| restock | a sold-out shop alerts its owner (`works_at`), who buys `supplies` at the `wholesale` (the note goes to the wholesaler) and uses them on the shop (+4 stock). Boats refill the wholesale daily. |
| protection | every shop with a `protection_fee` owes that much per day to the **group that holds its ground, if that group `extorts`** (gangs do) (`(:Faction)-[:EXTORTS {dues}]->(:Item)`). A member runs `collect_dues` there to take what is owed; the boss takes half. |
| wages | factions with `wage` (gangs, the dock crew): the leader pays each member every day |
| rent | a `rent_book` item: each tenant pays the landlord every day; arrears are tracked |

How it ties into factions and the story:

- Each payment strengthens the collecting gang's hold on that place (+0.5). Collecting from an unprotected shop starts a new racket there (+1).
- **Muscling in**: collecting on a rival's ground takes the rival's money, costs −3 standing with them, adds tension between the gangs, and is written into the chronicle.
- A member of a group that `polices` (the `authority` kind) on the spot stops the collection and remembers who tried.
- **Three days behind**: the gang smashes the shop (stock 0, owner hurt and afraid). This adds tension with the owner's `trade_guild` groups (guilds, crews) and goes into the chronicle.
- NPC dialogue and decisions see their cash, what they owe or are owed, and their shop's stock. Routines buy and eat (`"goal": "Use item on", "item_kind": "cash"`, then `"Use item", "item_kind": "food"`) and collect (`"action": "collect_dues"`).
- The play UI shows your cash, the money supply, and every shop's owner, protector, dues and stock. Cash is grouped in the inventory (`Cash ×4`).
- It is all content rules: a world without the `streets` pack has no street economy.

## Homestead life (`content/homestead`)

Residents of a homestead (a group of kind `homestead`) live by their needs, jobs and hobbies, all written as content rules:

- **Needs**: people with a `hunger` property get hungry and tired. They eat what is at hand or in the stockpile, sleep in their own bed (better beds, and beds under a roof, rest them faster) and wake when rested and it is day. Bedless residents claim a free bed at home.
- **Jobs and hobbies**: each resident has a `work` and a `hobby`. A job says what the resident cares about (a meal in the stockpile, firewood in the stockpile, the plots tended), not how to do it. Whatever isn't so goes on the resident's to-do list (`agent/todos.py`) next to promises made to others; during working hours (8–17 without a written routine) the planner gets it done with the actions that exist (recipes, `tend`). Nothing is produced by the rule itself. The list has no ranking: the LLM looks at it when deciding and picks what comes first ("Do to-do"), or something for the resident first. Hobbies (17–21) are how they like to spend the evening: they train a skill and music cheers whoever is around; they make nothing by themselves (carvings come from a recipe).
- Jobs and hobbies are data (`job/2`, `hobby/2` in `content/homestead/rules/jobs.pl`); world files set resident properties under `"props"`.
- **Seasons and weather** (`seasons.pl`): four 7-day seasons; daily weather from per-season odds. Rain waters the fields, storms halt outdoor work, cold nights burn firewood.
- **Farming** (`farming.pl`): plots go fallow → tilled → sown → ripe; they grow a day at a time when watered or rained on, and wither when dry, out of season or left to rot. Anyone `tend`s a plot; each plot carries `needs_care`, which is how a farmer's planner knows to go and tend it. Crops are data (`crop/2`).
- **Crafting**: recipes are data (`content/homestead/recipes/*.json`); each becomes a `craft_<recipe>` action (hold the ingredients, stand by the hearth, bench or block), so NPCs plan with them like any other action. `crafting.pl` only adds the skill gain.
- **Requests** (`requests.pl`): residents post what the household or they themselves lack on a board. Bringing it earns gratitude, loyalty and renown; ignoring it costs goodwill.
- **House rules** (`policies.pl`): edicts placed from the build menu (rest day, rationing, market day, night watch, feast days, work songs). Renown buys more slots, and morale feeds into efficiency.
- **Events** (`events.pl`): pests (kept off by scarecrows or a night watch), winter wolves, storms, and a peddler's cart you can `barter` with.
- **Romance** (`romance.pl`): fondness grows between compatible residents who spend time together. It can lead to sweethearts, jealousy, weddings (a new family group inside the homestead) and break-ups.
- **Ambitions** (`ambitions.pl`): each resident wants something long-term. Achieving it brings pride and loyalty; failing for too long makes them restless, and they may leave.
- All rule panels reach the client in the player state as `panels` (name → content).

## Project layout

```
AITown3/
├── web/           # FastAPI server + static play / inspect UI
├── worlds/        # Template world JSON
├── agent/         # Goals, planning, dialogue, game loop
├── actions/       # Move / talk / use_on / … + world interaction table
├── director/      # Blueprint plan / validate / materialize
├── neo4j/         # Neo4jWorld graph access
├── planner/       # PDDL / unified-planning / BFS pathfinding
├── memory/        # NPC memory (:Memory nodes in Neo4j)
├── utility/       # LLM router, GBNF, env loading
└── test/          # Pytest suite
```

## Tests

```bash
# From project root, with Neo4j up for graph-backed tests
pytest test/ -v
```

Some tests skip if Neo4j or `llama_cpp` is unavailable.

> ⚠️ Graph-backed tests **clear and rebuild the Neo4j database** they connect to. Reload a template world in the UI afterwards. Memory tests also need Neo4j (they only touch their own test NPCs' `:Memory` nodes).

`test/test_sim_regression.py` runs the campfire world for 40 ticks (rule mode, serial and parallel planning) and checks invariants: no errors, every NPC acts, the player never auto-acts.

## Seamless world

The world is one continuous terrain map (`actions/terrain_gen.py`, stored as a `:Terrain` node). Locations divide it the way places divide a real map:

- **Outdoor places** grow out from their centres with noisy borders, so they interlock (the Village wraps around the Forest) instead of being a row of rectangles.
- **Indoor places** (`"indoor": true`, `"parent": "TownSquare"`) are walled rooms in a building that stands inside the parent place. Linked rooms share a building and have doors between them; a room linked to another outdoor place gets a back door onto it.
- **Walls (`#`), hedges/fences (`%`) and water (`~`) are obstacles** and belong to no place. Places are only walkable into each other where the graph says they are adjacent: an open border, a doorway (`+`), or a gate in a fence. Touching places that aren't adjacent get a hedge between them. A locked door item sits in its doorway and blocks it until opened.

```json
{"name": "Forest", "tags": "work,wood", "area": [0, 10, 20, 20]},
{"name": "Tavern", "tags": "food,social", "indoor": true, "parent": "TownSquare", "grid": [16, 12]}
```

**Connectivity comes from the map.** The `ADJACENT_TO` / `LOCKED_ADJACENT_TO` edges in the graph are a summary of the terrain, rewritten by `spatial.sync_adjacency()`: places joined by open ground or an open doorway are `ADJACENT_TO`; places joined only through a locked door are `LOCKED_ADJACENT_TO` (with the door's key). The planner, routines and prompts read those edges as before. A world's `adjacencies` are only the design intent for generating the first map; a `locked` adjacency becomes a locked door item. After that, changes go through the map:

- `spatial.edit_terrain(world, {(x, y): ("#", None), ...})` builds or knocks down walls, opens doorways, lays ground, then re-syncs.
- Script ops: `link` / `unlink` of two Locations with `ADJACENT_TO` cut a passage / wall them off on the map; `spawn_location` grows the new place onto the map; setting a door's `locked` re-syncs (`graph_ops.apply_all`).
- An edge added straight to the graph with no passage on the map is dropped at the next sync.

`area` / `map` place a location's centre (optional); `grid` sets its rough size. The same world always gets the same map. A world can also hand-draw its map: `"terrain": {"rows": [...], "legend": {"V": "Village", "t": "Tavern"}}` with `#`, `%`, `~`, `+` and spaces as above. Places a questline adds later grow into the wilderness next to their neighbour; existing ground isn't touched.

- **AI reasons in regions** (PDDL, routines, knowledge, the Storyteller): "go to the Forest", "chop the OakTree".
- **The world runs in cells** (`actions/spatial.py`): people have world coordinates; `move` and "walk up to the target first" become A* paths whose length sets the action's duration (`WALK_CELLS_PER_SEC`). The path goes to the client so NPCs walk it in time.
- **Who is around** is distance-based (`VIEW_RADIUS`), not same-region, but walls hide people: someone indoors can't see someone outside, and the other way round.
- **The player walks freely**: the client reports the player's cell (`POST /api/player/position`); crossing into another region changes their region on the server.
- The play state's `world` block carries every region, item and person in world cells.

Coordinates: `Person.x/y` are world cells; `Item.x/y` stay local to the item's region (add the region's `area_x/area_y`, which is the bounding box of its ground on the map). Items are only placed on the location's own ground, never in walls, doorways or a nested building.

## Ownership, hostility and combat

**Ownership** (`agent/ownership.py`, `(:Person)-[:OWNS]->(:Item)`): what you start out holding, pick up when it's nobody's, gather or make is yours. Giving, buying and selling hand it over; stolen goods still belong to the owner when they change hands. Taking a living person's thing (not an ally's) is **theft**: everyone who can see you (`VIEW_RADIUS`, not through walls) records it (`WITNESSED`), the owner likes you less (−5), onlookers too (−2). Give it back to win some of that back. The dead own nothing, so their things are lootable. The client shows whose things are whose and offers "Steal (Mira's)" instead of "Pick up".

**Hostility** (`combat.hostility(a, b)`, the reason `a` treats `b` as an enemy): `attacked me` / `fighting` (within two game hours), `faction` (different factions where one is `monster` / `bandit` / …: set `"faction"` on a person), `criminal` (a person with `"guard": true` saw them steal or assault), `hatred` (feeling ≤ −6), `war` (alliances at war). The first four make NPCs attack; the last two only when they are clearly stronger. The client shows hostile people's names in red.

**Combat**: `attack` does one `strike`: damage = power + best held weapon (`Item.damage`) − target's armour (`Item.armor`), at least 1. At 0 HP a person dies, drops everything on the ground and owns nothing. The victim (−4), their allies (−3) and onlookers (−2) think worse of the attacker; an unprovoked attack is a crime the witnesses remember. NPCs react by rule before anything else (`GameLoop._combat_step`): hit back or chase, flee to a neighbouring place without enemies when losing at low HP, and drop what they were doing if they get hit. HP regenerates for people who aren't fighting. The LLM sees enemies and owners in its prompt.

## Object actions

Interactive objects (a tree, a dial…) list what can be done with them in their script, as **data**: the same `requires` / `effects` primitives as the content-pack actions.

```json
"script": {
  "initial_state": {"logs": 3},
  "on_tick": [{"op": "add_prop", "prop": "logs", "delta_per_sec": 0.02, "max": 3}],
  "actions": [
    {"id": "chop", "label": "Chop for wood",
     "requires": [{"op": "prop_gte", "entity": "@target", "prop": "logs", "value": 1,
                   "message": "@target has no good branches left; give it a few hours"}],
     "effects": [{"op": "spawn_item", "archetype": "firewood", "held_by": "@actor"},
                 {"op": "add_prop", "entity": "@target", "prop": "logs", "delta": -1, "min": 0}],
     "narrative": "@actor chops a dry log from @target."}
  ]
}
```

Placeholders: `@actor`, `@target` (the object), `@here` (where it stands). The engine adds "actor is alive and next to the object".

- **Same for everyone**: the player's menu, NPC decisions and the planner all see these actions. The play state lists each object's actions with `available` / `reason`, so the player sees what they can do right now and why the rest can't be done.
- **Validated** (`agent/ephemeral_action_dsl.py`); `test/test_authored_actions.py` checks every action in `worlds/*.json`.
- **Planned with**: the PDDL compiler turns each action into a normal PDDL action, so "campfire fuel ≥ 80" is solved as chop → walk back → feed the fire, and an NPC can work out how to solve the dial — no hand-written rules.

**LLM-invented actions are off by default** so the world stays predictable. With `AITOWN3_INVENT_ACTIONS=1`, objects without authored actions get 2–4 actions invented by the LLM in the same format (validated, with one round of error feedback). Authored actions always take priority.

## Questlines (Director v2)

`quest/` adds a questline **into the running world** — new regions, people, items with object actions, clues, and 2–6 stages — without clearing anything.

```bash
curl -X POST http://127.0.0.1:8765/api/questlines/draft -H "Content-Type: application/json" -d "{\"theme\": \"someone steals from the camp at night\"}"
curl -X POST http://127.0.0.1:8765/api/questlines/apply -H "Content-Type: application/json" -d "{}"
curl http://127.0.0.1:8765/api/questlines
```

1. **Draft** (`quest/author.py`): the creative model writes a JSON patch from a digest of the world (people, places, grudges, story arc). Obvious slips are fixed automatically; anything else is sent back with its previous answer so it edits rather than rewrites.
2. **Validate** (`quest/spec.py`): names, places, people and every condition / reward / object action use the same primitives and rules as object actions.
3. **Prove it's playable** (`quest/verify.py`): on an in-memory copy of the world, each stage becomes a PDDL action (*conditions → reward*) and the planner must finish the line as the player. Rejected: unreachable stages (the first one is named), stages already true at the start, and stages that complete the moment the previous one does. The plan is returned as a walkthrough.
4. **Apply** (`quest/apply.py`): written incrementally after re-checking against the world as it is now; new regions are laid out next to the map.
5. **Play** (`quest/runtime.py`, a `GameLoop` hook): each tick the current stage's conditions are checked; on completion the reward is applied, the news goes to everyone and the next stage's giver is prompted. The current objective shows under the Bevy clock.

Only `spatial`/`graph_ops`/`compiler` are reused; the engine sees questlines only through `GameLoop.hooks` and the compiler's generic `extra_actions`.

## Storyteller and plan conflicts

While the simulation runs, the **Storyteller** (`agent/storyteller.py`) reads the camp every few game hours — who is doing what, recent plan conflicts, grudges, public news — and asks the LLM where the story goes next. It can only act through three validated beats:

| Beat | Effect |
|------|--------|
| `announce` | Public event: chronicle entry + a news trigger for everyone |
| `whisper` | Private rumour / thought for one NPC; `urgent` interrupts their current plan |
| `adjust` | Modest change to a number an item's script actually uses (e.g. wind drains campfire `fuel`) |

LLM calls run off the tick thread and apply on a later tick. Without an LLM (rule mode) it falls back to templates. The current arc is in the play state (`simulation.story`) and shown under the Bevy clock.

**Plan conflicts** (`agent/conflicts.py`): when an NPC takes or uses up an item that someone else's plan relies on — after that person decided on the plan — the other plan is interrupted and replanned, both get a trigger, and the loser's dossier records `took_needed` against the taker. Grudges show up through dossiers in each NPC's LLM prompt and feed the Storyteller. Recent conflicts are in `simulation.conflicts`.

**NPC tool calls** (`agent/npc_tools.py`, off by default): with `AITOWN3_NPC_TOOLS=on` (or `talk` / `decide`, or a per-NPC `Person.tools`, settable with `POST /api/characters/{name}/brain` `{"brain": "llm", "tools": "on"}`) an LLM NPC can call tools before it decides or replies: `recent_history`, `search_memory`, `check_bag`, `look_around`, `relationships`, `faction_standing` (groups, read from the rules), `open_favors`, and, only while replying in a conversation, `give_item` / `give_cash` plus one `do_<action>` tool per content action marked `"talk": true` (base: `pick_up`, `drop`; rpg: `propose_alliance`; see `content/README.md`). A new in-talk behaviour is usually just that flag on an action plus its rules — no Python. Hand-overs go through the action registry (`give`'s rules) and the same after-effects as a planned give (`relations.after_action`: `job_board.on_give` closes a matching request — including one promised in talk — and the content rules' `after(give(...))` effects fire; then favors settle), so a refused give changes nothing. At most `AITOWN3_NPC_TOOL_CALLS` (4) calls per turn and 2 hand-overs; native function calling is used when the provider accepts `tools`, otherwise a JSON `{"tool": ..., "args": ...}` protocol (`AITOWN3_NPC_TOOLS_NATIVE=auto|1|0`). In the chat box the client shows what the NPC looked up or did as a small grey aside above the reply (`dialogue.aside`). Calls show in the NPC's History and in `/inspect` as `npc_tools` traces. Dialogue prefetched in the background only looks things up, it never hands anything over. Rule mode (no LLM) is unaffected.

## Performance knobs

| Env var | Default | Meaning |
|---------|---------|---------|
| `AITOWN3_PLAN_WORKERS` | `4` | NPCs that decide/plan in parallel per tick (`1` = serial) |
| `AITOWN3_UP_TIMEOUT` | `20` | Seconds before a unified-planning solve falls back |
| `AITOWN3_STORYTELLER` | `1` | `0` turns the Storyteller off |
| `AITOWN3_CHAT_PAUSE_SECONDS` | `60` | While an NPC is talking with the player the world clock stops; it starts again when the chat is closed or the player has said nothing for this many real seconds (`0` = never stop) |
| `OPENAI_CREATIVE_MODEL` | `OPENAI_MODEL` | Model for the Director, Storyteller and object-action generation |
| `AITOWN3_INVENT_ACTIONS` | `0` | `1` lets the LLM invent actions for objects that have none authored |
| `AITOWN3_STORY_HOURS` | `4` | Game hours between story beats |
| `AITOWN3_NPC_TOOLS` | `off` | `on` / `talk` / `decide`: LLM NPCs call tools (look things up, hand items over) — see *NPC tool calls* |
| `AITOWN3_NPC_TOOL_CALLS` | `4` | Max tool calls per decision / reply |

Within a tick, identical read queries hit Neo4j once (`Neo4jWorld.read_cache`); any write query invalidates the cache.

## Architecture (short)

```
Browser UI ──HTTP──► web/server.py
                         │
         ┌───────────────┼───────────────┐
         ▼               ▼               ▼
    Neo4jWorld      WorldSimulator    LLM / GBNF
    (graph)         (GameLoop ticks)  (dialogue + goals)
         ▲               │
         └──── actions / planner / director ────┘
```

- **State** — people, items, locations, facts, quests in Neo4j
- **Interactions** — item `effects_on` × target `accepts_from` compile to temporary `use_on` ops
- **Planning** — goal terms → rule pathfinding and/or PDDL; feasibility gate before commit
- **Memory** — per-character `:Memory` nodes (actions, dialogue, observations) in Neo4j, stamped with game time; semantic search via local embeddings
- **Packs per world** — a world file lists the content packs it uses (`"packs": ["homestead"]`); each `pack.json` lists what it `requires`. Building a world loads just those (plus `base` and the requirements) and records them on the graph, so a save or a restarted server runs with the same rules. No `packs` means every pack; `AITOWN_CONTENT_PACKS` overrides both
- **Rules** — content packs add Prolog rules (`content/<pack>/rules/*.pl`, format in `content/README.md`). The engine only reads the graph into facts, asks the rules, and writes back the effects they return as ordinary graph ops; `base` uses this for every action's aftermath (ownership, gifts, trades, theft, assault) as well as hostility with reasons and the forecasts NPCs see before acting

## License

Private / unspecified — add a license if you publish the repo.
