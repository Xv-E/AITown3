use bevy::prelude::*;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    io::{BufRead, BufReader, Read, Write},
    net::TcpStream,
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, Sender},
        Arc, Mutex,
    },
    thread,
    time::{Duration, Instant},
};

use crate::ui::{DialogueView, UiState};

pub const SYNC_INTERVAL: Duration = Duration::from_millis(500);
/// Server keepalives arrive every 15 s; a silent stream for longer than this is dead.
const STREAM_READ_TIMEOUT: Duration = Duration::from_secs(40);
const STREAM_MAX_BACKOFF: Duration = Duration::from_secs(5);

#[derive(Resource, Clone)]
pub struct ClientConfig {
    pub server: String,
}

impl ClientConfig {
    pub fn from_args() -> Self {
        let mut server = "http://127.0.0.1:8765".to_string();
        let mut args = std::env::args().skip(1);
        while let Some(arg) = args.next() {
            if arg == "--server" {
                if let Some(value) = args.next() {
                    server = value;
                }
            }
        }
        Self { server }
    }
}

#[derive(Resource)]
pub struct NetBridge {
    tx: Sender<NetRequest>,
    rx: Mutex<Receiver<NetResponse>>,
    server: String,
    state_in_flight: bool,
    /// The server knows the game language and sent its translations (again after a load).
    lang_synced: bool,
    last_state_sync: Instant,
    /// True while the `/api/stream` push channel is connected; polling pauses meanwhile.
    streaming: Arc<AtomicBool>,
    /// Player position reports go on their own thread (latest wins), so a slow request
    /// such as an LLM dialogue never holds them up.
    position_tx: Sender<IVec2>,
    pub last_message: String,
    /// The player's latest action, so their figure can act it out (crate::anim).
    acted: Mutex<crate::anim::LastAct>,
}

impl NetBridge {
    pub fn new(server: &str) -> Self {
        let (request_tx, request_rx) = mpsc::channel::<NetRequest>();
        let (response_tx, response_rx) = mpsc::channel::<NetResponse>();
        let streaming = Arc::new(AtomicBool::new(false));
        spawn_state_stream(server.to_string(), response_tx.clone(), streaming.clone());
        let position_tx = spawn_position_reporter(server.to_string());

        thread::spawn(move || {
            while let Ok(request) = request_rx.recv() {
                let response = handle_request(request);
                if response_tx.send(response).is_err() {
                    break;
                }
            }
        });

        let bridge = Self {
            tx: request_tx,
            rx: Mutex::new(response_rx),
            server: server.to_string(),
            state_in_flight: false,
            lang_synced: false,
            last_state_sync: Instant::now() - SYNC_INTERVAL,
            streaming,
            position_tx,
            last_message: "Starting offline; waiting for AITown3 server.".to_string(),
            acted: Mutex::new(None),
        };
        bridge.send(NetRequestKind::SimulationStatus);
        bridge
    }

    fn send(&self, kind: NetRequestKind) {
        let _ = self.tx.send(NetRequest {
            server: self.server.clone(),
            kind,
        });
    }

    fn note_act(&self, action: &str, words: String) {
        if let Ok(mut acted) = self.acted.lock() {
            *acted = Some((Instant::now(), action.to_string(), words));
        }
    }

    /// The player's latest action: when, which, and words naming what it was done with.
    pub fn last_act(&self) -> crate::anim::LastAct {
        self.acted.lock().ok().and_then(|a| a.clone())
    }

    pub fn execute(&self, action: &str, params: HashMap<String, String>) {
        if !matches!(action, "talk" | "move" | "wait") {
            // What it was done with: the item if there is one, else the thing acted on.
            let words = ["i", "item", "tool", "target", "box", "body"]
                .iter()
                .find_map(|k| params.get(*k))
                .cloned()
                .unwrap_or_default();
            self.note_act(action, words);
        }
        self.send(NetRequestKind::ExecuteAction {
            action: action.to_string(),
            params,
            message: String::new(),
            history: Vec::new(),
        });
    }

    /// Say something in a conversation (`history`: earlier lines of this chat, oldest first).
    pub fn say(&self, params: HashMap<String, String>, message: &str, history: &[(String, String)]) {
        self.send(NetRequestKind::ExecuteAction {
            action: "talk".to_string(),
            params,
            message: message.to_string(),
            history: history.to_vec(),
        });
    }

    /// The player has a chat with `npc` open: it stands and waits, and the world clock stops.
    /// Sent when the box opens and again now and then while it stays open.
    pub fn chat_start(&self, player: &str, npc: &str) {
        self.send(NetRequestKind::ChatStart { player: player.to_string(), npc: npc.to_string() });
    }

    /// The player closed their chat with `npc`: it no longer has to stand and wait.
    pub fn chat_end(&self, player: &str, npc: &str) {
        self.send(NetRequestKind::ChatEnd { player: player.to_string(), npc: npc.to_string() });
    }

    /// `mode`: who decides for the NPCs: "rules" or "voice" (the LLM sets goals and does the talking, rules take the steps).
    pub fn set_simulation(&self, running: bool, mode: &'static str) {
        self.send(NetRequestKind::SetSimulation { running, mode });
    }

    pub fn advance_time(&self, hours: f32) {
        self.send(NetRequestKind::AdvanceTime { hours });
    }

    pub fn refresh_now(&mut self) {
        self.last_state_sync = Instant::now() - SYNC_INTERVAL;
    }

    pub fn is_streaming(&self) -> bool {
        self.streaming.load(Ordering::Relaxed)
    }

    /// Tell the server which world cell the player stands on (it updates their region).
    pub fn report_position(&self, cell: IVec2) {
        let _ = self.position_tx.send(cell);
    }

    /// Make `name` an LLM character ("llm") or a background NPC that only follows its routine ("routine").
    pub fn set_brain(&self, name: &str, brain: &str) {
        self.send(NetRequestKind::SetBrain { name: name.to_string(), brain: brain.to_string() });
    }

    /// Debug: NPCs act as if the player weren't there.
    pub fn set_invisible(&self, on: bool) {
        self.send(NetRequestKind::SetInvisible { on });
    }

    /// Debug: the camera is on this person ("" = back on the player); the server keeps the
    /// people around them going.
    pub fn watch(&self, name: &str) {
        self.send(NetRequestKind::Watch { name: name.to_string() });
    }

    pub fn fetch_requests(&self) {
        self.send(NetRequestKind::FetchRequests);
    }

    /// The player's deals and commissions, step by step.
    pub fn fetch_quests(&self) {
        self.send(NetRequestKind::FetchQuests);
    }

    pub fn fetch_crafting(&self) {
        self.send(NetRequestKind::FetchCrafting);
    }

    /// What this person offers and needs (buy, sell, requests, what is under way).
    pub fn fetch_commissions(&self, npc: &str) {
        self.send(NetRequestKind::FetchCommissions { npc: npc.to_string() });
    }

    pub fn do_commission(&self, npc: &str, id: &str) {
        self.send(NetRequestKind::DoCommission { npc: npc.to_string(), id: id.to_string() });
    }

    pub fn fetch_trade(&self, npc: &str) {
        self.send(NetRequestKind::FetchTrade { npc: npc.to_string() });
    }

    /// Gather / craft / buy / sell: the server picks which materials, tool or coins to use.
    pub fn do_action(&self, action: &str, target: &str, other: &str) {
        self.note_act(action, format!("{target} {other}"));
        self.send(NetRequestKind::Do { action: action.to_string(), target: target.to_string(), other: other.to_string() });
    }

    pub fn fetch_saves(&self) {
        self.send(NetRequestKind::FetchSaves);
    }

    pub fn save_game(&self, slot: &str) {
        self.send(NetRequestKind::SaveGame { slot: slot.to_string() });
    }

    /// Replace the whole world (and NPC progress / memories) with a save.
    pub fn load_game(&self, slot: &str) {
        self.send(NetRequestKind::LoadGame { slot: slot.to_string() });
    }

    /// Who shares what with whom, for the Circles window and the People panel's Knows page.
    pub fn fetch_circles(&self) {
        self.send(NetRequestKind::FetchCircles);
    }

    /// Every faction: members, turf, relations, and where the player stands with each.
    pub fn fetch_factions(&self) {
        self.send(NetRequestKind::FetchFactions);
    }

    /// What everyone who has dealt with the player makes of them (their dossiers).
    pub fn fetch_relations(&self) {
        self.send(NetRequestKind::FetchRelations);
    }

    /// Ask to join (join = true) or leave a faction as the player.
    pub fn faction_op(&self, name: &str, join: bool) {
        self.send(NetRequestKind::FactionOp { name: name.to_string(), join });
    }

    /// Template worlds the server can build (worlds/*.json).
    pub fn fetch_worlds(&self) {
        self.send(NetRequestKind::FetchWorlds);
    }

    /// Clear the current world (NPC progress and memories too) and build a template world.
    pub fn load_world(&self, id: &str) {
        self.send(NetRequestKind::LoadWorld { id: id.to_string() });
    }

    /// Memories (optionally one type, or searched by meaning) and what `name` knows.
    pub fn fetch_mind(&self, name: &str, query: &str, kind: &str) {
        self.send(NetRequestKind::FetchMind { name: name.to_string(), query: query.to_string(), kind: kind.to_string() });
    }

    /// How `name` sees everyone they have dealt with (the Relations card's back).
    pub fn fetch_relation_views(&self, name: &str) {
        self.send(NetRequestKind::FetchRelationViews { name: name.to_string() });
    }

    /// Tell the server the game language; it answers with its translations (messages, world names).
    pub fn sync_language(&mut self) {
        self.lang_synced = true;
        self.send(NetRequestKind::SyncLanguage { lang: crate::i18n::language() });
    }

    /// What the player and `npc` said to each other before (the chat box shows it above the new lines).
    pub fn fetch_chat_log(&self, player: &str, npc: &str) {
        self.send(NetRequestKind::FetchChatLog { player: player.to_string(), npc: npc.to_string() });
    }

    pub fn fetch_history(&self, name: &str) {
        self.send(NetRequestKind::FetchHistory {
            name: name.to_string(),
        });
    }

    pub fn fetch_blueprints(&self) {
        self.send(NetRequestKind::FetchBlueprints);
    }

    pub fn build(&self, archetype: &str, x: i32, y: i32) {
        self.send(NetRequestKind::Build {
            archetype: archetype.to_string(),
            x,
            y,
        });
    }
}

enum NetRequestKind {
    FetchState,
    ExecuteAction {
        action: String,
        params: HashMap<String, String>,
        message: String,
        history: Vec<(String, String)>,
    },
    SetSimulation {
        running: bool,
        mode: &'static str,
    },
    SimulationStatus,
    ChatStart {
        player: String,
        npc: String,
    },
    ChatEnd {
        player: String,
        npc: String,
    },
    AdvanceTime {
        hours: f32,
    },
    FetchMind {
        name: String,
        query: String,
        kind: String,
    },
    FetchSaves,
    FetchWorlds,
    FetchRelationViews {
        name: String,
    },
    SyncLanguage {
        lang: String,
    },
    LoadWorld {
        id: String,
    },
    FetchFactions,
    FetchCircles,
    FetchArt,
    FetchRelations,
    FactionOp {
        name: String,
        join: bool,
    },
    FetchCrafting,
    FetchRequests,
    FetchQuests,
    FetchCommissions { npc: String },
    DoCommission { npc: String, id: String },
    FetchTrade {
        npc: String,
    },
    Do {
        action: String,
        target: String,
        other: String,
    },
    SetBrain {
        name: String,
        brain: String,
    },
    SetInvisible {
        on: bool,
    },
    Watch {
        name: String,
    },
    SaveGame {
        slot: String,
    },
    LoadGame {
        slot: String,
    },
    FetchHistory {
        name: String,
    },
    FetchChatLog {
        player: String,
        npc: String,
    },
    FetchBlueprints,
    Build {
        archetype: String,
        x: i32,
        y: i32,
    },
}

struct NetRequest {
    server: String,
    kind: NetRequestKind,
}

enum NetResponse {
    State(Result<PlayState, String>),
    Action(Result<ActionResult, String>),
    Simulation(Result<bool, String>),
    Time(Result<String, String>),
    History(String, Result<History, String>),
    ChatLog(String, Result<Vec<(String, String)>, String>),
    Blueprints(Result<Vec<Blueprint>, String>),
    Build(Result<(bool, String), String>),
    /// Fire-and-forget requests: nothing to show.
    Done,
    Saves(Result<Vec<SaveInfo>, String>),
    Mind(String, Result<MindData, String>),
    Crafting(Result<Vec<RecipeView>, String>),
    Requests(Result<Vec<RequestView>, String>),
    Quests(Result<Vec<QuestView>, String>),
    Commissions(Result<CommissionsView, String>),
    Trade(Result<TradeView, String>),
    Did(String, Result<(bool, String), String>),
    Saved(Result<String, String>),
    Loaded(Result<String, String>),
    RelationViews(String, Result<Vec<DossierCard>, String>),
    Language(String, Result<HashMap<String, String>, String>),
    Worlds(Result<Vec<WorldInfo>, String>),
    Factions(Result<FactionsData, String>),
    Circles(Result<CirclesData, String>),
    Art(Result<crate::art::ArtView, String>),
    Relations(Result<RelationsData, String>),
    FactionDone(Result<String, String>),
}

