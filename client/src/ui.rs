use bevy::input::mouse::{AccumulatedMouseMotion, AccumulatedMouseScroll, MouseScrollUnit};
use bevy::prelude::*;
use bevy::ui::FocusPolicy;
use std::{
    collections::{HashMap, HashSet},
    time::{Duration, Instant},
};

use crate::adapter::thought_line;
use crate::icons::{Icon, IconAtlas};
use crate::container::{open_container, ContainerView, Other};
use crate::circle_cards::{circles_of, face_of, small_cards, CirclesView};
use crate::net::{trim_line, Blueprint, CommissionOffer, CommissionsView, MindData, RecipeView, RequestView, QuestView, SaveInfo, WorldInfo, CirclesData, FactionInfo, FactionsData, RelationsData, TradeGood, TradeView, History, HistoryEntry, NetBridge, WorldSnapshot};
use crate::scene::{cell_at, cell_center, Interactive, PlayerAvatar, TargetKind, WalkGrid, ZoneGrid, TILE};

const TOAST_DURATION: Duration = Duration::from_secs(4);
const HISTORY_POLL: Duration = Duration::from_secs(1);
/// Where the People panel starts at first, in % of the window height: the game stays in view above
/// it. Its edge can be dragged (crate::panel_edge).
pub const PEOPLE_TOP: f32 = 54.0;
/// Wheel notches PgUp / PgDn move the People panel.
const PEOPLE_PAGE: usize = 5;
const MENU_WIDTH: f32 = 320.0;
/// The commission cards: each one's width, the gap between two, and the tallest they get.
const CARD_WIDTH: f32 = 250.0;
const CARD_GAP: f32 = 10.0;
const CARD_HEIGHT: f32 = 420.0;
/// Manual save slots (the server also keeps an "autosave").
const SAVE_SLOTS: [&str; 3] = ["slot1", "slot2", "slot3"];
/// How far PgUp / PgDn move the chat log (pixels).
const CHAT_PAGE: f32 = 220.0;
/// Longest line the player can type.
const CHAT_MAX_CHARS: usize = 200;
/// While a chat box is open, remind the server this often (it stops the clock while we chat).
const CHAT_HEARTBEAT: Duration = Duration::from_secs(15);
/// Re-plan the walk to a moving target this often.
const APPROACH_REPATH: Duration = Duration::from_millis(700);

/// The open Relations window: the cards, the card turned over (whose views), and those views.
pub struct RelationsView {
    pub data: RelationsData,
    pub detail: Option<String>,
    pub views: HashMap<String, Result<Vec<crate::net::DossierCard>, String>>,
    /// Bumped on every change, so the window knows to rebuild.
    pub rev: u64,
    /// Pixels the wheel asked to scroll (applied and cleared by the window).
    pub scroll: f32,
}

#[derive(Resource)]
pub struct UiState {
    pub debug_visible: bool,
    /// An action picked from a menu, run by ui_buttons on the next frame.
    pub queued_action: Option<UiAction>,
    pub toast: String,
    pub toast_at: Instant,
    /// What NPCs came over to say, kept until the player talks to them (the chat never pops open by itself).
    pub waiting_chats: HashMap<String, Vec<(String, String)>>,
    pub dialogue: Option<DialogueView>,
    pub menu: Option<Menu>,
    pub history: Option<HistoryView>,
    /// Where the People panel starts now, in % of the window height.
    pub people_top: f32,
    /// Debug: the camera is on this person instead of the player.
    pub follow: Option<String>,
    /// Looking around: the camera is on this spot (world position) until it is sent home.
    pub look: Option<Vec2>,
    /// The Relations cards (crate::relation_cards), while open.
    pub relations: Option<RelationsView>,
    /// The Circles window (crate::circle_cards), while open.
    pub circles_view: Option<CirclesView>,
    /// The circles as last fetched (that window, and the People panel's Knows page).
    pub circles: Option<CirclesData>,
    pub sim_running: bool,
    /// Blueprint being placed: the ghost follows the player until E / Esc.
    pub build: Option<BuildPlacement>,
    pub world_map: Option<WorldMapView>,
    /// Cells left to walk to a world-map destination (the player walks them automatically).
    pub auto_walk: Vec<IVec2>,
    pub travel_to: Option<String>,
    /// Walking up to this person / thing; its menu opens on arrival.
    pub approach: Option<String>,
    approach_path_at: Option<Instant>,
    /// Where the mouse points in the world (None = outside the window).
    pub cursor_world: Option<Vec2>,
    /// The mouse is over a panel or button: clicks belong to the UI, not the world.
    pub pointer_on_ui: bool,
    /// Screen position the open menu pops up at (None = default spot).
    pub menu_anchor: Option<Vec2>,
    /// The trader whose shop menu is open (refreshed after each buy / sell).
    pub trading_with: Option<String>,
    /// Whose commissions the open menu shows (refreshed after each one).
    pub commissions_of: Option<String>,
    /// The Requests board is the open menu (refreshed after taking one on / delivering).
    pub board_open: bool,
    /// The Craft panel is open (refreshed after each craft).
    pub crafting_open: bool,
    /// Container panel: your bag next to a chest / someone's pockets (drag between them).
    pub container: Option<ContainerView>,
    /// The bag window (I / Tab) is open.
    pub bag_open: bool,
    /// The item windows were opened this frame (the key / click that opened them is spent).
    pub item_windows_fresh: bool,
}

impl Default for UiState {
    fn default() -> Self {
        Self {
            debug_visible: false,
            queued_action: None,
            toast: String::new(),
            toast_at: Instant::now(),
            waiting_chats: HashMap::new(),
            dialogue: None,
            menu: None,
            history: None,
            people_top: PEOPLE_TOP,
            follow: None,
            look: None,
            relations: None,
            circles_view: None,
            circles: None,
            sim_running: false,
            build: None,
            world_map: None,
            auto_walk: Vec::new(),
            travel_to: None,
            approach: None,
            approach_path_at: None,
            cursor_world: None,
            pointer_on_ui: false,
            menu_anchor: None,
            trading_with: None,
            commissions_of: None,
            board_open: false,
            crafting_open: false,
            container: None,
            bag_open: false,
            item_windows_fresh: false,
        }
    }
}

#[derive(Clone)]
pub struct BuildPlacement {
    pub archetype: String,
    pub label: String,
    pub w: i32,
    pub h: i32,
}

impl BuildPlacement {
    pub fn footprint(&self) -> IVec2 {
        IVec2::new(self.w.max(1), self.h.max(1))
    }
}

pub struct WorldMapView {
    pub selected: String,
}

/// NPC behaviour log panel: decisions with reasons/triggers, actions and results.
pub struct HistoryView {
    pub name: String,
    pub data: Option<History>,
    pub error: String,
    pub scroll: usize,
    pub wheel: f32,
    /// Columns the plan graph is moved to the left (Shift + wheel).
    pub pan: usize,
    pub in_flight: bool,
    pub last_fetch: Option<Instant>,
    /// Entries clicked open (by key): they show what was said, why, the plan...
    pub expanded: HashSet<String>,
    /// The card of the Plan tab shown large.
    pub zoom: Option<PlanCard>,
    /// History / Memories / Knows.
    pub page: NpcPage,
    pub mind: Option<MindData>,
    pub mind_error: String,
    pub mind_in_flight: bool,
    pub mind_fetch: Option<Instant>,
    /// Memory filter: one type ("" = all) and a search typed by the player.
    pub mind_kind: String,
    pub mind_query: String,
    /// The search box has the keyboard.
    pub searching: bool,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum NpcPage {
    Profile,
    /// The day's routine: where, what, whose shift, what it pays.
    Schedule,
    /// Their to-do list (shifts, work, promises, things to fetch).
    Todo,
    /// What they are after and what waits on what (goals, steps, deals, other people's part).
    Plan,
    /// Contracts both ways: who they work for / employ, what they owe, what is owed to them.
    Contracts,
    /// What they have been doing (decisions, steps, conversations).
    #[default]
    History,
    Memories,
    Knows,
}

impl UiState {
    /// Open the People panel on someone, on a page by name (profile / agenda / activity /
    /// memories / knows).
    pub fn open_people(&mut self, name: &str, page: &str) {
        let mut view = HistoryView::new(name);
        view.page = match page.to_ascii_lowercase().as_str() {
            "profile" => NpcPage::Profile,
            "agenda" | "schedule" | "routine" => NpcPage::Schedule,
            "todo" | "todos" | "to-do" => NpcPage::Todo,
            "plan" | "planning" => NpcPage::Plan,
            "contracts" | "contract" => NpcPage::Contracts,
            "memories" => NpcPage::Memories,
            "knows" => NpcPage::Knows,
            _ => NpcPage::History,
        };
        self.history = Some(view);
    }
}

impl UiState {
    /// For the screenshot hook: show the nth box of the plan graph large.
    pub fn zoom_plan_card(&mut self, n: usize) {
        if let Some(view) = self.history.as_mut() {
            view.zoom = view.mind.as_ref().and_then(|m| m.planning.rows.get(n)).map(row_card);
        }
    }
}

impl HistoryView {
    fn new(name: impl Into<String>) -> Self {
        Self {
            name: name.into(),
            data: None,
            error: String::new(),
            scroll: 0,
            wheel: 0.0,
            pan: 0,
            in_flight: false,
            last_fetch: None,
            expanded: HashSet::new(),
            zoom: None,
            page: NpcPage::History,
            mind: None,
            mind_error: String::new(),
            mind_in_flight: false,
            mind_fetch: None,
            mind_kind: String::new(),
            mind_query: String::new(),
            searching: false,
        }
    }
}

impl UiState {
    pub fn toast(&mut self, text: impl Into<String>) {
        self.toast = text.into();
        self.toast_at = Instant::now();
    }

    pub fn blocks_movement(&self) -> bool {
        self.history.is_some() || self.covers_world()
    }

    /// Something is open that takes the mouse from the world (the People panel leaves it in view).
    pub fn covers_world(&self) -> bool {
        self.menu.is_some() || self.container.is_some() || self.dialogue.is_some() || self.world_map.is_some() || self.circles_view.is_some()
    }

    /// A people card was clicked: the People panel turns to them (same page), and so does the
    /// camera if it is on someone.
    pub fn pick_person(&mut self, name: String) {
        if let Some(view) = self.history.as_mut().filter(|v| v.name != name) {
            let page = view.page;
            *view = HistoryView::new(name.clone());
            view.page = page;
        }
        if self.follow.is_some() {
            self.follow = Some(name);
        }
    }

    /// The camera shows something other than the player.
    pub fn camera_away(&self) -> bool {
        self.follow.is_some() || self.look.is_some()
    }

    /// The camera goes back to the player.
    pub fn camera_home(&mut self) {
        self.follow = None;
        self.look = None;
    }

    pub fn travelling(&self) -> bool {
        !self.auto_walk.is_empty()
    }

    pub fn cancel_travel(&mut self) {
        self.auto_walk.clear();
        self.travel_to = None;
        self.approach = None;
    }

    /// Where a building being placed goes: under the mouse, else at the player.
    pub fn build_anchor(&self, player: Vec2) -> Vec2 {
        self.cursor_world.unwrap_or(player)
    }

    /// Open the container panel (closes any menu; nothing else is in the way then).
    pub fn open_container_panel(&mut self, other: Other) {
        self.menu = None;
        self.trading_with = None;
        self.commissions_of = None;
        self.board_open = false;
        self.crafting_open = false;
        self.cancel_travel();
        let was_open = self.bag_open || self.container.as_ref().is_some_and(|v| v.bag_was_open);
        self.container = Some(ContainerView::new(other, was_open));
        self.bag_open = true;
        self.item_windows_fresh = true;
    }

    /// I / Tab / the Bag button: open or close the bag window (with a chest open, close both).
    pub fn toggle_bag(&mut self) {
        self.menu = None;
        if self.container.is_some() {
            self.container = None;
            self.bag_open = false;
        } else {
            self.bag_open = !self.bag_open;
            self.item_windows_fresh = true;
        }
    }

    /// Clicked / pressed E at something: a chest opens its panel, anything else its menu.
    fn open_target(&mut self, world: &WorldSnapshot, target: &Interactive, anchor: Option<Vec2>) {
        if let TargetKind::Item { thing } = &target.kind {
            if thing.container {
                open_container(self, world, thing);
                return;
            }
        }
        let menu = target_menu(world, target, &self.waiting_chats);
        self.open_menu(menu, anchor);
    }

    /// The menu on one person, as if clicked (the screenshot hook).
    pub fn open_person_menu(&mut self, world: &WorldSnapshot, name: &str) {
        let person = Interactive { name: name.to_string(), prompt: String::new(), radius: 0.0, kind: TargetKind::Person { name: name.to_string() } };
        self.open_target(world, &person, None);
    }

    fn open_menu(&mut self, menu: Menu, anchor: Option<Vec2>) {
        self.menu = Some(menu);
        self.menu_anchor = anchor;
        self.trading_with = None;
        self.commissions_of = None;
        self.board_open = false;
        self.crafting_open = false;
    }

    /// Craft panel: what you can make now, and what each recipe still needs.
    pub fn open_craft_menu(&mut self, recipes: Vec<RecipeView>) {
        let ready = recipes.iter().filter(|r| r.ready).count();
        let mut menu = Menu::new("Craft", format!("{ready} of {} recipes ready", recipes.len()));
        for r in recipes {
            let parts: Vec<String> = r
                .inputs
                .iter()
                .map(|i| format!("{} {}/{}", i.kind, i.have, i.need))
                .chain((!r.station.is_empty()).then(|| {
                    format!("at a {}{}", r.station, if r.at_station { "" } else { " (not here)" })
                }))
                .collect();
            let label = format!("{}{}  -  {}", if r.ready { "" } else { "(missing) " }, r.label, parts.join(", "));
            let command = if r.ready {
                Command::Do { action: r.action.clone(), target: String::new(), other: String::new() }
            } else {
                Command::Examine { title: r.label.clone(), text: format!("{}\n\nNeeds: {}", r.description, parts.join(", ")) }
            };
            menu.add(label, command);
        }
        if menu.options.is_empty() {
            menu.add("(no recipes)", Command::Close);
        }
        menu.add("Close", Command::Close);
        self.open_menu(menu, None);
        self.crafting_open = true;
    }

    /// Requests people posted when they got stuck: deliver what they need and get paid.
    pub fn open_requests_menu(&mut self, list: Vec<RequestView>) {
        let open = list.iter().filter(|r| r.status == "open").count();
        let mut menu = Menu::new("Requests", format!("{open} open  ·  bring the thing to whoever asked"));
        let (yours, rest): (Vec<_>, Vec<_>) = list.iter().filter(|r| r.status == "open").partition(|r| r.offer.is_some());
        for r in yours.into_iter().chain(rest) {
            match &r.offer {
                Some(o) => menu.add_offer(&r.poster, o),
                // Your own, or someone else is on it: nothing to do, still worth reading.
                None => {
                    let now = if r.taker.is_empty() { "Waiting for someone to take it on".to_string() } else { format!("{} has taken it on", r.taker) };
                    menu.add_card(r.line.clone(), vec![("Why".into(), r.reason.clone()), ("Right now".into(), now)]);
                }
            }
        }
        for r in list.iter().filter(|r| r.status != "open").take(5) {
            let now = match (r.status.as_str(), r.taker.is_empty()) {
                ("done", false) => format!("Done by {}", r.taker),
                ("done", true) => "Done".to_string(),
                _ if r.note.is_empty() => "Withdrawn".to_string(),
                _ => format!("Withdrawn: {}", r.note),
            };
            menu.add_card(r.line.clone(), vec![("Why".into(), r.reason.clone()), ("Right now".into(), now)]);
        }
        if list.is_empty() {
            menu.add("(nobody needs anything right now)", Command::Close);
        }
        menu.add("Close", Command::Close);
        menu.start_cards(self.menu.as_ref().filter(|_| self.board_open));
        self.open_menu(menu, None);
        self.board_open = true;
    }

    /// Quests: the player's deals and commissions, each with its steps (done / doing now / not yet).
    /// The server writes them in English; each piece is translated on its own here, because a
    /// whole line ("[1/2] Ada will read Letter for Bo  -  with Ada") matches no template.
    pub fn open_quests_menu(&mut self, list: Vec<QuestView>) {
        use crate::i18n::tr;
        let open = list.iter().filter(|q| q.status == "open").count();
        let yours = list.iter().filter(|q| q.status == "open" && q.mine).count();
        let mut menu = Menu::new("Quests", format!("{open} going  ·  {yours} waiting on you"));
        for q in &list {
            let total = q.steps.iter().map(|s| s.n).max().unwrap_or(0).max(1);
            let done = q.steps.iter().filter(|s| s.state == "done" || s.state == "moot").map(|s| s.n).max().unwrap_or(0);
            let head = if q.status != "open" {
                format!("({})", tr(&q.status_text))
            } else if q.mine {
                tr("[you]")
            } else {
                format!("[{done}/{total}]")
            };
            let title = tr(&q.title);
            let with = if q.with_whom.is_empty() { String::new() } else { format!("  -  {}", tr(&format!("with {}", q.with_whom))) };
            menu.add(
                format!("{head} {}{with}", trim_line(&title, 70)),
                Command::Examine { title: trim_line(&title, 60), text: quest_text(q) },
            );
        }
        if list.is_empty() {
            menu.add("(no deals yet - agree on something with someone)", Command::Close);
        }
        menu.add("Close", Command::Close);
        self.open_menu(menu, None);
    }

    /// A trader's shop: buy their goods, sell yours for half their worth.
    pub fn open_trade_menu(&mut self, view: TradeView) {
        let npc = view.npc.clone();
        let mut menu = Menu::new(
            format!("Trade with {npc}"),
            format!("You have {} coins  ·  {npc} has {}", view.my_coins, view.npc_coins),
        );
        if !view.trader {
            menu.add(format!("{npc} doesn't trade."), Command::Close);
        }
        for (g, n) in group_goods(&view.sells) {
            let label = format!("Buy {}{}  -  {} coins{}", g.label, count(n), g.price, if g.affordable { "" } else { " (can't afford)" });
            menu.add(label, Command::Do { action: "buy".into(), target: g.name.clone(), other: npc.clone() });
        }
        if view.trader {
            for (g, n) in group_goods(&view.buys) {
                let label = format!("Sell {}{}  -  {} coins{}", g.label, count(n), g.price, if g.affordable { "" } else { " (they can't pay)" });
                menu.add(label, Command::Do { action: "sell".into(), target: g.name.clone(), other: npc.clone() });
            }
        }
        menu.add("Close", Command::Close);
        self.open_menu(menu, None);
        self.trading_with = Some(npc);
    }

    /// What one person will do business over: goods they sell or buy, what they need brought, and
    /// what is still under way between you. The server words each line; each is translated on its own.
    pub fn open_commissions_menu(&mut self, view: CommissionsView) {
        use crate::i18n::tr;
        let npc = view.npc.clone();
        let mut menu = Menu::new(
            format!("{npc}'s commissions"),
            format!("You have {} coins  ·  {npc} has {}", view.my_coins, view.npc_coins),
        );
        for o in &view.offers {
            menu.add_offer(&npc, o);
        }
        for q in &view.underway {
            menu.add_card(trim_line(&tr(&q.title), 60), vec![("Under way".into(), quest_text(q))]);
        }
        if menu.cards.is_empty() {
            menu.add("(nothing right now - talk to them, they may need something)", Command::Close);
        }
        menu.add("Close", Command::Close);
        menu.start_cards(self.menu.as_ref().filter(|_| self.commissions_of.as_deref() == Some(npc.as_str())));
        self.open_menu(menu, None);
        self.commissions_of = Some(npc);
    }

    /// Every faction: pick one for its members, turf, rivals and what it takes to join.
    pub fn open_factions_menu(&mut self, data: FactionsData) {
        let news: Vec<String> = data.chronicle.iter().take(2).map(|e| trim_line(&e.text, 90)).collect();
        let subtitle = if news.is_empty() {
            "Who runs these streets".to_string()
        } else {
            format!("Lately: {}", news.join(" / "))
        };
        let mut menu = Menu::new("Factions", subtitle);
        for f in &data.factions {
            let you = if f.member {
                format!("you: {}", if f.role.is_empty() { "member" } else { f.role.as_str() })
            } else {
                "outsider".to_string()
            };
            menu.add(
                trim_line(&format!("{}  ({}) - {you}", f.name, f.kind), 44),
                Command::Submenu(Box::new(faction_detail(f))),
            );
        }
        if data.factions.is_empty() {
            menu.subtitle = "No factions in this world.".to_string();
        }
        menu.add("Close", Command::Close);
        self.open_menu(menu, None);
    }

    /// Pick a template world; loading it (after a confirmation) clears the current one.
    /// Everyone who has dealt with you and what they make of you; pick one for their whole dossier.
    /// The Relations cards: everyone in town; a card's back shows how they see the others.
    pub fn open_relations(&mut self, data: RelationsData) {
        self.menu = None;
        let detail = self.relations.as_ref().and_then(|v| v.detail.clone());
        let rev = self.relations.as_ref().map_or(0, |v| v.rev + 1);
        self.relations = Some(RelationsView { data, detail, views: HashMap::new(), rev, scroll: 0.0 });
    }

    /// Tools for looking under the hood: NPC minds, the clock, other worlds.
    pub fn open_debug_menu(&mut self, invisible: bool) {
        let mut menu = Menu::new("Debug", "Inspect and drive the simulation");
        menu.add("People (NPC minds)", Command::Ui(UiAction::History));
        if self.sim_running {
            menu.add("Pause NPCs  [P]", Command::Ui(UiAction::Sim { mode: "rules" }));
        } else {
            menu.add("Run NPCs (rules)  [P]", Command::Ui(UiAction::Sim { mode: "rules" }));
            menu.add("Run NPCs (LLM)  [Shift+P]", Command::Ui(UiAction::Sim { mode: "voice" }));
        }
        menu.add("Circles (who shares what)", Command::Ui(UiAction::Circles));
        menu.add("+1 hour  [T]", Command::Ui(UiAction::AdvanceTime));
        menu.add("Switch world", Command::Ui(UiAction::Worlds));
        menu.add(
            if invisible { "Stop being invisible" } else { "Become invisible (NPCs ignore you)" },
            Command::Ui(UiAction::Invisible(!invisible)),
        );
        menu.add(
            if self.debug_visible { "Hide debug overlay  [~]" } else { "Show debug overlay  [~]" },
            Command::Ui(UiAction::DebugOverlay),
        );
        menu.add("Refresh  [R]", Command::Ui(UiAction::Refresh));
        menu.add("Close", Command::Close);
        self.open_menu(menu, None);
    }

