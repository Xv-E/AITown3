# AITown3 Bevy Client

This is a minimal real-time Bevy shell for AITown3. The world is one seamless map:
the camera follows the player, every region, item and NPC is in the same scene. It keeps the Python/FastAPI
server as the AI/world brain and uses Bevy for frame-level presentation,
movement, input, and future game-feel systems.

## Run

Start the existing AITown3 server first:

```powershell
python ..\web\server.py --host 127.0.0.1 --port 8765
```

Then run the Bevy client:

```powershell
cargo run
```

The client defaults to `http://127.0.0.1:8765`. Override it with:

```powershell
cargo run -- --server http://127.0.0.1:8765
```

If the server is not reachable, the client starts with an offline demo scene so
the game-side loop can still be developed.

## Controls

- `WASD` / arrow keys: walk anywhere in the world (fixtures block the way).
- `E` / click: interact with whoever or whatever is next to you.
- Middle-mouse drag, or `Shift` + `WASD` / arrows: look around (the player stays put). `Home`, `Esc`, the
  **Back to me** button or walking brings the camera back.
- `M`: world map; pick a region and press `Enter` to walk there (any move key stops).
- `I`: bag. `H`: an NPC's history. `P`: start/stop NPCs (`Ctrl+P`: rules decide and the LLM words the lines, `Shift+P`: the LLM decides).
- Talking: click anywhere in the line you are typing to put the cursor there; drag, double-click or `Shift` + arrows to select;
  `Ctrl+A/C/X/V/Z`, `Home` / `End`, `Delete` and up / down work as in any text box. `Enter` or **Send** says it, `Esc` or **Leave** ends the chat.
- `T`: skip an hour (`Shift+T`: six). `R`: force a state refresh. `~`: debug.

The toolbar keeps what a player uses: Bag, Craft, Requests, Map, **Relations** (who
you are to everyone who has dealt with you, in their words: "an old friend", "a stranger who
owes money", with the dossier summary and the key events; `GET /api/relations`). Quests, Build and Factions have no button. **System** holds saving / loading and the game language. Everything for looking under the hood sits in the
**Debug** menu one level down: NPC minds (People), run / pause the NPCs, +1 hour, switch world,
become invisible (NPCs don't see you, come to you or fight you, and talking to them gets no answer; you are drawn
see-through; `POST /api/player/invisible`, `agent/stealth.py`), the debug overlay and refresh. People has a strip of
cards on the left, one click to switch person; its **Follow with the camera** button puts the camera on that
person, invisible or not (click another card or person to switch, Esc / right-click / walking to stop; the people around them are
simulated too, however far from you: `POST /api/player/watch`, `agent/lod.py`). The panel lies along the bottom (drag its
top edge to make it higher or lower), so the
game stays in view above it: the camera keeps its subject in the middle of the free part, clicking someone there turns the
panel to them, and the wheel zooms there but scrolls over the panel. In People, the **Plan** tab shows the plan in hand, every goal with
what it waits on as a graph, left to right (a place to go first, a missing clue, a deal and each side's part,
followed into other people's lists; `web/planning_view.py`), and how they last decided. The keyboard shortcuts above still work.

The important boundary is intentional: AITown3 returns world state and high-level
actions, while Bevy owns the real-time layer.

## Live updates

The client subscribes to `GET /api/stream` (Server-Sent Events) on its own thread.
The server pushes a full play state after every simulation tick and after any
request that changes the world, so the view stays live even while a long dialogue
request is waiting on the LLM. If the stream drops, the client reconnects with
backoff and falls back to polling `/api/play/state` until it is back.

Each NPC's pending action carries the route the server planned (`pending_path`, world
cells) and when it completes (`pending_completes_at`, sim seconds). `SimClock` estimates
how fast sim time runs in real time, and the adapter walks the NPC along that route so it
arrives as the server's walk ends; without a route the NPC glides to its server cell.
The grey line under an NPC's name is their current goal; walk up to them to see their
reasoning.

## Look and animation

A world drawn in Tiled (`worlds/tiled_demo/README.md`) is shown with the artist's own tiles
(`src/art.rs`, `GET /api/art`): ground tiles lie on their cell in layer order, tiles from a
tileset taller than the map's cells (walls, fences, trees) stand up and are depth-sorted with
people. The ground, walls and water this client paints itself are then not drawn.

Every picture (items, people, moods, toolbar, HUD) is drawn in code as a tiny palette grid
and turned into a cartoon sticker by `src/cartoon.rs` (smoothed, cel shaded, outlined in its own
darkened colours); every window, button and bubble uses the shared skin in `src/skin.rs`. People animate
in `src/anim.rs` (walk cycle, facing, breathing, talking, lying down, working with the item in
hand; handled items wobble), and walls / big fixtures in front of someone fade out
(`src/occlude.rs`; around the player a wider window is cut through the walls in front).

Things in the world are solid 3D models, not icons: `src/props.rs` builds each one from
boxes, roofs, cylinders and balls and ray-casts it once, from the game camera's angle, into a
lit, outlined picture (also used, squared, for bag slots). Walls are two cells tall brick,
hedges and trees are models too. The camera starts close (mouse wheel zooms while no
scrolling panel is open). `AITOWN_PROP_SHEET=<dir> cargo test dump_contact_sheet -- --ignored`
dumps every model's picture (raw RGBA) for a look.
People are chibi anime figures (big head and eyes, bangs): girls in a sailor collar and
skirt, boys with spiky hair, an open jacket and tie; whether a person is a boy or a girl,
their hair, eyes, skin and clothes come from the name. Items have the anime icon look: bag-slot
pictures and loose things on the ground are cel shaded (flat light and cool shadow bands, white
glints, outlines in their own darkened colours, a sparkle in the bag), and the flat icons and
people get the same cel shadow and coloured outline. `AITOWN_PEOPLE_SHEET=<file.ppm> cargo test
dump_people_sheet -- --ignored` draws a sheet of people in every pose, and `<file>_items.ppm`
with every item icon.

Things' names are not written over the world (people keep their name tags; place names are
not shown, the status bar says where you are): pointing at a tile outlines it and lists who
and what is on it by the mouse (`src/hover.rs`). Loose things on one cell lie spread a little as a
pile; clicking a tile (or pressing E at it) with several things on it asks which one to use.

To check the look without sitting at the screen, `AITOWN_SCREENSHOT=out.png` saves three
screenshots (`out_0.png`…) a few seconds after start and quits; `AITOWN_SCREENSHOT_WALK=s`
holds those move keys first so people are caught walking; `AITOWN_SCREENSHOT_CURSOR=x,y`
pretends the mouse is at that window position (to catch the hover panel). `AITOWN_SCREENSHOT_PANEL=Marta/agenda`
opens the People panel on that person and page, `AITOWN_SCREENSHOT_FOLLOW=Marta` puts the camera on them,
`AITOWN_SCREENSHOT_MAP=1` opens the world map and `AITOWN_SCREENSHOT_ZOOM=1.4` sets the zoom.