fn handle_request(request: NetRequest) -> NetResponse {
    let server = &request.server;
    match request.kind {
        NetRequestKind::FetchState => match http_json(server, "GET", "/api/play/state", None) {
            Ok(value) => match serde_json::from_value::<PlayState>(value) {
                Ok(state) => NetResponse::State(Ok(state)),
                Err(err) => NetResponse::State(Err(format!("Bad state JSON: {err}"))),
            },
            Err(err) => NetResponse::State(Err(err)),
        },
        NetRequestKind::ExecuteAction { action, params, message, history } => {
            let history: Vec<_> = history
                .iter()
                .filter(|(who, _)| !who.is_empty() && who != crate::ui::ASIDE && who != crate::ui::DEAL && who != crate::ui::SOURCES)
                .map(|(who, text)| json!({ "speaker": who, "text": text }))
                .collect();
            let body = json!({ "action": action, "params": params, "message": message, "history": history });
            match http_json(server, "POST", "/api/actions/execute", Some(body.to_string())) {
                Ok(value) => NetResponse::Action(Ok(ActionResult::from_json(&action, &value))),
                Err(err) => NetResponse::Action(Err(err)),
            }
        }
        NetRequestKind::SetSimulation { running, mode } => {
            let result = if running {
                let body = json!({ "interval_seconds": 0.25, "mode": mode });
                http_json(server, "POST", "/api/simulation/start", Some(body.to_string()))
            } else {
                http_json(server, "POST", "/api/simulation/stop", Some("{}".to_string()))
            };
            NetResponse::Simulation(result.map(|v| {
                v.get("running").and_then(Value::as_bool).unwrap_or(running)
            }))
        }
        NetRequestKind::SimulationStatus => {
            let result = http_json(server, "GET", "/api/simulation/status", None);
            NetResponse::Simulation(
                result.map(|v| v.get("running").and_then(Value::as_bool).unwrap_or(false)),
            )
        }
        NetRequestKind::ChatStart { player, npc } => {
            let body = json!({ "player": player, "npc": npc });
            let _ = http_json(server, "POST", "/api/player/chat_start", Some(body.to_string()));
            NetResponse::Done
        }
        NetRequestKind::ChatEnd { player, npc } => {
            let body = json!({ "player": player, "npc": npc });
            let _ = http_json(server, "POST", "/api/player/chat_end", Some(body.to_string()));
            NetResponse::Done
        }
        NetRequestKind::AdvanceTime { hours } => {
            let body = json!({ "hours": hours });
            let result = http_json(server, "POST", "/api/time/advance", Some(body.to_string()));
            NetResponse::Time(result.map(|v| {
                v.get("clock")
                    .and_then(|c| c.get("text"))
                    .and_then(Value::as_str)
                    .unwrap_or("?")
                    .to_string()
            }))
        }
        NetRequestKind::FetchMind { name, query, kind } => {
            let path = format!(
                "/api/characters/{}/mind?query={}&kind={}&limit=80",
                url_encode(&name),
                url_encode(&query),
                url_encode(&kind)
            );
            let result = http_json(server, "GET", &path, None)
                .and_then(|v| serde_json::from_value::<MindData>(v).map_err(|err| format!("Bad memory JSON: {err}")));
            NetResponse::Mind(name, result)
        }
        NetRequestKind::SetBrain { name, brain } => NetResponse::Saved(
            http_json(
                server,
                "POST",
                &format!("/api/characters/{}/brain", url_encode(&name)),
                Some(json!({ "brain": brain }).to_string()),
            )
            .map(|v| v.get("message").and_then(Value::as_str).unwrap_or("Changed.").to_string()),
        ),
        NetRequestKind::SetInvisible { on } => NetResponse::Saved(
            http_json(server, "POST", "/api/player/invisible", Some(json!({ "on": on }).to_string()))
                .map(|v| v.get("message").and_then(Value::as_str).unwrap_or("Changed.").to_string()),
        ),
        NetRequestKind::Watch { name } => {
            match http_json(server, "POST", "/api/player/watch", Some(json!({ "name": name }).to_string())) {
                Ok(_) => NetResponse::Done,
                Err(err) => NetResponse::Saved(Err(err)),
            }
        }
        NetRequestKind::FetchRequests => NetResponse::Requests(
            http_json(server, "GET", "/api/requests", None).and_then(|v| {
                serde_json::from_value::<Vec<RequestView>>(v.get("requests").cloned().unwrap_or(Value::Array(Vec::new())))
                    .map_err(|err| format!("Bad requests JSON: {err}"))
            }),
        ),
        NetRequestKind::FetchQuests => NetResponse::Quests(
            http_json(server, "GET", "/api/quests", None).and_then(|v| {
                serde_json::from_value::<Vec<QuestView>>(v.get("quests").cloned().unwrap_or(Value::Array(Vec::new())))
                    .map_err(|err| format!("Bad quests JSON: {err}"))
            }),
        ),
        NetRequestKind::FetchCommissions { npc } => NetResponse::Commissions(
            http_json(server, "GET", &format!("/api/commissions/{}", url_encode(&npc)), None)
                .and_then(|v| serde_json::from_value(v).map_err(|err| format!("Bad commissions JSON: {err}"))),
        ),
        NetRequestKind::DoCommission { npc, id } => NetResponse::Did(
            "commission".to_string(),
            http_json(server, "POST", &format!("/api/commissions/{}", url_encode(&npc)), Some(json!({ "id": id }).to_string())).map(|v| {
                let ok = v.get("success").and_then(Value::as_bool).unwrap_or(false);
                (ok, v.get("message").and_then(Value::as_str).unwrap_or("").to_string())
            }),
        ),
        NetRequestKind::FetchCrafting => NetResponse::Crafting(
            http_json(server, "GET", "/api/crafting", None).and_then(|v| {
                serde_json::from_value::<Vec<RecipeView>>(v.get("recipes").cloned().unwrap_or(Value::Array(Vec::new())))
                    .map_err(|err| format!("Bad crafting JSON: {err}"))
            }),
        ),
        NetRequestKind::FetchTrade { npc } => NetResponse::Trade(
            http_json(server, "GET", &format!("/api/trade/{}", url_encode(&npc)), None)
                .and_then(|v| serde_json::from_value::<TradeView>(v).map_err(|err| format!("Bad trade JSON: {err}"))),
        ),
        NetRequestKind::Do { action, target, other } => {
            let body = json!({ "action": action, "target": target, "other": other });
            let result = http_json(server, "POST", "/api/do", Some(body.to_string())).map(|v| {
                (
                    v.get("success").and_then(Value::as_bool).unwrap_or(false),
                    v.get("message").and_then(Value::as_str).unwrap_or("").to_string(),
                )
            });
            NetResponse::Did(action, result)
        }
        NetRequestKind::FetchSaves => NetResponse::Saves(
            http_json(server, "GET", "/api/saves", None).and_then(|v| {
                serde_json::from_value::<Vec<SaveInfo>>(v.get("saves").cloned().unwrap_or(Value::Array(Vec::new())))
                    .map_err(|err| format!("Bad saves JSON: {err}"))
            }),
        ),
        NetRequestKind::SaveGame { slot } => NetResponse::Saved(
            http_json(server, "POST", &format!("/api/saves/{slot}"), Some("{}".to_string()))
                .map(|v| v.get("message").and_then(Value::as_str).unwrap_or("Saved.").to_string()),
        ),
        NetRequestKind::LoadGame { slot } => NetResponse::Loaded(
            http_json(server, "POST", &format!("/api/saves/{slot}/load"), Some("{}".to_string()))
                .map(|v| v.get("message").and_then(Value::as_str).unwrap_or("Loaded.").to_string()),
        ),
        NetRequestKind::FetchArt => NetResponse::Art(
            http_json(server, "GET", "/api/art", None)
                .and_then(|v| serde_json::from_value::<crate::art::ArtView>(v).map_err(|err| format!("Bad art JSON: {err}"))),
        ),
        NetRequestKind::FetchCircles => NetResponse::Circles(
            http_json(server, "GET", "/api/circles", None)
                .and_then(|v| serde_json::from_value::<CirclesData>(v).map_err(|err| format!("Bad circles JSON: {err}"))),
        ),
        NetRequestKind::FetchFactions => NetResponse::Factions(
            http_json(server, "GET", "/api/factions", None)
                .and_then(|v| serde_json::from_value::<FactionsData>(v).map_err(|err| format!("Bad factions JSON: {err}"))),
        ),
        NetRequestKind::FetchRelations => NetResponse::Relations(
            http_json(server, "GET", "/api/relations", None)
                .and_then(|v| serde_json::from_value::<RelationsData>(v).map_err(|err| format!("Bad relations JSON: {err}"))),
        ),
        NetRequestKind::FetchRelationViews { name } => {
            let path = format!("/api/relations/{}", url_encode(&name));
            let result = http_json(server, "GET", &path, None).and_then(|v| {
                serde_json::from_value::<Vec<DossierCard>>(v.get("views").cloned().unwrap_or_default())
                    .map_err(|err| format!("Bad relations JSON: {err}"))
            });
            NetResponse::RelationViews(name, result)
        }
        NetRequestKind::FactionOp { name, join } => {
            let path = format!("/api/factions/{}/{}", url_encode(&name), if join { "join" } else { "leave" });
            NetResponse::FactionDone(http_json(server, "POST", &path, Some("{}".to_string())).map(|v| {
                let notes: Vec<String> = v
                    .get("notes")
                    .and_then(Value::as_array)
                    .map(|a| a.iter().filter_map(|x| x.as_str().map(str::to_string)).collect())
                    .unwrap_or_default();
                let ok = v.get("ok").and_then(Value::as_bool).unwrap_or(false);
                let outcome = v
                    .get("outcome")
                    .and_then(Value::as_str)
                    .map(|s| s.replace('_', " "))
                    .unwrap_or_else(|| if ok { "done".to_string() } else { "refused".to_string() });
                if notes.is_empty() {
                    format!("{name}: {outcome}")
                } else {
                    format!("{name}: {outcome} - {}", notes.join(" "))
                }
            }))
        }
        NetRequestKind::FetchWorlds => NetResponse::Worlds(
            http_json(server, "GET", "/api/worlds", None).and_then(|v| {
                serde_json::from_value::<Vec<WorldInfo>>(v.get("worlds").cloned().unwrap_or(Value::Array(Vec::new())))
                    .map_err(|err| format!("Bad worlds JSON: {err}"))
            }),
        ),
        // Same outcome as loading a save: a new world, NPCs paused.
        NetRequestKind::LoadWorld { id } => NetResponse::Loaded(
            http_json(server, "POST", &format!("/api/worlds/{}/load", url_encode(&id)), Some("{}".to_string()))
                .map(|v| v.get("message").and_then(Value::as_str).unwrap_or("World loaded.").to_string()),
        ),
        NetRequestKind::SyncLanguage { lang } => {
            let body = serde_json::json!({ "lang": lang }).to_string();
            let result = http_json(server, "POST", "/api/lang", Some(body)).map(|v| {
                v.get("table")
                    .and_then(Value::as_object)
                    .map(|t| t.iter().filter_map(|(k, v)| Some((k.clone(), v.as_str()?.to_string()))).collect())
                    .unwrap_or_default()
            });
            NetResponse::Language(lang, result)
        }
        NetRequestKind::FetchChatLog { player, npc } => {
            let path = format!("/api/player/chat_log?player={}&npc={}", url_encode(&player), url_encode(&npc));
            let result = http_json(server, "GET", &path, None).map(|v| chat_log_lines(&v));
            NetResponse::ChatLog(npc, result)
        }
        NetRequestKind::FetchHistory { name } => {
            let path = format!("/api/characters/{name}/history?limit=80");
            let result = http_json(server, "GET", &path, None).and_then(|value| {
                serde_json::from_value::<History>(value).map_err(|err| format!("Bad history JSON: {err}"))
            });
            NetResponse::History(name, result)
        }
        NetRequestKind::FetchBlueprints => {
            let result = http_json(server, "GET", "/api/build/blueprints", None).and_then(|value| {
                serde_json::from_value::<Vec<Blueprint>>(
                    value.get("blueprints").cloned().unwrap_or(Value::Array(Vec::new())),
                )
                .map_err(|err| format!("Bad blueprints JSON: {err}"))
            });
            NetResponse::Blueprints(result)
        }
        NetRequestKind::Build { archetype, x, y } => {
            let body = json!({ "archetype": archetype, "x": x, "y": y });
            let result = http_json(server, "POST", "/api/build", Some(body.to_string())).map(|v| {
                (
                    v.get("success").and_then(Value::as_bool).unwrap_or(false),
                    v.get("message").and_then(Value::as_str).unwrap_or("").to_string(),
                )
            });
            NetResponse::Build(result)
        }
    }
}