    /// System: save / load, and the game language with the one in use marked.
    pub fn open_settings_menu(&mut self) {
        let mut menu = Menu::new("System", "Save, load and language");
        menu.add("Save / load", Command::Ui(UiAction::SaveMenu));
        let now = crate::i18n::language();
        for (i, (code, name)) in crate::i18n::LANGUAGES.iter().enumerate() {
            let label = if *code == now { format!("{name}  (in use)") } else { name.to_string() };
            if *code == now {
                menu.selected = i + 1; // after Save / load
            }
            menu.add(label, Command::Ui(UiAction::SetLanguage(code)));
        }
        menu.add("Close", Command::Close);
        self.open_menu(menu, None);
    }

    pub fn open_worlds_menu(&mut self, worlds: Vec<WorldInfo>) {
        let mut menu = Menu::new(
            "Switch world",
            "Loading clears the current world, NPC progress and memories - save first to keep them",
        );
        for w in worlds {
            let title = if w.title.is_empty() { w.id.clone() } else { w.title.clone() };
            // 简介放进确认页：列表里每项一行，十来个世界也不会溢出窗口
            let premise = trim_line(&w.premise, 160);
            let mut confirm = Menu::new(
                format!("Load {title}?"),
                if premise.is_empty() {
                    "This clears the current world, NPC progress and memories.".to_string()
                } else {
                    format!("{premise}\n\nThis clears the current world, NPC progress and memories.")
                },
            );
            confirm.add("Yes, load it", Command::LoadWorld(w.id.clone()));
            confirm.add("Back", Command::Back);
            menu.add(trim_line(&title, 34), Command::Submenu(Box::new(confirm)));
        }
        menu.add("Close", Command::Close);
        self.open_menu(menu, None);
    }

    /// Save into one of the slots, or load any save (autosave included) after a confirmation.
    pub fn open_save_menu(&mut self, saves: Vec<SaveInfo>) {
        let describe = |s: &SaveInfo| {
            let when = s.saved_at.replace('T', " ");
            let who = if s.player.is_empty() { String::new() } else { format!("{}, ", s.player) };
            if s.clock.is_empty() { format!("{who}{when}") } else { format!("{who}{}  ·  saved {when}", s.clock) }
        };
        let mut menu = Menu::new("Save / Load", "Saves keep the world, what every NPC is doing, and their memories");
        for slot in SAVE_SLOTS {
            let label = match saves.iter().find(|s| s.slot == slot) {
                Some(s) => format!("Save to {slot}  (overwrite: {})", describe(s)),
                None => format!("Save to {slot}  (empty)"),
            };
            menu.add(label, Command::SaveGame(slot.to_string()));
        }
        for s in &saves {
            let mut confirm = Menu::new(
                format!("Load {}?", s.slot),
                "This replaces the current world, NPC progress and memories.",
            );
            confirm.add("Yes, load it", Command::LoadGame(s.slot.clone()));
            confirm.add("Back", Command::Back);
            menu.add(format!("Load {}  ({})", s.slot, describe(s)), Command::Submenu(Box::new(confirm)));
        }
        menu.add("Close", Command::Close);
        self.open_menu(menu, None);
    }

    pub fn open_build_menu(&mut self, blueprints: Vec<Blueprint>) {
        let mut menu = Menu::new("Build", "Pick a blueprint, then walk to place it");
        for bp in blueprints {
            let size = format!("{}x{}", bp.w, bp.h);
            if bp.available {
                menu.add(
                    format!("{}  ({size})", bp.label),
                    Command::StartBuild(BuildPlacement {
                        archetype: bp.archetype,
                        label: bp.label,
                        w: bp.w,
                        h: bp.h,
                    }),
                );
            } else {
                menu.add(
                    format!("{}  ({size}) - locked", bp.label),
                    Command::Examine {
                        title: bp.label,
                        text: format!("{}\n\nNot yet: {}", bp.description, bp.reason),
                    },
                );
            }
        }
        if menu.options.is_empty() {
            menu.add("(nothing can be built here)", Command::Close);
        }
        menu.add("Close", Command::Close);
        self.open_menu(menu, None);
    }
}

pub struct DialogueView {
    pub partner: String,
    pub lines: Vec<(String, String)>,
    pub waiting: bool,
    /// A conversation the player types into (else: just text to read).
    pub chat: bool,
    pub input: crate::text_edit::TextEdit,
    /// Text still being composed in the input method (e.g. pinyin), not yet committed.
    pub preedit: String,
    /// What was said in earlier chats with this person (from the server), shown above `lines`.
    /// Not sent back as this chat's history.
    pub earlier: Vec<(String, String)>,
    /// Pixels to scroll the chat log back (positive) or forward, taken by the chat window next frame.
    pub scroll_request: f32,
    /// Jump to the newest line next frame (just opened, or the player just spoke).
    pub to_bottom: bool,
    /// Stay where the log is scrolled to although it grew (sources were unfolded).
    pub hold: bool,
    /// Lines whose sources are unfolded: place in `lines` (negative: in `earlier`, from its end).
    pub unfolded: HashSet<isize>,
    /// The Send button was pressed.
    pub send: bool,
}

impl DialogueView {
    pub fn shown(partner: impl Into<String>, lines: Vec<(String, String)>) -> Self {
        Self {
            partner: partner.into(),
            lines,
            waiting: false,
            chat: false,
            input: crate::text_edit::TextEdit::default(),
            preedit: String::new(),
            earlier: Vec::new(),
            scroll_request: 0.0,
            to_bottom: true,
            hold: false,
            unfolded: HashSet::new(),
            send: false,
        }
    }

    /// The input line as it shows: what is being composed stands at the caret (in place of the
    /// selection), and the caret after it.
    pub fn typed(&self) -> (String, usize) {
        if self.preedit.is_empty() {
            return (self.input.text().to_string(), self.input.caret());
        }
        let (range, mut text) = (self.input.selection(), self.input.text().to_string());
        text.replace_range(range.clone(), &self.preedit);
        (text, range.start + self.preedit.len())
    }

    /// The earlier chats arrived. The server log already has whatever this chat opened with
    /// (what they came over to say), so the part that `lines` starts with is left out.
    pub fn set_earlier(&mut self, mut earlier: Vec<(String, String)>) {
        let overlap = (1..=earlier.len().min(self.lines.len()))
            .rev()
            .find(|&k| earlier[earlier.len() - k..] == self.lines[..k])
            .unwrap_or(0);
        earlier.truncate(earlier.len() - overlap);
        if earlier.last().is_some_and(|(who, _)| who == ASIDE) {
            earlier.pop(); // a "when, where" line with nothing left under it
        }
        self.earlier = earlier;
    }

    /// Everything the chat box can show, oldest first.
    pub fn all_lines(&self) -> Vec<(String, String)> {
        let mut all = self.earlier.clone();
        if !all.is_empty() {
            all.push((ASIDE.to_string(), "now".to_string()));
        }
        all.extend(self.lines.iter().cloned());
        all
    }

    fn chat(partner: impl Into<String>) -> Self {
        Self { chat: true, ..Self::shown(partner, Vec::new()) }
    }
}

#[derive(Resource, Default)]
pub struct NearbyInteract {
    pub target: Option<Interactive>,
    pub position: Vec2,
}

// ---------------------------------------------------------------------------
// Menus
// ---------------------------------------------------------------------------

#[derive(Clone)]
pub struct Menu {
    title: String,
    subtitle: String,
    /// Side by side in a strip that scrolls sideways (the commissions); options no card holds go below it.
    cards: Vec<MenuCard>,
    /// The lit card, and how far the strip is scrolled (logical pixels).
    card: usize,
    scroll: f32,
    options: Vec<MenuOption>,
    selected: usize,
    parent: Option<Box<Menu>>,
}

/// A commission in full: what it is about, and its own buttons.
#[derive(Clone)]
struct MenuCard {
    title: String,
    /// (heading, text)
    details: Vec<(String, String)>,
    /// Which of the menu's options are its buttons.
    options: std::ops::Range<usize>,
}

#[derive(Clone)]
struct MenuOption {
    label: String,
    command: Command,
}

#[derive(Clone)]
enum Command {
    Act {
        action: &'static str,
        params: Vec<(&'static str, String)>,
    },
    Talk {
        person: String,
    },
    Examine {
        title: String,
        text: String,
    },
    /// Examine a thing in the world: what it looks like, with its id in small print.
    Inspect {
        name: String,
        text: String,
    },
    // History / Trade: the person menu no longer offers them (it is Talk / Items /
    // Attack only); kept wired so another entry point can bring them back.
    #[allow(dead_code)]
    History {
        person: String,
    },
    StartBuild(BuildPlacement),
    /// Gather / craft / buy / sell through the server (it picks the materials).
    Do {
        action: String,
        target: String,
        other: String,
    },
    /// Open a trader's shop.
    #[allow(dead_code)]
    Trade {
        person: String,
    },
    /// Open what this person offers and needs.
    Commissions {
        person: String,
    },
    /// Do one of them (the server knows what the id stands for).
    Commission {
        person: String,
        id: String,
    },
    SaveGame(String),
    LoadGame(String),
    LoadWorld(String),
    FactionOp {
        name: String,
        join: bool,
    },
    /// Open the drag-and-drop panel on a chest or a person.
    OpenItems(Other),
    /// A toolbar action picked from a menu (the Debug menu).
    Ui(UiAction),
    Submenu(Box<Menu>),
    /// Walk up to this person / thing and open its menu (picked from a stacked tile).
    Approach(String),
    Back,
    Close,
}

impl Menu {
    fn new(title: impl Into<String>, subtitle: impl Into<String>) -> Self {
        Self {
            title: title.into(),
            subtitle: subtitle.into(),
            cards: Vec::new(),
            card: 0,
            scroll: 0.0,
            options: Vec::new(),
            selected: 0,
            parent: None,
        }
    }

    fn add(&mut self, label: impl Into<String>, command: Command) {
        self.options.push(MenuOption {
            label: label.into(),
            command,
        });
    }

    fn add_card(&mut self, title: String, details: Vec<(String, String)>) {
        let at = self.options.len();
        let details = details.into_iter().filter(|(_, text)| !text.is_empty()).collect();
        self.cards.push(MenuCard { title, details, options: at..at });
    }

    /// One commission: who, why, what, pay, where from, and a button for each thing you can do.
    fn add_offer(&mut self, person: &str, o: &CommissionOffer) {
        self.add_card(o.line.clone(), o.details.iter().map(|d| (d.label.clone(), d.text.clone())).collect());
        for a in std::iter::once(o).chain(&o.more).filter(|a| !a.act.is_empty()) {
            self.add(a.label.clone(), Command::Commission { person: person.to_string(), id: a.id.clone() });
        }
        if let Some(card) = self.cards.last_mut() {
            card.options.end = self.options.len();
        }
    }

    /// Light the first card, or stay where the same list (`before`, now refreshed) was.
    fn start_cards(&mut self, before: Option<&Menu>) {
        if let Some(b) = before {
            self.scroll = b.scroll;
        }
        self.light_card(before.map_or(0, |b| b.card));
    }

    /// Light card `at`; its first button is the one E presses (none: E does nothing).
    fn light_card(&mut self, at: usize) {
        if self.cards.is_empty() {
            return;
        }
        self.card = at.min(self.cards.len() - 1);
        let own = &self.cards[self.card].options;
        self.selected = if own.is_empty() { usize::MAX } else { own.start };
    }

    /// Scroll just enough to show the whole lit card in a strip `width` wide.
    fn reveal_card(&mut self, width: f32) {
        let left = self.card as f32 * (CARD_WIDTH + CARD_GAP);
        self.scroll = self.scroll.min(left).max(left + CARD_WIDTH - width);
    }
}

/// Several people / things on one tile: pick which one to use.
fn tile_chooser(here: &[(Vec2, &Interactive)]) -> Menu {
    let mut menu = Menu::new("On this spot", format!("{} things here", here.len()));
    for (_, target) in here {
        menu.add(crate::hover::describe(target), Command::Approach(target.name.clone()));
    }
    menu.add("Close", Command::Close);
    menu
}

fn act(action: &'static str, params: &[(&'static str, &str)]) -> Command {
    Command::Act {
        action,
        params: params.iter().map(|(k, v)| (*k, v.to_string())).collect(),
    }
}

