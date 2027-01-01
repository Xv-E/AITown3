# AITown3

A small open-world play sandbox: locations, people, and items live in **Neo4j**; NPCs plan and talk with an LLM; you play in a browser client.

## What you get

- **Playable web UI** — map, people/things at a location, actions, simulation, character dossiers
- **Template worlds** — JSON scenarios under `worlds/`
- **Director** — sketch an event; AI places people, items, quests and factions on a hand-configured map
- **Living factions** — families, gangs and guilds hold territory, feud and rise on their own (stopped by default: `AITOWN3_FACTIONS=1`)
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
OPENAI_CREATIVE_MODEL=qwen-plus    # New events / questlines / object actions: rare calls, need quality

# Optional decision-model (yes/no and pick-one judgments, ~50 ms, no text): what a hungry or thirsty NPC has, did a talk strike a deal,
# which action to take on an item. Unset = those judgments use the wording rules / OPENAI_MODEL as before.
# DASHSCOPE_WORKSPACE_ID=your_workspace_id   # endpoint https://<id>.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/systemone
# DASHSCOPE_REGION=ap-southeast-1           # or DECISION_MODEL_URL=<full systemone URL>; DECISION_MODEL=0 turns it off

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

The game uses the server's default database (`neo4j`; set `NEO4J_DATABASE` to use another). The tests
wipe and rebuild their database, so they always run in a separate one, `aitowntest` (override with
`NEO4J_TEST_DATABASE`), which they create on first run. That needs Neo4j Enterprise / Desktop (several
databases); where it can't be created, the graph tests are skipped rather than touching the game's world.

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

The world is **The Copper Pot** diner town (`worlds/diner.json`, its people in `worlds/diner/*.json`). If the database is empty when the server starts, it is built automatically; an existing world is left as it is (`AITOWN3_DEFAULT_WORLD` picks another). Load it again any time with `POST /api/worlds/diner/load` (this resets the world and NPC memories).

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
| `diner` | The Copper Pot — a small diner town (owner Marta, her regulars and passers-by); the default world |
| `lab_survival` | A tiny survival test map (one NPC, a tap and a chest) |
| `lab_commissions` | One person for every kind of commission: buy, sell, a posted request, a favour asked in a talk |
| `lab_star_room` | A big puzzle map: 38 places, 7 locked doors, clues in letters and in people's heads (see below) |
| `lab_journey` | Long-term goals: Ada wants a fish, the rod and the pier are further off than one plan reaches (see below) |
| `manor` | Murder at Mistcrag Manor: a body in a study bolted from the inside, an LLM detective, six witnesses, one liar (see *Detective lab*) |
| `estate` | Blackthorn Estate: 19 places, a cook, a gardener, a merchant and a smith on daily schedules, and Mia, an LLM servant who does whatever you order (see *Blackthorn Estate*) |
| `riverbend` | Growth without an LLM: five settlers, a plan board (Workshop, Bakery, Village Hall), hunger and thirst on (see *Growth lab*) |

Add a new world by placing a JSON file in `worlds/` (filename stem = world id). Any entry of a list in a world file
(a person, an item, a place…) can instead be a path to a JSON file, relative to the world file:
`"persons": [{"name": "Traveller", ...}, "diner/marta.json"]`. The file holds one object or a list of them.

### Goal lab: watch a long-term goal unfold