#[derive(Deserialize, Clone, Default)]
pub struct Blueprint {
    #[serde(default, deserialize_with = "lenient_string")]
    pub archetype: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub label: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub description: String,
    #[serde(default = "one")]
    pub w: i32,
    #[serde(default = "one")]
    pub h: i32,
    #[serde(default)]
    pub available: bool,
    #[serde(default, deserialize_with = "lenient_string")]
    pub reason: String,
}

fn one() -> i32 {
    1
}

#[derive(Deserialize, Clone, Default)]
pub struct History {
    #[serde(default, deserialize_with = "lenient_string")]
    pub goal: String,
    /// The goal in plain words ("feed the campfire").
    #[serde(default, deserialize_with = "lenient_string")]
    pub goal_line: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub goal_reason: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub status: String,
    /// The whole current plan, each step marked done / current / todo.
    #[serde(default)]
    pub steps: Vec<PlanStep>,
    /// 1-based step being worked on (0 = no plan).
    #[serde(default)]
    pub step: usize,
    #[serde(default)]
    pub now: PlanNow,
    #[serde(default)]
    pub entries: Vec<HistoryEntry>,
}

#[derive(Deserialize, Clone, Default)]
pub struct PlanStep {
    #[serde(default, deserialize_with = "lenient_string")]
    pub line: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
    /// "done" | "current" | "todo"
    #[serde(default, deserialize_with = "lenient_string")]
    pub state: String,
}

/// What the NPC is doing this moment, in words, and how far along.
#[derive(Deserialize, Clone, Default)]
pub struct PlanNow {
    #[serde(default, deserialize_with = "lenient_string")]
    pub label: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub phase: String,
    #[serde(default)]
    pub progress: Option<f32>,
}

#[derive(Deserialize, Clone, Default)]
pub struct HistoryEntry {
    #[serde(default, deserialize_with = "lenient_string")]
    pub clock: String,
    /// The same thing logged several times in a row is one entry: how many times, and since when.
    #[serde(default)]
    pub count: u32,
    #[serde(default, deserialize_with = "lenient_string")]
    pub first_clock: String,
    /// The goal this entry served ("get Wood1"), and why it was chosen at the time.
    #[serde(default, rename = "for", deserialize_with = "lenient_string")]
    pub for_goal: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub why: String,
    /// The event as one plain sentence (story view).
    #[serde(default, deserialize_with = "lenient_string")]
    pub line: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub note: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub kind: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub reason: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub message: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub source: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub mode: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub step: String,
    #[serde(default, deserialize_with = "lenient_vec")]
    pub triggers: Vec<String>,
    #[serde(default, deserialize_with = "lenient_vec")]
    pub plan: Vec<String>,
    #[serde(default, deserialize_with = "lenient_vec")]
    pub dialogue: Vec<String>,
}

pub struct ActionResult {
    pub action: String,
    pub success: bool,
    pub message: String,
    pub lines: Vec<(String, String)>,
    /// What the NPC looked up or handed over before replying (tool calls); shown as a grey aside.
    pub aside: String,
    /// Something was read: (what, the text on it).
    pub reading: Option<(String, String)>,
}

impl ActionResult {
    fn from_json(action: &str, value: &Value) -> Self {
        let message = value
            .get("message")
            .and_then(Value::as_str)
            .unwrap_or("Action complete")
            .to_string();
        let success = value.get("success").and_then(Value::as_bool).unwrap_or(true);
        let dialogue = value.get("dialogue");
        let mut lines = dialogue
            .and_then(|d| d.get("lines"))
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .filter_map(|line| {
                        let speaker = line.get("speaker").and_then(Value::as_str)?.to_string();
                        let text = line.get("text").and_then(Value::as_str)?.to_string();
                        (!text.trim().is_empty()).then(|| std::iter::once((speaker, text)).chain(sources_of(line)).chain(deals_of(line)))
                    })
                    .flatten()
                    .collect::<Vec<_>>()
            })
            .unwrap_or_default();
        if lines.is_empty() {
            if let Some(err) = dialogue.and_then(|d| d.get("error")).and_then(Value::as_str) {
                lines.push((String::new(), format!("(dialogue failed: {err})")));
            }
        }
        let aside = dialogue
            .and_then(|d| d.get("aside"))
            .and_then(Value::as_str)
            .map(|s| s.trim().trim_end_matches('.').to_string())
            .unwrap_or_default();
        Self {
            action: action.to_string(),
            success,
            message,
            lines,
            aside,
            reading: value.get("reading").and_then(|r| {
                let part = |k: &str| r.get(k).and_then(Value::as_str).map(str::to_string);
                Some((part("item")?, part("text")?))
            }),
        }
    }
}

pub fn schedule_state_sync(mut net: ResMut<NetBridge>) {
    // The server pushes every change while the stream is up; poll only as a fallback.
    if net.is_streaming() || net.state_in_flight || net.last_state_sync.elapsed() < SYNC_INTERVAL {
        return;
    }
    net.state_in_flight = true;
    net.last_state_sync = Instant::now();
    net.send(NetRequestKind::FetchState);
}