fn target_menu(world: &WorldSnapshot, target: &Interactive, waiting: &HashMap<String, Vec<(String, String)>>) -> Menu {
    let me = world.player.name.as_str();
    let here = world.current_location.name.as_str();
    let held = world.held_items();

    match &target.kind {
        TargetKind::Person { name } => {
            let actor = world.person_here(name).or_else(|| world.character(name));
            let alive = actor.is_none_or(|a| a.alive);
            let mut subtitle = match actor {
                Some(a) if !a.alive => format!("{} (down)", a.role),
                Some(a) if a.mood.is_empty() => format!("{}  HP {}", a.role, a.hp),
                Some(a) => format!("{}  HP {}  mood: {}", a.role, a.hp, a.mood),
                None => String::new(),
            };
            if let Some(a) = actor {
                let status = a.status_line();
                if a.alive && !status.is_empty() {
                    subtitle.push_str(&format!("
{status}"));
                }
                if a.trader {
                    subtitle.push_str("  ·  trader");
                }
            }
            // Hostility comes with the seamless-world snapshot (the person entry there).
            if let Some(p) = world.world.persons.iter().find(|p| &p.name == name) {
                if !p.hostile.is_empty() {
                    subtitle.push_str(&format!("  ·  HOSTILE ({})", p.hostile));
                }
            }
            // Only four things: talk, commissions (buy, sell, what they need), their things (by dragging), attack. Who they are,
            // their schedule, to-dos and contracts live in the People panel.
            let mut menu = Menu::new(name.clone(), subtitle);
            if alive {
                let label = if waiting.contains_key(name) { "Talk  (they have something to tell you)" } else { "Talk" };
                menu.add(label, Command::Talk { person: name.clone() });
                menu.add("Commissions", Command::Commissions { person: name.clone() });
                menu.add("Items", Command::OpenItems(Other::Person(name.clone())));
                if world.world.can_accuse {
                    menu.add("Accuse of the murder", act("accuse", &[("c", me), ("w", name), ("l", here)]));
                }
                menu.add("Attack", act("attack", &[("attacker", me), ("target", name), ("l", here)]));
            } else {
                menu.add("Search the body", Command::OpenItems(Other::Person(name.clone())));
            }
            menu
        }
        TargetKind::Item { thing } => {
            let name = thing.name.as_str();
            let mut subtitle = thing.item_kind.clone();
            if thing.locked {
                subtitle = format!("{subtitle} (locked)").trim().to_string();
            }
            let theirs = !thing.owner.is_empty() && thing.owner != me;
            if theirs {
                subtitle = format!("{subtitle}  ·  {}'s", thing.owner).trim().to_string();
            } else if thing.owner == me {
                subtitle = format!("{subtitle}  ·  yours").trim().to_string();
            }
            let mut menu = Menu::new(name, subtitle);
            if thing.container {
                menu.add("Open", Command::OpenItems(Other::Container(name.to_string())));
            }
            if thing.can_pick_up() {
                // Someone else's: taking it is stealing (anyone who sees it will remember).
                let label = if theirs { format!("Steal ({}'s)", thing.owner) } else { "Pick up".to_string() };
                menu.add(label, act("pick_up", &[("c", me), ("i", name), ("l", here)]));
            }
            if thing.unread {
                let written = matches!(thing.item_kind.as_str(), "letter" | "notice" | "book" | "journal")
                    || thing.item_kind.contains("design");
                menu.add(if written { "Read" } else { "Look closely" }, act("read", &[("c", me), ("b", name), ("l", here)]));
            } else if !thing.writing.is_empty() {
                menu.add("Read", Command::Examine { title: name.to_string(), text: thing.writing.clone() });
            }
            // The object's own actions: what you can do now, and why the rest can't be done.
            for action in &thing.actions {
                if action.available {
                    // "do:<action>" = a gathering action (the server picks the tool); else an authored one
                    let command = match action.id.strip_prefix("do:") {
                        Some(content_action) => Command::Do {
                            action: content_action.to_string(),
                            target: name.to_string(),
                            other: String::new(),
                        },
                        None => act("interact", &[("c", me), ("target", name), ("option", &action.id)]),
                    };
                    menu.add(action.label.clone(), command);
                } else {
                    menu.add(
                        format!("({}: not now)", action.label),
                        Command::Examine {
                            title: action.label.clone(),
                            text: action.reason.clone(),
                        },
                    );
                }
            }
            // Tools that are known to work on it go straight in the card; anything else you
            // carry is one "Use something else..." entry, not a line per item.
            let recommended = world.recommended_tools(name);
            let (useful, other): (Vec<&String>, Vec<&String>) = held.iter().partition(|t| recommended.contains(t));
            for group in group_items(useful) {
                menu.add(format!("{}  *", use_text(world, &group, name)), use_on(me, &group.first, name, here));
            }
            if !other.is_empty() {
                let mut sub = Menu::new(format!("Use on {name}"), "Try something you carry");
                for group in group_items(other) {
                    sub.add(
                        world.use_label(name, &group.first).map(str::to_string).unwrap_or_else(|| group.label()),
                        use_on(me, &group.first, name, here),
                    );
                }
                sub.add("Back", Command::Back);
                menu.add("Use something else on it...", Command::Submenu(Box::new(sub)));
            }
            let text = if thing.description.is_empty() {
                "Nothing special about it.".to_string()
            } else {
                thing.description.clone()
            };
            menu.add(
                "Examine",
                Command::Inspect {
                    name: name.to_string(),
                    text,
                },
            );
            menu.add("Leave", Command::Close);
            menu
        }
    }
}

/// Several of the same thing ("Berry1", "Berry2", "Berry3"): one menu line, the first one stands in.
struct ItemGroup {
    base: String,
    count: usize,
    first: String,
}

impl ItemGroup {
    fn label(&self) -> String {
        format!("{}{}", self.base, count(self.count))
    }
}

fn count(n: usize) -> String {
    if n > 1 { format!(" x{n}") } else { String::new() }
}

/// The name without its running number: "Berry3" / "Berry_3" / "Berry 3" -> "Berry".
fn item_base(name: &str) -> &str {
    let trimmed = name.trim_end_matches(|c: char| c.is_ascii_digit());
    let trimmed = trimmed.trim_end_matches(['_', ' ', '-', '#']);
    if trimmed.is_empty() { name } else { trimmed }
}

fn group_items<'a>(names: impl IntoIterator<Item = &'a String>) -> Vec<ItemGroup> {
    let mut out: Vec<ItemGroup> = Vec::new();
    for name in names {
        let base = item_base(name);
        match out.iter_mut().find(|g| g.base == base) {
            Some(g) => g.count += 1,
            None => out.push(ItemGroup { base: base.to_string(), count: 1, first: name.clone() }),
        }
    }
    out
}

/// Goods with the same label and price are one line in the shop.
fn group_goods(goods: &[TradeGood]) -> Vec<(&TradeGood, usize)> {
    let mut out: Vec<(&TradeGood, usize)> = Vec::new();
    for g in goods {
        match out.iter_mut().find(|(o, _)| o.label == g.label && o.price == g.price) {
            Some((_, n)) => *n += 1,
            None => out.push((g, 1)),
        }
    }
    out
}

/// How a menu names using what you carry on a target: the world's own words ("Buy a bowl of stew
/// (1 cash)") when it has them, else "Use Cash on Counter".
fn use_text(world: &WorldSnapshot, group: &ItemGroup, target: &str) -> String {
    world
        .use_label(target, &group.first)
        .map(str::to_string)
        .unwrap_or_else(|| format!("Use {} on {target}", group.base))
}

fn use_on(me: &str, tool: &str, target: &str, here: &str) -> Command {
    act(
        "use_on",
        &[("c", me), ("i", tool), ("target", target), ("from", here), ("to", here)],
    )
}

// ---------------------------------------------------------------------------
// Input
// ---------------------------------------------------------------------------

pub fn detect_nearby(
    player: Query<&Transform, With<PlayerAvatar>>,
    targets: Query<(&Transform, &Interactive), Without<PlayerAvatar>>,
    mut nearby: ResMut<NearbyInteract>,
) {
    let Ok(player_tf) = player.single() else {
        return;
    };
    let player_pos = player_tf.translation.truncate();
    let mut best: Option<(f32, Vec2, &Interactive)> = None;
    for (transform, interactive) in &targets {
        let pos = transform.translation.truncate();
        let dist = player_pos.distance(pos);
        if dist <= interactive.radius && best.is_none_or(|(d, _, _)| dist < d) {
            best = Some((dist, pos, interactive));
        }
    }
    match best {
        Some((_, pos, interactive)) => {
            nearby.position = pos;
            nearby.target = Some(interactive.clone());
        }
        None => nearby.target = None,
    }
}

#[allow(clippy::too_many_arguments)]
pub fn interaction_input(
    keys: Res<ButtonInput<KeyCode>>,
    mouse: Res<ButtonInput<MouseButton>>,
    world: Res<WorldSnapshot>,
    nearby: Res<NearbyInteract>,
    windows: Query<&Window>,
    camera: Query<(&Camera, &GlobalTransform)>,
    camera_at: Query<(&Transform, &Projection), With<Camera2d>>,
    player: Query<&Transform, With<PlayerAvatar>>,
    targets: Query<(&Transform, &Interactive), Without<PlayerAvatar>>,
    hovered: Query<&Interaction>,
    grid: Res<WalkGrid>,
    mut ui: ResMut<UiState>,
    mut net: ResMut<NetBridge>,
) {
    ui.cursor_world = cursor_world(&windows, &camera);
    ui.pointer_on_ui = hovered.iter().any(|i| *i != Interaction::None);
    let screen_cursor = windows.single().ok().and_then(|w| w.cursor_position());
    let left = mouse.just_pressed(MouseButton::Left) && !ui.pointer_on_ui;
    let right = mouse.just_pressed(MouseButton::Right) && !ui.pointer_on_ui;
    let player_pos = player.single().ok().map(|t| t.translation.truncate());

    if keys.just_pressed(KeyCode::Backquote) {
        ui.debug_visible = !ui.debug_visible;
    }

    // The container panel has the mouse and keys (see container::container_input);
    // clicks there or the click that closes it never walk the player anywhere.
    if ui.container.is_some() {
        return;
    }

    if let Some(view) = ui.relations.as_mut() {
        if keys.just_pressed(KeyCode::Escape) || right {
            if view.detail.take().is_some() {
                view.rev += 1;
            } else {
                ui.relations = None;
            }
        }
        return;
    }

    if ui.circles_view.is_some() {
        if keys.just_pressed(KeyCode::Escape) || right {
            ui.circles_view = None;
        }
        return;
    }

    if ui.dialogue.is_some() {
        let key = [KeyCode::Escape, KeyCode::Space, KeyCode::KeyE, KeyCode::Enter]
            .iter()
            .any(|k| keys.just_pressed(*k));
        let (waiting, chat) = ui.dialogue.as_ref().map_or((false, false), |d| (d.waiting, d.chat));
        // Esc while the input method is composing only drops what is being composed.
        let composing = ui.dialogue.as_ref().is_some_and(|d| !d.preedit.is_empty());
        if (keys.just_pressed(KeyCode::Escape) && !composing) || right || (!chat && (key || left) && !waiting) {
            ui.dialogue = None;
        }
        return;
    }

    if ui.menu.is_some() {
        if right {
            let parent = ui.menu.as_mut().and_then(|m| m.parent.take());
            ui.menu = parent.map(|p| *p);
            return;
        }
        if !left {
            menu_input(&keys, &world, &mut ui, &net);
            return;
        }
        // Clicked somewhere else: close the menu and handle the click below.
        ui.menu = None;
    }

    if ui.history.is_some() {
        if ui.history.as_ref().is_some_and(|v| v.searching) {
            // Typing a memory search: keys belong to the search box (see mind_search_typing).
            if left || right {
                if let Some(view) = ui.history.as_mut() {
                    view.searching = false;
                }
            }
            return;
        }
        if right {
            ui.history = None;
            return;
        }
        if left {
            // Someone in the view above the panel: the panel turns to them.
            if let Some(cursor) = ui.cursor_world {
                let here = crate::hover::under_cursor(cursor, targets.iter().map(|(t, i)| (t.translation.truncate(), i)));
                if let Some((_, i)) = here.iter().find(|(_, i)| matches!(i.kind, TargetKind::Person { .. })) {
                    ui.pick_person(i.name.clone());
                }
            }
            return;
        }
        history_input(&keys, &world, &mut ui);
        global_keys(&keys, &mut ui, &mut net);
        return;
    }

    if ui.world_map.is_some() {
        let here = player_pos.map(cell_at);
        let hovered_region = match (ui.cursor_world, camera_at.single()) {
            (Some(cursor), Ok((cam, projection))) => {
                let offset = crate::iso::to_screen(cursor - cam.translation.truncate());
                crate::world_map::region_at(&world, offset / crate::world_map::zoom(projection))
            }
            _ => None,
        };
        if let (Some(name), Some(view)) = (hovered_region.as_ref(), ui.world_map.as_mut()) {
            if view.selected != *name {
                view.selected = name.clone();
            }
        }
        if right {
            ui.world_map = None;
            return;
        }
        if left {
            match hovered_region {
                Some(name) => crate::world_map::walk_to_region(&name, &world, &grid, here, &mut ui),
                None => ui.world_map = None,
            }
            return;
        }
        crate::world_map::map_input(&keys, &world, &grid, here, &mut ui);
        global_keys(&keys, &mut ui, &mut net);
        return;
    }

    if ui.build.is_some() {
        global_keys(&keys, &mut ui, &mut net);
        if keys.just_pressed(KeyCode::Escape) || keys.just_pressed(KeyCode::KeyB) || right {
            ui.build = None;
            ui.toast("Building cancelled.");
        } else if keys.just_pressed(KeyCode::KeyE) || keys.just_pressed(KeyCode::Enter) || left {
            let (Some(build), Some(player_pos)) = (ui.build.clone(), player_pos) else {
                return;
            };
            let zone = ZoneGrid::of(&world);
            let cell = zone.build_cell(ui.build_anchor(player_pos), build.footprint());
            if !zone.can_place(&world, cell, build.footprint()) {
                ui.toast("Can't build there - the outline must be red-free (inside the zone, not on another building).");
            } else if ensure_online(&world, &mut ui) {
                net.build(&build.archetype, cell.x, cell.y);
            }
        }
        return;
    }

    global_keys(&keys, &mut ui, &mut net);
    if keys.just_pressed(KeyCode::KeyM) {
        run_ui_action(UiAction::Map, &world, &nearby, &mut ui, &mut net);
        return;
    }
    if keys.just_pressed(KeyCode::KeyH) {
        run_ui_action(UiAction::History, &world, &nearby, &mut ui, &mut net);
        return;
    }
    if keys.just_pressed(KeyCode::KeyI) || keys.just_pressed(KeyCode::Tab) {
        run_ui_action(UiAction::Bag, &world, &nearby, &mut ui, &mut net);
        return;
    }
    if keys.just_pressed(KeyCode::Escape) && ui.bag_open {
        ui.bag_open = false;
        return;
    }

    if keys.just_pressed(KeyCode::Home) || (ui.look.is_some() && keys.just_pressed(KeyCode::Escape)) {
        ui.camera_home();
        return;
    }
    // The camera is on someone else: the mouse picks whom to follow, nobody walks anywhere.
    if ui.follow.is_some() {
        if right || keys.just_pressed(KeyCode::Escape) {
            ui.follow = None;
        } else if let (true, Some(cursor)) = (left, ui.cursor_world) {
            let here = crate::hover::under_cursor(cursor, targets.iter().map(|(t, i)| (t.translation.truncate(), i)));
            if let Some((_, i)) = here.iter().find(|(_, i)| matches!(i.kind, TargetKind::Person { .. })) {
                ui.follow = Some(i.name.clone());
            }
        }
        return;
    }

    let Some(player_pos) = player_pos else { return };

    if left {
        let Some(cursor) = ui.cursor_world else { return };
        // Everything on the tile under the mouse: several stacked there -> pick one.
        // What is under the mouse: the clicked tile's contents, or someone's figure.
        let here = crate::hover::under_cursor(cursor, targets.iter().map(|(t, i)| (t.translation.truncate(), i)));
        if here.len() > 1 {
            ui.cancel_travel();
            let menu = tile_chooser(&here);
            ui.open_menu(menu, screen_cursor);
            return;
        }
        // A person or thing under the mouse: talk / use it, walking over first if needed.
        // An empty tile is just somewhere to walk, even right next to something.
        let hit = here.first().map(|(pos, i)| (0.0, *pos, *i));
        ui.cancel_travel();
        match hit {
            Some((_, pos, interactive)) if player_pos.distance(pos) <= interactive.radius => {
                ui.open_target(&world, interactive, screen_cursor);
            }
            Some((_, pos, interactive)) => {
                ui.approach = Some(interactive.name.clone());
                if !walk_toward(&grid, player_pos, pos, interactive.radius, &mut ui) {
                    ui.approach = None;
                    ui.toast(format!("Can't find a way to {}.", interactive.name));
                }
            }
            None => {
                if !walk_toward(&grid, player_pos, cursor, TILE * 0.5, &mut ui) {
                    ui.toast("Can't walk there.");
                }
            }
        }
        return;
    }
    if right && ui.travelling() {
        ui.cancel_travel();
        return;
    }

    // Walking up to someone: open their menu once in reach; keep re-aiming if they move.
    if let Some(name) = ui.approach.clone() {
        let target = targets.iter().find(|(_, i)| i.name == name);
        match target {
            None => ui.cancel_travel(),
            Some((transform, interactive)) => {
                let pos = transform.translation.truncate();
                if player_pos.distance(pos) <= interactive.radius {
                    ui.cancel_travel();
                    let anchor = camera
                        .single()
                        .ok()
                        .and_then(|(cam, gt)| cam.world_to_viewport(gt, pos.extend(0.0)).ok());
                    ui.open_target(&world, interactive, anchor);
                } else if (ui.auto_walk.is_empty()
                    || ui.approach_path_at.is_none_or(|t| t.elapsed() >= APPROACH_REPATH))
                    && !walk_toward(&grid, player_pos, pos, interactive.radius, &mut ui)
                {
                    ui.cancel_travel();
                    ui.toast(format!("Can't reach {name}."));
                }
            }
        }
    }

    if keys.just_pressed(KeyCode::KeyE) {
        match &nearby.target {
            Some(target) => {
                // Standing at a stack: pick which of the things there to use.
                let here = crate::hover::tile_contents(cell_at(nearby.position), targets.iter().map(|(t, i)| (t.translation.truncate(), i)));
                if here.len() > 1 && here.iter().any(|(_, i)| i.name == target.name) {
                    let menu = tile_chooser(&here);
                    ui.open_menu(menu, None);
                    return;
                }
                let target = target.clone();
                ui.open_target(&world, &target, None);
            }
            None => ui.toast("Click someone or something (or walk up to it and press E)."),
        }
    }
}

/// Plan a walk to within `reach` px of `target`; false if there is no way there.
fn walk_toward(grid: &WalkGrid, from: Vec2, target: Vec2, reach: f32, ui: &mut UiState) -> bool {
    let start = cell_at(from);
    let center = cell_at(target);
    let r = (reach / TILE).ceil() as i32 + 1;
    let limit = reach.max(TILE * 0.5) * 0.9;
    let mut goals: HashSet<IVec2> = (-r..=r)
        .flat_map(|dx| (-r..=r).map(move |dy| center + IVec2::new(dx, dy)))
        .filter(|c| grid.is_open(*c) && cell_center(*c).distance(target) <= limit)
        .collect();
    if goals.is_empty() && grid.is_open(center) {
        goals.insert(center);
    }
    ui.approach_path_at = Some(Instant::now());
    if goals.contains(&start) {
        ui.auto_walk.clear();
        return true;
    }
    match grid.path(start, &goals) {
        Some(path) => {
            ui.auto_walk = path;
            true
        }
        None => false,
    }
}

/// Pause the NPCs, or start them with `mode` deciding for them (see `NetBridge::set_simulation`).
fn toggle_simulation(ui: &mut UiState, net: &NetBridge, mode: &'static str) {
    let start = !ui.sim_running;
    net.set_simulation(start, mode);
    ui.toast(match (start, mode) {
        (false, _) => "Pausing NPC simulation...",
        (true, "voice") => "Starting NPC simulation (the LLM sets goals and does the talking)...",
        _ => "Starting NPC simulation (rule-based)...",
    });
}

fn global_keys(keys: &ButtonInput<KeyCode>, ui: &mut UiState, net: &mut NetBridge) {
    let shift = keys.pressed(KeyCode::ShiftLeft) || keys.pressed(KeyCode::ShiftRight);
    if keys.just_pressed(KeyCode::KeyR) {
        net.refresh_now();
    }
    if keys.just_pressed(KeyCode::KeyP) {
        let ctrl = keys.pressed(KeyCode::ControlLeft) || keys.pressed(KeyCode::ControlRight);
        toggle_simulation(ui, net, if shift || ctrl { "voice" } else { "rules" });
    }
    if keys.just_pressed(KeyCode::KeyT) {
        net.advance_time(if shift { 6.0 } else { 1.0 });
    }
}

pub(crate) fn npc_names(world: &WorldSnapshot) -> Vec<String> {
    let mut names: Vec<String> = world
        .characters
        .iter()
        .filter(|c| c.name != world.player.name)
        .map(|c| c.name.clone())
        .collect();
    names.sort();
    names
}

fn history_input(keys: &ButtonInput<KeyCode>, world: &WorldSnapshot, ui: &mut UiState) {
    if keys.just_pressed(KeyCode::Escape) || keys.just_pressed(KeyCode::KeyH) {
        // Esc puts a large card back first.
        let card_open = ui.history.as_mut().is_some_and(|v| v.zoom.take().is_some());
        if !card_open || keys.just_pressed(KeyCode::KeyH) {
            ui.history = None;
        }
        return;
    }
    let Some(view) = ui.history.as_mut() else {
        return;
    };
    let names = npc_names(world);
    let step: isize = if keys.just_pressed(KeyCode::KeyD) || keys.just_pressed(KeyCode::ArrowRight) {
        1
    } else if keys.just_pressed(KeyCode::KeyA) || keys.just_pressed(KeyCode::ArrowLeft) {
        -1
    } else {
        0
    };
    if step != 0 && !names.is_empty() {
        let idx = names.iter().position(|n| *n == view.name).unwrap_or(0) as isize;
        let next = (idx + step).rem_euclid(names.len() as isize) as usize;
        ui.pick_person(names[next].clone());
        return;
    }
    if keys.just_pressed(KeyCode::KeyW) || keys.just_pressed(KeyCode::ArrowUp) {
        view.scroll = view.scroll.saturating_sub(1);
    }
    if keys.just_pressed(KeyCode::KeyS) || keys.just_pressed(KeyCode::ArrowDown) {
        view.scroll += 1;
    }
    if keys.just_pressed(KeyCode::PageUp) {
        view.scroll = view.scroll.saturating_sub(PEOPLE_PAGE);
    }
    if keys.just_pressed(KeyCode::PageDown) {
        view.scroll += PEOPLE_PAGE;
    }
    if keys.just_pressed(KeyCode::Home) {
        view.scroll = 0;
    }
}

/// Mouse wheel scrolls the People panel while the mouse is on it (else it zooms the game),
/// or the open chat (wheel up = back to earlier lines).
pub fn history_wheel(
    scroll: Res<AccumulatedMouseScroll>,
    keys: Res<ButtonInput<KeyCode>>,
    windows: Query<&Window>,
    mut ui: ResMut<UiState>,
) {
    if scroll.delta.y == 0.0 || (ui.history.is_some() && crate::people_list::pointer_on_list(&windows, &ui)) {
        return;
    }
    let notches = match scroll.unit {
        MouseScrollUnit::Line => scroll.delta.y,
        MouseScrollUnit::Pixel => scroll.delta.y / 40.0,
    };
    if let Some(chat) = ui.dialogue.as_mut().filter(|d| d.chat) {
        chat.scroll_request += notches * 48.0;
        return;
    }
    if let Some(view) = ui.relations.as_mut() {
        view.scroll -= notches * 60.0;
        return;
    }
    if let Some(view) = ui.circles_view.as_mut() {
        view.scroll -= notches * 60.0;
        return;
    }
    if !ui.pointer_on_ui {
        return;
    }
    let Some(view) = ui.history.as_mut() else {
        return;
    };
    view.wheel -= notches;
    let whole = view.wheel.trunc();
    if whole != 0.0 {
        view.wheel -= whole;
        let moved = |at: usize| (at as isize + whole as isize).max(0) as usize;
        if view.page == NpcPage::Plan && keys.any_pressed([KeyCode::ShiftLeft, KeyCode::ShiftRight]) {
            view.pan = moved(view.pan);
        } else {
            view.scroll = moved(view.scroll);
        }
    }
}

/// Re-fetch the open history panel about once a second.
pub fn poll_history(net: Res<NetBridge>, mut ui: ResMut<UiState>) {
    let Some(view) = ui.history.as_mut() else {
        return;
    };
    if view.in_flight || view.last_fetch.is_some_and(|t| t.elapsed() < HISTORY_POLL) {
        return;
    }
    view.in_flight = true;
    view.last_fetch = Some(Instant::now());
    net.fetch_history(&view.name);
}

fn menu_input(keys: &ButtonInput<KeyCode>, world: &WorldSnapshot, ui: &mut UiState, net: &NetBridge) {
    let Some(menu) = ui.menu.as_mut() else {
        return;
    };
    if !menu.cards.is_empty() {
        cards_input(keys, menu);
        let confirm = [KeyCode::KeyE, KeyCode::Enter, KeyCode::Space].iter().any(|k| keys.just_pressed(*k));
        let selected = menu.selected;
        if confirm && selected < menu.options.len() {
            choose_menu_option(selected, world, ui, net);
        } else if [KeyCode::Escape, KeyCode::Backspace, KeyCode::KeyI, KeyCode::Tab].iter().any(|k| keys.just_pressed(*k)) {
            ui.menu = None;
        }
        return;
    }
    let count = menu.options.len().max(1);
    if keys.just_pressed(KeyCode::KeyW) || keys.just_pressed(KeyCode::ArrowUp) {
        menu.selected = (menu.selected + count - 1) % count;
    }
    if keys.just_pressed(KeyCode::KeyS) || keys.just_pressed(KeyCode::ArrowDown) {
        menu.selected = (menu.selected + 1) % count;
    }

    let digits = [
        KeyCode::Digit1,
        KeyCode::Digit2,
        KeyCode::Digit3,
        KeyCode::Digit4,
        KeyCode::Digit5,
        KeyCode::Digit6,
        KeyCode::Digit7,
        KeyCode::Digit8,
        KeyCode::Digit9,
    ];
    let mut confirm = [KeyCode::KeyE, KeyCode::Enter, KeyCode::Space]
        .iter()
        .any(|k| keys.just_pressed(*k));
    for (i, key) in digits.iter().enumerate() {
        if keys.just_pressed(*key) && i < menu.options.len() {
            menu.selected = i;
            confirm = true;
        }
    }

    if keys.just_pressed(KeyCode::Escape) || keys.just_pressed(KeyCode::Backspace) {
        ui.menu = menu.parent.take().map(|parent| *parent);
        return;
    }
    if keys.just_pressed(KeyCode::KeyI) || keys.just_pressed(KeyCode::Tab) {
        ui.menu = None;
        return;
    }
    if !confirm || menu.options.is_empty() {
        return;
    }
    let selected = menu.selected;
    choose_menu_option(selected, world, ui, net);
}

/// A / D: the card before / after. W / S: its buttons.
fn cards_input(keys: &ButtonInput<KeyCode>, menu: &mut Menu) {
    let pressed = |a: KeyCode, b: KeyCode| keys.just_pressed(a) || keys.just_pressed(b);
    let step = pressed(KeyCode::KeyD, KeyCode::ArrowRight) as isize - pressed(KeyCode::KeyA, KeyCode::ArrowLeft) as isize;
    if step != 0 {
        menu.light_card((menu.card as isize + step).max(0) as usize);
    }
    let own = menu.cards[menu.card].options.clone();
    let turn = pressed(KeyCode::KeyS, KeyCode::ArrowDown) as usize + pressed(KeyCode::KeyW, KeyCode::ArrowUp) as usize * (own.len().max(1) - 1);
    if turn > 0 && !own.is_empty() {
        menu.selected = own.start + (menu.selected - own.start + turn) % own.len();
    }
}

fn choose_menu_option(index: usize, world: &WorldSnapshot, ui: &mut UiState, net: &NetBridge) {
    let Some(menu) = ui.menu.as_mut() else {
        return;
    };
    if menu.options.is_empty() {
        return;
    }
    let selected = index.min(menu.options.len() - 1);
    menu.selected = selected;
    let command = menu.options[selected].command.clone();
    match command {
        Command::Close => ui.menu = None,
        Command::Ui(action) => {
            ui.menu = None;
            ui.queued_action = Some(action); // ui_buttons runs it (it has what run_ui_action needs)
        }
        Command::Approach(name) => {
            ui.menu = None;
            ui.cancel_travel();
            ui.approach = Some(name);
            ui.approach_path_at = None;
        }
        Command::OpenItems(other) => {
            if let Other::Container(name) = &other {
                if world.container(name).is_some_and(|c| c.locked) {
                    ui.menu = None;
                    ui.toast(format!("{name} is locked."));
                    return;
                }
            }
            ui.open_container_panel(other);
        }
        Command::Do { action, target, other } => {
            // Shops and the craft panel stay open and refresh after the deal.
            if ensure_online(world, ui) {
                net.do_action(&action, &target, &other);
            }
        }
        Command::Trade { person } => {
            if ensure_online(world, ui) {
                net.fetch_trade(&person);
            }
        }
        Command::Commissions { person } => {
            if ensure_online(world, ui) {
                net.fetch_commissions(&person);
            }
        }
        Command::Commission { person, id } => {
            // The list stays open and refreshes after the deal.
            if ensure_online(world, ui) {
                net.do_commission(&person, &id);
            }
        }
        Command::SaveGame(slot) => {
            ui.menu = None;
            if ensure_online(world, ui) {
                net.save_game(&slot);
                ui.toast(format!("Saving to {slot}..."));
            }
        }
        Command::LoadGame(slot) => {
            ui.menu = None;
            ui.cancel_travel();
            if ensure_online(world, ui) {
                net.load_game(&slot);
                ui.toast(format!("Loading {slot}..."));
            }
        }
        Command::FactionOp { name, join } => {
            ui.menu = None;
            if ensure_online(world, ui) {
                net.faction_op(&name, join);
                ui.toast(format!("{} {name}...", if join { "Asking to join" } else { "Leaving" }));
            }
        }
        Command::LoadWorld(id) => {
            ui.menu = None;
            ui.cancel_travel();
            if ensure_online(world, ui) {
                net.load_world(&id);
                ui.toast(format!("Building world {id}..."));
            }
        }
        Command::Back => ui.menu = menu.parent.take().map(|parent| *parent),
        Command::Submenu(mut sub) => {
            sub.parent = ui.menu.take().map(Box::new);
            ui.menu = Some(*sub);
        }
        Command::Examine { title, text } => {
            ui.menu = None;
            ui.dialogue = Some(DialogueView::shown(title, vec![(String::new(), text)]));
        }
        Command::Inspect { name, text } => {
            ui.menu = None;
            let id = (FINE_PRINT.to_string(), format!("id: {name}"));
            ui.dialogue = Some(DialogueView::shown(name, vec![(String::new(), text), id]));
        }
        Command::History { person } => {
            ui.menu = None;
            ui.history = Some(HistoryView::new(person));
        }
        Command::StartBuild(placement) => {
            ui.menu = None;
            ui.toast(format!(
                "Placing {}: move the mouse to place the outline, click to build, right-click to cancel.",
                placement.label
            ));
            ui.build = Some(placement);
        }
        Command::Talk { person } => {
            ui.menu = None;
            if !ensure_online(world, ui) {
                return;
            }
            // Open the chat box; whatever they came over to say is waiting at the top.
            let mut view = DialogueView::chat(person.clone());
            view.lines = ui.waiting_chats.remove(&person).unwrap_or_default();
            ui.dialogue = Some(view);
            net.fetch_chat_log(&world.player.name, &person);
        }
        Command::Act { action, params } => {
            ui.menu = None;
            if !ensure_online(world, ui) {
                return;
            }
            let params = params
                .into_iter()
                .map(|(k, v)| (k.to_string(), v))
                .collect::<HashMap<_, _>>();
            net.execute(action, params);
        }
    }
}

/// One faction's page: who is in it, what it holds, who it fights, and join / leave.
fn faction_detail(f: &FactionInfo) -> Menu {
    let mut lines: Vec<String> = Vec::new();
    if !f.description.is_empty() {
        lines.push(trim_line(&f.description, 140));
    }
    let mut kind = format!("{} {}", f.scale, f.kind).trim().to_string();
    if !f.parent.is_empty() {
        kind.push_str(&format!(", part of {}", f.parent));
    }
    lines.push(kind);
    if !f.goal.is_empty() {
        lines.push(format!("Goal: {}", trim_line(&f.goal, 110)));
    }
    if !f.members.is_empty() {
        let names: Vec<String> = f.members.iter().take(8).map(|m| format!("{} ({})", m.name, m.role)).collect();
        let more = if f.members.len() > 8 { format!(" +{} more", f.members.len() - 8) } else { String::new() };
        lines.push(format!("Members: {}{more}", names.join(", ")));
    }
    lines.push(if f.controls.is_empty() {
        "Holds: nowhere outright".to_string()
    } else {
        format!("Holds: {}", f.controls.join(", "))
    });
    let mut contested: Vec<(&String, &f64)> = f.territory.iter().filter(|(l, _)| !f.controls.contains(*l)).collect();
    contested.sort_by(|a, b| b.1.partial_cmp(a.1).unwrap_or(std::cmp::Ordering::Equal).then(a.0.cmp(b.0)));
    if !contested.is_empty() {
        let turf: Vec<String> = contested.iter().take(6).map(|(l, s)| format!("{l} {s:.0}")).collect();
        lines.push(format!("Also present: {}", turf.join(", ")));
    }
    if !f.relations.is_empty() {
        let rel: Vec<String> = f.relations.iter().map(|r| format!("{} with {}", r.stance, r.other)).collect();
        lines.push(format!("Relations: {}", rel.join(", ")));
    }
    for e in f.events.iter().take(2) {
        lines.push(format!("- {}", trim_line(&e.text, 100)));
    }
    if f.member {
        lines.push(format!("You are {} here.", if f.role.is_empty() { "a member" } else { f.role.as_str() }));
    } else {
        if let Some(j) = &f.join {
            if j.can_join && !j.trial_text.is_empty() {
                lines.push(format!("Trial: {}", trim_line(&j.trial_text, 110)));
            } else if !j.can_join {
                let why = if j.blockers.is_empty() { format!("{} membership", j.policy) } else { j.blockers.join("; ") };
                lines.push(format!("Can't join yet: {}", trim_line(&why, 110)));
            }
        }
    }
    let mut menu = Menu::new(f.name.clone(), lines.join("\n"));
    if f.member && f.direct {
        menu.add("Leave this faction", Command::FactionOp { name: f.name.clone(), join: false });
    } else if !f.member && f.join.as_ref().is_some_and(|j| j.can_join) {
        menu.add("Ask to join", Command::FactionOp { name: f.name.clone(), join: true });
    }
    menu.add("Back", Command::Back);
    menu
}

fn ensure_online(world: &WorldSnapshot, ui: &mut UiState) -> bool {
    if world.online && world.found {
        return true;
    }
    ui.toast("Not connected to a live world yet; press R after the server is ready.");
    false
}

/// The mouse on the window; `AITOWN_SCREENSHOT_CURSOR=x,y` (screenshot pixels) pretends it is
/// there (for the screenshot check, without moving the real mouse).
pub fn screen_cursor(window: &Window) -> Option<Vec2> {
    let fake = std::env::var("AITOWN_SCREENSHOT_CURSOR").ok().and_then(|v| {
        let (x, y) = v.split_once(',')?;
        // Given in screenshot (physical) pixels.
        Some(Vec2::new(x.trim().parse().ok()?, y.trim().parse().ok()?) / window.scale_factor())
    });
    fake.or_else(|| window.cursor_position())
}

fn cursor_world(
    windows: &Query<&Window>,
    camera: &Query<(&Camera, &GlobalTransform)>,
) -> Option<Vec2> {
    let window = windows.single().ok()?;
    let cursor = screen_cursor(window)?;
    let (camera, transform) = camera.single().ok()?;
    camera.viewport_to_world_2d(transform, cursor).ok()
}

// ---------------------------------------------------------------------------
// Widgets
// ---------------------------------------------------------------------------

#[derive(Component)]
pub struct DebugHud;

#[derive(Component)]
pub struct StatusText;

#[derive(Component)]
pub struct PromptText;

#[derive(Component)]
pub struct ToastText;

#[derive(Component)]
pub struct MenuPanel;

#[derive(Component)]
pub struct NightOverlay;

#[derive(Component)]
pub struct ClockText;

#[derive(Component)]
pub struct HistoryPanel;

pub fn setup_ui(mut commands: Commands, skin: Res<crate::skin::UiSkin>) {
    commands.spawn((
        Node {
            position_type: PositionType::Absolute,
            width: percent(100),
            height: percent(100),
            ..default()
        },
        BackgroundColor(Color::NONE),
        GlobalZIndex(-10),
        NightOverlay,
    ));
    commands.spawn((
        Text::new(""),
        TextFont {
            font_size: 14.0,
            ..default()
        },
        Node {
            position_type: PositionType::Absolute,
            top: px(14),
            left: px(16),
            max_width: px(560),
            padding: UiRect::all(px(10)),
            border: UiRect::all(px(crate::skin::PANEL_BORDER)),
            border_radius: crate::skin::rounded(),
            ..default()
        },
        crate::skin::panel(),
        Visibility::Hidden,
        DebugHud,
    ));
    commands.spawn((
        Text::new(""),
        TextFont {
            font_size: 16.0,
            ..default()
        },
        Node {
            position_type: PositionType::Absolute,
            top: px(14),
            left: px(16),
            ..default()
        },
        StatusText,
    ));
    commands.spawn((
        Text::new(""),
        TextFont {
            font_size: 26.0,
            ..default()
        },
        TextColor(Color::srgb(0.98, 0.92, 0.70)),
        TextLayout::new_with_justify(Justify::Right),
        Node {
            position_type: PositionType::Absolute,
            top: px(10),
            right: px(16),
            padding: UiRect::axes(px(14), px(6)),
            border: UiRect::all(px(crate::skin::PANEL_BORDER)),
            border_radius: crate::skin::rounded(),
            ..default()
        },
        crate::skin::panel(),
        crate::skin::text_shadow(),
        ClockText,
    ));
    commands.spawn((
        Text::new(""),
        TextFont {
            font_size: 18.0,
            ..default()
        },
        TextColor(Color::srgb(0.98, 0.85, 0.40)),
        TextLayout::new_with_justify(Justify::Center),
        Node {
            position_type: PositionType::Absolute,
            bottom: px(200),
            width: percent(100),
            justify_content: JustifyContent::Center,
            ..default()
        },
        PromptText,
    ));
    commands.spawn((
        Text::new(""),
        TextFont {
            font_size: 16.0,
            ..default()
        },
        Node {
            position_type: PositionType::Absolute,
            top: px(100),
            right: px(16),
            max_width: px(460),
            padding: UiRect::axes(px(14), px(9)),
            border: UiRect::all(px(crate::skin::PANEL_BORDER)),
            border_radius: crate::skin::rounded(),
            ..default()
        },
        crate::skin::panel(),
        // Over the commission cards: what came of the button just pressed shows there.
        GlobalZIndex(12),
        Visibility::Hidden,
        ToastText,
    ));
    commands.spawn((
        Node {
            position_type: PositionType::Absolute,
            top: percent(22),
            right: percent(8),
            width: px(MENU_WIDTH),
            flex_direction: FlexDirection::Column,
            padding: crate::skin::UiSkin::window_padding(),
            border_radius: crate::skin::rounded(),
            ..default()
        },
        skin.window_node(),
        crate::skin::drop_shadow(),
        Interaction::default(),
        FocusPolicy::Block,
        GlobalZIndex(10),
        Visibility::Hidden,
        MenuPanel,
    ));
    commands.spawn((
        Node {
            position_type: PositionType::Absolute,
            top: percent(PEOPLE_TOP),
            left: px(crate::people_list::LIST_RIGHT + 8.0),
            right: px(16),
            bottom: px(crate::panel_edge::PANEL_BOTTOM),
            flex_direction: FlexDirection::Column,
            row_gap: px(2),
            padding: UiRect::all(px(14)),
            border: UiRect::all(px(crate::skin::PANEL_BORDER)),
            border_radius: crate::skin::rounded(),
            overflow: Overflow::clip(),
            ..default()
        },
        crate::skin::panel(),
        Interaction::default(),
        FocusPolicy::Block,
        GlobalZIndex(5),
        Visibility::Hidden,
        HistoryPanel,
    ));
    commands.spawn((
        Node {
            position_type: PositionType::Absolute,
            bottom: px(10),
            left: px(16),
            flex_direction: FlexDirection::Row,
            column_gap: px(6),
            ..default()
        },
        GlobalZIndex(6),
        Toolbar,
    ));
}

fn short_clock(clock: &str) -> &str {
    clock.split(" (").next().unwrap_or(clock)
}

fn set_text(text: &mut Text, value: String) {
    if crate::i18n::differs(&text.0, &value) {
        text.0 = value;
    }
}

fn set_visible(vis: &mut Visibility, visible: bool) {
    let next = if visible {
        Visibility::Visible
    } else {
        Visibility::Hidden
    };
    if *vis != next {
        *vis = next;
    }
}

/// Darkness by hour of day: full night 22–4, fading through dusk and dawn.
fn darkness(hour: f32) -> f32 {
    let h = hour.rem_euclid(24.0);
    let night = 0.55;
    match h {
        h if (4.0..7.0).contains(&h) => night * (7.0 - h) / 3.0,
        h if (7.0..18.0).contains(&h) => 0.0,
        h if (18.0..22.0).contains(&h) => night * (h - 18.0) / 4.0,
        _ => night,
    }
}

pub fn update_night_overlay(
    world: Res<WorldSnapshot>,
    mut query: Query<&mut BackgroundColor, With<NightOverlay>>,
) {
    let Ok(mut bg) = query.single_mut() else {
        return;
    };
    let alpha = if world.online && !world.simulation.clock.text.is_empty() {
        darkness(world.simulation.clock.hour)
    } else {
        0.0
    };
    let next = Color::srgba(0.02, 0.03, 0.12, alpha);
    if bg.0 != next {
        bg.0 = next;
    }
}

pub fn update_status(
    world: Res<WorldSnapshot>,
    ui: Res<UiState>,
    net: Res<NetBridge>,
    mut query: Query<&mut Text, With<StatusText>>,
) {
    let Ok(mut text) = query.single_mut() else {
        return;
    };
    let value = if ui.debug_visible {
        String::new()
    } else if !world.online {
        trim_line(&net.last_message, 140)
    } else {
        String::new() // online: the player card (crate::player_card) is there instead
    };
    set_text(&mut text, value);
}

pub fn update_clock(
    world: Res<WorldSnapshot>,
    ui: Res<UiState>,
    mut query: Query<(&mut Text, &mut Visibility), With<ClockText>>,
) {
    let Ok((mut text, mut vis)) = query.single_mut() else {
        return;
    };
    let clock = &world.simulation.clock;
    let shown = world.online && !clock.text.is_empty();
    set_visible(&mut vis, shown);
    if !shown {
        return;
    }
    let total_minutes = (clock.hour.rem_euclid(24.0) * 60.0).floor() as u32;
    let held = &world.simulation.held;
    let state = if !ui.sim_running {
        "  (paused)".to_string()
    } else if !held.is_empty() {
        format!("  (time stopped: {held})")
    } else {
        String::new()
    };
    // The HUD only shows the time.
    set_text(
        &mut text,
        format!(
            "Day {}  {:02}:{:02}\n{}{}",
            clock.day.max(1),
            total_minutes / 60,
            total_minutes % 60,
            clock.phase_label,
            state,
        ),
    );
}

pub fn update_prompt(
    nearby: Res<NearbyInteract>,
    ui: Res<UiState>,
    world: Res<WorldSnapshot>,
    mut query: Query<&mut Text, With<PromptText>>,
) {
    let Ok(mut text) = query.single_mut() else {
        return;
    };
    let value = match (&ui.build, &nearby.target) {
        _ if ui.follow.is_some() && ui.history.is_none() => format!(
            "Following {}   (click someone to switch, Esc to stop)",
            ui.follow.clone().unwrap_or_default()
        ),
        _ if ui.look.is_some() && !ui.blocks_movement() => "Looking around   (Home to go back to yourself)".to_string(),
        (Some(build), _) => format!("Placing {}   click to build   right-click to cancel", build.label),
        _ if ui.approach.is_some() => format!("Walking to {}...", ui.approach.clone().unwrap_or_default()),
        // Things say what they are when the mouse points at them (see hover.rs), not when walked up to.
        (None, Some(target)) if !ui.blocks_movement() && matches!(target.kind, TargetKind::Person { .. }) => {
            let mut line = format!("{}  (click)", target.prompt);
            // Standing next to an NPC: show what they are after and why.
            if let TargetKind::Person { name } = &target.kind {
                if let Some(activity) = world.activity(name) {
                    let goal = thought_line(activity);
                    if !goal.is_empty() {
                        line.push_str(&format!("\n{name} wants: {goal}"));
                    }
                    if !activity.reason.is_empty() {
                        line.push_str(&format!("\n\"{}\"", trim_line(&activity.reason, 110)));
                    }
                }
            }
            line
        }
        _ if ui.travelling() => format!(
            "Walking to {}...   (right-click to stop)",
            ui.travel_to.clone().unwrap_or_default()
        ),
        _ => String::new(),
    };
    set_text(&mut text, value);
}

pub fn update_toast(ui: Res<UiState>, mut query: Query<(&mut Text, &mut Visibility), With<ToastText>>) {
    let Ok((mut text, mut vis)) = query.single_mut() else {
        return;
    };
    let show = !ui.toast.is_empty() && ui.toast_at.elapsed() < TOAST_DURATION;
    set_visible(&mut vis, show);
    if show {
        set_text(&mut text, ui.toast.clone());
    }
}

/// Speaker tag for an aside: what the NPC looked up or handed over before replying
/// (server `dialogue.aside`, from agent/npc_tools.py). Shown small and grey, not as speech.
pub const ASIDE: &str = "\u{1}aside";
/// The "speaker" of a line in small print, shown as it is (a thing's id).
pub const FINE_PRINT: &str = "\u{1}fine";
/// The "speaker" of the terms of a deal just made (server `deals` on a line): small print in the middle.
pub const DEAL: &str = "\u{1}deal";
/// Speaker marker for what the line above was made from (server `sources`, from agent/sources.py),
/// as JSON. Shown as a small tag under that bubble, see `chat_window`.
pub const SOURCES: &str = "\u{1}sources";

pub fn update_debug_hud(
    world: Res<WorldSnapshot>,
    net: Res<NetBridge>,
    ui: Res<UiState>,
    mut query: Query<(&mut Text, &mut Visibility), With<DebugHud>>,
) {
    let Ok((mut text, mut vis)) = query.single_mut() else {
        return;
    };
    set_visible(&mut vis, ui.debug_visible);
    if !ui.debug_visible {
        return;
    }
    let people = world
        .people_here
        .iter()
        .map(|p| format!("{} ({}, HP {})", p.name, p.role, p.hp))
        .collect::<Vec<_>>()
        .join(", ");
    let items = world
        .items_here
        .iter()
        .map(|i| i.name.clone())
        .collect::<Vec<_>>()
        .join(", ");
    let activity = world
        .simulation
        .npc_activity
        .iter()
        .map(|a| {
            let doing = if !a.state.is_empty() {
                a.state.clone()
            } else if !a.now_label.is_empty() {
                format!("{} [{}/{}]", a.now_label, a.plan_step, a.plan_len)
            } else if a.pending_action.is_empty() {
                a.status.clone()
            } else {
                format!("{}({})", a.pending_action, a.pending_args.join(", "))
            };
            let body = world
                .character(&a.name)
                .map(|c| format!("  [HP {}{}]", c.hp, c.survival_debug()))
                .unwrap_or_default();
            let mut line = if a.reason.is_empty() {
                format!("  {}: {doing}{body}", a.name)
            } else {
                format!("  {}: {doing}{body} — {}", a.name, trim_line(&a.reason, 60))
            };
            if !a.trigger.is_empty() {
                line.push_str(&format!("\n      because: {}", trim_line(&a.trigger, 70)));
            }
            line
        })
        .collect::<Vec<_>>()
        .join("\n");
    let news = world
        .simulation
        .chronicle
        .iter()
        .take(4)
        .map(|e| format!("  {}: {}", e.clock, trim_line(&e.text, 80)))
        .collect::<Vec<_>>()
        .join("\n");
    let value = format!(
        "AITown3 [{mode}]  sim {sim}  tick {tick}  {clock}\n{player} @ {loc}  HP {hp}{body}\n{desc}\n\nPeople: {people}\nItems: {items}\nBag: {bag}\nExits: {exits}\n\nNPC activity:\n{activity}\n\nVillage news:\n{news}\n\nClick: walk / interact | Right-click: cancel | WASD walk | E interact | I bag | P sim (Shift+P: LLM) | T +1h (Shift+T: +6h) | R refresh | ~ debug\n{message}",
        mode = if world.online { "online" } else { "offline" },
        sim = if ui.sim_running { "running" } else { "paused" },
        tick = world.simulation.tick,
        clock = world.simulation.clock.text,
        player = world.player.name,
        loc = world.current_location.name,
        hp = world.player.hp,
        body = world.player.survival_debug(),
        desc = trim_line(&world.current_location.description, 100),
        bag = world.held_items().join(", "),
        exits = world.adjacent.join(", "),
        activity = if activity.is_empty() { "  (none)".to_string() } else { activity },
        news = if news.is_empty() { "  (none)".to_string() } else { news },
        message = net.last_message,
    );
    set_text(&mut text, value);
}

// ---------------------------------------------------------------------------
// Mouse UI: buttons, toolbar, click-to-expand history
// ---------------------------------------------------------------------------

pub(crate) const TEXT: Color = Color::srgb(0.94, 0.95, 0.92);
pub(crate) const MUTED: Color = Color::srgb(0.66, 0.72, 0.74);
pub(crate) const TITLE: Color = Color::srgb(0.98, 0.88, 0.60);
const SAID: Color = Color::srgb(0.98, 0.86, 0.55);

#[derive(Clone, PartialEq, Debug)]
pub enum UiAction {
    MenuOption(usize),
    Bag,
    Craft,
    Requests,
    Quests,
    SaveMenu,
    Worlds,
    Factions,
    Circles,
    /// The Circles window on one circle (its members), from the People panel.
    Circle(Vec<String>),
    CloseCircles,
    /// The People panel on this person's Knows page (where their circles are), from a circle.
    Person(String),
    Relations,
    /// The Debug menu (NPC minds, clock, worlds).
    DebugMenu,
    /// Debug: NPCs act as if the player weren't there (or notice them again).
    Invisible(bool),
    DebugOverlay,
    Build,
    Map,
    History,
    /// Start (rules / rules worded by the LLM / LLM decisions) or pause the NPC simulation.
    Sim { mode: &'static str },
    AdvanceTime,
    Refresh,
    ToggleEntry(String),
    /// Show a card of the Plan tab large, with all of its text; None closes it.
    ZoomCard(Option<PlanCard>),
    /// A card in the people list: show them in the People panel, or move the camera to them.
    PickPerson(String),
    /// Debug: the camera follows this person (being invisible is a separate switch).
    Follow(String),
    /// The People panel on whoever the camera follows.
    FollowDetails,
    StopFollowing,
    /// Stop looking around / following: the camera back on the player.
    CameraHome,
    CloseHistory,
    /// NPC tab pages and the memory filter / search box.
    NpcPage(NpcPage),
    /// Switch the open character between "llm" and "routine".
    SetBrain(String),
    MemoryKind(String),
    MemorySearch,
    ClearMemorySearch,
    CloseDialogue,
    /// Say what is typed in the chat box.
    SendChat,
    LeaveChat,
    /// The Settings menu (game language).
    SettingsMenu,
    /// Switch the game language (the client's text and what NPCs say) to this code.
    SetLanguage(&'static str),
    /// Turn a Relations card over: how this person sees the others.
    RelationCard(String),
    RelationsBack,
    CloseRelations,
}

#[derive(Component, Clone)]
pub struct UiButton(pub UiAction);

#[derive(Component)]
pub struct ButtonColors {
    pub base: Color,
    pub hover: Color,
}

#[derive(Component)]
pub struct Toolbar;

pub(crate) fn button(p: &mut ChildSpawnerCommands, label: impl Into<String>, action: UiAction, font: f32, highlighted: bool, wide: bool) {
    skin_button(p, None, label.into(), action, font, highlighted, wide);
}

/// A toolbar button: a picture and a short word.
pub(crate) fn icon_button(p: &mut ChildSpawnerCommands, icon: Handle<Image>, label: impl Into<String>, action: UiAction, highlighted: bool) {
    skin_button(p, Some(icon), label.into(), action, 14.0, highlighted, false);
}

/// A cartoon button from the skin (crate::skin); `picked` ones stay lit.
#[derive(Component)]
pub struct SkinButton {
    picked: bool,
}

fn skin_button(p: &mut ChildSpawnerCommands, icon: Option<Handle<Image>>, label: String, action: UiAction, font: f32, picked: bool, wide: bool) {
    let skin = crate::skin::get();
    p.spawn((
        Button,
        UiButton(action),
        SkinButton { picked },
        Node {
            padding: UiRect::new(px(if icon.is_some() { 8 } else { 12 }), px(12), px(6), px(8)),
            margin: UiRect::vertical(px(2)),
            width: if wide { percent(100) } else { Val::Auto },
            flex_direction: FlexDirection::Row,
            align_items: AlignItems::Center,
            column_gap: px(6),
            ..default()
        },
        skin.button_node_for(picked),
    ))
    .with_children(|b| {
        if let Some(icon) = icon {
            b.spawn((ImageNode::new(icon), Node { width: px(22), height: px(22), ..default() }));
        }
        if !label.is_empty() {
            b.spawn((Text::new(label), TextFont { font_size: font, ..default() }, TextColor(TEXT), crate::skin::text_shadow()));
        }
    });
}

pub fn button_hover(
    mut buttons: Query<(&Interaction, &ButtonColors, &mut BackgroundColor), Changed<Interaction>>,
    mut skinned: Query<(&Interaction, &SkinButton, &mut ImageNode, &mut Node), (Changed<Interaction>, Without<ButtonColors>)>,
) {
    for (interaction, colors, mut bg) in &mut buttons {
        bg.0 = if *interaction == Interaction::None { colors.base } else { colors.hover };
    }
    let skin = crate::skin::get();
    for (interaction, button, mut image, mut node) in &mut skinned {
        image.image = skin.button_image(button.picked, *interaction != Interaction::None);
        // Pressed buttons sink a little.
        let down = if *interaction == Interaction::Pressed { 2.0 } else { 0.0 };
        node.top = px(down);
    }
}

pub fn ui_buttons(
    pressed: Query<(&Interaction, &UiButton), Changed<Interaction>>,
    world: Res<WorldSnapshot>,
    nearby: Res<NearbyInteract>,
    mut ui: ResMut<UiState>,
    mut net: ResMut<NetBridge>,
) {
    let mut actions: Vec<UiAction> = pressed
        .iter()
        .filter(|(i, _)| **i == Interaction::Pressed)
        .map(|(_, b)| b.0.clone())
        .collect();
    actions.extend(ui.queued_action.take());
    for action in actions {
        run_ui_action(action, &world, &nearby, &mut ui, &mut net);
    }
}

fn run_ui_action(action: UiAction, world: &WorldSnapshot, nearby: &NearbyInteract, ui: &mut UiState, net: &mut NetBridge) {
    match action {
        UiAction::MenuOption(i) => choose_menu_option(i, world, ui, net),
        UiAction::Bag => ui.toggle_bag(),
        UiAction::Requests => {
            if ensure_online(world, ui) {
                net.fetch_requests();
            }
        }
        UiAction::Quests => {
            if ensure_online(world, ui) {
                net.fetch_quests();
            }
        }
        UiAction::Craft => {
            if ui.crafting_open && ui.menu.is_some() {
                ui.menu = None;
                ui.crafting_open = false;
            } else if ensure_online(world, ui) {
                net.fetch_crafting();
            }
        }
        UiAction::SaveMenu => {
            if ensure_online(world, ui) {
                net.fetch_saves();
            }
        }
        UiAction::Circles => {
            if ensure_online(world, ui) {
                ui.circles_view = Some(CirclesView::default());
                net.fetch_circles();
            }
        }
        UiAction::Circle(members) => {
            ui.history = None;
            ui.circles_view = Some(CirclesView { picked: Some(members), ..default() });
            net.fetch_circles();
        }
        UiAction::CloseCircles => ui.circles_view = None,
        UiAction::Person(name) => {
            if name == world.player.name {
                ui.toast("That's you.");
            } else {
                ui.circles_view = None;
                ui.open_people(&name, "knows");
            }
        }
        UiAction::Factions => {
            if ensure_online(world, ui) {
                net.fetch_factions();
            }
        }
        UiAction::Relations => {
            if ui.relations.is_some() {
                ui.relations = None;
            } else if ensure_online(world, ui) {
                net.fetch_relations();
            }
        }
        UiAction::RelationCard(name) => {
            if let Some(view) = ui.relations.as_mut() {
                view.detail = Some(name.clone());
                view.views.remove(&name);
                view.rev += 1;
                net.fetch_relation_views(&name);
            }
        }
        UiAction::RelationsBack => {
            if let Some(view) = ui.relations.as_mut() {
                view.detail = None;
                view.rev += 1;
            }
        }
        UiAction::CloseRelations => ui.relations = None,
        UiAction::DebugMenu => {
            if ui.menu.as_ref().is_some_and(|m| m.title == "Debug") {
                ui.menu = None;
            } else {
                ui.open_debug_menu(world.player.invisible);
            }
        }
        UiAction::Invisible(on) => {
            if ensure_online(world, ui) {
                net.set_invisible(on);
                net.refresh_now();
            }
        }
        UiAction::DebugOverlay => ui.debug_visible = !ui.debug_visible,
        UiAction::Worlds => {
            if ensure_online(world, ui) {
                net.fetch_worlds();
            }
        }
        UiAction::Build => {
            if ensure_online(world, ui) {
                net.fetch_blueprints();
            }
        }
        UiAction::SettingsMenu => {
            if ui.menu.as_ref().is_some_and(|m| m.title == "System") {
                ui.menu = None;
            } else {
                ui.open_settings_menu();
            }
        }
        UiAction::SetLanguage(code) => {
            if crate::i18n::language() != code {
                crate::i18n::set_language(code);
                net.sync_language();
            }
            ui.open_settings_menu(); // stays open, the new language marked
        }
        UiAction::Map => {
            ui.menu = None;
            ui.history = None;
            ui.world_map = match ui.world_map {
                Some(_) => None,
                None => Some(WorldMapView { selected: world.current_location.name.clone() }),
            };
        }
        UiAction::History => {
            ui.menu = None;
            ui.world_map = None;
            if ui.history.is_some() {
                ui.history = None;
                return;
            }
            let near_person = match nearby.target.as_ref().map(|t| &t.kind) {
                Some(TargetKind::Person { name }) => Some(name.clone()),
                _ => None,
            };
            match ui.follow.clone().or(near_person).or_else(|| npc_names(world).into_iter().next()) {
                Some(name) => ui.history = Some(HistoryView::new(name)),
                None => ui.toast("No NPCs to inspect."),
            }
        }
        UiAction::Sim { mode } => {
            toggle_simulation(ui, net, mode);
        }
        UiAction::AdvanceTime => net.advance_time(1.0),
        UiAction::Refresh => net.refresh_now(),
        UiAction::ToggleEntry(key) => {
            if let Some(view) = ui.history.as_mut() {
                if !view.expanded.remove(&key) {
                    view.expanded.insert(key);
                }
            }
        }
        UiAction::ZoomCard(card) => {
            if let Some(view) = ui.history.as_mut() {
                view.zoom = card;
            }
        }
        UiAction::PickPerson(name) => ui.pick_person(name),
        UiAction::Follow(name) => {
            if ensure_online(world, ui) {
                ui.cancel_travel();
                ui.look = None;
                ui.follow = Some(name);
            }
        }
        UiAction::FollowDetails => ui.history = ui.follow.clone().map(HistoryView::new),
        UiAction::StopFollowing | UiAction::CameraHome => ui.camera_home(),
        UiAction::CloseHistory => {
            ui.history = None;
        }
        UiAction::NpcPage(page) => {
            if let Some(view) = ui.history.as_mut() {
                view.page = page;
                view.zoom = None;
                view.searching = false;
                view.mind_fetch = None;
                view.scroll = 0;
            }
        }
        UiAction::SetBrain(brain) => {
            if let Some(view) = ui.history.as_mut() {
                net.set_brain(&view.name, &brain);
                if let Some(mind) = view.mind.as_mut() {
                    mind.profile.brain = brain; // show it right away; the next fetch confirms
                }
                view.mind_fetch = None;
            }
        }
        UiAction::MemoryKind(kind) => {
            if let Some(view) = ui.history.as_mut() {
                view.mind_kind = kind;
                view.mind_fetch = None;
                view.scroll = 0;
            }
        }
        UiAction::MemorySearch => {
            if let Some(view) = ui.history.as_mut() {
                view.searching = !view.searching;
                if !view.searching {
                    view.mind_fetch = None;
                }
            }
        }
        UiAction::ClearMemorySearch => {
            if let Some(view) = ui.history.as_mut() {
                view.mind_query.clear();
                view.searching = false;
                view.mind_fetch = None;
            }
        }
        UiAction::SendChat => {
            if let Some(view) = ui.dialogue.as_mut() {
                view.send = true;
            }
        }
        UiAction::LeaveChat => ui.dialogue = None,
        UiAction::CloseDialogue => {
            if ui.dialogue.as_ref().is_some_and(|d| !d.waiting && !d.chat) {
                ui.dialogue = None;
            }
        }
    }
}

/// Bottom bar: everything the keyboard shortcuts do, as buttons.
pub fn update_toolbar(
    mut commands: Commands,
    world: Res<WorldSnapshot>,
    icons: Res<IconAtlas>,
    ui: Res<UiState>,
    bar: Query<Entity, With<Toolbar>>,
    mut shown: Local<String>,
) {
    let Ok(bar) = bar.single() else { return };
    let away = ui.camera_away();
    let signature = format!("{}|{away}", world.online);
    if *shown == signature {
        return;
    }
    *shown = signature;
    commands.entity(bar).despawn_related::<Children>();
    commands.entity(bar).with_children(|p| {
        if !world.online {
            icon_button(p, icons.get(Icon::Globe), "Reconnect", UiAction::Refresh, false);
            return;
        }
        let i = |icon: Icon| icons.get(icon);
        icon_button(p, i(Icon::Bag), "Bag", UiAction::Bag, false);
        icon_button(p, i(Icon::Tool), "Craft", UiAction::Craft, false);
        icon_button(p, i(Icon::Scroll), "Requests", UiAction::Requests, false);
        icon_button(p, i(Icon::Map), "Map", UiAction::Map, false);
        icon_button(p, i(Icon::Heart), "Relations", UiAction::Relations, false);
        // NPC minds, run / pause, +1h, worlds: one level down
        icon_button(p, i(Icon::Dial), "Debug", UiAction::DebugMenu, false);
        icon_button(p, i(Icon::Gear), "System", UiAction::SettingsMenu, false);
        if away {
            icon_button(p, i(Icon::House), "Back to me", UiAction::CameraHome, true);
        }
    });
}

pub fn update_menu_panel(
    mut commands: Commands,
    ui: Res<UiState>,
    windows: Query<&Window>,
    mut panel: Query<(Entity, &mut Node, &mut Visibility), With<MenuPanel>>,
    mut shown: Local<String>,
) {
    let Ok((entity, mut node, mut vis)) = panel.single_mut() else {
        return;
    };
    let Some(menu) = &ui.menu else {
        set_visible(&mut vis, false);
        if !shown.is_empty() {
            shown.clear();
            commands.entity(entity).despawn_related::<Children>();
        }
        return;
    };
    set_visible(&mut vis, true);
    let labels: Vec<&str> = menu.options.iter().map(|o| o.label.as_str()).collect();
    let signature = format!("{}|{}|{:?}|{:?}|{}|{}", menu.title, menu.subtitle, menu.cards.iter().map(|c| (&c.title, &c.details)).collect::<Vec<_>>(), (ui.menu_anchor, menu.card), menu.selected, labels.join("|"));
    if *shown == signature {
        return;
    }
    *shown = signature;

    let window = windows.single().ok().map(|w| Vec2::new(w.width(), w.height()));
    node.width = px(MENU_WIDTH);
    node.bottom = Val::Auto;
    if !menu.cards.is_empty() {
        let size = window.unwrap_or(Vec2::new(1280.0, 760.0));
        let strip = menu.cards.len() as f32 * (CARD_WIDTH + CARD_GAP) - CARD_GAP;
        let width = (strip + 48.0).max(MENU_WIDTH).min(size.x - 32.0);
        node.width = px(width);
        node.left = px((size.x - width) / 2.0);
        node.right = Val::Auto;
        node.top = percent(12);
        commands.entity(entity).despawn_related::<Children>();
        commands.entity(entity).with_children(|p| card_strip(p, menu, CARD_HEIGHT.min(size.y - 300.0)));
        return;
    }
    match (ui.menu_anchor, window) {
        (Some(at), Some(size)) => {
            let height = 80.0 + menu.options.len() as f32 * 34.0;
            node.left = px((at.x + 18.0).min(size.x - MENU_WIDTH - 8.0).max(8.0));
            node.top = px((at.y - 24.0).min(size.y - height - 8.0).max(8.0));
            node.right = Val::Auto;
        }
        _ => {
            node.left = Val::Auto;
            node.right = percent(8);
            node.top = percent(22);
        }
    }
    commands.entity(entity).despawn_related::<Children>();
    commands.entity(entity).with_children(|p| {
        p.spawn((Text::new(menu.title.clone()), TextFont { font_size: 19.0, ..default() }, TextColor(TITLE)));
        if !menu.subtitle.is_empty() {
            p.spawn((
                Text::new(menu.subtitle.clone()),
                TextFont { font_size: 14.0, ..default() },
                TextColor(MUTED),
            ));
        }
        p.spawn(Node { height: px(6), ..default() });
        for (i, option) in menu.options.iter().enumerate() {
            button(p, option.label.clone(), UiAction::MenuOption(i), 16.0, i == menu.selected, true);
        }
    });
}

/// The strip the cards sit in, and the bar under it that shows how far it is scrolled.
#[derive(Component)]
pub struct CardStrip;
#[derive(Component)]
pub struct CardThumb;

fn card_strip(p: &mut ChildSpawnerCommands, menu: &Menu, height: f32) {
    let skin = crate::skin::get();
    let words = |text: &str, size: f32, color: Color| (Text::new(text), TextFont { font_size: size, ..default() }, TextColor(color));
    p.spawn(words(&menu.title, 19.0, TITLE));
    if !menu.subtitle.is_empty() {
        p.spawn(words(&menu.subtitle, 14.0, MUTED));
    }
    p.spawn((
        Node {
            flex_direction: FlexDirection::Row,
            column_gap: px(CARD_GAP),
            margin: UiRect::top(px(8)),
            overflow: Overflow::scroll_x(),
            ..default()
        },
        ScrollPosition(Vec2::new(menu.scroll, 0.0)),
        CardStrip,
    ))
    .with_children(|strip| {
        for (at, card) in menu.cards.iter().enumerate() {
            strip
                .spawn((
                    Node {
                        width: px(CARD_WIDTH),
                        min_height: px(220),
                        max_height: px(height),
                        flex_shrink: 0.0,
                        flex_direction: FlexDirection::Column,
                        padding: UiRect::all(px(12)),
                        ..default()
                    },
                    skin.slot_node(at == menu.card),
                ))
                .with_children(|c| {
                    c.spawn((words(&card.title, 16.0, TITLE), Node { flex_shrink: 0.0, ..default() }));
                    // Takes the room that is left, so the buttons line up at the bottom.
                    c.spawn(Node { flex_direction: FlexDirection::Column, flex_grow: 1.0, min_height: px(0), overflow: Overflow::clip(), ..default() })
                        .with_children(|d| {
                            for (heading, text) in &card.details {
                                d.spawn((words(heading, 12.0, MUTED), Node { margin: UiRect::top(px(5)), flex_shrink: 0.0, ..default() }));
                                d.spawn((words(text, 14.0, TEXT), Node { flex_shrink: 0.0, ..default() }));
                            }
                        });
                    c.spawn(Node { height: px(8), flex_shrink: 0.0, ..default() });
                    for i in card.options.clone() {
                        button(c, menu.options[i].label.clone(), UiAction::MenuOption(i), 15.0, i == menu.selected, true);
                    }
                });
        }
    });
    p.spawn((
        Node { width: percent(100), height: px(6), margin: UiRect::vertical(px(8)), border_radius: BorderRadius::all(px(3)), ..default() },
        BackgroundColor(Color::srgba(0.0, 0.0, 0.0, 0.35)),
        Visibility::Hidden,
    ))
    .with_children(|bar| {
        bar.spawn((
            Node { position_type: PositionType::Absolute, height: percent(100), border_radius: BorderRadius::all(px(3)), ..default() },
            BackgroundColor(TITLE),
            CardThumb,
        ));
    });
    let used = menu.cards.last().map_or(0, |c| c.options.end);
    p.spawn(Node { flex_direction: FlexDirection::Row, ..default() }).with_children(|row| {
        for (i, option) in menu.options.iter().enumerate().skip(used) {
            button(row, option.label.clone(), UiAction::MenuOption(i), 15.0, false, false);
        }
    });
}

/// Scroll the cards sideways: the wheel, dragging, or moving to a card with the keys.
#[allow(clippy::too_many_arguments)]
pub fn scroll_cards(
    wheel: Res<AccumulatedMouseScroll>,
    motion: Res<AccumulatedMouseMotion>,
    mut ui: ResMut<UiState>,
    panel: Query<&Interaction, With<MenuPanel>>,
    mut strip: Query<(&mut ScrollPosition, &ComputedNode), With<CardStrip>>,
    mut thumb: Query<(&mut Node, &ChildOf), With<CardThumb>>,
    mut bars: Query<&mut Visibility, Without<MenuPanel>>,
    mut lit: Local<usize>,
) {
    let Some(menu) = ui.bypass_change_detection().menu.as_mut().filter(|m| !m.cards.is_empty()) else {
        *lit = 0;
        return;
    };
    let Ok((mut at, node)) = strip.single_mut() else { return };
    let scale = node.inverse_scale_factor();
    let (seen, all) = (node.size().x * scale, node.content_size().x * scale);
    if seen <= 0.0 {
        return; // just drawn, not laid out yet
    }
    let step = if wheel.unit == MouseScrollUnit::Line { 90.0 } else { 1.0 };
    menu.scroll += (wheel.delta.x - wheel.delta.y) * step;
    if panel.iter().any(|i| *i == Interaction::Pressed) {
        menu.scroll -= motion.delta.x * scale;
    }
    if *lit != menu.card {
        *lit = menu.card;
        menu.reveal_card(seen);
    }
    menu.scroll = menu.scroll.clamp(0.0, (all - seen).max(0.0));
    if at.x != menu.scroll {
        at.x = menu.scroll;
    }
    if let Ok((mut node, bar)) = thumb.single_mut() {
        let part = (seen / all.max(1.0)).min(1.0);
        node.width = percent(part * 100.0);
        node.left = percent(menu.scroll / all.max(1.0) * 100.0);
        if let Ok(mut vis) = bars.get_mut(bar.parent()) {
            set_visible(&mut vis, part < 0.999);
        }
    }
}

fn entry_key(e: &HistoryEntry) -> String {
    // A repeated entry keeps its first time, so its key (and whether it is open) survives the repeats.
    let when = if e.first_clock.is_empty() { &e.clock } else { &e.first_clock };
    format!("{}|{}|{}", when, e.kind, e.text)
}

/// Keys of the listed entries, in display order (for keeping the scroll position).
pub fn listed_keys(data: &History) -> Vec<String> {
    listed_entries(data).into_iter().map(entry_key).collect()
}

/// One plain sentence for the list.
fn entry_summary(e: &HistoryEntry) -> String {
    let text = if e.line.is_empty() { e.text.as_str() } else { e.line.as_str() };
    let times = if e.count > 1 {
        format!("   (x{}, since {})", e.count, short_clock(&e.first_clock))
    } else {
        String::new()
    };
    format!("{}   {}{times}", short_clock(&e.clock), trim_line(text, 140))
}

/// What opens up when the entry is clicked: what was said, why, the plan, the raw step.
fn entry_details(e: &HistoryEntry) -> (Vec<String>, Vec<String>) {
    let said: Vec<String> = e.dialogue.iter().map(|d| d.to_string()).collect();
    let mut more = Vec::new();
    for t in &e.triggers {
        more.push(format!("because: {t}"));
    }
    if !e.reason.is_empty() && e.reason != e.why {
        let label = if e.kind == "decision" { "thinking" } else { "why" };
        more.push(format!("{label}: {}", e.reason));
    }
    if !e.message.is_empty() && e.kind != "done" {
        more.push(e.message.clone());
    }
    if !e.plan.is_empty() {
        more.push(format!("plan: {}", e.plan.join(" -> ")));
    }
    if !e.note.is_empty() {
        more.push(format!("({})", e.note));
    }
    let tags: Vec<&str> = [e.source.as_str(), e.mode.as_str(), e.step.as_str()]
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect();
    let tags = if tags.is_empty() { String::new() } else { format!("  ({})", tags.join(", ")) };
    more.push(format!("[{}] {}{tags}", e.kind, e.text));
    (said, more)
}

/// Entries worth listing: "sets off for X" only while it is still happening (the newest).
fn listed_entries(data: &History) -> Vec<&HistoryEntry> {
    data.entries
        .iter()
        .enumerate()
        .filter(|(i, e)| !(e.kind == "start" && *i > 0))
        .map(|(_, e)| e)
        .collect()
}

pub fn update_history_panel(
    mut commands: Commands,
    mut ui: ResMut<UiState>,
    world: Res<WorldSnapshot>,
    icons: Res<IconAtlas>,
    mut people: ResMut<crate::icons::PersonIcons>,
    mut images: ResMut<Assets<Image>>,
    mut panel: Query<(Entity, &mut Visibility), With<HistoryPanel>>,
    page_frame: Query<&ComputedNode, With<PageFrame>>,
    page_content: Query<&ComputedNode, With<PageContent>>,
    mut shown: Local<String>,
) {
    let Ok((entity, mut vis)) = panel.single_mut() else {
        return;
    };
    let ui = &mut *ui;
    let circles = ui.circles.as_ref();
    let Some(view) = ui.history.as_mut() else {
        set_visible(&mut vis, false);
        if !shown.is_empty() {
            shown.clear();
            commands.entity(entity).despawn_related::<Children>();
        }
        return;
    };
    set_visible(&mut vis, true);
    // Stop with the end in view (sizes are 0 until a fresh page has been laid out).
    if let (Ok(frame), Ok(content)) = (page_frame.single(), page_content.single()) {
        if content.size.y > 0.0 {
            let over = (content.size.y - frame.size.y).max(0.0) * content.inverse_scale_factor;
            view.scroll = view.scroll.min((over / PAGE_SCROLL).ceil() as usize);
        }
    }
    if view.page != NpcPage::History {
        let columns = view.mind.as_ref().map_or(0, |m| plan_columns(&m.planning.rows));
        view.pan = view.pan.min(columns.saturating_sub(PLAN_COLUMNS));
        let body = world.character(&view.name).cloned();
        let plan = if view.page == NpcPage::Plan { view.data.as_ref().map(plan_signature) } else { None };
        // The "now" mark of the day's timeline moves in steps of five minutes.
        let clock = &world.simulation.clock;
        let hour = (view.page == NpcPage::Schedule && !clock.text.is_empty()).then(|| (clock.hour * 12.0).floor() / 12.0);
        let signature = format!(
            "{}|{hour:?}|{:?}|{}|{}",
            mind_signature(view),
            (view.page == NpcPage::Knows).then(|| circles_of(circles, &view.name)),
            body.as_ref().map(body_signature).unwrap_or_default(),
            plan.unwrap_or_default()
        );
        if *shown == signature {
            return;
        }
        *shown = signature;
        let view = &*view;
        commands.entity(entity).despawn_related::<Children>();
        commands.entity(entity).with_children(|p| {
            npc_header(p, &view.name, view.page);
            match view.page {
                NpcPage::Profile => profile_page(p, view, body.as_ref(), &icons),
                NpcPage::Plan => plan_page(p, view),
                NpcPage::Schedule => scrolled(p, view, |p| schedule_page(p, view, hour)),
                NpcPage::Todo => scrolled(p, view, |p| todo_page(p, view)),
                NpcPage::Contracts => scrolled(p, view, |p| contracts_page(p, view)),
                NpcPage::Memories => scrolled(p, view, |p| memories_page(p, view)),
                _ => scrolled(p, view, |p| knows_page(p, view, circles, &mut |name: &str| face_of(name, &world, &mut people, &mut images))),
            }
            if let Some(card) = &view.zoom {
                zoomed_card(p, card);
            }
        });
        return;
    }
    let entries = view.data.as_ref().map(listed_entries).unwrap_or_default();
    let mut expanded: Vec<&String> = view.expanded.iter().collect();
    expanded.sort();
    let signature = format!(
        "{}|{}|{}|{}|{}|{:?}|{}",
        view.name,
        view.error,
        view.data.as_ref().map(plan_signature).unwrap_or_default(),
        view.scroll,
        entries.len(),
        expanded,
        entries.iter().map(|e| entry_key(e)).collect::<Vec<_>>().join("\n"),
    );
    if *shown == signature {
        return;
    }
    *shown = signature;

    let name = view.name.clone();
    let view = &*view;
    commands.entity(entity).despawn_related::<Children>();
    commands.entity(entity).with_children(|p| {
        npc_header(p, &name, view.page);
        scrolled(p, view, |p| activity_page(p, view, &entries));
    });
}

/// Activity tab: what they are at and their plan on the left, what they have been doing on the right.
fn activity_page(p: &mut ChildSpawnerCommands, view: &HistoryView, entries: &[&HistoryEntry]) {
    let Some(data) = view.data.as_ref() else {
        let text = if view.error.is_empty() { "Loading...".to_string() } else { format!("Error: {}", view.error) };
        p.spawn((Text::new(text), TextFont { font_size: 15.0, ..default() }, TextColor(TEXT)));
        return;
    };
    p.spawn(Node { width: percent(100), column_gap: px(18), ..default() }).with_children(|p| {
        p.spawn(Node { flex_direction: FlexDirection::Column, width: percent(34), flex_shrink: 0.0, ..default() }).with_children(|p| {
            let now = if data.goal_line.is_empty() { "nothing in particular" } else { data.goal_line.as_str() };
            let mut now = format!("Right now: wants to {now}.");
            if !data.goal_reason.is_empty() {
                now.push_str(&format!("\nWhy: {}", trim_line(&data.goal_reason, 200)));
            }
            if data.steps.is_empty() && !data.goal.is_empty() {
                now.push_str(&format!("\nGoal: {}", trim_line(&data.goal, 200)));
            }
            p.spawn((
                Text::new(now),
                TextFont { font_size: 15.0, ..default() },
                TextColor(TEXT),
                Node { margin: UiRect::vertical(px(6)), ..default() },
            ));
            plan_box(p, data);
        });
        p.spawn(Node { flex_direction: FlexDirection::Column, flex_grow: 1.0, flex_basis: px(0), min_width: px(0), ..default() }).with_children(|p| {
            p.spawn((
                Text::new("Newest first. Click an entry to see what was said and why; scroll with the wheel."),
                TextFont { font_size: 13.0, ..default() },
                TextColor(MUTED),
            ));
            if entries.is_empty() {
                p.spawn((
                    Text::new("(nothing yet - start the NPCs from Debug, or press P)"),
                    TextFont { font_size: 15.0, ..default() },
                    TextColor(MUTED),
                ));
            }
            for e in entries {
                let key = entry_key(e);
                let open = view.expanded.contains(&key);
                let (said, more) = entry_details(e);
                let mut summary = entry_summary(e);
                if !said.is_empty() {
                    summary.push_str(&format!("   [{} said - {}]", said.len(), if open { "hide" } else { "read" }));
                } else {
                    summary.push_str(if open { "   [-]" } else { "   [+]" });
                }
                let base = if open { Color::srgba(1.0, 0.86, 0.6, 0.12) } else { Color::srgba(0.0, 0.0, 0.0, 0.0) };
                p.spawn((
                    Button,
                    UiButton(UiAction::ToggleEntry(key)),
                    ButtonColors { base, hover: Color::srgba(1.0, 0.80, 0.5, 0.18) },
                    Node {
                        flex_direction: FlexDirection::Column,
                        width: percent(100),
                        padding: UiRect::axes(px(10), px(5)),
                        border_radius: BorderRadius::all(px(8)),
                        ..default()
                    },
                    BackgroundColor(base),
                ))
                .with_children(|b| {
                    b.spawn((Text::new(summary), TextFont { font_size: 15.0, ..default() }, TextColor(TEXT)));
                    let reason = entry_reason_line(e, if open { 600 } else { 150 });
                    if !reason.is_empty() {
                        b.spawn((
                            Text::new(format!("      {reason}")),
                            TextFont { font_size: 13.0, ..default() },
                            TextColor(MUTED),
                        ));
                    }
                    if !open {
                        return;
                    }
                    for line in said {
                        b.spawn((
                            Text::new(format!("    {line}")),
                            TextFont { font_size: 15.0, ..default() },
                            TextColor(SAID),
                        ));
                    }
                    b.spawn((
                        Text::new(more.iter().map(|l| format!("    {l}")).collect::<Vec<_>>().join("\n")),
                        TextFont { font_size: 13.0, ..default() },
                        TextColor(MUTED),
                    ));
                });
            }
        });
    });
}

/// Typing into the chat box: letters, IME (Chinese input), the editing keys (text_edit.rs), Enter to say it.
#[allow(clippy::too_many_arguments)]
pub fn chat_typing(
    mut keys: MessageReader<bevy::input::keyboard::KeyboardInput>,
    mut ime: MessageReader<bevy::window::Ime>,
    mut windows: Query<&mut Window>,
    world: Res<WorldSnapshot>,
    mut ui: ResMut<UiState>,
    net: Res<NetBridge>,
    layout: Res<crate::chat_window::ChatLayout>,
    held: Res<ButtonInput<KeyCode>>,
    line: Query<&bevy::text::ComputedTextBlock, With<crate::chat_window::ChatInput>>,
    mut clip: Local<crate::text_edit::Clipboard>,
) {
    use crate::text_edit::Pressed;
    use bevy::input::keyboard::Key;
    use bevy::window::Ime;

    let chatting = ui.dialogue.as_ref().is_some_and(|d| d.chat);
    let searching = ui.history.as_ref().is_some_and(|v| v.searching);
    if let Ok(mut window) = windows.single_mut() {
        if window.ime_enabled != (chatting || searching) {
            window.ime_enabled = chatting || searching;
        }
        if chatting {
            let at = layout.input_at().unwrap_or(Vec2::new(window.width() * 0.12, window.height() - 60.0));
            if window.ime_position != at {
                window.ime_position = at;
            }
        }
    }
    if !chatting {
        keys.clear();
        ime.clear();
        return;
    }
    let Some(view) = ui.dialogue.as_mut() else { return };
    let mut send = std::mem::take(&mut view.send);
    let ctrl = held.any_pressed([KeyCode::ControlLeft, KeyCode::ControlRight]);
    let shift = held.any_pressed([KeyCode::ShiftLeft, KeyCode::ShiftRight]);
    for event in ime.read() {
        match event {
            Ime::Preedit { value, .. } => view.preedit = value.clone(),
            Ime::Commit { value, .. } => {
                view.preedit.clear();
                view.input.insert(value, CHAT_MAX_CHARS);
            }
            _ => {}
        }
    }
    for event in keys.read() {
        if !event.state.is_pressed() || !view.preedit.is_empty() {
            continue;
        }
        match &event.logical_key {
            Key::Escape => {}
            Key::ArrowUp | Key::ArrowDown => {
                let lines = if event.logical_key == Key::ArrowUp { -1.0 } else { 1.0 };
                let to = line.single().ok().and_then(|b| crate::chat_window::line_away(b, view.input.caret(), lines));
                if let Some(to) = to {
                    view.input.move_to(to, shift);
                }
            }
            Key::PageUp => view.scroll_request += CHAT_PAGE,
            Key::PageDown => view.scroll_request -= CHAT_PAGE,
            _ => send |= view.input.key(event, ctrl, shift, CHAT_MAX_CHARS, &mut clip) == Pressed::Enter,
        }
    }
    if !send || view.waiting {
        return;
    }
    let message = view.input.text().trim().to_string();
    if message.is_empty() {
        return;
    }
    let history = view.lines.clone();
    view.lines.push((world.player.name.clone(), message.clone()));
    view.to_bottom = true;
    view.input.clear();
    view.waiting = true;
    let mut params = HashMap::new();
    params.insert("a".to_string(), world.player.name.clone());
    params.insert("b".to_string(), view.partner.clone());
    params.insert("l".to_string(), world.current_location.name.clone());
    net.say(params, &message, &history);
}

/// Everything the plan box shows (rebuild only when it changes; progress in 5% steps).
fn plan_signature(d: &History) -> String {
    let steps: Vec<String> = d.steps.iter().map(|s| format!("{}{}", s.state, s.line)).collect();
    format!(
        "{}|{}|{}|{}|{}|{:?}|{}",
        d.status,
        d.goal_line,
        d.goal_reason,
        d.now.label,
        d.now.phase,
        d.now.progress.map(|p| (p * 20.0) as i32),
        steps.join(";"),
    )
}

fn progress_bar(progress: f32) -> String {
    let filled = (progress.clamp(0.0, 1.0) * 20.0).round() as usize;
    format!("[{}{}] {:>3}%", "#".repeat(filled), "-".repeat(20 - filled), (progress * 100.0).round() as i32)
}

/// "Now: doing X [####----] 40%" and the plan as a checklist.
fn plan_box(p: &mut ChildSpawnerCommands, data: &History) {
    let mut status = format!("Now: {}", if data.now.label.is_empty() { data.status.as_str() } else { data.now.label.as_str() });
    if let Some(progress) = data.now.progress {
        status.push_str(&format!("   {}", progress_bar(progress)));
    }
    p.spawn(Node {
        flex_direction: FlexDirection::Column,
        padding: UiRect::all(px(12)),
        margin: UiRect::bottom(px(6)),
        ..default()
    })
    .insert(crate::skin::get().slot_node(false))
    .with_children(|b| {
        b.spawn((Text::new(status), TextFont { font_size: 16.0, ..default() }, TextColor(TITLE)));
        if data.steps.is_empty() {
            b.spawn((Text::new("No plan right now."), TextFont { font_size: 14.0, ..default() }, TextColor(MUTED)));
            return;
        }
        b.spawn((
            Text::new(format!("Plan - step {} of {}:", data.step.max(1), data.steps.len())),
            TextFont { font_size: 14.0, ..default() },
            TextColor(MUTED),
            Node { margin: UiRect::top(px(4)), ..default() },
        ));
        for step in &data.steps {
            let (mark, color) = match step.state.as_str() {
                "done" => ("[x]", MUTED),
                "current" => ("[>]", SAID),
                _ => ("[ ]", TEXT),
            };
            b.spawn((
                Text::new(format!("  {mark} {}", step.line)),
                TextFont { font_size: 15.0, ..default() },
                TextColor(color),
            ))
            .with_child((
                TextSpan::new(format!("    {}", step.text)),
                TextFont { font_size: 12.0, ..default() },
                TextColor(Color::srgba(0.6, 0.65, 0.68, 0.7)),
            ));
        }
    });
}

/// An NPC spoke to the player: open the chat box with what they said, so the player
/// answers in their own words. Closing the box tells the server the NPC can go.
pub fn npc_chat_requests(
    world: Res<WorldSnapshot>,
    net: Res<NetBridge>,
    mut ui: ResMut<UiState>,
    mut seen: Local<HashSet<String>>,
    mut synced: Local<bool>,
    mut chatting_with: Local<Option<String>>,
    mut told_at: Local<Option<Instant>>,
) {
    let me = world.player.name.clone();
    // Chat box closed (or switched to someone else): release the NPC we were talking to.
    let now = ui.dialogue.as_ref().filter(|d| d.chat).map(|d| d.partner.clone());
    if *chatting_with != now {
        if let Some(npc) = chatting_with.take() {
            if world.online && !me.is_empty() {
                net.chat_end(&me, &npc);
            }
        }
        *chatting_with = now;
        *told_at = None;
    }
    // Chat box open: the NPC waits and the world clock stops. Say so when it opens and again
    // every few seconds (the server lets time run again if it stops hearing from us).
    if let Some(npc) = chatting_with.as_ref() {
        if world.online && !me.is_empty() && told_at.is_none_or(|t| t.elapsed() >= CHAT_HEARTBEAT) {
            net.chat_start(&me, npc);
            *told_at = Some(Instant::now());
        }
    }

    if !world.is_changed() {
        return;
    }
    for convo in &world.simulation.conversations {
        if !seen.insert(convo.id.clone()) || !*synced {
            continue;
        }
        if convo.b != me || convo.a == me {
            continue;
        }
        let lines: Vec<(String, String)> = convo
            .lines
            .iter()
            .filter(|l| !l.text.trim().is_empty())
            .flat_map(|l| {
                let sources = crate::net::sources_line(&l.topic, &l.sources);
                std::iter::once((l.speaker.clone(), l.text.clone())).chain(sources)
            })
            .collect();
        if lines.is_empty() {
            continue;
        }
        match ui.dialogue.as_mut() {
            Some(view) if view.chat && view.partner == convo.a => view.lines.extend(lines),
            _ => {
                // Don't pop the chat open: the player finds out what they want by going over and talking.
                let first = !ui.waiting_chats.contains_key(&convo.a);
                ui.waiting_chats.entry(convo.a.clone()).or_default().extend(lines);
                if first {
                    ui.toast(format!("{} wants to talk to you - walk over and talk to them.", convo.a));
                }
            }
        }
    }
    if world.online {
        *synced = true;
    }
}

/// "for: get Wood1  ·  why: the fire is dying" under every history entry.
fn entry_reason_line(e: &HistoryEntry, max: usize) -> String {
    let mut parts = Vec::new();
    if !e.for_goal.is_empty() && e.kind != "decision" {
        parts.push(format!("for: {}", e.for_goal));
    }
    if !e.why.is_empty() {
        parts.push(format!("why: {}", e.why));
    }
    trim_line(&parts.join("  ·  "), max)
}

/// The big panel's title and its Close button.
pub(crate) fn section(p: &mut ChildSpawnerCommands, title: &str) {
    p.spawn((
        Text::new(title.to_string()),
        TextFont { font_size: 16.0, ..default() },
        TextColor(TITLE),
        Node { margin: UiRect::top(px(10)), ..default() },
    ));
}

pub(crate) fn line(p: &mut ChildSpawnerCommands, text: String, color: Color, size: f32) {
    p.spawn((Text::new(text), TextFont { font_size: size, ..default() }, TextColor(color)));
}

const MIND_POLL: Duration = Duration::from_secs(3);
/// Memory types in the order the filter shows them (others follow alphabetically).
const MEMORY_KINDS: [&str; 5] = ["dialogue", "fact", "action", "conflict", "event"];

/// Whose panel it is, the page buttons and Close.
fn npc_header(p: &mut ChildSpawnerCommands, name: &str, page: NpcPage) {
    p.spawn(Node { flex_direction: FlexDirection::Row, flex_shrink: 0.0, align_items: AlignItems::Center, column_gap: px(8), margin: UiRect::bottom(px(4)), ..default() })
        .with_children(|row| {
            row.spawn((Text::new(name.to_string()), TextFont { font_size: 20.0, ..default() }, TextColor(TITLE)));
            row.spawn(Node { width: px(16), ..default() });
            for (label, which) in [
                ("Profile", NpcPage::Profile),
                ("Plan", NpcPage::Plan),
                ("Schedule", NpcPage::Schedule),
                ("To-do", NpcPage::Todo),
                ("Contracts", NpcPage::Contracts),
                ("Activity", NpcPage::History),
                ("Memories", NpcPage::Memories),
                ("Knows", NpcPage::Knows),
            ] {
                button(row, label, UiAction::NpcPage(which), 15.0, page == which, false);
            }
            row.spawn(Node { flex_grow: 1.0, ..default() });
            button(row, "Close", UiAction::CloseHistory, 15.0, false, false);
        });
}

/// Fetch memories / knowledge for the open NPC page every few seconds (and right after a filter change).
pub fn poll_mind(net: Res<NetBridge>, mut ui: ResMut<UiState>) {
    let Some(view) = ui.history.as_mut() else { return };
    if view.page == NpcPage::History || view.searching || view.mind_in_flight {
        return;
    }
    if view.mind_fetch.is_some_and(|t| t.elapsed() < MIND_POLL) {
        return;
    }
    view.mind_in_flight = true;
    view.mind_fetch = Some(Instant::now());
    net.fetch_mind(&view.name, &view.mind_query, &view.mind_kind);
    if view.page == NpcPage::Knows {
        net.fetch_circles();
    }
}

/// Typing into the memory search box (letters, IME, Backspace; Enter / Esc finishes).
pub fn mind_search_typing(
    mut keys: MessageReader<bevy::input::keyboard::KeyboardInput>,
    mut ime: MessageReader<bevy::window::Ime>,
    mut ui: ResMut<UiState>,
) {
    if let Some(view) = ui.history.as_mut().filter(|v| v.searching) {
        if type_into(&mut keys, &mut ime, &mut view.mind_query, 80) {
            view.searching = false;
            view.mind_fetch = None;
        }
    } else {
        keys.clear();
        ime.clear();
    }
}

/// Feed typed text (IME included) into `text`; true when Enter / Esc ends the typing.
fn type_into(
    keys: &mut MessageReader<bevy::input::keyboard::KeyboardInput>,
    ime: &mut MessageReader<bevy::window::Ime>,
    text: &mut String,
    max: usize,
) -> bool {
    use bevy::input::keyboard::Key;
    use bevy::window::Ime;

    for event in ime.read() {
        if let Ime::Commit { value, .. } = event {
            text.push_str(value);
        }
    }
    let mut finished = false;
    for event in keys.read() {
        if !event.state.is_pressed() {
            continue;
        }
        match &event.logical_key {
            Key::Enter | Key::Escape => finished = true,
            Key::Backspace => {
                text.pop();
            }
            _ => {
                if let Some(typed) = &event.text {
                    if typed.chars().all(|c| !c.is_control()) && text.chars().count() < max {
                        text.push_str(typed);
                    }
                }
            }
        }
    }
    finished
}

fn mind_signature(view: &HistoryView) -> String {
    let data = view.mind.as_ref().map(|d| {
        let mems: Vec<String> = d.memories.iter().map(|m| format!("{}{}", m.time, m.text)).collect();
        let k = &d.knows;
        let profile: Vec<String> = d
            .profile
            .fields
            .iter()
            .map(|f| f.value.clone())
            .chain(d.profile.status.clone())
            .chain([d.profile.brain.clone(), format!("{:?}{:?}", d.profile.held, d.profile.owned)])
            .collect();
        let routine: Vec<String> = d.routine.slots.iter().map(|s| format!("{}{}{}{}{}", s.hours, s.r#where, s.what, s.notes, s.now)).collect();
        let a = &d.agenda;
        let agenda = format!(
            "{}|{}|{}",
            a.todos.iter().map(|t| format!("{}{}{}", t.kind, t.text, t.detail)).collect::<Vec<_>>().join(";"),
            a.owed.join(";"),
            a.error
        );
        let planning = format!("{:?}", d.planning);
        let stuck: Vec<String> = k.stuck.iter().map(|s| format!("{}{}", s.goal, s.missing)).collect();
        format!(
            "{}|{}|{}|{}|{}|{}|{}|{:?}|{}|{}|{}|{}|{}",
            planning,
            stuck.join(";"),
            profile.join(";"),
            routine.join(";"),
            agenda,
            d.routine.state,
            d.total,
            d.types,
            mems.join(";"),
            format!("{}{}", k.relations.join(";"), k.facts.iter().map(|f| f.text.as_str()).collect::<Vec<_>>().join(";")),
            k.places.join(","),
            k.seen.join(";"),
            k.toward_player,
        )
    });
    format!(
        "{:?}|{}|{:?}|{}|{}|{}|{}|{}|{}|{:?}",
        view.zoom, view.name, view.page, view.pan, view.mind_kind, view.mind_query, view.searching, view.mind_error,
        view.scroll, data
    )
}

fn memories_page(p: &mut ChildSpawnerCommands, view: &HistoryView) {
    let Some(data) = view.mind.as_ref() else {
        let text = if view.mind_error.is_empty() { "Loading...".to_string() } else { format!("Error: {}", view.mind_error) };
        line(p, text, MUTED, 15.0);
        return;
    };
    if !data.available {
        line(p, "Memory store is not available on the server.".into(), MUTED, 15.0);
        return;
    }
    // Filter by type.
    p.spawn(Node { flex_direction: FlexDirection::Row, flex_wrap: FlexWrap::Wrap, column_gap: px(4), margin: UiRect::top(px(6)), ..default() })
        .with_children(|row| {
            button(row, format!("All ({})", data.total), UiAction::MemoryKind(String::new()), 13.0, view.mind_kind.is_empty(), false);
            let mut kinds: Vec<&String> = data.types.keys().collect();
            kinds.sort_by_key(|k| (MEMORY_KINDS.iter().position(|m| m == k).unwrap_or(99), k.to_string()));
            for kind in kinds {
                let n = data.types.get(kind).copied().unwrap_or(0);
                button(row, format!("{kind} ({n})"), UiAction::MemoryKind(kind.clone()), 13.0, view.mind_kind == *kind, false);
            }
        });
    // Search by meaning: the same lookup the NPC does when deciding.
    p.spawn(Node { flex_direction: FlexDirection::Row, column_gap: px(6), margin: UiRect::vertical(px(4)), ..default() })
        .with_children(|row| {
            let caret = if view.searching { "|" } else { "" };
            let label = if view.mind_query.is_empty() && !view.searching {
                "Search memories by meaning (click, type, Enter)".to_string()
            } else {
                format!("Search: {}{caret}", view.mind_query)
            };
            button(row, label, UiAction::MemorySearch, 14.0, view.searching, false);
            if !view.mind_query.is_empty() {
                button(row, "Clear", UiAction::ClearMemorySearch, 14.0, false, false);
            }
        });
    let how = if view.mind_query.is_empty() {
        "Newest first.".to_string()
    } else {
        format!("Closest in meaning to \"{}\" - what they would recall when this comes up.", view.mind_query)
    };
    line(p, how, MUTED, 13.0);
    if data.memories.is_empty() {
        line(p, "  (nothing remembered yet)".into(), MUTED, 14.0);
    }
    for m in &data.memories {
        p.spawn(Node { flex_direction: FlexDirection::Column, padding: UiRect::axes(px(8), px(3)), ..default() })
            .with_children(|b| {
                line(b, m.text.clone(), TEXT, 15.0);
                let place = if m.location.is_empty() { String::new() } else { format!("  ·  {}", m.location) };
                line(b, format!("      {}{place}  ·  {}", m.kind, m.time), MUTED, 12.0);
            });
    }
}

/// One person's relationship notes: who they are to them, summary, key moments, tallies.
fn dossier_card(p: &mut ChildSpawnerCommands, d: &crate::net::DossierCard) {
    let head = format!("  {}  ·  {}", d.who, d.label);
    p.spawn(Node { flex_direction: FlexDirection::Column, padding: UiRect::axes(px(8), px(3)), ..default() })
        .with_children(|b| {
            line(b, head, TEXT, 15.0);
            if !d.summary.is_empty() {
                line(b, format!("      {}", d.summary), TEXT, 13.0);
            }
            for e in &d.key_events {
                line(b, format!("      • {} ({})", e.text, e.when), MUTED, 12.0);
            }
            let mut tail = d.counts.clone();
            if !d.last.is_empty() {
                if !tail.is_empty() {
                    tail.push_str("  ·  ");
                }
                tail.push_str(&format!("last {}", d.last));
            }
            if !tail.is_empty() {
                line(b, format!("      {tail}"), MUTED, 12.0);
            }
        });
}

fn knows_page(p: &mut ChildSpawnerCommands, view: &HistoryView, circles: Option<&CirclesData>, face: &mut impl FnMut(&str) -> Handle<Image>) {
    let Some(data) = view.mind.as_ref() else {
        let text = if view.mind_error.is_empty() { "Loading...".to_string() } else { format!("Error: {}", view.mind_error) };
        line(p, text, MUTED, 15.0);
        return;
    };
    let k = &data.knows;
    if !k.player.is_empty() {
        section(p, "The player");
        let text = if k.toward_player.is_empty() {
            format!("  {} is a stranger to them", k.player)
        } else {
            format!("  {} is, to them, {}", k.player, k.toward_player)
        };
        line(p, text, TEXT, 15.0);
    }
    if !k.stuck.is_empty() {
        section(p, "Meant to do, but can't yet");
        for s in &k.stuck {
            line(p, format!("  {} - {}", s.goal, s.missing), TEXT, 14.0);
        }
    }
    section(p, "Circles");
    let mine = circles_of(circles, &view.name);
    if mine.is_empty() {
        line(p, if circles.is_some() { "  (in no circle)" } else { "Loading..." }.into(), MUTED, 14.0);
    } else {
        small_cards(p, &mine, face);
    }
    section(p, "People");
    if k.dossiers.is_empty() && k.relations.is_empty() {
        line(p, "  (hasn't dealt with anyone yet)".into(), MUTED, 14.0);
    }
    if k.dossiers.is_empty() {
        for r in &k.relations {
            line(p, format!("  {r}"), TEXT, 14.0);
        }
    }
    for d in &k.dossiers {
        dossier_card(p, d);
    }
    section(p, "Facts and rumours");
    if k.facts.is_empty() {
        line(p, "  (none yet - they learn facts when someone tells them)".into(), MUTED, 14.0);
    }
    for f in &k.facts {
        let (tag, color) = if f.kind == "rumor" { ("rumour", MUTED) } else { ("fact", TEXT) };
        line(p, format!("  [{tag}] {}", f.text), color, 14.0);
    }
    section(p, "Places they know");
    if k.omniscient {
        line(p, "  Knows the whole world.".into(), MUTED, 14.0);
    } else if k.places.is_empty() {
        line(p, "  (none)".into(), MUTED, 14.0);
    } else {
        line(p, format!("  {}", k.places.join(", ")), TEXT, 14.0);
    }
    if !k.seen.is_empty() {
        section(p, "Where they think things are (may be out of date)");
        for s in &k.seen {
            line(p, format!("  {s}"), TEXT, 14.0);
        }
    }
}

/// Profile page: who they are (as written), how they are now, and their day.
/// Whole numbers only, so the profile redraws when a need drops a point, not every tick.
fn body_signature(a: &crate::net::Actor) -> String {
    match &a.survival {
        Some(s) => format!(
            "{}|{}|{:.0}|{:.0}|{}|{:.0}",
            a.hp, a.max_hp(), s.satiety, s.hydration, s.disease, s.disease_severity
        ),
        None => format!("{}", a.hp),
    }
}

fn stat_bar(p: &mut ChildSpawnerCommands, label: &str, cur: f32, max: f32, color: Color) {
    let ratio = (cur / max.max(1.0)).clamp(0.0, 1.0);
    p.spawn(Node { flex_direction: FlexDirection::Row, align_items: AlignItems::Center, column_gap: px(8), padding: UiRect::axes(px(8), px(2)), ..default() })
        .with_children(|row| {
            row.spawn((Text::new(label.to_string()), TextFont { font_size: 13.0, ..default() }, TextColor(MUTED), Node { width: px(56), ..default() }));
            row.spawn((
                Node { width: px(200), height: px(12), border: UiRect::all(px(2)), border_radius: BorderRadius::MAX, overflow: Overflow::clip(), ..default() },
                BackgroundColor(Color::srgba(0.0, 0.0, 0.0, 0.45)),
                BorderColor::all(Color::srgb_u8(46, 30, 26)),
            ))
            .with_children(|track| {
                track.spawn((Node { width: percent(ratio * 100.0), height: percent(100), border_radius: BorderRadius::MAX, ..default() }, BackgroundColor(color)));
            });
            row.spawn((Text::new(format!("{cur:.0}/{max:.0}")), TextFont { font_size: 13.0, ..default() }, TextColor(TEXT)));
        });
}

/// HP, hunger, thirst and illness (survival worlds); just HP elsewhere.
fn body_section(p: &mut ChildSpawnerCommands, a: &crate::net::Actor) {
    section(p, "Body");
    if !a.alive {
        line(p, "  Dead.".into(), MUTED, 14.0);
        return;
    }
    stat_bar(p, "HP", a.hp.max(0) as f32, a.max_hp() as f32, Color::srgb(0.82, 0.22, 0.20));
    let Some(s) = &a.survival else {
        return;
    };
    stat_bar(p, "Food", s.satiety, s.satiety_max, Color::srgb(0.86, 0.58, 0.20));
    stat_bar(p, "Water", s.hydration, s.hydration_max, Color::srgb(0.25, 0.58, 0.90));
    if !s.disease.is_empty() {
        line(p, format!("  Ill: {} (severity {:.0}/100)", s.disease_label, s.disease_severity), Color::srgb(0.95, 0.45, 0.40), 14.0);
    }
    let status = a.status_line();
    if status.is_empty() {
        line(p, "  Healthy.".into(), MUTED, 14.0);
    } else {
        line(p, format!("  {status}"), Color::srgb(0.96, 0.74, 0.30), 14.0);
    }
}

/// What they carry / what is theirs: a name, how many, and whose or where it is.
fn belongings_column(p: &mut ChildSpawnerCommands, title: &str, things: &[crate::net::BelongingView], icons: &IconAtlas) {
    p.spawn(Node { flex_direction: FlexDirection::Column, flex_grow: 1.0, flex_basis: px(0), ..default() }).with_children(|p| {
        section(p, title);
        if things.is_empty() {
            line(p, "  (nothing)".into(), MUTED, 14.0);
        }
        for t in things {
            // Separate texts, so that each is translated on its own.
            p.spawn(Node { flex_wrap: FlexWrap::Wrap, align_items: AlignItems::Center, column_gap: px(8), padding: UiRect::left(px(8)), ..default() })
                .with_children(|r| {
                    let icon = icons.item(crate::icons::icon_for_text(&t.looks));
                    r.spawn((ImageNode::new(icon), Node { width: px(26), height: px(26), ..default() }));
                    line(r, t.name.clone(), TEXT, 14.0);
                    if t.count > 1 {
                        line(r, format!("x{}", t.count), TITLE, 14.0);
                    }
                    if !t.note.is_empty() {
                        line(r, t.note.clone(), MUTED, 12.0);
                    }
                });
        }
    });
}

fn profile_page(p: &mut ChildSpawnerCommands, view: &HistoryView, body: Option<&crate::net::Actor>, icons: &IconAtlas) {
    let Some(data) = view.mind.as_ref() else {
        let text = if view.mind_error.is_empty() { "Loading...".to_string() } else { format!("Error: {}", view.mind_error) };
        line(p, text, MUTED, 15.0);
        return;
    };
    scrolled(p, view, |p| profile_body(p, data, body, icons));
}

fn profile_body(p: &mut ChildSpawnerCommands, data: &crate::net::MindData, body: Option<&crate::net::Actor>, icons: &IconAtlas) {
    let mut now = data.profile.status.join("  ·  ");
    if !data.routine.state.is_empty() {
        now = format!("{}  ·  {now}", data.routine.state);
    }
    if !now.is_empty() {
        line(p, now, SAID, 15.0);
    }
    if !data.profile.brain.is_empty() {
        let (what, other, label) = if data.profile.brain == "routine" {
            ("Background NPC: follows the daily routine only, never asks the LLM what to do.", "llm", "Let them think (LLM)")
        } else {
            ("LLM character: decides with the language model when something happens.", "routine", "Routine only")
        };
        p.spawn(Node { flex_direction: FlexDirection::Row, align_items: AlignItems::Center, column_gap: px(8), margin: UiRect::top(px(4)), ..default() })
            .with_children(|row| {
                row.spawn((Text::new(what.to_string()), TextFont { font_size: 14.0, ..default() }, TextColor(TEXT)));
                button(row, label, UiAction::SetBrain(other.to_string()), 13.0, false, false);
            });
    }
    if let Some(a) = body {
        body_section(p, a);
    }
    p.spawn(Node { width: percent(100), column_gap: px(24), ..default() }).with_children(|p| {
        belongings_column(p, "Carrying", &data.profile.held, icons);
        belongings_column(p, "Owns", &data.profile.owned, icons);
    });
    section(p, "Character");
    if data.profile.fields.is_empty() {
        line(p, "  (nothing written about them)".into(), MUTED, 14.0);
    }
    for f in &data.profile.fields {
        p.spawn(Node { flex_direction: FlexDirection::Column, padding: UiRect::axes(px(8), px(2)), ..default() })
            .with_children(|b| {
                line(b, f.label.clone(), MUTED, 12.0);
                line(b, f.value.clone(), TEXT, 15.0);
            });
    }
    line(p, "Plan, schedule, to-do list and contracts: their own tabs above.".into(), MUTED, 12.0);
}

/// The mind data the Schedule / To-do / Contracts tabs read, or a "Loading..." / error line.
fn mind_or_wait<'a>(p: &mut ChildSpawnerCommands, view: &'a HistoryView) -> Option<&'a crate::net::MindData> {
    let data = view.mind.as_ref();
    if data.is_none() {
        let text = if view.mind_error.is_empty() { "Loading...".to_string() } else { format!("Error: {}", view.mind_error) };
        line(p, text, MUTED, 15.0);
    }
    data
}

/// Schedule tab: the day's routine, and what they have agreed to do at set times.
fn schedule_page(p: &mut ChildSpawnerCommands, view: &HistoryView, hour: Option<f32>) {
    let Some(data) = mind_or_wait(p, view) else { return };
    section(p, "Schedule");
    if data.routine.slots.is_empty() {
        line(p, "  (no routine: they decide everything themselves)".into(), MUTED, 14.0);
    } else {
        // The bar is today; what is booked for another day only has its box below.
        let today: Vec<_> = data.routine.slots.iter().filter(|s| s.day.is_empty()).cloned().collect();
        day_timeline(p, &today, hour);
    }
    card_wall(p, data.routine.slots.iter().map(slot_card).collect());
    line(p, "The routine is a default: news, requests and emergencies can make them do something else.".into(), MUTED, 12.0);
}

/// One part of the day as a box: when, where, what; the one going on now is filled in.
fn slot_card(s: &crate::net::RoutineSlotView) -> PlanCard {
    PlanCard {
        tag: if s.day.is_empty() { s.hours.clone() } else { format!("{} {}", s.day, s.hours) },
        state: if s.now { "now" } else { "" }.into(),
        color: if s.now { DOING } else { MUTED },
        strong: s.now,
        who: s.r#where.clone(),
        text: s.what.clone(),
        notes: s.notes.split(", ").map(str::to_string).collect(),
    }
}

/// "22:00-06:00" -> the stretches of the day it covers, in hours: one, or two when it runs past midnight.
fn slot_spans(hours: &str) -> Vec<(f32, f32)> {
    let hour = |t: &str| {
        let (h, m) = t.trim().split_once(':')?;
        Some(h.parse::<f32>().ok()? + m.parse::<f32>().ok()? / 60.0)
    };
    let Some((start, end)) = hours.split_once('-').and_then(|(a, b)| Some((hour(a)?, hour(b)?))) else {
        return Vec::new();
    };
    let spans = if start == end {
        vec![(0.0, 24.0)] // the server reads this as all day
    } else if start < end {
        vec![(start, end)]
    } else {
        vec![(start, 24.0), (0.0, end)]
    };
    spans.into_iter().filter(|(a, b)| b > a).collect()
}

/// Which row of the timeline each slot goes in: the first where it covers nothing already there.
fn slot_lanes(slots: &[Vec<(f32, f32)>]) -> Vec<usize> {
    let mut lanes: Vec<Vec<(f32, f32)>> = Vec::new();
    slots
        .iter()
        .map(|spans| {
            let free = |lane: &Vec<(f32, f32)>| spans.iter().all(|(a, b)| lane.iter().all(|(c, d)| b <= c || d <= a));
            let at = lanes.iter().position(free).unwrap_or(lanes.len());
            if at == lanes.len() {
                lanes.push(Vec::new());
            }
            lanes[at].extend(spans);
            at
        })
        .collect()
}

/// The day from 0 to 24 as a bar: each part where it falls (a click shows its card large), and a line at the time it is now.
fn day_timeline(p: &mut ChildSpawnerCommands, slots: &[crate::net::RoutineSlotView], hour: Option<f32>) {
    const LANE: f32 = 28.0;
    const TOP: f32 = 18.0; // the time now is written above the bar
    let spans: Vec<_> = slots.iter().map(|s| slot_spans(&s.hours)).collect();
    let lanes = slot_lanes(&spans);
    let bar = (lanes.iter().max().map_or(0, |n| n + 1)) as f32 * LANE;
    let at = |h: f32| percent(h / 24.0 * 100.0);
    let mark = |h: f32, top: f32, height: f32, width: f32| Node {
        position_type: PositionType::Absolute,
        left: at(h),
        top: px(top),
        width: px(width),
        height: px(height),
        margin: UiRect::left(px(-width / 2.0)),
        justify_content: JustifyContent::Center,
        ..default()
    };
    // Room at both ends for the labels centred on 0 and 24.
    p.spawn(Node { width: percent(100), padding: UiRect::horizontal(px(24)), margin: UiRect::vertical(px(4)), ..default() }).with_children(|p| {
        p.spawn(Node { flex_grow: 1.0, height: px(TOP + bar + 22.0), ..default() }).with_children(|p| {
            p.spawn((
                Node { position_type: PositionType::Absolute, top: px(TOP), width: percent(100), height: px(bar), ..default() },
                BackgroundColor(Color::srgba(0.0, 0.0, 0.0, 0.28)),
            ));
            for h in (0..=24).step_by(3) {
                p.spawn((mark(h as f32, TOP, bar + 4.0, 1.0), BackgroundColor(FAINT)));
                p.spawn(mark(h as f32, TOP + bar + 5.0, 16.0, 48.0)).with_children(|p| line(p, format!("{h:02}:00"), MUTED, 11.0));
            }
            for ((slot, spans), lane) in slots.iter().zip(&spans).zip(&lanes) {
                let card = slot_card(slot);
                let base = card.color.with_alpha(if card.strong { 0.45 } else { 0.22 });
                for (start, end) in spans {
                    p.spawn((
                        Node {
                            position_type: PositionType::Absolute,
                            left: at(*start),
                            top: px(TOP + *lane as f32 * LANE + 2.0),
                            width: at(end - start),
                            height: px(LANE - 4.0),
                            padding: UiRect::horizontal(px(6)),
                            border: UiRect::all(px(1)),
                            border_radius: BorderRadius::all(px(4)),
                            align_items: AlignItems::Center,
                            overflow: Overflow::clip(),
                            ..default()
                        },
                        BorderColor::all(card.color),
                        BackgroundColor(base),
                        Button,
                        ButtonColors { base, hover: card.color.with_alpha(0.60) },
                        UiButton(UiAction::ZoomCard(Some(card.clone()))),
                    ))
                    .with_children(|b| {
                        b.spawn((
                            Text::new(slot.what.clone()),
                            TextFont { font_size: 12.0, ..default() },
                            TextColor(TEXT),
                            TextLayout::new_with_no_wrap(),
                            Node { flex_shrink: 0.0, ..default() },
                        ));
                    });
                }
            }
            if let Some(h) = hour {
                p.spawn((mark(h, TOP - 2.0, bar + 6.0, 2.0), BackgroundColor(SAID)));
                let minutes = (h * 60.0).round() as u32;
                p.spawn(mark(h, 0.0, 16.0, 48.0)).with_children(|p| line(p, format!("{:02}:{:02}", minutes / 60 % 24, minutes % 60), SAID, 12.0));
            }
        });
    });
}

/// Pixels one wheel notch moves a page of the People panel.
const PAGE_SCROLL: f32 = 48.0;

/// Columns of the plan graph that fit in the panel; deeper chains are reached with Shift + wheel.
const PLAN_COLUMNS: usize = 5;
/// The panel's inside and the gap between two columns (the lines live there), in % of the window width.
const PLAN_WIDTH: f32 = 66.0;
const PLAN_GAP: f32 = 3.0;

#[derive(Component)]
pub struct PageFrame;
#[derive(Component)]
pub struct PageContent;

fn plan_columns(rows: &[crate::net::PlanRow]) -> usize {
    rows.iter().map(|r| r.depth + 1).max().unwrap_or(0)
}

/// Plan tab: the plan in hand as a chain of steps, everything they mean to do as a graph (each thing
/// is joined to what it waits for, followed into other people's lists), and how they last decided.
fn plan_page(p: &mut ChildSpawnerCommands, view: &HistoryView) {
    let Some(data) = mind_or_wait(p, view) else { return };
    scrolled(p, view, |p| plan_body(p, view, &data.planning));
}

/// The rest of the panel, moved up by the mouse wheel.
fn scrolled(p: &mut ChildSpawnerCommands, view: &HistoryView, body: impl FnOnce(&mut ChildSpawnerCommands)) {
    p.spawn((
        Node { width: percent(100), flex_grow: 1.0, flex_basis: px(0), min_height: px(0), overflow: Overflow::clip(), ..default() },
        PageFrame,
    ))
        .with_children(|frame| {
            frame
                .spawn((
                    Node {
                        flex_direction: FlexDirection::Column,
                        width: percent(100),
                        height: Val::Auto,
                        flex_shrink: 0.0,
                        align_self: AlignSelf::FlexStart,
                        top: px(-(view.scroll as f32) * PAGE_SCROLL),
                        ..default()
                    },
                    PageContent,
                ))
                .with_children(body);
        });
}

fn plan_body(p: &mut ChildSpawnerCommands, view: &HistoryView, planning: &crate::net::PlanningView) {
    let d = &planning.decision;
    if let Some(h) = view.data.as_ref() {
        if !h.goal_line.is_empty() {
            line(p, format!("Right now: wants to {}.", h.goal_line), TEXT, 15.0);
        }
        if !h.goal_reason.is_empty() {
            line(p, format!("Why: {}", h.goal_reason), MUTED, 13.0);
        }
        plan_chain(p, h, &d.later);
    }
    if !d.error.is_empty() {
        line(p, format!("Planning failed: {}", d.error), STUCK, 13.0);
    }

    section(p, "Goals and what they depend on");
    plan_legend(p);
    if planning.rows.is_empty() && planning.error.is_empty() {
        line(p, "  (nothing on their list)".into(), MUTED, 14.0);
    }
    let columns = plan_columns(&planning.rows);
    if columns > PLAN_COLUMNS {
        line(p, "Shift + wheel: move sideways.".into(), MUTED, 12.0);
    }
    let card = PLAN_WIDTH / columns.clamp(3, PLAN_COLUMNS) as f32 - PLAN_GAP;
    p.spawn(Node {
        flex_direction: FlexDirection::Column,
        align_items: AlignItems::FlexStart,
        row_gap: px(8),
        margin: UiRect { left: vw(-(view.pan as f32) * (card + PLAN_GAP)), top: px(4), ..default() },
        ..default()
    })
    .with_children(|p| {
        for goal in plan_branches(&planning.rows) {
            plan_branch(p, goal, card);
        }
    });
    if !planning.error.is_empty() {
        line(p, format!("(could not read all of it: {})", planning.error), MUTED, 12.0);
    }

    section(p, "Last decision");
    if d.triggers.is_empty() && d.options.is_empty() {
        line(p, "  (nothing yet - start the NPCs from Debug, or press P)".into(), MUTED, 14.0);
    }
    if !d.mode.is_empty() {
        let how = match d.mode.as_str() {
            "llm" => "Decided with the language model",
            "intent" => "Went on with something on their list",
            _ => "Decided by the rules",
        };
        line(p, how.into(), MUTED, 13.0);
    }
    for t in &d.triggers {
        line(p, format!("because: {t}"), MUTED, 13.0);
    }
    p.spawn(Node { flex_wrap: FlexWrap::Wrap, column_gap: px(8), row_gap: px(8), margin: UiRect::top(px(4)), ..default() })
        .with_children(|p| {
            for o in &d.options {
                let color = if o.picked { DOING } else { FAINT };
                let card = PlanCard {
                    tag: if o.picked { "Chosen" } else { "" }.into(),
                    state: o.source.clone(),
                    color,
                    strong: o.picked,
                    text: o.text.clone(),
                    notes: vec![o.reason.clone()],
                    ..default()
                };
                small_card(p, card, vw(20), 13.0, None);
            }
        });
}

const STUCK: Color = Color::srgb(0.95, 0.50, 0.42);
const WAITING: Color = Color::srgb(0.96, 0.74, 0.30);
const DOING: Color = Color::srgb(0.45, 0.76, 1.0);
const CAN_DO: Color = Color::srgb(0.56, 0.82, 0.52);
const FAINT: Color = Color::srgba(0.66, 0.72, 0.74, 0.45);

/// What a box of the Plan, Schedule, To-do or Contracts tab says, in full.
#[derive(Clone, PartialEq, Debug, Default)]
pub struct PlanCard {
    tag: String,
    state: String,
    color: Color,
    /// Filled in: being done now, or the one chosen.
    strong: bool,
    /// Whose it is ("" = their own); for a part of the day, where it is spent.
    who: String,
    text: String,
    notes: Vec<String>,
}

impl PlanCard {
    fn text_color(&self) -> Color {
        if self.color == FAINT { MUTED } else { TEXT }
    }
}

/// Characters of a line that a small box shows; the rest is read by clicking it.
const CARD_CHARS: usize = 120;

/// Shortened for a small box. Translated first: the tables only know whole lines.
fn card_line(text: &str) -> String {
    trim_line(&crate::i18n::tr(text), CARD_CHARS)
}

/// A box of the Plan, Schedule, To-do or Contracts tab; a click shows it large.
fn small_card(p: &mut ChildSpawnerCommands, card: PlanCard, width: Val, font: f32, progress: Option<f32>) {
    let base = card_fill(card.color, card.strong);
    p.spawn((
        card_node(width, card.color, card.strong),
        Button,
        ButtonColors { base, hover: card.color.with_alpha(0.30) },
        UiButton(UiAction::ZoomCard(Some(card.clone()))),
    ))
    .with_children(|b| {
        card_head(b, &card.tag, &card.state, card.color, 11.0);
        if !card.who.is_empty() {
            line(b, card.who.clone(), TITLE, 12.0);
        }
        line(b, card_line(&card.text), card.text_color(), font);
        for n in card.notes.iter().filter(|n| !n.is_empty()) {
            line(b, card_line(n), MUTED, 11.0);
        }
        if let Some(progress) = progress {
            line(b, progress_bar(progress), DOING, 11.0);
        }
    });
}

/// A box shown large over the panel (and up over the game if it is long) with all of its text; a click anywhere puts it back.
fn zoomed_card(p: &mut ChildSpawnerCommands, card: &PlanCard) {
    p.spawn((
        Node {
            position_type: PositionType::Absolute,
            bottom: px(0),
            left: px(0),
            width: percent(100),
            min_height: percent(100),
            padding: UiRect::vertical(px(12)),
            align_items: AlignItems::Center,
            justify_content: JustifyContent::Center,
            ..default()
        },
        BackgroundColor(Color::srgba(0.0, 0.0, 0.0, 0.65)),
        Button,
        UiButton(UiAction::ZoomCard(None)),
        OverrideClip,
        FocusPolicy::Block,
        GlobalZIndex(6),
    ))
    .with_children(|p| {
        p.spawn((
            Node {
                flex_direction: FlexDirection::Column,
                width: percent(80),
                row_gap: px(8),
                padding: UiRect::axes(px(22), px(16)),
                border: UiRect::all(px(3)),
                border_radius: BorderRadius::all(px(10)),
                ..default()
            },
            BorderColor::all(card.color),
            BackgroundColor(Color::srgb(0.13, 0.09, 0.08)),
        ))
        .with_children(|b| {
            card_head(b, &card.tag, &card.state, card.color, 15.0);
            if !card.who.is_empty() {
                line(b, card.who.clone(), TITLE, 17.0);
            }
            line(b, card.text.clone(), card.text_color(), 21.0);
            for n in card.notes.iter().filter(|n| !n.is_empty()) {
                line(b, n.clone(), TEXT, 16.0);
            }
            line(b, "Click to close.".into(), MUTED, 13.0);
        });
    });
}

fn card_fill(color: Color, strong: bool) -> Color {
    if strong { color.with_alpha(0.20) } else { Color::srgba(0.0, 0.0, 0.0, 0.28) }
}

/// A box of the plan graph; its frame says how the thing stands.
fn card_node(width: Val, color: Color, strong: bool) -> impl Bundle {
    (
        Node {
            flex_direction: FlexDirection::Column,
            flex_shrink: 0.0,
            width,
            padding: UiRect::axes(px(8), px(5)),
            border: UiRect::all(px(2)),
            border_radius: BorderRadius::all(px(6)),
            overflow: Overflow::clip(),
            ..default()
        },
        BorderColor::all(color),
        BackgroundColor(card_fill(color, strong)),
    )
}

/// The small line on top of a box: what it is, how it stands.
fn card_head(p: &mut ChildSpawnerCommands, tag: &str, state: &str, color: Color, font: f32) {
    if tag.is_empty() && state.is_empty() {
        return;
    }
    p.spawn(Node { flex_wrap: FlexWrap::Wrap, column_gap: px(6), ..default() }).with_children(|r| {
        for (text, color) in [(tag, MUTED), (state, color)] {
            if !text.is_empty() {
                line(r, text.into(), color, font);
            }
        }
    });
}

/// The plan in hand, left to right: done, doing, still to do, and roughly what follows.
fn plan_chain(p: &mut ChildSpawnerCommands, data: &History, later: &[String]) {
    if data.steps.is_empty() {
        line(p, "No plan right now.".into(), MUTED, 14.0);
        return;
    }
    let steps = data.steps.iter().map(|s| match s.state.as_str() {
        "done" => ("done", s.line.as_str(), FAINT),
        "current" => ("doing it now", s.line.as_str(), DOING),
        _ => ("", s.line.as_str(), CAN_DO),
    });
    let later = later.iter().map(|t| ("Then, roughly", t.as_str(), FAINT));
    p.spawn(Node { flex_wrap: FlexWrap::Wrap, align_items: AlignItems::Center, row_gap: px(6), margin: UiRect::top(px(6)), ..default() })
        .with_children(|p| {
            for (i, (state, text, color)) in steps.chain(later).enumerate() {
                // The line belongs to the box after it, so both wrap together.
                p.spawn(Node { align_items: AlignItems::Center, ..default() }).with_children(|p| {
                    if i > 0 {
                        p.spawn((Node { width: px(16), height: px(2), ..default() }, BackgroundColor(FAINT)));
                    }
                    let now = color == DOING;
                    let card = PlanCard { state: state.into(), color, strong: now, text: text.into(), ..default() };
                    small_card(p, card, Val::Auto, 13.0, data.now.progress.filter(|_| now));
                });
            }
        });
}

/// What the colours of the graph mean.
fn plan_legend(p: &mut ChildSpawnerCommands) {
    p.spawn(Node { flex_wrap: FlexWrap::Wrap, align_items: AlignItems::Center, column_gap: px(6), ..default() }).with_children(|r| {
        line(r, "Each box waits for the ones joined to its right. Click a box to read all of it.".into(), MUTED, 12.0);
        for (text, color) in [("doing it now", DOING), ("can be done", CAN_DO), ("waiting", WAITING), ("stuck", STUCK)] {
            r.spawn((
                Node { width: px(12), height: px(12), margin: UiRect::left(px(10)), border_radius: BorderRadius::all(px(3)), ..default() },
                BackgroundColor(color),
            ));
            line(r, text.into(), MUTED, 12.0);
        }
    });
}

/// Rows in reading order -> one slice per top row (the row itself, then everything below it).
fn plan_branches(rows: &[crate::net::PlanRow]) -> Vec<&[crate::net::PlanRow]> {
    let mut out = Vec::new();
    let mut rest = rows;
    while let Some(top) = rest.first() {
        let end = rest[1..].iter().position(|r| r.depth <= top.depth).map_or(rest.len(), |n| n + 1);
        out.push(&rest[..end]);
        rest = &rest[end..];
    }
    out
}

/// A box, and to its right the branches it waits for, each joined to it by a line.
fn plan_branch(p: &mut ChildSpawnerCommands, rows: &[crate::net::PlanRow], width: f32) {
    let Some((top, below)) = rows.split_first() else { return };
    p.spawn(Node { align_items: AlignItems::Center, padding: UiRect::vertical(px(3)), ..default() }).with_children(|p| {
        plan_card(p, top, width);
        let branches = plan_branches(below);
        if branches.is_empty() {
            return;
        }
        p.spawn((Node { width: vw(PLAN_GAP / 2.0), height: px(2), ..default() }, BackgroundColor(FAINT)));
        p.spawn(Node { flex_direction: FlexDirection::Column, ..default() }).with_children(|p| {
            let last = branches.len() - 1;
            for (i, branch) in branches.into_iter().enumerate() {
                p.spawn(Node { align_items: AlignItems::Stretch, ..default() }).with_children(|p| {
                    elbow(p, i > 0, i < last, plan_state(&branch[0]).1);
                    plan_branch(p, branch, width);
                });
            }
        });
    });
}

/// The line from the trunk to a branch, at half its height; `up` / `down`: the trunk goes on that way.
fn elbow(p: &mut ChildSpawnerCommands, up: bool, down: bool, color: Color) {
    let side = |on: bool| if on { px(2) } else { px(0) };
    p.spawn(Node { flex_direction: FlexDirection::Column, width: vw(PLAN_GAP / 2.0), flex_shrink: 0.0, ..default() }).with_children(|p| {
        let half = Node { flex_grow: 1.0, flex_basis: px(0), ..default() };
        p.spawn((
            Node { border: UiRect { left: side(up), bottom: px(2), ..default() }, ..half.clone() },
            BorderColor { left: FAINT, bottom: color, ..BorderColor::DEFAULT },
        ));
        p.spawn((Node { border: UiRect { left: side(down), ..default() }, ..half }, BorderColor::all(FAINT)));
    });
}

/// How a row stands: words and colour.
fn plan_state(row: &crate::net::PlanRow) -> (&'static str, Color) {
    match (row.kind.as_str(), row.state.as_str()) {
        ("then", _) => ("", FAINT), // the tag says it already
        ("clue", _) => ("", STUCK),
        ("deal", _) => ("", WAITING),
        (_, "current") => ("doing it now", DOING),
        (_, "open") => ("can be done", CAN_DO),
        (_, "waiting") => ("waiting", WAITING),
        (_, "stuck") => ("stuck", STUCK),
        (_, "aside") => ("set aside for now", FAINT),
        (_, "done") => ("done", FAINT),
        (_, "moot") => ("no longer needed", FAINT),
        _ => ("", FAINT),
    }
}

/// One box of the graph: what kind of thing, how it stands, whose it is; notes below.
fn plan_card(p: &mut ChildSpawnerCommands, row: &crate::net::PlanRow, width: f32) {
    small_card(p, row_card(row), vw(width), if row.depth == 0 { 14.0 } else { 13.0 }, None);
}

fn row_card(row: &crate::net::PlanRow) -> PlanCard {
    let tag = match row.kind.as_str() {
        "leg" => "Go there first",
        "step" => "Do first",
        "then" => "Then, roughly",
        "clue" => "Missing",
        "promise" => "Help coming",
        "deal" => "Deal",
        "term" => "Step",
        _ => "Goal",
    };
    let (state, color) = plan_state(row);
    PlanCard {
        tag: tag.into(),
        state: state.into(),
        color,
        strong: row.state == "current",
        who: row.who.clone(),
        text: row.text.clone(),
        notes: row.notes.clone(),
    }
}

/// Boxes side by side, three to a row.
fn card_wall(p: &mut ChildSpawnerCommands, cards: Vec<PlanCard>) {
    p.spawn(Node { width: percent(100), flex_wrap: FlexWrap::Wrap, column_gap: px(8), row_gap: px(8), margin: UiRect::vertical(px(6)), ..default() })
        .with_children(|p| {
            for card in cards {
                small_card(p, card, percent(32), 14.0, None);
            }
        });
}

/// Their list as boxes. How each thing stands comes from the plan graph, whose top rows are the same list.
fn todo_cards(data: &crate::net::MindData) -> Vec<(&crate::net::TodoView, PlanCard)> {
    let rows: Vec<_> = data.planning.rows.iter().filter(|r| r.depth == 0 && r.kind == "todo").collect();
    let todos = &data.agenda.todos;
    let same_list = rows.len() == todos.len();
    todos
        .iter()
        .enumerate()
        .map(|(i, t)| {
            let row = rows.iter().find(|r| r.text == t.text).or_else(|| rows.get(i).filter(|_| same_list));
            let (state, color) = row.map_or(("", CAN_DO), |r| plan_state(r));
            let tag = match t.kind.as_str() {
                "chore" => "Work",
                "shift" => "Shift",
                "deliver" => "Fetch",
                _ if t.r#for.is_empty() => "Goal",
                _ => "Promise",
            };
            let mut notes = vec![t.detail.clone()];
            notes.extend(row.iter().flat_map(|r| r.notes.clone()));
            let card = PlanCard {
                tag: tag.into(),
                state: state.into(),
                color,
                strong: row.is_some_and(|r| r.state == "current"),
                who: t.r#for.clone(),
                text: t.text.clone(),
                notes,
            };
            (t, card)
        })
        .collect()
}

/// A line of what others owe them ("Bea promised to ... (on Day 2, 3 days ago) — not done yet") as
/// a box, and whether it is still to come.
fn owed_card(line: &str) -> (bool, PlanCard) {
    let (what, state) = line.split_once(" \u{2014} ").unwrap_or((line, ""));
    let (what, age) = match what.rsplit_once(" (on ") {
        Some((what, age)) if age.ends_with(')') => (what, format!("on {}", age.trim_end_matches(')'))),
        _ => (what, String::new()),
    };
    let open = state.is_empty() || state.starts_with("not ") || state.starts_with("nobody");
    let failed = state.starts_with("gave up") || state.starts_with("taken down");
    let (tag, who, text) = if let Some(asked) = what.strip_prefix("On the board: ") {
        ("On the board", "", asked)
    } else if let Some((who, text)) = what.split_once(" promised to ") {
        ("Promise", who, text)
    } else {
        ("", "", what)
    };
    let mut text = text.to_string();
    if let Some(first) = text.get_mut(0..1) {
        first.make_ascii_uppercase();
    }
    let color = if open { WAITING } else if failed { STUCK } else { FAINT };
    let card = PlanCard { tag: tag.into(), state: state.into(), color, who: who.into(), text, notes: vec![age], ..default() };
    (open, card)
}

/// To-do tab: shifts, work, promises and things to fetch on their list.
fn todo_page(p: &mut ChildSpawnerCommands, view: &HistoryView) {
    let Some(data) = mind_or_wait(p, view) else { return };
    let cards = todo_cards(data);
    if cards.is_empty() {
        line(p, "  (nothing on their list)".into(), MUTED, 14.0);
    }
    card_wall(p, cards.into_iter().map(|(_, card)| card).collect());
    if !data.agenda.error.is_empty() {
        line(p, format!("(could not read all of it: {})", data.agenda.error), MUTED, 12.0);
    }
}

/// Contracts tab: what they owe, what is owed to them (what is over comes last).
fn contracts_page(p: &mut ChildSpawnerCommands, view: &HistoryView) {
    let Some(data) = mind_or_wait(p, view) else { return };
    let promised: Vec<PlanCard> = todo_cards(data).into_iter().filter(|(t, _)| !t.r#for.is_empty()).map(|(_, card)| card).collect();
    let mut owed: Vec<(bool, PlanCard)> = data.agenda.owed.iter().map(|o| owed_card(o)).collect();
    owed.sort_by_key(|(open, _)| !open);
    if promised.is_empty() && owed.is_empty() {
        line(p, "  (no contracts with anyone)".into(), MUTED, 14.0);
    }
    if !promised.is_empty() {
        section(p, "They owe");
        card_wall(p, promised);
    }
    if !owed.is_empty() {
        section(p, "Owed to them");
        card_wall(p, owed.into_iter().map(|(_, card)| card).collect());
    }
    if !data.agenda.error.is_empty() {
        line(p, format!("(could not read all of it: {})", data.agenda.error), MUTED, 12.0);
    }
}

#[cfg(test)]
mod menu_tests {
    use super::*;

    #[test]
    fn what_others_owe_becomes_a_box() {
        let (open, card) = owed_card("Bea promised to go to Graveyard (on Day 2 13:32, 2 days ago) \u{2014} not yet (first Bea will rest)");
        assert!(open);
        assert_eq!((card.who.as_str(), card.text.as_str()), ("Bea", "Go to Graveyard"));
        assert_eq!((card.state.as_str(), card.notes[0].as_str()), ("not yet (first Bea will rest)", "on Day 2 13:32, 2 days ago"));
        let (open, card) = owed_card("On the board: you asked for shovel, pays 4 \u{2014} taken down (nobody came)");
        assert!(!open && card.color == STUCK);
        assert_eq!((card.tag.as_str(), card.text.as_str()), ("On the board", "You asked for shovel, pays 4"));
        assert_eq!(owed_card("something else").1.text, "Something else");
    }

    #[test]
    fn a_part_of_the_day_becomes_a_box() {
        let slot = |now| crate::net::RoutineSlotView {
            hours: "08:00-12:00".into(),
            r#where: "Diner".into(),
            what: "cook".into(),
            notes: "chats with people around".into(),
            now,
            day: String::new(),
        };
        let card = slot_card(&slot(true));
        assert_eq!((card.tag.as_str(), card.who.as_str(), card.text.as_str()), ("08:00-12:00", "Diner", "cook"));
        assert_eq!((card.state.as_str(), card.strong, card.color), ("now", true, DOING));
        assert_eq!(card.notes, ["chats with people around"]);
        let later = slot_card(&slot(false));
        assert!(later.state.is_empty() && !later.strong && later.text_color() == TEXT);
        let booked = slot_card(&crate::net::RoutineSlotView { day: "Day 3".into(), notes: "promised Bea, done".into(), ..slot(false) });
        assert_eq!(booked.tag, "Day 3 08:00-12:00");
        assert_eq!(booked.notes, ["promised Bea", "done"]);
    }

    #[test]
    fn the_day_is_laid_out_from_0_to_24() {
        assert_eq!(slot_spans("08:30-12:00"), [(8.5, 12.0)]);
        assert_eq!(slot_spans("22:00-06:00"), [(22.0, 24.0), (0.0, 6.0)], "past midnight: both ends of the bar");
        assert_eq!(slot_spans("20:00-00:00"), [(20.0, 24.0)]);
        assert_eq!(slot_spans("00:00-00:00"), [(0.0, 24.0)]);
        assert!(slot_spans("sometime").is_empty());
        let slots = ["07:00-21:00", "12:00-13:00", "21:00-06:00", "13:00-14:00"].map(slot_spans);
        assert_eq!(slot_lanes(&slots), [0, 1, 0, 1], "only what overlaps goes a row down");
    }

    #[test]
    fn a_to_do_stands_as_the_plan_graph_says() {
        let data: crate::net::MindData = serde_json::from_value(serde_json::json!({
            "agenda": {"todos": [
                {"kind": "task", "text": "Get kind:shovel", "detail": "their own idea", "for": ""},
                {"kind": "task", "text": "Read it for Tess", "detail": "promised Tess", "for": "Tess"}]},
            "planning": {"rows": [
                {"depth": 0, "kind": "todo", "state": "stuck", "text": "Get some shovel", "notes": ["why: to dig"]},
                {"depth": 1, "kind": "clue", "state": "stuck", "text": "no idea where"},
                {"depth": 0, "kind": "todo", "state": "current", "text": "Read it for Tess"}]}
        }))
        .unwrap();
        let cards = todo_cards(&data);
        assert_eq!((cards[0].1.tag.as_str(), cards[0].1.state.as_str()), ("Goal", "stuck"));
        assert_eq!(cards[0].1.notes, ["their own idea", "why: to dig"]);
        assert_eq!((cards[1].1.tag.as_str(), cards[1].1.who.as_str()), ("Promise", "Tess"));
        assert!(cards[1].1.strong, "being done now");
    }

    #[test]
    fn similar_items_are_one_line() {
        let held: Vec<String> = ["Berry1", "Berry2", "Wood_1", "Key", "Berry3"].iter().map(|s| s.to_string()).collect();
        let groups = group_items(&held);
        let labels: Vec<String> = groups.iter().map(ItemGroup::label).collect();
        assert_eq!(labels, vec!["Berry x3", "Wood", "Key"]);
        assert_eq!(groups[0].first, "Berry1", "the first one stands in for the group");
    }

    #[test]
    fn names_that_are_only_digits_keep_their_name() {
        assert_eq!(item_base("42"), "42");
        assert_eq!(item_base("Lantern"), "Lantern");
        assert_eq!(item_base("Fish 12"), "Fish");
    }
}

/// A quest's steps for the Examine box: one line each, marked done / doing now / not yet.
fn quest_text(q: &QuestView) -> String {
    use crate::i18n::tr;
    let mut out = Vec::new();
    if !q.with_whom.is_empty() {
        out.push(tr(&format!("With {}  ·  {}", q.with_whom, q.status_text)));
    }
    for t in &q.terms {
        out.push(format!("  {}", tr(t)));
    }
    for s in &q.steps {
        let mark = match s.state.as_str() {
            "done" => "[x]",
            "current" => "[>]",
            "moot" => "[-]",
            _ => "[ ]",
        };
        let you = if s.mine { format!("  {}", tr("(you)")) } else { String::new() };
        let wait = if s.waiting.is_empty() {
            String::new()
        } else {
            let first: Vec<String> = s.waiting.split("; ").map(tr).collect();
            format!("\n        {} {}", tr("not yet:"), first.join("; "))
        };
        out.push(format!("{mark} {}. {}{you}{wait}", s.n, tr(&s.text)));
        for sub in &s.subs {
            out.push(format!("        -> {}", tr(sub)));
        }
    }
    if !q.why.is_empty() {
        out.push(tr(&format!("Why it ended: {}", q.why)));
    }
    out.join("\n")
}

#[cfg(test)]
mod card_tests {
    use super::*;

    fn offer(id: &str, act: &str) -> CommissionOffer {
        CommissionOffer { id: id.into(), line: id.into(), act: act.into(), label: act.into(), ..default() }
    }

    fn menu() -> Menu {
        let mut m = Menu::new("", "");
        let taken = CommissionOffer { more: vec![offer("drop", "drop")], ..offer("b", "deliver") };
        for o in [offer("a", "buy"), taken, offer("c", "")] {
            m.add_offer("Tom", &o);
        }
        m.add("Close", Command::Close);
        m.start_cards(None);
        m
    }

    #[test]
    fn each_card_presses_only_its_own_buttons() {
        let mut m = menu();
        assert_eq!((m.card, m.selected), (0, 0));
        let mut keys = ButtonInput::default();
        keys.press(KeyCode::KeyD);
        cards_input(&keys, &mut m);
        assert_eq!((m.card, m.selected), (1, 1));
        keys.reset_all();
        keys.press(KeyCode::KeyS);
        cards_input(&keys, &mut m);
        assert_eq!(m.selected, 2, "give it up");
        cards_input(&keys, &mut m);
        assert_eq!(m.selected, 1, "round to the first again, never another card's");
        m.light_card(2);
        assert!(m.selected >= m.options.len(), "nothing to press on a card you can't act on");
    }

    #[test]
    fn a_refreshed_list_stays_where_it_was_and_shows_the_lit_card() {
        let mut before = menu();
        before.light_card(2);
        before.reveal_card(300.0);
        assert_eq!(before.scroll, 2.0 * (CARD_WIDTH + CARD_GAP) + CARD_WIDTH - 300.0);
        let mut m = menu();
        m.start_cards(Some(&before));
        assert_eq!((m.card, m.scroll), (2, before.scroll));
    }
}