`worlds/lab_journey.json`, always in its own database `aitownlab` (created if missing, wiped every run; the game's database is not touched).

```
python scripts/goal_lab.py              # all six scenes, no LLM: trip, interrupt, gone, aside, ask, find (or name one)
python scripts/goal_lab.py free --llm   # nothing arranged: the LLM decides (uses your configured LLM)
.\scripts\play.ps1 -Lab                 # the same world in the game client, port 8766, saves in saves/lab
```

### Growth lab: does the world develop without an LLM?

The rules are the base and the LLM is an extra, so the world has to develop with the LLM off. This runs `worlds/riverbend.json`
for 30 game days on rules alone and says how far it got. Every model entry point is blocked: a call is an error and fails the run.
It uses the lab database `aitownlab` (wiped every run; the game's database is not touched).

```bash
python scripts/growth_lab.py                       # 30 days; takes a long while, one line block per day
python scripts/growth_lab.py --days 3 --log        # 3 days, every action printed
python scripts/growth_lab.py --out report.json     # also keep the numbers
```

Each day also counts wasted trips: plans that failed after the walking was done.

It passes when nobody died, at least 2 buildings were finished and one of them is used, work was done every day, the last
building is at most 10 days old, no model was called and nothing raised an error. To run several at once give each its own
database: `NEO4J_LAB_DATABASE=aitownlab1`.

### Star Room lab: letters, mechanisms and people who know

`worlds/lab_star_room.json`: 38 places, 7 locked doors, one goal. Nora starts on the quay with an unopened letter and
wants to reach the StarRoom at the far end. She knows nothing about the way.

```
 LampRoom                Orchard                          Pantry   Archive--ObsHall--Dome==StarRoom
    #winch                  |                                |                 #weight    light
 Lighthouse  Inn  Post    Mill(iron)            Stables--Kitchen   Terrace--HillPath
    |          \  |         |                      |               #silver
  Quay-------Market--Lane--Crossroads--Bridge--GateRoad==Courtyard==Library--Study
    |       (silver) |       |            |        iron    |     brass
  Chapel          Smithy    Farm------ForestEdge         Garden--Greenhouse(sphere)
    |                        |            |                |
 Graveyard(winch)     OldWell(brass)   DeepWood--HermitHut Crypt
                                          |      (bone)    |
                                        Ruins--Cave======Tunnel        == or # : shut, with what opens it
                                                    bone               (x)    : where that is
```

| Door | What opens it | Where the clue is |
|------|---------------|-------------------|
| EstateGate | an iron key, on a hook at the Mill | the notice by the gate; Hanna at the inn |
| TunnelGrate (a way around the gate) | a bone key Osric wears | the letter at the post office; Hanna. He has to be talked round, so the LLM or the player |
| LibraryDoor | a brass key, down the OldWell | Tess in the garden; the note in the stables |
| TerraceDoor | a silver key Milo sells | the ledger in the library; Bram |
| ObservatoryDoor | a weight: the bronze sphere from the Greenhouse, set on the pedestal beside it | the diary in the study |
| LampDoor | a winch in the Graveyard, on the other side of the harbour | the plate on the lighthouse; Pell |
| StarDoor | light: a star lantern she builds at the Smithy, with the lens from the LampRoom | the plate in the Dome, then the drawing in the Archive |

```
python scripts/star_room_lab.py                  # the whole way, no LLM (some minutes)
python scripts/star_room_lab.py --from terrace   # one door: gate library terrace observatory star tunnel
python scripts/star_room_lab.py --llm            # the LLM decides (uses your configured LLM)
.\scripts\play.ps1 -StarRoomLab                  # the same world in the game client, port 8766
```

To run several at once, give each its own database: set `NEO4J_LAB_DATABASE` to `aitownlab1`, `aitownlab2`...

Letters are items with `teaches` (`places`, `facts`, `actions`); the `mystery` pack adds the `read` action. How she gets
on when stuck: with an LLM, the to-do says which ways she could try (read this, ask them, go there, from what she has
seen and heard) and she picks one, or something of her own; the wish waits and goes on after it. Only if she picks the
same stuck wish again does the code take a step for her. Without an LLM the order is fixed: first what she hasn't read
nearby, then who or where goes with the thing in her way; what she hasn't read far away comes last. Nothing assumes a door needs a key, and nothing tells her what
is missing: the planner only looks for "this door is open" among the things she knows. A mechanism (a fixture with its
own `script.actions`) counts as known once she has seen it. Behind a shut door she knows nothing, so she plans as far
as opening it and looks again. A locked adjacency needs no `key` when a locked door item stands in it.

### Blackthorn Estate: a servant who does as she is told

`worlds/estate.json`: you are the master of a big house with a kitchen, greenhouse, orchard, lake and a locked vault. **Mia** is an
LLM character who has chosen to serve you, ends her lines with 喵, and is happier the harsher you are (`scold` her, or `praise` /
`pat_head` to embarrass her). Say an order in plain words: she can go anywhere, follow you or stay, fetch, make, clean, take a
message to someone, dance, kneel, play the piano. An order she takes becomes a promise on her to-do list, like any other deal;
what makes her obey is `content/estate/rules/servant.pl` and `"serves": "Master"` in her file.
She won't steal other people's things, and an order to attack or to use two named things at once isn't understood.

```powershell
.\scripts\play.ps1 -Estate                     # play it in the game client, port 8766; Shift+P for the LLM to run her
python scripts/estate_lab.py "fetch me a rose!"  # give one order and watch her carry it out (uses your configured LLM)
```

### Detective lab: a murder in a bolted room

`worlds/manor.json`: Edmund Voss lies dead in his study, and the door was bolted from the inside. **Quill** the detective is
an LLM character: the model sets her goals and does the talking, rules work out each step. Nothing in the engine is made for
detective work except `accuse`: she looks, asks and remembers like anyone else, and who did it is the LLM's own idea.
The same name can't be accused twice without a new finding. The six people in the house have `"brain": "routine"`: they stay
where their day puts them and only their *talk* is written by the LLM, from the facts each one knows. One of them did it and lies.
You are the detective's assistant and can do all the same things yourself.

```
python scripts/detective_lab.py            # the LLM works the case until it is closed (uses your configured LLM); --zh for Chinese
python scripts/detective_lab.py --solve    # no LLM: walk one known solution, to check the puzzle can be solved
.\scripts\play.ps1 -DetectiveLab           # play it in the game client, port 8766; Shift+P sets the detective to work
```

- **Clues** are items with `teaches`: *Look closely* (`read`) at one and what it shows goes into your facts. Testimony does too:
  a reply lists the facts it really told in its `told` field, so it works in any language.
- **The bolted room** has a way out, worked by a mechanism in the study. What sets it is written elsewhere, or a witness knows.
  Behind it are a second mechanism and the key to a third door.
- **Accusing** (`accuse`) takes the answer to *how*, then at least two proofs against that person. A wrong name is remembered by
  whoever you accused. Who did it is only in `content/manor/rules/case.pl` and in the murderer's own head: no other prompt has it.

### Commission lab: buy, sell and run errands

Click a person and pick **Commissions**: what they sell (paid on the spot, or made to order), what they buy from you,
what they posted on the board (take on, hand over, give up), what they asked you for in a talk, and your open deals with
them. Each is a card - who, why, what, the pay, where it comes from, whether you can do it now - in a strip that
scrolls sideways (wheel, drag, or A / D; E presses the lit card's button)
(`agent/commissions.py`, `GET` / `POST /api/commissions/{npc}`). `worlds/lab_commissions.json` has one of each on one
square, in the same separate database as the goal lab.

```
python scripts/commission_lab.py                # every kind once, checked, no LLM (or name one: buy, stall, sell, request, giveup, favor)
python scripts/commission_lab.py talk           # real conversations (your configured LLM): what do they set off?
python scripts/commission_lab.py talk --who Iris --say "What's wrong?"
.\scripts\play.ps1 -CommissionLab              # the same world in the game client, port 8766
```

A world file can start with requests on the board: `"requests": [{"poster": "Tom", "kind": "wood", "reward": 9, "reason": "..."}]`.

### NPC lab: debug a character by editing its file

An NPC is just text. Each person in `worlds/diner.json` is a file in `worlds/diner/` (e.g. `marta.json`:
personality, background, goal, aims, desire, fear, speech style, verbal tic, and rule properties such as `work`, `skills`,
`hunger`). `goal` is a sentence for the LLM and the UI; `aims` is what the rules can act on, each pointing at an entity of the
world: `"aims": [{"goal": "Go to location", "target_entity": "StarRoom", "reason": "..."}]`. Edit the file and run:

```bash
python scripts/npc_lab.py                  # 4 game hours from 6:00: every decision (why, the candidates, the plan),
                                           # every action, how her needs move, and what changes in the world
python scripts/npc_lab.py --prompt         # also: the rule lines she gets, what she wants, the full LLM prompt
python scripts/npc_lab.py --watch          # re-run whenever the NPC, world or content rules change
python scripts/npc_lab.py --npc other.json --hours 24 --at 18
python scripts/npc_lab.py --say "How's business?" --llm   # talk to her / LLM decisions (needs a configured LLM)
python scripts/npc_lab.py --who Ren                        # follow another NPC
python scripts/npc_lab.py --world lab_survival         # survival on: she drinks at the tap, eats from the chest
```

Ask an NPC for something in conversation. If she promises (the reply's
`promise` field), the engine records a deal she owes you (`content/base/rules/promises.pl`), and her goal
becomes `Fulfil request`. Nothing says how: the planner works it out from the actions, recipes and contracts
(fetch it, cook it, order it from the diner, buy it). Planning needs a planning engine:
`pip install up-fast-downward` (no Java; see Requirements). Small whole-number counters (logs a site still needs, logs left on a tree) are unrolled into levels so those problems stay classical too; numeric problems (and, by default, counts of alike items: planning.json `count_as: "numbers"`) need `up-enhsp` + Java. Classical problems are translated by Fast Downward inside the server process and searched by its `downward` binary directly (no new Python process per solve; `AITOWN3_FD_INPROCESS=0` goes back to the driver). They go to one resident ENHSP JVM (`planner/enhsp_service/`, started on first use, which the server does itself: both engines are warmed up in the background at startup, `[WARM]` in its log; each solve reloads ENHSP's own classes because it keeps static state); if it can't start, planning fails with "the ENHSP service failed to start: ..." and the error is logged. `AITOWN3_ENHSP_SERVICE=0` goes back to one JVM per solve (`AITOWN3_ENHSP_CDS=0` turns off the class archive kept in `~/.cache/aitown3` for that).

Without an LLM the decisions are the rule-based ones (reproducible, free); the prompt an LLM would get is still printed.
The script rebuilds the Neo4j database.

### Character inner life

Persons may carry optional fields that drive emotional dialogue and motivated requests:

```json
{
  "name": "Ash",
  "desire": "To get through one night without waking in a panic.",
  "fear": "The dark — the fire went out the night the old camp burned.",
  "verbal_tic": "喵"
}
```

- `verbal_tic` is a word the person ends every sentence with ("是也", "喵", "nya"). The dialogue prompt asks for it, and
  if the model forgets, each line gets it added before its final punctuation ("炖菜好了！" → "炖菜好了喵！").

- Dialogue prompts include desire / fear and the speaker's **relationship dossier** on the listener (an LLM-written label such as "oldest friend" or "a bitter rival", a summary, up to five key events, recent dealings and counts; see `content/README.md`).
- `FRIENDS_WITH` / `LIKES` / `RIVALS_WITH` in a world file are history before the game starts: the builder writes them into both people's dossiers, with a starting label ("an old friend", "a well-liked friend", "an old rival"; labels carry no pronouns, so "Lin: a thief" reads right in the player's Relations menu).
- When an NPC genuinely asks for help, the reply may carry a `favor` → a `Quest` (`kind=favor`) whose description is the personal reason. It completes when the asker holds the item; helping as the player is remembered in their dossier.
- Dialogue may also update the speaker's `mood`.
- Social relations also accept `RIVALS_WITH`, `FAMILY_OF` and `KNOWS`; they become dossier history too (`FAMILY_OF` is a memory that never fades, labelled "family"; `KNOWS` a bare `met`). There are no person-to-person edges besides `REGARD`, and **no affection score**: who someone is to you is the label the LLM writes when it summarises the dossier, and no rule reads it. The rules only count dealings and let them fade.

### Factions

Worlds may declare factions of any size — a family, a gang, a guild, the town watch, the whole town:

```json
"factions": [
  { "name": "Axemen", "kind": "gang", "scale": "small", "parent": "EmberCamp",
    "goal": "Wood comes first — whoever hauls the logs eats first",
    "members": [{ "name": "Rowan", "role": "boss" }],
    "relations": [{ "with": "BerryCircle", "stance": "rival", "reason": "who eats first" }],
    "standing": { "Traveler": 3 } }
]
```

- `kind` is any word; content rules give each kind its default traits (`content/base/rules/groups.pl`: family, town, guild, crew, gang, order, authority, band, beast, …), so a new kind of group is one line of data. `scale`: small | medium | large; `stance`: allied | friendly | neutral | rival | hostile.
- Families, towns, gangs, bands and monster packs are all the same kind of thing (a group); a person's `"faction": "beast"` that names no group becomes a group of that kind.
- Membership is inherited up `parent` (at half weight), so a town's feud reaches every family in it.
- **Groups score nobody**: there is no standing and no loyalty. What members think of someone lives in their own dossiers. Starting `standing` in a world file only picks a starting label in the members' dossiers ("someone Axemen thinks well of" / "… distrusts").
- **Attitude**: when two people meet, shared factions, the stances between their factions and whose ground it is give a lean (loyal / friendly / neutral / wary / hostile). It goes into dialogue and NPC decision prompts.
- **Deeds reach a faction through its members**: giving, attacking, kept or broken promises go into the dossiers of the people involved and the people who saw it. There is no separate ripple.
- Facts may set `"faction"`: that faction's private business, shared with members, maybe with allies, never with rivals.
- The play UI lists each faction, its members and ground, and whether you can join.

#### Territory and traits

- `territory`: `{"Place": strength 0-10}`. A place is **held** by the faction with the highest strength (≥ 1); the map shows a coloured dot and the tooltip names the holder.
- `traits`: `[{"id": "...", "why": "..."}]`, picked from `expansionist`, `insular`, `welcoming`, `militant`, `pacifist`, `vengeful`, `mercantile`, `zealous`, `secretive`. Each one needs a story reason (`why`) and has a mechanical effect:

| trait | effect |
|-------|--------|
| expansionist | claims ground 1.5× faster |
| insular | claims 0.7× |
| welcoming | (story only) |
| militant | wears rivals down 1.5× in contested places, escalates faster |
| pacifist | escalates at half speed |
| vengeful | escalates 1.5× |
| mercantile | escalates slower |
| zealous | escalates faster |
| secretive | (story only) |

- Meeting someone from a rival faction on your ground makes you warier of them (−1 attitude); on their ground, −0.5.

#### Factions evolve on their own

**Stopped by default**: factions in the world stay exactly as they are (members, ground, stances), no new ones appear and there is no faction news. Set `AITOWN3_FACTIONS=1` to run the rounds below.

Every `group_tick_hours` (default 6) game hours, the content rules in `content/base/rules/group_life.pl` run a round. After skipping time the engine catches up period by period (at most 8).

1. **Territory**: members standing in a place raise their faction's hold (each member counts 1). Unwatched ground loses 0.3 per round. Rival or hostile factions in the same place wear each other down.
2. **Tension**: factions sharing ground build tension (allies ease it). At ±6 (about a game day and a half of friction) the stance moves one step along hostile ↔ rival ↔ neutral ↔ friendly ↔ allied. Parent and child factions never clash.
3. **New factions**, at most one per game day: newcomers settle an unheld place (`arrival_chance`, default 0.15 per round) and keep unnamed members there until driven out. The LLM writes the new faction's name, goal, origin and traits (`agent/rule_extensions.py`), grounded in recent events. Each trait must cite the story. Without an LLM (or with `FACTION_STORY_LLM=0`), the rules' own story is used. (Nobody splinters off or bands together over how much they like each other: there is no such score.)
4. **Recruiting, growth, decline**: a faction takes in people on its ground who belong to no group yet. It grows small → medium → large with members plus ground, and dissolves with neither.

Every event goes into the chronicle (`:FactionEvent`, shown in the play UI). Members remember it, and it is announced as news, so NPCs reconsider their plans. Dialogue and decision prompts show each faction's traits, territory and latest history.

Knobs are rule constants in `group_life.pl` (`group_tick_hours`, `max_groups`, `arrival_chance`, …). `POST /api/factions/tick?ticks=N` pushes history forward right away.

#### Joining factions

Each faction has a joining rule (`join_policy`, `trial`; defaults come from its kind's traits):

| policy | defaults | what it takes |
|--------|----------|---------------|
| `open` | town | a member here to ask |
| `sponsor` | guild, crew, other | a member here to vouch for you (recorded as `sponsor`) |
| `trial` | gang, order, authority | a member here, then a `Quest(kind=trial)`: hand the leader `trial.item` yourself |
| `closed` | family | outsiders cannot join |

- Being in a faction it is hostile to blocks joining. Whether a member is *willing* to vouch for you is for them to say in conversation; the rule only checks who is present.
- Joining makes you a `member` and teaches you the faction's facts.
- Leaving is remembered: every member who stays records that you walked out on them (`left_us`, fades over about ten days).
- NPCs who are members are told the real rules when they talk to you, so they don't promise what the game won't allow.
- API: `POST /api/factions/{name}/join` (`{"via": "Rowan"}` optional), `POST /api/factions/{name}/leave`. The play UI shows a join / leave button per faction, with the reason in the tooltip when it is disabled.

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
python scripts/run_tests.py      # everything, 8 parts at a time (each with its own test database)
pytest test/test_deals.py -v     # one file
```

Some tests skip if Neo4j or `llama_cpp` is unavailable.

> ⚠️ Graph-backed tests **clear and rebuild the Neo4j database** they connect to. Reload a template world in the UI afterwards. Memory tests also need Neo4j (they only touch their own test NPCs' `:Memory` nodes).

`test/test_growth.py` runs the first hours of the `riverbend` village on rules alone and checks that nobody errors, everyone works, the building site gets its materials and no model is called. The full 30 days are `scripts/growth_lab.py` (see *Growth lab*).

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

- **AI reasons in regions** (PDDL, routines, knowledge): "go to the Forest", "chop the OakTree".
- **The world runs in cells** (`actions/spatial.py`): people have world coordinates; `move` and "walk up to the target first" become A* paths whose length sets the action's duration (`WALK_CELLS_PER_SEC`). The path goes to the client so NPCs walk it in time.
- **Who is around** is distance-based (`VIEW_RADIUS`), not same-region, but walls hide people: someone indoors can't see someone outside, and the other way round.
- **The player walks freely**: the client reports the player's cell (`POST /api/player/position`); crossing into another region changes their region on the server.
- The play state's `world` block carries every region, item and person in world cells.

Coordinates: `Person.x/y` are world cells; `Item.x/y` stay local to the item's region (add the region's `area_x/area_y`, which is the bounding box of its ground on the map). Items are only placed on the location's own ground, never in walls, doorways or a nested building.

## Ownership, hostility and combat

**Ownership** (`agent/ownership.py`, `(:Person)-[:OWNS]->(:Item)`): what you start out holding, pick up when it's nobody's, gather or make is yours. Giving, buying and selling hand it over; stolen goods still belong to the owner when they change hands. Taking a living person's thing is **theft**, unless the owner lent it or let you take it in a deal (`ENTRUSTED`): everyone who can see you (`VIEW_RADIUS`, not through walls) records it (`WITNESSED`), and the owner and onlookers note it in their dossiers. Giving it back is noted too. The dead own nothing, so their things are lootable. The client shows whose things are whose and offers "Steal (Mira's)" instead of "Pick up".

**Hostility** (`combat.hostility(a, b)`, the reason `a` treats `b` as an enemy): `attacked me` / `fighting` (within two game hours), `faction` (different factions where one is `monster` / `bandit` / …: set `"faction"` on a person), `criminal` (a person with `"guard": true` saw them steal or assault), `war` (feuding groups at war). The first four make NPCs attack; `war` only when they are clearly stronger. A grudge in a dossier is not a reason by itself: whether to pick a fight is the NPC's own decision. The client shows hostile people's names in red.

**Combat**: `attack` does one `strike`: damage = power + best held weapon (`Item.damage`) − target's armour (`Item.armor`), at least 1. At 0 HP a person dies, drops everything on the ground and owns nothing. The victim and onlookers note the assault in their dossiers; an unprovoked attack is a crime the witnesses remember. NPCs react by rule before anything else (`GameLoop._combat_step`): hit back or chase, flee to a neighbouring place without enemies when losing at low HP, and drop what they were doing if they get hit. HP regenerates for people who aren't fighting. The LLM sees enemies and owners in its prompt.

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

## Questlines

`quest/` adds a questline **into the running world** — new regions, people, items with object actions, clues, and 2–6 stages — without clearing anything.

```bash
curl -X POST http://127.0.0.1:8765/api/questlines/draft -H "Content-Type: application/json" -d "{\"theme\": \"someone steals from the camp at night\"}"
curl -X POST http://127.0.0.1:8765/api/questlines/apply -H "Content-Type: application/json" -d "{}"
curl http://127.0.0.1:8765/api/questlines
```

1. **Draft** (`quest/author.py`): the creative model writes a JSON patch from a digest of the world (people, places, grudges). Obvious slips are fixed automatically; anything else is sent back with its previous answer so it edits rather than rewrites.
2. **Validate** (`quest/spec.py`): names, places, people and every condition / reward / object action use the same primitives and rules as object actions.
3. **Prove it's playable** (`quest/verify.py`): on an in-memory copy of the world, each stage becomes a PDDL action (*conditions → reward*) and the planner must finish the line as the player. Rejected: unreachable stages (the first one is named), stages already true at the start, and stages that complete the moment the previous one does. The plan is returned as a walkthrough.
4. **Apply** (`quest/apply.py`): written incrementally after re-checking against the world as it is now; new regions are laid out next to the map.
5. **Play** (`quest/runtime.py`, a `GameLoop` hook): each tick the current stage's conditions are checked; on completion the reward is applied, the news goes to everyone and the next stage's giver is prompted. The current objective shows under the Bevy clock.

Only `spatial`/`graph_ops`/`compiler` are reused; the engine sees questlines only through `GameLoop.hooks` and the compiler's generic `extra_actions`.

## Plan conflicts

**Plan conflicts** (`agent/conflicts.py`): when an NPC takes or uses up an item that someone else's plan relies on — after that person decided on the plan — the other plan is interrupted and replanned, both get a trigger, and the loser's dossier records `took_needed` against the taker. Grudges show up through dossiers in each NPC's LLM prompt. Recent conflicts are in `simulation.conflicts`.

**NPC tool calls** (`agent/npc_tools.py`, on by default) — one tool set for everything an LLM NPC says or decides. Before it decides, opens a conversation, or replies, it can call tools to look things up: `recent_history` (what it did lately, one line per thing it set about: `agent/recap.py`), `check_schedule` (shifts, bookings and commissions, ahead and past, with how each turned out; also what others promised it), `past_talks` (earlier talks word for word), `search_memory`, `check_bag` (its own, or what someone standing here carries), `look_around`, `where_is` (a thing, place or person, as far as it knows: items where it last saw them, places with the way there), `check_item` (is it within reach, before mentioning or asking for it), `what_i_know` (facts and rumours on a topic; for a place also what it saw there), `relationships`, `faction_standing` (groups, read from the rules), `open_favors` (favors, requests, quests). Only while replying in a conversation it can also act: `give_item` / `give_cash` plus one `do_<action>` tool per content action marked `"talk": true` (base: `pick_up`, `drop`; see `content/README.md`). A new in-talk behaviour is usually just that flag on an action plus its rules — no Python. Hand-overs go through the action registry (`give`'s rules) and the same after-effects as a planned give (`relations.after_action`: `job_board.on_give` closes a matching request — including one promised in talk — and the content rules' `after(give(...))` effects fire; then favors settle), so a refused give changes nothing. Switch it with `AITOWN3_NPC_TOOLS=on|off|talk|decide` (`talk` covers both the opening line and replies) or per NPC with `Person.tools`, settable with `POST /api/characters/{name}/brain` `{"brain": "llm", "tools": "off"}`; the player never uses them. Limits: `AITOWN3_NPC_TOOL_CALLS` (4) calls per decision, `AITOWN3_NPC_TOOL_CALLS_TALK` (2) per line, 2 hand-overs, and `AITOWN3_NPC_TOOL_BUDGET` (15) seconds of looking up before it must answer. Native function calling is used when the provider accepts `tools`, otherwise a JSON `{"tool": ..., "args": ...}` protocol (`AITOWN3_NPC_TOOLS_NATIVE=auto|1|0`). In the chat box the client shows what the NPC looked up or did as a small grey aside above the reply (`dialogue.aside`). Under each NPC bubble a "Sources" tag says what the line is about (`topic`) and what it was made from (`agent/sources.py`, stored on the line as `sources`): point at it for a glance, click it for all of it — what came up in the line, then what was only in the prompt. Calls show in the NPC's History and in `/inspect` as `npc_tools` traces. Dialogue prefetched in the background only looks things up, it never hands anything over. Rule mode (no LLM) is unaffected; any tool failure falls back to the single prompt. When a reply looked up its own record (`recent_history`, `check_schedule`, what it saw) and was asked about exactly that, what was found has to be told: `dialogue_service._from_her_record` works out what kind of question it is, `must_tell` picks the lines in code, one short extra call words them, and any line the model still leaves out is appended. Someone whose background says they hide something ("keeps this to himself", "never admits it", "admits it only ...") is left out of this and plays their part.

## Performance knobs

| Env var | Default | Meaning |
|---------|---------|---------|
| `AITOWN3_PLAN_WORKERS` | `4` | NPCs that decide/plan in parallel per tick (`1` = serial) |
| `AITOWN3_UP_TIMEOUT` | `20` | Seconds before a unified-planning solve falls back |
| `AITOWN3_CHAT_PAUSE_SECONDS` | `60` | While an NPC is talking with the player the world clock stops; it starts again when the chat is closed or the player has said nothing for this many real seconds (`0` = never stop) |
| `OPENAI_CREATIVE_MODEL` | `OPENAI_MODEL` | Model for new events, questlines and object-action generation |
| `AITOWN3_FACTIONS` | `0` | `1` lets factions evolve on their own (new ones, territory, tension, recruiting) — see *Factions evolve on their own* |
| `AITOWN3_TRUE_STATE` | `0` | `1` lets NPCs plan with the true state of far-off fixtures (logs left, stones a site needs) and people's true places. By default they go by what they last saw, moved on by the fixture's own `on_tick` rule (`agent/knowledge.py`) |
| `AITOWN3_AMBITION` | (unset) | In `voice` mode the LLM also picks a bigger goal for each NPC and the one thing to do next towards it (`agent/ambition.py`). It is asked when they have no goal, when that thing is done, after a whole day without progress on it (six hours if nothing can be done about it now), or when they are hurt or robbed. It weighs who they are, what they have learnt, up to ten memories (talks, promises, favors, things seen) and the people most on their mind (their dossiers). It can only name things that NPC knows; it only says what to do with what (look, ask, open, use, get, give, go, or an action such as bowing), and the rules turn that into a state for the planner; what is closely linked to what they want, directly or through other things they know, is shown first (`leads.heat`); the rules and the planner work out every step and decide when it is done. `0` = off; names separated by commas = only those NPCs. |
| `AITOWN3_FREE_TALK` | (unset) | How NPCs talk to each other follows the decision mode picked when the simulation starts (`agent/decision_mode.py`): `rules` - rules decide, the tags are shown as they are ("ask · EstateGate · want: unlocked", `agent/talk_raw.py`), no model; `voice` - rules decide what to do, the rules also work out what is said (the tags), and that is the main part of the prompt from which the LLM speaks each line, after looking things up with tools (`agent/talk_agent.py`: a line that loses or invents a name or number is said again, or falls back to the plain one; when you type to an NPC the LLM first turns your words into tags, `agent/player_talk.py`: rules answer, a price is named before you pay); it also writes the notes people keep on each other. (`llm` is an old name for `voice`.) `1` always lets the LLM write freely, `0` always uses tags: in `voice` the LLM then only rewords the lines, without tools. With tags, what NPCs tell each other is a set of tags picked by rules - ask / answer, tell, plan / yield, request / agree / refuse - and only the tags change anyone's memory or make a deal. With an LLM they are first written as fixed sentences, which it only rewords, and a rewording that changes a name or number is dropped One meeting can take several questions: after an answer she asks for the next thing she still lacks (the recipe, then what it needs), up to four, each answered with just the line that fits. A tag can point at any entity in the graph (person, item, place, fact, faction, recipe, a deal of one's own; every recipe file becomes a `:Recipe` node, and whoever learned it, from a drawing or from a person, can teach it on; every special way the world's own item data offers to change something - a key on a door, a winch, a weight in a bowl - is a `:Method` node with what it requires and what it changes, derived when the world is built (`agent/methods.py`), and a fact that speaks of one is linked to it); the listener is linked to that same node. Asking for a thing its owner carries is buying it at its value, paid and handed over on the spot; the owner refuses only if they need it themselves. What someone asks for a thing of their own depends on them: twice its worth if they know a use for it, five times if their own plans need it (`own_price` in `trade.pl`, `agent/worth.py`); goods put up for sale go at the market price. Money is the only thing anyone trades with; it buys things and services (opening a door for someone) alike. (`agent/talk_tags.py`) |
| `AITOWN3_INVENT_ACTIONS` | `0` | `1` lets the LLM invent actions for objects that have none authored |
| `AITOWN3_NPC_TOOLS` | `on` | `off` / `talk` / `decide`: LLM NPCs call tools (look things up, hand items over) — see *NPC tool calls* |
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
- **Packs per world** — a world file lists the content packs it uses (`"packs": ["rpg", "diner"]`); each `pack.json` lists what it `requires`. Building a world loads just those (plus `base` and the requirements) and records them on the graph, so a save or a restarted server runs with the same rules. No `packs` means every pack; `AITOWN_CONTENT_PACKS` overrides both
- **Rules** — content packs add Prolog rules (`content/<pack>/rules/*.pl`, format in `content/README.md`). The engine only reads the graph into facts, asks the rules, and writes back the effects they return as ordinary graph ops; `base` uses this for every action's aftermath (ownership, gifts, trades, theft, assault) as well as hostility with reasons and the forecasts NPCs see before acting

## License

Private / unspecified — add a license if you publish the repo.