pub fn receive_network_messages(
    mut net: ResMut<NetBridge>,
    mut world: ResMut<WorldSnapshot>,
    mut clock: ResMut<SimClock>,
    mut ui: ResMut<UiState>,
    mut art: ResMut<crate::art::TileArt>,
) {
    let responses = {
        let rx = net.rx.lock().expect("network response receiver poisoned");
        let mut responses = Vec::new();
        while let Ok(response) = rx.try_recv() {
            responses.push(response);
        }
        responses
    };

    for response in responses {
        match response {
            NetResponse::State(Ok(state)) => {
                let mut next = WorldSnapshot::from(state);
                next.revision = world.revision + 1;
                let latest = next.simulation.chronicle.first().map(|e| e.text.clone());
                let previous = world.simulation.chronicle.first().map(|e| e.text.clone());
                if world.revision > 0 && latest.is_some() && latest != previous {
                    ui.toast(format!("News: {}", latest.unwrap_or_default()));
                }
                clock.observe(&next.simulation);
                // A world drawn in Tiled: fetch its tiles once per version
                let wanted = next.world.art_version.clone();
                if !wanted.is_empty() && art.requested != wanted {
                    art.requested = wanted;
                    net.send(NetRequestKind::FetchArt);
                }
                *world = next;
                net.state_in_flight = false;
                if !net.lang_synced {
                    net.sync_language();
                }
                net.last_message = if net.is_streaming() {
                    "Live (server push).".to_string()
                } else {
                    "Synced with AITown3.".to_string()
                };
            }
            NetResponse::State(Err(err)) => {
                net.state_in_flight = false;
                net.lang_synced = false;
                net.last_message = format!("Offline: {err}");
                if world.online {
                    world.online = false;
                }
            }
            NetResponse::Action(Ok(result)) => {
                net.last_message = result.message.clone();
                net.refresh_now();
                if result.action == "talk" && ui.dialogue.as_ref().is_some_and(|d| d.chat) {
                    // Typed chat: add their reply under what we said.
                    let me = world.player.name.clone();
                    if let Some(view) = ui.dialogue.as_mut() {
                        view.waiting = false;
                        if !result.success {
                            view.lines.push((String::new(), format!("(can't talk: {})", result.message)));
                        } else if result.lines.iter().all(|(who, _)| who.is_empty() || *who == me) {
                            view.lines.push((String::new(), format!("({})", result.message)));
                        } else {
                            if !result.aside.is_empty() {
                                view.lines.push((crate::ui::ASIDE.to_string(), result.aside.clone()));
                            }
                            view.lines.extend(result.lines.into_iter().filter(|(who, _)| *who != me));
                        }
                    }
                } else if result.action == "talk" && !result.success {
                    ui.dialogue = None;
                    ui.toast(format!("Can't talk: {}", result.message));
                } else if result.action == "talk" {
                    let partner = ui
                        .dialogue
                        .as_ref()
                        .map(|d| d.partner.clone())
                        .unwrap_or_default();
                    let lines = if result.lines.is_empty() {
                        vec![(String::new(), result.message.clone())]
                    } else {
                        // The aside goes just before the NPC's first line (after anything the player said).
                        let mut lines = result.lines;
                        if !result.aside.is_empty() {
                            let me = world.player.name.clone();
                            let at = lines.iter().position(|(who, _)| !who.is_empty() && *who != me).unwrap_or(0);
                            lines.insert(at, (crate::ui::ASIDE.to_string(), result.aside.clone()));
                        }
                        lines
                    };
                    ui.dialogue = Some(DialogueView::shown(partner, lines));
                } else if let (true, Some((item, text))) = (result.success, result.reading) {
                    ui.toast(result.message);
                    ui.dialogue = Some(DialogueView::shown(item, vec![(String::new(), text)]));
                } else if result.success {
                    if !ui.travelling() {
                        ui.toast(result.message);
                    }
                } else {
                    ui.cancel_travel();
                    ui.toast(format!("Can't do that: {}", result.message));
                }
            }
            NetResponse::Blueprints(Ok(list)) => ui.open_build_menu(list),
            NetResponse::Saves(Ok(list)) => ui.open_save_menu(list),
            NetResponse::Worlds(Ok(list)) => ui.open_worlds_menu(list),
            NetResponse::Art(Ok(view)) => art.arrived(view),
            NetResponse::Art(Err(err)) => {
                art.requested.clear(); // try again with the next state
                net.last_message = format!("Can't load the map's tiles: {err}");
            }
            NetResponse::Circles(Ok(data)) => ui.circles = Some(data),
            NetResponse::Circles(Err(err)) => {
                // The People panel just asks again in a moment.
                if ui.circles_view.take().is_some() {
                    ui.toast(format!("Can't load circles: {err}"));
                }
            }
            NetResponse::Factions(Ok(data)) => ui.open_factions_menu(data),
            NetResponse::Factions(Err(err)) => ui.toast(format!("Can't load factions: {err}")),
            NetResponse::Relations(Ok(data)) => ui.open_relations(data),
            NetResponse::RelationViews(name, result) => {
                if let Some(view) = ui.relations.as_mut() {
                    view.views.insert(name, result);
                    view.rev += 1;
                }
            }
            NetResponse::Relations(Err(err)) => ui.toast(format!("Can't load relations: {err}")),
            NetResponse::FactionDone(result) => {
                net.refresh_now();
                match result {
                    Ok(msg) => {
                        ui.toast(msg);
                        net.fetch_factions();
                    }
                    Err(err) => ui.toast(format!("Failed: {err}")),
                }
            }
            NetResponse::Worlds(Err(err)) => ui.toast(format!("Can't list worlds: {err}")),
            NetResponse::Crafting(Ok(list)) => ui.open_craft_menu(list),
            NetResponse::Requests(Ok(list)) => ui.open_requests_menu(list),
            NetResponse::Requests(Err(err)) => ui.toast(format!("Can't load requests: {err}")),
            NetResponse::Commissions(Ok(view)) => ui.open_commissions_menu(view),
            NetResponse::Commissions(Err(err)) => ui.toast(format!("Can't load commissions: {err}")),
            NetResponse::Quests(Ok(list)) => ui.open_quests_menu(list),
            NetResponse::Quests(Err(err)) => ui.toast(format!("Can't load quests: {err}")),
            NetResponse::Crafting(Err(err)) => ui.toast(format!("Can't load recipes: {err}")),
            NetResponse::Trade(Ok(view)) => ui.open_trade_menu(view),
            NetResponse::Trade(Err(err)) => ui.toast(format!("Can't trade: {err}")),
            NetResponse::Did(action, result) => {
                net.refresh_now();
                // Done or not, the list they were picking from may have changed.
                if action == "commission" && ui.menu.is_some() {
                    if let Some(npc) = ui.commissions_of.clone() {
                        net.fetch_commissions(&npc);
                    } else if ui.board_open {
                        net.fetch_requests();
                    }
                }
                match result {
                    Ok((true, msg)) => {
                        ui.toast(msg);
                        // Keep the shop / workshop open with fresh numbers.
                        if (action == "buy" || action == "sell") && ui.menu.is_some() {
                            if let Some(npc) = ui.trading_with.clone() {
                                net.fetch_trade(&npc);
                            }
                        } else if action.starts_with("craft_") && ui.crafting_open && ui.menu.is_some() {
                            net.fetch_crafting();
                        }
                    }
                    Ok((false, msg)) => ui.toast(format!("Can't do that: {msg}")),
                    Err(err) => ui.toast(format!("Failed: {err}")),
                }
            }
            NetResponse::Mind(name, result) => {
                if let Some(view) = ui.history.as_mut().filter(|v| v.name == name) {
                    view.mind_in_flight = false;
                    match result {
                        Ok(data) => {
                            view.mind = Some(data);
                            view.mind_error.clear();
                        }
                        Err(err) => view.mind_error = err,
                    }
                }
            }
            NetResponse::Saves(Err(err)) => ui.toast(format!("Can't list saves: {err}")),
            NetResponse::Saved(result) => ui.toast(match result {
                Ok(msg) => msg,
                Err(err) => format!("Failed: {err}"),
            }),
            NetResponse::Loaded(result) => {
                net.refresh_now();
                net.sync_language();
                ui.sim_running = false;
                ui.toast(match result {
                    Ok(msg) => format!("{msg} - NPCs are paused; start them from the bar."),
                    Err(err) => format!("Load failed: {err}"),
                });
            }
            NetResponse::Done => {}
            // An older server without /api/lang: the client's own table still works.
            NetResponse::Language(lang, Ok(table)) => crate::i18n::set_server_table(&lang, table),
            NetResponse::Language(_, Err(_)) => {}
            NetResponse::Blueprints(Err(err)) => ui.toast(format!("Can't load blueprints: {err}")),
            NetResponse::Build(Ok((success, message))) => {
                net.refresh_now();
                if success {
                    ui.build = None;
                    ui.toast(message);
                } else {
                    ui.toast(format!("Can't build: {message}"));
                }
            }
            NetResponse::Build(Err(err)) => ui.toast(format!("Build failed: {err}")),
            NetResponse::Action(Err(err)) => {
                net.last_message = format!("Action failed: {err}");
                net.refresh_now();
                ui.cancel_travel();
                if ui.dialogue.as_ref().is_some_and(|d| d.waiting) {
                    ui.dialogue = None;
                }
                ui.toast(format!("Action failed: {err}"));
            }
            NetResponse::Simulation(Ok(running)) => {
                ui.sim_running = running;
            }
            NetResponse::Simulation(Err(err)) => {
                ui.toast(format!("Simulation request failed: {err}"));
            }
            NetResponse::Time(Ok(clock)) => {
                net.refresh_now();
                ui.toast(format!("Time skipped -> {clock}"));
            }
            NetResponse::Time(Err(err)) => {
                ui.toast(format!("Time skip failed: {err}"));
            }
            NetResponse::ChatLog(npc, result) => match result {
                Ok(earlier) => {
                    if let Some(view) = ui.dialogue.as_mut().filter(|v| v.chat && v.partner == npc) {
                        view.set_earlier(earlier);
                    }
                }
                Err(err) => ui.toast(format!("Couldn't load the earlier chat: {err}")),
            },
            NetResponse::History(name, result) => {
                if let Some(view) = ui.history.as_mut().filter(|v| v.name == name) {
                    view.in_flight = false;
                    match result {
                        Ok(data) => {
                            // Scrolled down? Keep the entry being read in place while new ones arrive on top.
                            let top = view
                                .data
                                .as_ref()
                                .and_then(|d| crate::ui::listed_keys(d).into_iter().nth(view.scroll));
                            if let Some(i) = top.filter(|_| view.scroll > 0).and_then(|key| {
                                crate::ui::listed_keys(&data).iter().position(|k| *k == key)
                            }) {
                                view.scroll = i;
                            }
                            view.data = Some(data);
                            view.error.clear();
                        }
                        Err(err) => view.error = err,
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------
// World snapshot (what the client knows about the server world)
// ---------------------------------------------------------------------------

#[derive(Resource, Clone)]
pub struct WorldSnapshot {
    pub found: bool,
    pub player: Actor,
    pub current_location: Location,
    pub adjacent: Vec<String>,
    pub inventory: Vec<String>,
    /// What the player carries, with kind / value / owner (bag and container panels).
    pub inventory_detail: Vec<ItemInfo>,
    /// Containers here (chests...) and what is in them.
    pub containers: Vec<ContainerInfo>,
    /// What each person here carries (give / buy / loot by dragging).
    pub person_items: HashMap<String, Vec<ItemInfo>>,
    pub people_here: Vec<Actor>,
    pub items_here: Vec<Thing>,
    pub use_on_by_target: HashMap<String, Vec<String>>,
    /// target -> tool -> what using it there is called ("Buy a bowl of stew (1 cash)"); missing = "Use X on Y".
    pub use_labels: HashMap<String, HashMap<String, String>>,
    pub characters: Vec<Actor>,
    pub simulation: Simulation,
    /// The seamless world: regions, everything on the ground and everyone, in world cells.
    pub world: WorldView,
    pub online: bool,
    pub revision: u64,
}

impl WorldSnapshot {
    pub fn offline() -> Self {
        Self {
            found: true,
            player: Actor {
                name: "Traveler".to_string(),
                location: Some("Town Square".to_string()),
                hp: 100,
                alive: true,
                role: "player".to_string(),
                ..default()
            },
            current_location: Location {
                name: "Town Square".to_string(),
                description: "Offline Bevy shell. Start the Python server to sync real AITown3 state."
                    .to_string(),
                ..default()
            },
            adjacent: vec!["Clinic".to_string(), "Forest Path".to_string()],
            inventory: Vec::new(),
            inventory_detail: Vec::new(),
            containers: Vec::new(),
            person_items: HashMap::new(),
            people_here: vec![Actor {
                name: "Mira".to_string(),
                location: Some("Town Square".to_string()),
                hp: 100,
                alive: true,
                role: "npc".to_string(),
                ..default()
            }],
            items_here: vec![Thing {
                name: "Old key".to_string(),
                portable: true,
                description: "A demo item".to_string(),
                ..default()
            }],
            use_on_by_target: HashMap::new(),
            use_labels: HashMap::new(),
            characters: Vec::new(),
            simulation: Simulation::default(),
            world: WorldView::default(),
            online: false,
            revision: 0,
        }
    }

    /// Where the server last put the player (world cell).
    pub fn player_cell(&self) -> Option<IVec2> {
        self.world
            .persons
            .iter()
            .find(|p| p.name == self.player.name)
            .and_then(Actor::cell)
    }

    pub fn region(&self, name: &str) -> Option<&RegionView> {
        self.world.regions.iter().find(|r| r.name == name)
    }

    pub fn held_items(&self) -> Vec<String> {
        let mut out: Vec<String> = Vec::new();
        for item in self.inventory.iter().chain(self.player.held_items.iter()) {
            if !item.is_empty() && !out.contains(item) {
                out.push(item.clone());
            }
        }
        out
    }


    pub fn person_here(&self, name: &str) -> Option<&Actor> {
        self.people_here.iter().find(|p| p.name == name)
    }

    pub fn character(&self, name: &str) -> Option<&Actor> {
        self.characters.iter().find(|p| p.name == name)
    }

    pub fn activity(&self, name: &str) -> Option<&NpcActivity> {
        self.simulation.npc_activity.iter().find(|a| a.name == name)
    }

    pub fn container(&self, name: &str) -> Option<&ContainerInfo> {
        self.containers.iter().find(|c| c.name == name)
    }

    /// The player's things with details; names the detail list lacks still show up.
    pub fn bag(&self) -> Vec<ItemInfo> {
        let mut out = self.inventory_detail.clone();
        for name in self.held_items() {
            if !out.iter().any(|i| i.name == name) {
                out.push(ItemInfo { name, ..default() });
            }
        }
        out
    }

    pub fn recommended_tools(&self, target: &str) -> &[String] {
        self.use_on_by_target
            .get(target)
            .map(Vec::as_slice)
            .unwrap_or(&[])
    }

    /// What using `tool` on `target` is called, if the world says (otherwise the menu says "Use X on Y").
    pub fn use_label(&self, target: &str, tool: &str) -> Option<&str> {
        self.use_labels
            .get(target)
            .and_then(|by_tool| by_tool.get(tool))
            .map(String::as_str)
            .filter(|label| !label.is_empty())
    }
}

impl From<PlayState> for WorldSnapshot {
    fn from(state: PlayState) -> Self {
        if !state.found {
            let mut offline = WorldSnapshot::offline();
            offline.found = false;
            offline.online = true;
            offline.current_location.description = state.message.unwrap_or_else(|| {
                "Server reachable, but no player exists. Load a template world.".to_string()
            });
            return offline;
        }

        let here = state.here.unwrap_or_default();
        let player = state.player.unwrap_or_default();
        let current_location = state.current_location.unwrap_or_else(|| Location {
            name: player
                .location
                .clone()
                .unwrap_or_else(|| "Unknown location".to_string()),
            ..default()
        });
        let mut use_on_by_target = HashMap::new();
        let mut use_labels = HashMap::new();
        if let Some(map) = state.use_on_by_target.as_object() {
            for (target, entry) in map {
                if let Some(labels) = entry.get("label_by_tool").and_then(Value::as_object) {
                    let labels: HashMap<String, String> = labels
                        .iter()
                        .filter_map(|(tool, label)| label.as_str().map(|l| (tool.clone(), l.to_string())))
                        .collect();
                    if !labels.is_empty() {
                        use_labels.insert(target.clone(), labels);
                    }
                }
                let tools = entry
                    .get("tools")
                    .and_then(Value::as_array)
                    .map(|tools| {
                        tools
                            .iter()
                            .filter_map(Value::as_str)
                            .map(str::to_string)
                            .collect::<Vec<_>>()
                    })
                    .unwrap_or_default();
                use_on_by_target.insert(target.clone(), tools);
            }
        }
        let player_name = player.name.clone();

        Self {
            found: true,
            player,
            current_location,
            adjacent: state.adjacent.unwrap_or_default(),
            inventory: state.inventory.unwrap_or_default(),
            inventory_detail: state.inventory_detail.unwrap_or_default(),
            containers: state.containers.unwrap_or_default(),
            person_items: state.person_items.unwrap_or_default(),
            people_here: here
                .persons
                .into_iter()
                .filter(|p| p.name != player_name)
                .collect(),
            items_here: here
                .items
                .into_iter()
                .chain(here.interactables)
                .collect::<Vec<_>>(),
            use_on_by_target,
            use_labels,
            characters: state.characters.unwrap_or_default(),
            simulation: state.simulation.unwrap_or_default(),
            world: state.world.unwrap_or_default(),
            online: true,
            revision: 0,
        }
    }
}

#[derive(Deserialize)]
struct PlayState {
    #[serde(default)]
    found: bool,
    #[serde(default)]
    message: Option<String>,
    #[serde(default)]
    player: Option<Actor>,
    #[serde(default)]
    current_location: Option<Location>,
    #[serde(default)]
    adjacent: Option<Vec<String>>,
    #[serde(default)]
    here: Option<Here>,
    #[serde(default)]
    inventory: Option<Vec<String>>,
    #[serde(default)]
    inventory_detail: Option<Vec<ItemInfo>>,
    #[serde(default)]
    containers: Option<Vec<ContainerInfo>>,
    #[serde(default)]
    person_items: Option<HashMap<String, Vec<ItemInfo>>>,
    #[serde(default)]
    use_on_by_target: Value,
    #[serde(default)]
    characters: Option<Vec<Actor>>,
    #[serde(default)]
    simulation: Option<Simulation>,
    #[serde(default)]
    world: Option<WorldView>,
}

#[derive(Deserialize, Clone, Default)]
pub struct WorldView {
    #[serde(default)]
    pub width: i32,
    #[serde(default)]
    pub height: i32,
    #[serde(default)]
    pub regions: Vec<RegionView>,
    /// Everything on the ground; x / y are world cells.
    #[serde(default)]
    pub items: Vec<Thing>,
    #[serde(default)]
    pub persons: Vec<Actor>,
    /// The whole terrain, one string per row of world cells: '.' outdoor ground, ',' indoor
    /// floor, '+' doorway, '#' wall, '%' fence / hedge, '~' water, ' ' wilderness.
    #[serde(default)]
    pub tiles: Vec<String>,
    /// Ground decoration, same size as `tiles`: '=' dirt path, 'c' cobbles, 'p' planks,
    /// 'w' wheat, 'v' vegetables, 'f' flowers, 'g' gravel, 's' stall ground, ' ' none.
    #[serde(default)]
    pub decor: Vec<String>,
    /// The world has the artist's tiles (drawn in Tiled; `GET /api/art`); fetched again when it changes.
    #[serde(default)]
    pub art_version: String,
    /// The player is on a murder case that is still open: people's menus offer "Accuse of the murder".
    #[serde(default)]
    pub can_accuse: bool,
}

impl WorldView {
    /// The place a world cell belongs to (walls, fences and wilderness belong to none).
    pub fn region_at(&self, cell: IVec2) -> Option<&RegionView> {
        self.regions.iter().find(|r| r.contains(cell))
    }
}

#[derive(Deserialize, Clone, Default)]
pub struct RegionView {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default)]
    pub x: i32,
    #[serde(default)]
    pub y: i32,
    #[serde(default)]
    pub w: i32,
    #[serde(default)]
    pub h: i32,
    /// This place's own ground inside the bounding area: one string per row, '#' = ground
    /// (empty = the whole rectangle). Walls and buildings nested inside are not part of it.
    #[serde(default)]
    pub rows: Vec<String>,
    #[serde(default, deserialize_with = "lenient_string")]
    pub description: String,
    /// A room inside a building (walls around it, entered through a doorway).
    #[serde(default)]
    pub indoor: bool,
    /// The outdoor place an indoor room's building stands in.
    #[serde(default, deserialize_with = "lenient_string")]
    pub parent: String,
    /// The faction that holds this place (empty = nobody does).
    #[serde(default, deserialize_with = "lenient_string")]
    pub controlled_by: String,
    /// A cell in the middle of this place's ground (label / where to walk to).
    #[serde(default)]
    pub cx: Option<i32>,
    #[serde(default)]
    pub cy: Option<i32>,
}

impl RegionView {
    /// On this region's ground (inside its shape, not just its bounding rectangle).
    pub fn contains(&self, cell: IVec2) -> bool {
        let inside = cell.x >= self.x && cell.x < self.x + self.w && cell.y >= self.y && cell.y < self.y + self.h;
        if !inside || self.rows.is_empty() {
            return inside;
        }
        self.rows
            .get((cell.y - self.y) as usize)
            .and_then(|row| row.as_bytes().get((cell.x - self.x) as usize))
            .is_some_and(|c| *c == b'#')
    }

    pub fn center(&self) -> IVec2 {
        match (self.cx, self.cy) {
            (Some(x), Some(y)) => IVec2::new(x, y),
            _ => IVec2::new(self.x + self.w / 2, self.y + self.h / 2),
        }
    }
}

#[derive(Deserialize, Clone, Default)]
pub struct Actor {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default)]
    pub location: Option<String>,
    #[serde(default, deserialize_with = "lenient_i32")]
    pub hp: i32,
    #[serde(default)]
    pub alive: bool,
    #[serde(default, deserialize_with = "lenient_string")]
    pub role: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub mood: String,
    #[serde(default, deserialize_with = "lenient_string")]
    #[allow(dead_code)] // shown in the People profile from the server's own fields, not from here
    pub personality: String,
    #[serde(default, deserialize_with = "lenient_vec")]
    pub held_items: Vec<String>,
    #[serde(default, deserialize_with = "lenient_i32")]
    pub coins: i32,
    /// Debug: NPCs don't see this person (the player, from the Debug menu).
    #[serde(default)]
    pub invisible: bool,
    /// Buys and sells things (Trade in their menu).
    #[serde(default)]
    pub trader: bool,
    /// World cell (seamless world).
    #[serde(default)]
    pub x: Option<i32>,
    #[serde(default)]
    pub y: Option<i32>,
    /// Why this person treats the player as an enemy ("" = they don't).
    #[serde(default, deserialize_with = "lenient_string")]
    pub hostile: String,
    /// Hunger / thirst / disease; None when the world has no survival rules.
    #[serde(default)]
    pub survival: Option<Survival>,
}

#[derive(Deserialize, Clone, Default)]
pub struct Survival {
    #[serde(default)]
    pub satiety: f32,
    #[serde(default = "hundred")]
    pub satiety_max: f32,
    #[serde(default, deserialize_with = "lenient_string")]
    pub satiety_level: String,
    #[serde(default)]
    pub hydration: f32,
    #[serde(default = "hundred")]
    pub hydration_max: f32,
    #[serde(default, deserialize_with = "lenient_string")]
    pub hydration_level: String,
    #[serde(default, deserialize_with = "lenient_i32")]
    pub max_hp: i32,
    #[serde(default, deserialize_with = "lenient_string")]
    pub disease: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub disease_label: String,
    #[serde(default)]
    pub disease_severity: f32,
    #[serde(default)]
    pub status: Vec<StatusBadge>,
}

#[derive(Deserialize, Clone, Default)]
pub struct StatusBadge {
    #[serde(default, deserialize_with = "lenient_string")]
    pub label: String,
    /// "warn" | "danger"
    #[serde(default, deserialize_with = "lenient_string")]
    pub level: String,
}

fn hundred() -> f32 {
    100.0
}

impl Actor {
    pub fn cell(&self) -> Option<IVec2> {
        Some(IVec2::new(self.x?, self.y?))
    }

    pub fn max_hp(&self) -> i32 {
        self.survival
            .as_ref()
            .map(|s| s.max_hp)
            .filter(|m| *m > 0)
            .unwrap_or(100)
            .max(self.hp)
    }

    /// "Hungry, Food Poisoning" style summary of active status effects.
    pub fn status_line(&self) -> String {
        self.survival
            .as_ref()
            .map(|s| s.status.iter().map(|b| b.label.clone()).collect::<Vec<_>>().join(", "))
            .unwrap_or_default()
    }

    /// " food 40 water 70 Dysentery(55)" for the debug panel.
    pub fn survival_debug(&self) -> String {
        match &self.survival {
            Some(sv) => {
                let disease = if sv.disease.is_empty() {
                    String::new()
                } else {
                    format!(" {}({:.0})", sv.disease_label, sv.disease_severity)
                };
                format!(" food {:.0} water {:.0}{disease}", sv.satiety, sv.hydration)
            }
            None => String::new(),
        }
    }
}

#[derive(Deserialize, Clone, Default)]
pub struct Thing {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub item_kind: String,
    #[serde(default)]
    pub locked: bool,
    #[serde(default = "default_true")]
    pub portable: bool,
    #[serde(default, deserialize_with = "lenient_string")]
    pub description: String,
    /// Grid cell of the top-left corner in the current zone (None = not placed).
    #[serde(default)]
    pub x: Option<i32>,
    #[serde(default)]
    pub y: Option<i32>,
    #[serde(default = "one")]
    pub w: i32,
    #[serde(default = "one")]
    pub h: i32,
    /// Fixed actions this object offers (server tells whether each is doable right now).
    #[serde(default)]
    pub actions: Vec<ThingAction>,
    /// A construction site's missing materials ("3 log, 2 stone"; "" = none / not a site).
    #[serde(default, deserialize_with = "lenient_string")]
    pub needs: String,
    /// A gathering spot's remaining supply (it regrows in fractions; shown whole).
    #[serde(default, deserialize_with = "lenient_opt_i32")]
    pub stock: Option<i32>,
    /// Whose it is ("" = nobody's: finders keepers). Taking someone else's is stealing.
    #[serde(default, deserialize_with = "lenient_string")]
    pub owner: String,
    /// A chest / box: things can be put in and taken out (opens the container panel).
    #[serde(default)]
    pub container: bool,
    /// Something is written on it that the player has not read yet.
    #[serde(default)]
    pub unread: bool,
    /// What is written on it, once read ("" = nothing, or not read yet).
    #[serde(default, deserialize_with = "lenient_string")]
    pub writing: String,
}

/// One carried or stored item (bag, chest, someone's pockets).
#[derive(Deserialize, Clone, Default, Debug, PartialEq)]
pub struct ItemInfo {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub item_kind: String,
    /// Content archetype (picks its icon in the bag grid).
    #[serde(default, deserialize_with = "lenient_string")]
    pub archetype: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub description: String,
    #[serde(default, deserialize_with = "lenient_i32")]
    pub value: i32,
    /// Whose it is ("" = nobody's). Taking someone else's is stealing.
    #[serde(default, deserialize_with = "lenient_string")]
    pub owner: String,
    /// A trader's goods: for sale at this price.
    #[serde(default)]
    pub for_sale: bool,
    #[serde(default, deserialize_with = "lenient_i32")]
    pub price: i32,
    /// Taking it (out of a chest / off a body) is stealing - decided by the server's rules.
    #[serde(default)]
    pub stealing: bool,
    /// What the rules say before you take it ("taking it is stealing", "then Tom would turn hostile (...)").
    #[serde(default, deserialize_with = "lenient_vec")]
    pub forecast: Vec<String>,
    /// What eating / drinking it does (survival worlds).
    #[serde(default)]
    pub satiety: Option<f32>,
    #[serde(default)]
    pub hydration: Option<f32>,
    #[serde(default)]
    pub risk: Option<f32>,
    #[serde(default)]
    pub cure_power: Option<f32>,
    /// A stack (cash): how many are in this one node. Missing / 0 = one thing.
    #[serde(default, deserialize_with = "lenient_i32")]
    pub count: i32,
    /// Something is written on it that the player has not read yet.
    #[serde(default)]
    pub unread: bool,
    /// What is written on it, once read ("" = nothing, or not read yet).
    #[serde(default, deserialize_with = "lenient_string")]
    pub writing: String,
}

impl ItemInfo {
    /// How many things this entry is (a stack of cash is one entry with a count).
    pub fn units(&self) -> usize {
        self.count.max(1) as usize
    }

    /// How it is used up, if it can be (the server's use_item takes only these: food, drink,
    /// medicine; never money, tools or materials).
    pub fn consume_verb(&self) -> Option<&'static str> {
        let pos = |v: Option<f32>| v.is_some_and(|x| x > 0.0);
        let kind = self.item_kind.to_ascii_lowercase();
        if pos(self.cure_power) || ["potion", "medicine"].contains(&kind.as_str()) || self.name.to_ascii_lowercase().starts_with("potion") {
            Some("Take")
        } else if pos(self.satiety) || ["food", "meal", "cooked"].contains(&kind.as_str()) {
            Some("Eat")
        } else if pos(self.hydration) || ["water", "drink"].contains(&kind.as_str()) {
            Some("Drink")
        } else {
            None
        }
    }

    /// "Food +22  Water +5  Risk 35%".
    pub fn effect_summary(&self) -> String {
        let mut parts = Vec::new();
        if let Some(v) = self.satiety.filter(|v| *v > 0.0) {
            parts.push(format!("Food +{v:.0}"));
        }
        if let Some(v) = self.hydration.filter(|v| *v > 0.0) {
            parts.push(format!("Water +{v:.0}"));
        }
        if let Some(v) = self.cure_power.filter(|v| *v > 0.0) {
            parts.push(format!("Cure {v:.0}"));
        }
        if let Some(v) = self.risk.filter(|v| *v > 0.0) {
            parts.push(format!("Risk {:.0}%", v * 100.0));
        }
        parts.join("  ")
    }
}

/// A container here and what is in it.
#[derive(Deserialize, Clone, Default, Debug)]
pub struct ContainerInfo {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default)]
    pub locked: bool,
    #[serde(default, deserialize_with = "lenient_string")]
    pub owner: String,
    #[serde(default)]
    pub items: Vec<ItemInfo>,
}

#[derive(Deserialize, Clone, Default)]
pub struct ThingAction {
    #[serde(default, deserialize_with = "lenient_string")]
    pub id: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub label: String,
    #[serde(default)]
    pub available: bool,
    #[serde(default, deserialize_with = "lenient_string")]
    pub reason: String,
}

impl Thing {
    /// Verb for consuming it, or None when it isn't food / drink / medicine.
    pub fn cell(&self) -> Option<IVec2> {
        Some(IVec2::new(self.x?, self.y?))
    }

    pub fn footprint(&self) -> IVec2 {
        IVec2::new(self.w.max(1), self.h.max(1))
    }

    pub fn is_door(&self) -> bool {
        self.item_kind.eq_ignore_ascii_case("door")
    }

    pub fn is_fixture(&self) -> bool {
        self.is_door() || !self.portable
    }

    pub fn can_pick_up(&self) -> bool {
        self.portable && !self.locked && !self.is_fixture()
    }
}

#[derive(Deserialize, Clone, Default)]
pub struct Location {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub description: String,
}

#[derive(Deserialize, Clone, Default)]
struct Here {
    #[serde(default)]
    persons: Vec<Actor>,
    #[serde(default)]
    items: Vec<Thing>,
    #[serde(default)]
    interactables: Vec<Thing>,
}

#[derive(Deserialize, Clone, Default)]
pub struct Simulation {
    #[serde(default)]
    pub tick: u64,
    /// Server simulation clock, in sim seconds.
    #[serde(default)]
    pub sim_time: f32,
    #[serde(default)]
    pub running: bool,
    #[serde(default)]
    pub interval_seconds: f32,
    #[serde(default)]
    pub sim_dt: f32,
    /// Why the world clock is stopped ("talking with Big Ma"); empty = time runs.
    #[serde(default, deserialize_with = "lenient_string")]
    pub held: String,
    #[serde(default)]
    pub clock: Clock,
    #[serde(default)]
    pub npc_activity: Vec<NpcActivity>,
    /// World announcements, newest first.
    #[serde(default)]
    pub chronicle: Vec<ChronicleEntry>,
    /// Recent conversations, oldest first (played back as speech bubbles).
    #[serde(default)]
    pub conversations: Vec<Conversation>,
    /// Recent mutters (NPCs talking to themselves on the road), oldest first.
    #[serde(default)]
    pub mutters: Vec<Mutter>,
}

#[derive(Deserialize, Clone, Default)]
pub struct Mutter {
    #[serde(default, deserialize_with = "lenient_string")]
    pub id: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub who: String,
    /// Empty: just the mood icon.
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
    /// Mood icon key (happy, angry, sad, scared, tired, love, surprised, thinking, hurt, secret).
    #[serde(default, deserialize_with = "lenient_string")]
    pub icon: String,
    /// "action": what they say as they start doing something; "" = a mutter to themselves.
    #[serde(default, deserialize_with = "lenient_string")]
    pub kind: String,
    /// Something that matters (a clue slipping out); `overheard` when the player was close enough.
    #[serde(default)]
    pub important: bool,
    #[serde(default)]
    pub overheard: bool,
}

#[derive(Deserialize, Clone, Default)]
pub struct Conversation {
    #[serde(default, deserialize_with = "lenient_string")]
    pub id: String,
    /// The two people talking (both stand still until it has been said).
    #[serde(default, deserialize_with = "lenient_string")]
    pub a: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub b: String,
    #[serde(default)]
    pub lines: Vec<ConversationLine>,
}

#[derive(Deserialize, Clone, Default)]
pub struct ConversationLine {
    #[serde(default, deserialize_with = "lenient_string")]
    pub speaker: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
    /// What it is about, for the chat box.
    #[serde(default, deserialize_with = "lenient_string")]
    pub topic: String,
    /// What the line was made from.
    #[serde(default)]
    pub sources: Vec<Source>,
}

#[derive(Deserialize, Clone, Default)]
pub struct ChronicleEntry {
    #[serde(default, deserialize_with = "lenient_string")]
    pub clock: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct Clock {
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
    #[serde(default)]
    pub hour: f32,
    #[serde(default)]
    pub day: u32,
    #[serde(default, deserialize_with = "lenient_string")]
    pub phase_label: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct NpcActivity {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub status: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub pending_action: String,
    #[serde(default, deserialize_with = "lenient_vec")]
    pub pending_args: Vec<String>,
    /// Sim time the pending action will complete on the server.
    #[serde(default)]
    pub pending_completes_at: Option<f32>,
    /// World cells the NPC walks before the action happens (start included).
    #[serde(default)]
    pub pending_path: Option<Vec<[i32; 2]>>,
    /// Sim time the pending action started, and how much of it is walking (sim seconds).
    #[serde(default)]
    pub pending_started_at: Option<f32>,
    #[serde(default)]
    pub pending_walk_seconds: Option<f32>,
    /// Plan progress: step `plan_step` of `plan_len`, that step in words, and what they are doing now.
    #[serde(default)]
    pub plan_step: usize,
    #[serde(default)]
    pub plan_len: usize,
    #[serde(default, deserialize_with = "lenient_string")]
    pub step_line: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub now_label: String,
    /// Their open request ("needs stone (3c)"), shown as a "!" over their head.
    #[serde(default, deserialize_with = "lenient_string")]
    pub request: String,
    /// A background NPC thinking with the LLM for a while (emergency / stuck).
    #[serde(default)]
    pub thinking_hard: bool,
    #[serde(default, deserialize_with = "lenient_string")]
    pub goal: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub target: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub reason: String,
    /// 持续状态（内容包 states/，如 asleep）；空 = 无
    #[serde(default, deserialize_with = "lenient_string")]
    pub state: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub state_label: String,
    /// What they are doing right now, in plain words (shown under the name).
    #[serde(default, deserialize_with = "lenient_string")]
    pub doing: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub trigger: String,
}

fn default_true() -> bool {
    true
}

fn value_to_string(value: Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::String(s) => s,
        other => other.to_string(),
    }
}

fn lenient_string<'de, D: serde::Deserializer<'de>>(de: D) -> Result<String, D::Error> {
    Ok(value_to_string(Value::deserialize(de)?))
}

fn lenient_i32<'de, D: serde::Deserializer<'de>>(de: D) -> Result<i32, D::Error> {
    Ok(Value::deserialize(de)?.as_f64().map(|v| v as i32).unwrap_or(0))
}

fn lenient_opt_i32<'de, D: serde::Deserializer<'de>>(de: D) -> Result<Option<i32>, D::Error> {
    Ok(Value::deserialize(de)?.as_f64().map(|v| v.floor() as i32))
}

fn lenient_vec<'de, D: serde::Deserializer<'de>>(de: D) -> Result<Vec<String>, D::Error> {
    Ok(match Value::deserialize(de)? {
        Value::Array(items) => items
            .into_iter()
            .map(value_to_string)
            .filter(|s| !s.is_empty())
            .collect(),
        _ => Vec::new(),
    })
}

pub fn trim_line(value: &str, max_chars: usize) -> String {
    let mut out = value.replace('\n', " ");
    if out.chars().count() > max_chars {
        out = out.chars().take(max_chars.saturating_sub(3)).collect::<String>();
        out.push_str("...");
    }
    out
}

fn http_json(
    base_url: &str,
    method: &str,
    path: &str,
    body: Option<String>,
) -> Result<Value, String> {
    let ServerAddr {
        host,
        port,
        host_port,
        full_path,
    } = ServerAddr::parse(base_url, path)?;
    let (host, host_port) = (host.as_str(), host_port.as_str());

    let mut stream = TcpStream::connect((host, port))
        .map_err(|err| format!("Could not connect to {host}:{port}: {err}"))?;
    let read_timeout = if method == "POST" { 90 } else { 15 };
    stream
        .set_read_timeout(Some(Duration::from_secs(read_timeout)))
        .map_err(|err| err.to_string())?;
    stream
        .set_write_timeout(Some(Duration::from_secs(5)))
        .map_err(|err| err.to_string())?;

    let body = body.unwrap_or_default();
    let request = if method == "POST" {
        format!(
            "POST {full_path} HTTP/1.1\r\nHost: {host_port}\r\nContent-Type: application/json\r\nAccept: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            body.len(),
            body
        )
    } else {
        format!(
            "GET {full_path} HTTP/1.1\r\nHost: {host_port}\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
        )
    };
    stream
        .write_all(request.as_bytes())
        .map_err(|err| err.to_string())?;

    let mut response = String::new();
    stream
        .read_to_string(&mut response)
        .map_err(|err| err.to_string())?;
    let (head, body) = response
        .split_once("\r\n\r\n")
        .ok_or_else(|| "Malformed HTTP response".to_string())?;
    if !head.starts_with("HTTP/1.1 200") && !head.starts_with("HTTP/1.0 200") {
        let status = head.lines().next().unwrap_or("HTTP error");
        let detail = serde_json::from_str::<Value>(body)
            .ok()
            .and_then(|v| v.get("detail").and_then(Value::as_str).map(str::to_string))
            .unwrap_or_default();
        if detail.contains("7687") {
            return Err(
                "Server cannot reach Neo4j (localhost:7687). Start Neo4j, then press R.".to_string(),
            );
        }
        if detail.is_empty() {
            return Err(status.to_string());
        }
        return Err(format!("{status}: {}", trim_line(&detail, 160)));
    }
    serde_json::from_str(body).map_err(|err| format!("Invalid JSON response: {err}"))
}

struct ServerAddr {
    host: String,
    port: u16,
    host_port: String,
    full_path: String,
}

impl ServerAddr {
    fn parse(base_url: &str, path: &str) -> Result<Self, String> {
        let base = base_url
            .strip_prefix("http://")
            .ok_or_else(|| "Only http:// servers are supported in this minimal client".to_string())?;
        let (host_port, prefix) = base.split_once('/').unwrap_or((base, ""));
        let (host, port) = host_port
            .split_once(':')
            .map(|(h, p)| (h, p.parse::<u16>().unwrap_or(80)))
            .unwrap_or((host_port, 80));
        let full_path = if prefix.is_empty() {
            path.to_string()
        } else {
            format!("/{prefix}{path}")
        };
        Ok(Self {
            host: host.to_string(),
            port,
            host_port: host_port.to_string(),
            full_path,
        })
    }
}

// ---------------------------------------------------------------------------
// Server push: `/api/stream` (Server-Sent Events)
// ---------------------------------------------------------------------------

/// Keeps one SSE connection open on its own thread, reconnecting with backoff.
/// Every `event: state` frame becomes a normal `NetResponse::State`, so the rest of
/// the client handles pushed and polled state the same way.
fn spawn_state_stream(server: String, tx: Sender<NetResponse>, streaming: Arc<AtomicBool>) {
    thread::spawn(move || {
        let mut backoff = Duration::from_secs(1);
        loop {
            let started = Instant::now();
            let receiver_gone = read_state_stream(&server, &tx, &streaming).is_err();
            streaming.store(false, Ordering::Relaxed);
            if receiver_gone {
                break;
            }
            if started.elapsed() > Duration::from_secs(10) {
                backoff = Duration::from_secs(1);
            }
            thread::sleep(backoff);
            backoff = (backoff * 2).min(STREAM_MAX_BACKOFF);
        }
    });
}

/// Returns `Err(())` only when the app side hung up; connection problems return `Ok(())`
/// so the caller reconnects.
fn read_state_stream(
    server: &str,
    tx: &Sender<NetResponse>,
    streaming: &AtomicBool,
) -> Result<(), ()> {
    let Ok(addr) = ServerAddr::parse(server, "/api/stream") else {
        return Ok(());
    };
    let Ok(mut stream) = TcpStream::connect((addr.host.as_str(), addr.port)) else {
        return Ok(());
    };
    let _ = stream.set_read_timeout(Some(STREAM_READ_TIMEOUT));
    let request = format!(
        "GET {} HTTP/1.1\r\nHost: {}\r\nAccept: text/event-stream\r\nCache-Control: no-cache\r\n\r\n",
        addr.full_path, addr.host_port
    );
    if stream.write_all(request.as_bytes()).is_err() {
        return Ok(());
    }

    let mut reader = BufReader::new(stream);
    let mut line = String::new();
    if reader.read_line(&mut line).is_err() || !line.contains(" 200") {
        return Ok(());
    }
    let mut chunked = false;
    loop {
        line.clear();
        if reader.read_line(&mut line).unwrap_or(0) == 0 {
            return Ok(());
        }
        let header = line.trim();
        if header.is_empty() {
            break;
        }
        if header.eq_ignore_ascii_case("transfer-encoding: chunked") {
            chunked = true;
        }
    }
    streaming.store(true, Ordering::Relaxed);

    let mut events = SseBuffer::default();
    loop {
        let Some(bytes) = next_body_bytes(&mut reader, chunked) else {
            return Ok(());
        };
        for data in events.push(&bytes) {
            // A frame we can't read is reported (shown as the offline reason), not dropped:
            // polling is paused while the stream is up, so silence would look like "offline".
            let response = match serde_json::from_str::<PlayState>(&data) {
                Ok(state) => NetResponse::State(Ok(state)),
                Err(err) => NetResponse::State(Err(format!("Bad state from server: {err}"))),
            };
            if tx.send(response).is_err() {
                return Err(());
            }
        }
    }
}

/// Next piece of the response body, de-chunked. `None` = connection over.
fn next_body_bytes(reader: &mut BufReader<TcpStream>, chunked: bool) -> Option<Vec<u8>> {
    if !chunked {
        let buf = reader.fill_buf().ok()?;
        if buf.is_empty() {
            return None;
        }
        let out = buf.to_vec();
        reader.consume(out.len());
        return Some(out);
    }
    let mut size_line = String::new();
    if reader.read_line(&mut size_line).ok()? == 0 {
        return None;
    }
    let size_hex = size_line.trim().split(';').next().unwrap_or("");
    let size = usize::from_str_radix(size_hex, 16).ok()?;
    if size == 0 {
        return None;
    }
    let mut out = vec![0u8; size];
    reader.read_exact(&mut out).ok()?;
    let mut crlf = [0u8; 2];
    reader.read_exact(&mut crlf).ok()?;
    Some(out)
}

/// Splits an SSE byte stream into the `data` payloads of `event: state` frames.
#[derive(Default)]
struct SseBuffer {
    pending: Vec<u8>,
}

impl SseBuffer {
    fn push(&mut self, bytes: &[u8]) -> Vec<String> {
        self.pending.extend(bytes.iter().filter(|&&b| b != b'\r'));
        let mut out = Vec::new();
        while let Some(end) = self.pending.windows(2).position(|w| w == b"\n\n") {
            let frame: Vec<u8> = self.pending.drain(..end + 2).collect();
            let frame = String::from_utf8_lossy(&frame);
            let mut event = "message";
            let mut data: Vec<&str> = Vec::new();
            for line in frame.lines() {
                if let Some(v) = line.strip_prefix("event:") {
                    event = v.trim();
                } else if let Some(v) = line.strip_prefix("data:") {
                    data.push(v.strip_prefix(' ').unwrap_or(v));
                }
            }
            if event == "state" && !data.is_empty() {
                out.push(data.join("\n"));
            }
        }
        out
    }
}

// ---------------------------------------------------------------------------
// Simulation clock (maps server sim seconds to local wall time)
// ---------------------------------------------------------------------------

/// Tracks the server's sim clock between state updates so animations can be timed
/// to finish when the server-side action does.
#[derive(Resource)]
pub struct SimClock {
    sim_time: f32,
    at: Instant,
    running: bool,
    /// Real seconds per sim second, smoothed over recent updates.
    wall_per_sim: f32,
}

impl Default for SimClock {
    fn default() -> Self {
        Self {
            sim_time: 0.0,
            at: Instant::now(),
            running: false,
            wall_per_sim: 1.0,
        }
    }
}

impl SimClock {
    pub fn observe(&mut self, sim: &Simulation) {
        let now = Instant::now();
        let advanced = sim.sim_time - self.sim_time;
        // Time stopped on the server (a chat with the player, a choice): don't extrapolate.
        let running = sim.running && sim.held.is_empty();
        if self.running && running && advanced > 0.0 {
            let measured = now.duration_since(self.at).as_secs_f32() / advanced;
            self.wall_per_sim = (0.7 * self.wall_per_sim + 0.3 * measured).clamp(0.02, 20.0);
        } else if running && !self.running && sim.sim_dt > 0.0 && sim.interval_seconds > 0.0 {
            // Fresh start: the configured pace is the best first guess.
            self.wall_per_sim = sim.interval_seconds / sim.sim_dt;
        }
        if advanced != 0.0 || running != self.running {
            self.sim_time = sim.sim_time;
            self.at = now;
        }
        self.running = running;
    }

    /// Estimated current server sim time (extrapolated while running).
    pub fn now(&self) -> f32 {
        if !self.running {
            return self.sim_time;
        }
        let elapsed = self.at.elapsed().as_secs_f32() / self.wall_per_sim.max(1e-3);
        self.sim_time + elapsed
    }

}

// ---------------------------------------------------------------------------
// Player position reports (seamless world)
// ---------------------------------------------------------------------------

/// One thread, latest position wins: queued reports collapse to the newest cell.
fn spawn_position_reporter(server: String) -> Sender<IVec2> {
    let (tx, rx) = mpsc::channel::<IVec2>();
    thread::spawn(move || {
        while let Ok(mut cell) = rx.recv() {
            while let Ok(newer) = rx.try_recv() {
                cell = newer;
            }
            let body = json!({ "x": cell.x, "y": cell.y }).to_string();
            let _ = http_json(&server, "POST", "/api/player/position", Some(body));
        }
    });
    tx
}

impl SimClock {
    /// Real seconds one sim second takes right now (1.0 until measured).
    pub fn wall_per_sim(&self) -> f32 {
        self.wall_per_sim
    }

    /// Server time is moving (simulation on and not held for a chat or a choice).
    pub fn ticking(&self) -> bool {
        self.running
    }
}

#[cfg(test)]
mod tests {
    use super::SseBuffer;

    #[test]
    fn sse_frames_split_across_reads() {
        let mut buf = SseBuffer::default();
        assert!(buf.push(b": connected\n\nevent: state\ndata: {\"a\"").is_empty());
        let out = buf.push(b":1}\n\n: keepalive\n\nevent: state\r\ndata: 2\r\n\r\n");
        assert_eq!(out, vec!["{\"a\":1}".to_string(), "2".to_string()]);
    }

    #[test]
    fn a_deal_shows_under_the_line_now_and_in_the_log() {
        let lines = serde_json::json!([{"speaker": "Mia", "text": "Yes", "deals": ["New commission\nMia will meet Bo at Kitchen"]}]);
        let want = vec![
            ("Mia".to_string(), "Yes".to_string()),
            (crate::ui::DEAL.to_string(), "New commission\nMia will meet Bo at Kitchen".to_string()),
        ];
        let now = super::ActionResult::from_json("talk", &serde_json::json!({"dialogue": {"lines": lines}}));
        assert_eq!(now.lines, want);
        let log = super::chat_log_lines(&serde_json::json!({"conversations": [{"clock": "Day 1", "lines": lines}]}));
        assert_eq!(log[1..], want);
    }

    #[test]
    fn other_events_are_ignored() {
        let mut buf = SseBuffer::default();
        assert!(buf.push(b"event: ping\ndata: x\n\n").is_empty());
    }
}


/// One save file (what the Save / Load menu shows).
#[derive(Deserialize, Clone, Default)]
pub struct SaveInfo {
    #[serde(default, deserialize_with = "lenient_string")]
    pub slot: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub saved_at: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub clock: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub player: String,
}

/// GET /api/relations (the Relations menu): each card is what `who` makes of the player.
#[derive(Deserialize, Clone, Default)]
pub struct RelationsData {
    /// Everyone alive but the player (the Relations cards), people you know first.
    #[serde(default)]
    pub cards: Vec<PersonCard>,
}

/// One person on the Relations cards.
#[derive(Deserialize, Clone, Default)]
pub struct PersonCard {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub work: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub mood: String,
    #[serde(default)]
    pub trader: bool,
    #[serde(default, deserialize_with = "lenient_string")]
    pub at: String,
    /// Who you are to them (None: they have not dealt with you).
    #[serde(default)]
    pub to_you: Option<DossierCard>,
}

/// GET /api/circles (Debug, Circles): who has grown into a circle through what they told each other.
#[derive(Deserialize, Clone, Default, Debug)]
#[serde(default)]
pub struct CirclesData {
    pub circles: Vec<CircleInfo>,
    /// Close to each other, but without enough that is only theirs.
    pub almost: Vec<CircleInfo>,
    /// The closest pairs, closest first.
    pub pairs: Vec<ClosePair>,
    pub people: usize,
    /// How many things somebody has told somebody.
    pub shared: usize,
    /// How many times closer than usual counts as close; how many things of their own a circle needs.
    pub link: f64,
    pub own: usize,
}

#[derive(Deserialize, Clone, Default, Debug)]
#[serde(default)]
pub struct CircleInfo {
    pub members: Vec<String>,
    pub ours: Vec<CircleThing>,
}

#[derive(Deserialize, Clone, Default, Debug)]
#[serde(default)]
pub struct CircleThing {
    pub name: String,
    pub text: String,
    /// How many outside the circle know it too.
    pub outside: usize,
}

#[derive(Deserialize, Clone, Default, Debug)]
#[serde(default)]
pub struct ClosePair {
    pub a: String,
    pub b: String,
    /// How many times closer than usual `a` feels to `b`, and the other way round.
    pub ab: f64,
    pub ba: f64,
    pub linked: bool,
}

/// GET /api/factions (the Factions menu).
#[derive(Deserialize, Clone, Default)]
pub struct FactionsData {
    #[serde(default)]
    pub factions: Vec<FactionInfo>,
    /// Recent faction events, newest first.
    #[serde(default)]
    pub chronicle: Vec<FactionEvent>,
}

#[derive(Deserialize, Clone, Default)]
pub struct FactionInfo {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub kind: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub scale: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub goal: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub description: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub parent: String,
    /// The player belongs to it (directly, or through a smaller faction inside it).
    #[serde(default)]
    pub member: bool,
    /// Directly (so the player can leave it).
    #[serde(default)]
    pub direct: bool,
    #[serde(default, deserialize_with = "lenient_string")]
    pub role: String,
    #[serde(default)]
    pub join: Option<FactionJoin>,
    #[serde(default)]
    pub members: Vec<FactionMember>,
    /// Places it holds outright.
    #[serde(default)]
    pub controls: Vec<String>,
    /// Presence everywhere it has some: place -> strength.
    #[serde(default)]
    pub territory: HashMap<String, f64>,
    #[serde(default)]
    pub relations: Vec<FactionRelation>,
    #[serde(default)]
    pub events: Vec<FactionEvent>,
}

#[derive(Deserialize, Clone, Default)]
pub struct FactionJoin {
    #[serde(default, deserialize_with = "lenient_string")]
    pub policy: String,
    #[serde(default)]
    pub can_join: bool,
    #[serde(default, deserialize_with = "lenient_vec")]
    pub blockers: Vec<String>,
    #[serde(default, deserialize_with = "lenient_string")]
    pub trial_text: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct FactionMember {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub role: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct FactionRelation {
    #[serde(default, rename = "with", deserialize_with = "lenient_string")]
    pub other: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub stance: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct FactionEvent {
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
}

/// One template world (what the Worlds menu shows).
#[derive(Deserialize, Clone, Default)]
pub struct WorldInfo {
    #[serde(default, deserialize_with = "lenient_string")]
    pub id: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub title: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub premise: String,
}

/// One thing a line was made from (agent/sources.py).
#[derive(Deserialize, Serialize, Clone, Default, PartialEq, Debug)]
pub struct Source {
    /// fact, rumor, memory, lookup, or the kind of tag it was.
    #[serde(default, deserialize_with = "lenient_string")]
    pub kind: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
    /// Who told them (empty: they know it themselves).
    #[serde(default, deserialize_with = "lenient_string")]
    pub from: String,
    /// Came up in the line; else it was only at hand.
    #[serde(default)]
    pub used: bool,
}

/// The topic and sources of a line as a chat entry that goes right under it; none when there are none.
pub fn sources_line(topic: &str, sources: &[Source]) -> Option<(String, String)> {
    (!topic.is_empty() || !sources.is_empty())
        .then(|| (crate::ui::SOURCES.to_string(), serde_json::to_string(&(topic, sources)).unwrap_or_default()))
}

/// What [`sources_line`] packed.
pub fn read_sources(text: &str) -> (String, Vec<Source>) {
    serde_json::from_str(text).unwrap_or_default()
}

/// The deals made in this exchange, one entry each: a heading, then a term or a time per line.
fn deals_of(line: &Value) -> Vec<(String, String)> {
    let deals = line.get("deals").and_then(Value::as_array).into_iter().flatten();
    deals.filter_map(Value::as_str).map(|text| (crate::ui::DEAL.to_string(), text.to_string())).collect()
}

fn sources_of(line: &Value) -> Option<(String, String)> {
    let sources: Vec<Source> = line.get("sources").and_then(|s| Vec::deserialize(s).ok()).unwrap_or_default();
    let topic = line.get("topic").and_then(Value::as_str).unwrap_or("");
    sources_line(topic, &sources)
}

/// `/api/player/chat_log` → lines to show: a small grey "when, where" line, then what each one said.
fn chat_log_lines(value: &Value) -> Vec<(String, String)> {
    let mut out = Vec::new();
    let mut last_when: Option<String> = None;
    for convo in value.get("conversations").and_then(Value::as_array).into_iter().flatten() {
        let clock = convo.get("clock").and_then(Value::as_str).unwrap_or("");
        let place = convo.get("location").and_then(Value::as_str).unwrap_or("");
        let when = match (clock.is_empty(), place.is_empty()) {
            (false, false) => format!("{clock} · {place}"),
            (false, true) => clock.to_string(),
            (true, false) => place.to_string(),
            (true, true) => "earlier".to_string(),
        };
        // Each thing the player says is its own exchange on the server; one "when, where" line per sitting.
        if last_when.as_deref() != Some(when.as_str()) {
            out.push((crate::ui::ASIDE.to_string(), when.clone()));
            last_when = Some(when);
        }
        for line in convo.get("lines").and_then(Value::as_array).into_iter().flatten() {
            let speaker = line.get("speaker").and_then(Value::as_str).unwrap_or("");
            let text = line.get("text").and_then(Value::as_str).unwrap_or("").trim();
            if !text.is_empty() {
                out.push((speaker.to_string(), text.to_string()));
                out.extend(sources_of(line));
                out.extend(deals_of(line));
            }
        }
    }
    out
}

/// Percent-encode a query-string value (UTF-8, so Chinese searches work too).
pub fn url_encode(text: &str) -> String {
    let mut out = String::new();
    for b in text.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => out.push(b as char),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// What an NPC remembers and knows (NPC tab: Memories / Knows pages).
#[derive(Deserialize, Clone, Default)]
pub struct MindData {
    #[serde(default)]
    pub available: bool,
    #[serde(default)]
    pub total: usize,
    #[serde(default)]
    pub types: std::collections::BTreeMap<String, usize>,
    #[serde(default)]
    pub memories: Vec<MemoryView>,
    #[serde(default)]
    pub knows: KnowsView,
    #[serde(default)]
    pub profile: ProfileView,
    #[serde(default)]
    pub routine: RoutineView,
    #[serde(default)]
    pub agenda: AgendaView,
    #[serde(default)]
    pub planning: PlanningView,
}

/// The Plan tab: what they mean to do and what each thing waits for, plus their last decision.
#[derive(Deserialize, Clone, Default, Debug)]
pub struct PlanningView {
    /// The dependency tree in reading order; `depth` is the column it is drawn in.
    #[serde(default)]
    pub rows: Vec<PlanRow>,
    #[serde(default)]
    pub decision: DecisionView,
    #[serde(default, deserialize_with = "lenient_string")]
    pub error: String,
}

#[derive(Deserialize, Clone, Default, Debug)]
pub struct PlanRow {
    #[serde(default)]
    pub depth: usize,
    /// todo | leg | step | then | clue | promise | deal | term
    #[serde(default, deserialize_with = "lenient_string")]
    pub kind: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
    /// current | open | waiting | stuck | aside | done | moot
    #[serde(default, deserialize_with = "lenient_string")]
    pub state: String,
    #[serde(default)]
    pub notes: Vec<String>,
    /// Whose part this is, when it is someone else's ("" = their own).
    #[serde(default, deserialize_with = "lenient_string")]
    pub who: String,
}

#[derive(Deserialize, Clone, Default, Debug)]
pub struct DecisionView {
    /// "llm" or how the rules decided.
    #[serde(default, deserialize_with = "lenient_string")]
    pub mode: String,
    /// What made them stop and think.
    #[serde(default)]
    pub triggers: Vec<String>,
    #[serde(default)]
    pub options: Vec<DecisionOption>,
    /// Why no plan could be made ("" = there is one).
    #[serde(default, deserialize_with = "lenient_string")]
    pub error: String,
    /// What comes after the plan in hand, roughly.
    #[serde(default)]
    pub later: Vec<String>,
}

#[derive(Deserialize, Clone, Default, Debug)]
pub struct DecisionOption {
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub reason: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub source: String,
    #[serde(default)]
    pub picked: bool,
}

/// What they have to do and who owes whom: the to-do list (chores, promises, shifts) and what
/// others owe them.
#[derive(Deserialize, Clone, Default)]
pub struct AgendaView {
    #[serde(default)]
    pub todos: Vec<TodoView>,
    #[serde(default)]
    pub owed: Vec<String>,
    #[serde(default, deserialize_with = "lenient_string")]
    pub error: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct TodoView {
    /// chore | task | deliver | shift
    #[serde(default, deserialize_with = "lenient_string")]
    pub kind: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub detail: String,
    /// Who it was promised to ("" = their own work).
    #[serde(default, deserialize_with = "lenient_string")]
    pub r#for: String,
}

/// The character as written (persona fields) and how they are right now.
#[derive(Deserialize, Clone, Default)]
pub struct ProfileView {
    #[serde(default)]
    pub fields: Vec<ProfileField>,
    #[serde(default)]
    pub status: Vec<String>,
    /// What they carry, and what is theirs wherever it is.
    #[serde(default)]
    pub held: Vec<BelongingView>,
    #[serde(default)]
    pub owned: Vec<BelongingView>,
    /// "llm" (decides with the language model) | "routine" (background NPC) | "" (the player)
    #[serde(default, deserialize_with = "lenient_string")]
    pub brain: String,
}

#[derive(Deserialize, Clone, Default, Debug)]
pub struct BelongingView {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default)]
    pub count: usize,
    /// Name, kind and archetype: picks its icon, as in the bag.
    #[serde(default, deserialize_with = "lenient_string")]
    pub looks: String,
    /// Whose it is, or where it is now ("" = nothing to say).
    #[serde(default, deserialize_with = "lenient_string")]
    pub note: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct ProfileField {
    #[serde(default, deserialize_with = "lenient_string")]
    pub label: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub value: String,
}

/// Their day: each slot, which one is now, which once-a-day ones are done.
#[derive(Deserialize, Clone, Default)]
pub struct RoutineView {
    #[serde(default)]
    pub slots: Vec<RoutineSlotView>,
    /// A held state such as "Asleep" (empty when none).
    #[serde(default, deserialize_with = "lenient_string")]
    pub state: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct RoutineSlotView {
    #[serde(default, deserialize_with = "lenient_string")]
    pub hours: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub r#where: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub what: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub notes: String,
    #[serde(default)]
    pub now: bool,
    /// Something booked for another day ("Day 3"); empty for the daily routine and for today.
    #[serde(default, deserialize_with = "lenient_string")]
    pub day: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct MemoryView {
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
    #[serde(default, rename = "type", deserialize_with = "lenient_string")]
    pub kind: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub location: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub time: String,
}

/// One relationship dossier: what someone makes of another person.
#[derive(Deserialize, Clone, Default)]
pub struct DossierCard {
    #[serde(default, deserialize_with = "lenient_string")]
    pub who: String,
    /// Who the other person is to them, in their words ("her oldest friend", "a stranger").
    #[serde(default, deserialize_with = "lenient_string")]
    pub label: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub summary: String,
    #[serde(default)]
    pub key_events: Vec<DossierEvent>,
    #[serde(default, deserialize_with = "lenient_string")]
    pub counts: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub last: String,
    /// In someone's views: this card is about the player.
    #[serde(default)]
    pub is_player: bool,
    #[serde(default)]
    pub dead: bool,
}

#[derive(Deserialize, Clone, Default)]
pub struct DossierEvent {
    #[serde(default, deserialize_with = "lenient_string")]
    pub when: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct KnowsView {
    /// What they mean to do but can't yet, and what's missing ("I don't know how to make stew").
    #[serde(default)]
    pub stuck: Vec<StuckView>,
    /// Who people are to them ("Sage: an old friend - gave me berries").
    #[serde(default)]
    pub relations: Vec<String>,
    /// Their relationship notes, one card per person they have dealt with (most recent first).
    #[serde(default)]
    pub dossiers: Vec<DossierCard>,
    #[serde(default)]
    pub facts: Vec<FactView>,
    #[serde(default)]
    pub places: Vec<String>,
    #[serde(default)]
    pub seen: Vec<String>,
    #[serde(default)]
    pub omniscient: bool,
    /// Who the player is to them ("" = no dealings yet).
    #[serde(default, deserialize_with = "lenient_string")]
    pub toward_player: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub player: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct StuckView {
    #[serde(default, deserialize_with = "lenient_string")]
    pub goal: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub missing: String,
}

#[derive(Deserialize, Clone, Default)]
pub struct FactView {
    #[serde(default, deserialize_with = "lenient_string")]
    pub kind: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
}

#[cfg(test)]
mod url_tests {
    use super::url_encode;

    #[test]
    fn a_regrowing_stock_with_decimals_still_parses() {
        let thing: super::Thing = serde_json::from_str(r#"{"name": "QuarryFace", "stock": 5.0}"#).unwrap();
        assert_eq!(thing.stock, Some(5));
        let thing: super::Thing = serde_json::from_str(r#"{"name": "Pier", "stock": 3.7}"#).unwrap();
        assert_eq!(thing.stock, Some(3), "shown whole: 3.7 left is 3 you can take");
    }

    #[test]
    fn query_values_are_percent_encoded() {
        assert_eq!(url_encode("oak tree"), "oak%20tree");
        assert_eq!(url_encode("木头"), "%E6%9C%A8%E5%A4%B4");
        assert_eq!(url_encode("a&b=c"), "a%26b%3Dc");
    }
}

/// One recipe as the Craft panel shows it.
#[derive(Deserialize, Clone, Default)]
pub struct RecipeView {
    #[serde(default, deserialize_with = "lenient_string")]
    pub action: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub label: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub description: String,
    #[serde(default)]
    pub inputs: Vec<RecipeInput>,
    #[serde(default, deserialize_with = "lenient_string")]
    pub station: String,
    #[serde(default)]
    pub at_station: bool,
    #[serde(default)]
    pub ready: bool,
}

#[derive(Deserialize, Clone, Default)]
pub struct RecipeInput {
    #[serde(default, deserialize_with = "lenient_string")]
    pub kind: String,
    #[serde(default)]
    pub need: u32,
    #[serde(default)]
    pub have: u32,
}

/// A trader's offer: what they sell, what they would buy from you.
#[derive(Deserialize, Clone, Default)]
pub struct TradeView {
    #[serde(default, deserialize_with = "lenient_string")]
    pub npc: String,
    #[serde(default)]
    pub trader: bool,
    #[serde(default)]
    pub my_coins: i64,
    #[serde(default)]
    pub npc_coins: i64,
    #[serde(default)]
    pub sells: Vec<TradeGood>,
    #[serde(default)]
    pub buys: Vec<TradeGood>,
}

#[derive(Deserialize, Clone, Default)]
pub struct TradeGood {
    #[serde(default, deserialize_with = "lenient_string")]
    pub name: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub label: String,
    #[serde(default)]
    pub price: i64,
    #[serde(default)]
    pub affordable: bool,
}

/// One step of a quest: "done" | "current" | "waiting" | "moot".
#[derive(Deserialize, Clone, Default)]
pub struct QuestStep {
    #[serde(default)]
    pub n: i64,
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub state: String,
    /// The player has to do this step.
    #[serde(default)]
    pub mine: bool,
    /// For a waiting step: what has to happen first.
    #[serde(default, deserialize_with = "lenient_string")]
    pub waiting: String,
    /// What the one doing this step set going for it: deals made with others, a step of their own first.
    #[serde(default, deserialize_with = "lenient_vec")]
    pub subs: Vec<String>,
}

/// A deal or commission the player is part of, with its steps.
#[derive(Deserialize, Clone, Default)]
pub struct QuestView {
    #[allow(dead_code)]
    #[serde(default, deserialize_with = "lenient_string")]
    pub id: String,
    #[serde(default, deserialize_with = "lenient_string", rename = "with")]
    pub with_whom: String,
    /// "open" | "done" | "broken" | "dropped" | "cancelled" ...
    #[serde(default, deserialize_with = "lenient_string")]
    pub status: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub status_text: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub title: String,
    /// Money and rights ("Keeper pays Ada 3 cash").
    #[serde(default, deserialize_with = "lenient_vec")]
    pub terms: Vec<String>,
    #[serde(default)]
    pub steps: Vec<QuestStep>,
    /// The player has something left to do in it.
    #[serde(default)]
    pub mine: bool,
    #[serde(default, deserialize_with = "lenient_string")]
    pub why: String,
}

/// One person's commissions: what they sell, buy and need, and your open deals with them.
#[derive(Deserialize, Clone, Default)]
pub struct CommissionsView {
    #[serde(default, deserialize_with = "lenient_string")]
    pub npc: String,
    #[serde(default)]
    pub my_coins: i64,
    #[serde(default)]
    pub npc_coins: i64,
    #[serde(default)]
    pub offers: Vec<CommissionOffer>,
    #[serde(default)]
    pub underway: Vec<QuestView>,
}

#[derive(Deserialize, Clone, Default)]
pub struct CommissionOffer {
    #[serde(default, deserialize_with = "lenient_string")]
    pub id: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub line: String,
    /// What can be done with it ("" = nothing right now), and the button for it.
    #[serde(default, deserialize_with = "lenient_string")]
    pub act: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub label: String,
    /// Who, why, what, the pay, where it comes from, whether it can be done now.
    #[serde(default)]
    pub details: Vec<CommissionDetail>,
    /// What else can be done with it (give it up).
    #[serde(default)]
    pub more: Vec<CommissionOffer>,
}

#[derive(Deserialize, Clone, Default)]
pub struct CommissionDetail {
    #[serde(default, deserialize_with = "lenient_string")]
    pub label: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub text: String,
}

/// A request someone posted ("needs stone - pays 3 coins").
#[derive(Deserialize, Clone, Default)]
pub struct RequestView {
    /// The same row as in the poster's commissions, when you can do something about it.
    #[serde(default)]
    pub offer: Option<CommissionOffer>,
    #[serde(default, deserialize_with = "lenient_string")]
    pub poster: String,
    /// "open" | "done" | "cancelled"
    #[serde(default, deserialize_with = "lenient_string")]
    pub status: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub reason: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub taker: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub note: String,
    #[serde(default, deserialize_with = "lenient_string")]
    pub line: String,
}
