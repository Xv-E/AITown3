//! Item windows: the player's bag, and a chest (or someone's pockets) next to it. Both are
//! framed windows that move by their title bar; things are dragged between them with the mouse,
//! and out of the bag onto the ground.
//!
//! Every move is a server action, so ownership and theft follow the server rules:
//!   bag -> chest      put_in          chest -> bag     take_out (someone else's = stealing)
//!   bag -> person     give / sell     person -> bag    buy (trader's goods) / loot (a body)
//!   bag -> ground     drop            right-click      use_item
//! The windows never move anything themselves; they show the server state after each refresh.

use bevy::prelude::*;
use bevy::ui::{FocusPolicy, RelativeCursorPosition};
use std::collections::HashMap;
use std::time::{Duration, Instant};

use crate::icons::{icon_for_text, IconAtlas};
use crate::net::{ItemInfo, NetBridge, Thing, WorldSnapshot};
use crate::skin::{UiSkin, GOOD, MUTED, TEXT, TITLE, WARN};
use crate::ui::UiState;

const SLOT: f32 = 50.0;
const GAP: f32 = 4.0;
const ICON: f32 = 34.0;
const COLUMNS: usize = 6;
const MIN_ROWS: usize = 4;
/// A moved item stays greyed out until the server's answer (or this long) has come back.
const MOVE_TIMEOUT: Duration = Duration::from_secs(4);

/// What the second window shows.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Other {
    /// A chest / box at this place.
    Container(String),
    /// A person here (alive: give / trade; down: search the body).
    Person(String),
}

impl Other {
    pub fn name(&self) -> &str {
        match self {
            Other::Container(n) | Other::Person(n) => n,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Side {
    Bag,
    Other,
}

/// The chest / person window that is open.
pub struct ContainerView {
    pub other: Other,
    /// The bag window was already open before (it stays open when this one closes).
    pub bag_was_open: bool,
}

impl ContainerView {
    pub fn new(other: Other, bag_was_open: bool) -> Self {
        Self { other, bag_was_open }
    }
}

// ---------------------------------------------------------------------------
// What a drop means (pure: unit-tested)
// ---------------------------------------------------------------------------

#[derive(Debug, PartialEq, Eq)]
pub enum Move {
    /// A content action through /api/actions/execute.
    Act { action: &'static str, params: Vec<(&'static str, String)> },
    /// Buy / sell through /api/do (the server works out price and coins).
    Do { action: &'static str, target: String, other: String },
}

/// What dragging `item` from one window to the other asks the server to do.
/// Err = not something you can do (nothing is sent; a non-empty message is shown).
pub fn plan_move(world: &WorldSnapshot, other: &Other, from: Side, to: Side, item: &ItemInfo, shift: bool) -> Result<Move, String> {
    if from == to {
        return Err(String::new());
    }
    let me = world.player.name.clone();
    let here = world.current_location.name.clone();
    let i = item.name.clone();
    match (other, from) {
        (Other::Container(bx), Side::Bag) => {
            Ok(Move::Act { action: "put_in", params: vec![("c", me), ("i", i), ("box", bx.clone()), ("l", here)] })
        }
        (Other::Container(bx), Side::Other) => {
            Ok(Move::Act { action: "take_out", params: vec![("c", me), ("i", i), ("box", bx.clone()), ("l", here)] })
        }
        (Other::Person(who), Side::Bag) => {
            let actor = world.person_here(who);
            if !actor.is_some_and(|a| a.alive) {
                return Err(format!("{who} can't take anything now."));
            }
            if actor.is_some_and(|a| a.trader) && !shift {
                Ok(Move::Do { action: "sell", target: i, other: who.clone() })
            } else {
                Ok(Move::Act { action: "give", params: vec![("giver", me), ("i", i), ("receiver", who.clone()), ("l", here)] })
            }
        }
        (Other::Person(who), Side::Other) => {
            let actor = world.person_here(who);
            if actor.is_some_and(|a| !a.alive) {
                return Ok(Move::Act { action: "loot", params: vec![("c", me), ("i", i), ("body", who.clone()), ("l", here)] });
            }
            if actor.is_some_and(|a| a.trader) && item.for_sale {
                return Ok(Move::Do { action: "buy", target: i, other: who.clone() });
            }
            Err(format!("That's {who}'s - they won't just hand it over (trade or ask them)."))
        }
    }
}

/// Dropped outside every window: from the bag it goes on the ground (only when no chest /
/// person window is open, so a slip while sorting a chest never throws things away).
pub fn plan_drop_outside(world: &WorldSnapshot, from: Side, other_open: bool, item: &ItemInfo) -> Option<Move> {
    (from == Side::Bag && !other_open).then(|| Move::Act {
        action: "drop",
        params: vec![("c", world.player.name.clone()), ("i", item.name.clone()), ("l", world.current_location.name.clone())],
    })
}

/// Right-click on something in the bag: use it.
pub fn plan_use(world: &WorldSnapshot, item: &ItemInfo) -> Move {
    Move::Act { action: "use_item", params: vec![("c", world.player.name.clone()), ("i", item.name.clone())] }
}

/// The items in the chest / person window.
pub fn other_items(world: &WorldSnapshot, other: &Other) -> Vec<ItemInfo> {
    match other {
        Other::Container(name) => world.container(name).map(|c| c.items.clone()).unwrap_or_default(),
        Other::Person(name) => {
            let mut items = world.person_items.get(name).cloned().unwrap_or_default();
            if let Some(actor) = world.person_here(name) {
                for n in &actor.held_items {
                    if !items.iter().any(|i| &i.name == n) {
                        items.push(ItemInfo { name: n.clone(), ..default() });
                    }
                }
            }
            items
        }
    }
}

/// Several of the same thing are one slot ("Berry1", "Berry2" -> Berry x2); things with a
/// different owner or price stay apart (taking them means something different).
#[derive(Clone, Debug, PartialEq)]
pub struct Stack {
    pub label: String,
    pub items: Vec<ItemInfo>,
}

fn base_name(name: &str) -> &str {
    let trimmed = name.trim_end_matches(|c: char| c.is_ascii_digit());
    let trimmed = trimmed.trim_end_matches(['_', ' ', '-', '#']);
    if trimmed.is_empty() { name } else { trimmed }
}

pub fn stacks(items: &[ItemInfo]) -> Vec<Stack> {
    let mut out: Vec<Stack> = Vec::new();
    for item in items {
        let base = base_name(&item.name);
        let same = |s: &&mut Stack| {
            let first = &s.items[0];
            s.label == base && first.owner == item.owner && first.for_sale == item.for_sale && first.price == item.price
        };
        match out.iter_mut().find(same) {
            Some(s) => s.items.push(item.clone()),
            None => out.push(Stack { label: base.to_string(), items: vec![item.clone()] }),
        }
    }
    out
}

fn describe(item: &ItemInfo, me: &str, side: Side) -> String {
    let mut parts = vec![item.name.clone()];
    if !item.item_kind.is_empty() {
        parts.push(item.item_kind.clone());
    }
    if item.value > 0 {
        parts.push(format!("worth {}", item.value));
    }
    if item.for_sale && item.price > 0 {
        parts.push(format!("for sale: {} coins", item.price));
    }
    let owner = if item.owner.is_empty() {
        "nobody's".to_string()
    } else if item.owner == me {
        "yours".to_string()
    } else {
        format!("{}'s", item.owner)
    };
    parts.push(owner);
    let mut line = parts.join("  ·  ");
    // Food / water / medicine: what eating or drinking it does (survival worlds).
    let effects = item.effect_summary();
    if !effects.is_empty() {
        line.push('\n');
        if let (Side::Bag, Some(verb)) = (side, item.consume_verb()) {
            line.push_str(&format!("{effects}   (right-click: {verb})"));
        } else {
            line.push_str(&effects);
        }
    }
    // Taking it: what the server's rules say (stealing? who would turn on you?), not a guess here.
    if side == Side::Other && !item.forecast.is_empty() {
        line.push('\n');
        line.push_str(&item.forecast.join("; "));
    }
    if !item.description.is_empty() {
        line.push('\n');
        line.push_str(&item.description);
    }
    line
}

// ---------------------------------------------------------------------------
// Opening
// ---------------------------------------------------------------------------

/// Open the windows on a chest / box (called when the player clicks it or presses E at it).
pub fn open_container(ui: &mut UiState, world: &WorldSnapshot, thing: &Thing) {
    if thing.locked || world.container(&thing.name).is_some_and(|c| c.locked) {
        ui.toast(format!("{} is locked.", thing.name));
        return;
    }
    ui.open_container_panel(Other::Container(thing.name.clone()));
}

// ---------------------------------------------------------------------------
// Windows, drag state, layout
// ---------------------------------------------------------------------------

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum WindowId {
    Bag,
    Container,
}

impl WindowId {
    fn side(self) -> Side {
        match self {
            WindowId::Bag => Side::Bag,
            WindowId::Container => Side::Other,
        }
    }
}

/// A window's root node.
#[derive(Component)]
pub struct ItemWindow(pub WindowId);

/// The strip a window is moved by.
#[derive(Component)]
pub struct TitleBar(pub WindowId);

#[derive(Component)]
pub struct CloseButton(pub WindowId);

/// One slot: the stack's first item (not on its way somewhere) stands in for it.
#[derive(Component)]
pub struct Slot {
    side: Side,
    item: ItemInfo,
    label: String,
    stealing: bool,
}

#[derive(Component)]
pub struct DragGhost;

#[derive(Component)]
pub struct DragGhostIcon;

#[derive(Component)]
pub struct Tooltip;

#[derive(Clone, Debug)]
struct Drag {
    from: Side,
    item: ItemInfo,
    label: String,
}

/// Where the windows are (kept while they are closed) and what is being dragged.
#[derive(Resource, Default)]
pub struct ItemWindows {
    pos: HashMap<WindowId, Vec2>,
    /// Moving a window: which, and where in it the mouse grabbed it.
    grab: Option<(WindowId, Vec2)>,
    drag: Option<Drag>,
    /// Items sent to the server and not yet back in a fresh state (greyed out).
    moving: HashMap<String, Instant>,
    revision: u64,
}

fn window_width() -> f32 {
    COLUMNS as f32 * (SLOT + GAP) - GAP + 2.0 * (crate::skin::WINDOW_BORDER + 2.0) + 12.0
}

fn clamp_to_screen(at: Vec2, screen: Vec2) -> Vec2 {
    let w = window_width();
    Vec2::new(at.x.clamp(8.0 - w * 0.7, (screen.x - w * 0.3).max(8.0)), at.y.clamp(4.0, (screen.y - 40.0).max(4.0)))
}

/// First placement: the bag on the right, a chest window to the left of the bag.
fn default_pos(id: WindowId, layout: &ItemWindows, screen: Vec2) -> Vec2 {
    let w = window_width();
    match id {
        WindowId::Bag => Vec2::new(screen.x - w - 24.0, screen.y * 0.18),
        WindowId::Container => {
            let bag = layout.pos.get(&WindowId::Bag).copied().unwrap_or(Vec2::new(screen.x - w - 24.0, screen.y * 0.18));
            Vec2::new((bag.x - w - 12.0).max(8.0), bag.y)
        }
    }
}

// ---------------------------------------------------------------------------
// Input
// ---------------------------------------------------------------------------

fn send(net: &NetBridge, mv: Move) {
    match mv {
        Move::Act { action, params } => net.execute(action, params.into_iter().map(|(k, v)| (k.to_string(), v)).collect()),
        Move::Do { action, target, other } => net.do_action(action, &target, &other),
    }
}

fn close_container(ui: &mut UiState) {
    if let Some(view) = ui.container.take() {
        ui.bag_open = view.bag_was_open;
    }
}

#[allow(clippy::too_many_arguments)]
pub fn item_windows_input(
    keys: Res<ButtonInput<KeyCode>>,
    mouse: Res<ButtonInput<MouseButton>>,
    world: Res<WorldSnapshot>,
    windows: Query<&Window>,
    roots: Query<(&ItemWindow, &RelativeCursorPosition, &Visibility)>,
    titles: Query<(&TitleBar, &RelativeCursorPosition)>,
    closes: Query<(&CloseButton, &RelativeCursorPosition)>,
    slots: Query<(&Slot, &RelativeCursorPosition)>,
    mut layout: ResMut<ItemWindows>,
    mut ui: ResMut<UiState>,
    net: Res<NetBridge>,
) {
    if !ui.bag_open && ui.container.is_none() {
        layout.drag = None;
        layout.grab = None;
        return;
    }
    if ui.item_windows_fresh {
        // Opened this frame: the key / click that opened them must not also close them.
        ui.item_windows_fresh = false;
        return;
    }
    if layout.revision != world.revision {
        layout.revision = world.revision;
        layout.moving.clear();
    }
    layout.moving.retain(|_, at| at.elapsed() < MOVE_TIMEOUT);

    let cursor = windows.single().ok().and_then(|w| w.cursor_position());
    let over_window = |id: WindowId| roots.iter().any(|(w, r, v)| w.0 == id && *v != Visibility::Hidden && r.cursor_over());
    let hovered_slot = slots.iter().find(|(_, r)| r.cursor_over()).map(|(s, _)| s);
    let pressed = mouse.just_pressed(MouseButton::Left);
    let released = mouse.just_released(MouseButton::Left);
    let container_open = ui.container.is_some();

    // Keys. (With only the bag open, I / Tab / Esc reach ui.rs, which toggles the bag.)
    if container_open
        && [KeyCode::Escape, KeyCode::KeyE, KeyCode::KeyI, KeyCode::Tab].iter().any(|k| keys.just_pressed(*k))
    {
        // Closing never moves anything: an unfinished drag is simply dropped.
        layout.drag = None;
        if keys.just_pressed(KeyCode::KeyI) || keys.just_pressed(KeyCode::Tab) {
            ui.container = None;
            ui.bag_open = false;
        } else {
            close_container(&mut ui);
        }
        return;
    }
    // The chest or person is gone (walked off, someone carried the box away).
    if let Some(view) = &ui.container {
        let gone = match &view.other {
            Other::Container(n) => world.online && world.container(n).is_none(),
            Other::Person(n) => world.online && world.person_here(n).is_none(),
        };
        if gone {
            let name = view.other.name().to_string();
            close_container(&mut ui);
            ui.toast(format!("{name} is out of reach."));
            return;
        }
    }

    // Right-click: use something in the bag; anywhere else closes the chest window.
    if mouse.just_pressed(MouseButton::Right) {
        match hovered_slot {
            Some(slot) if slot.side == Side::Bag && !layout.moving.contains_key(&slot.item.name) => {
                if world.online {
                    layout.moving.insert(slot.item.name.clone(), Instant::now());
                    send(&net, plan_use(&world, &slot.item));
                }
            }
            Some(_) => {}
            None if container_open && !over_window(WindowId::Bag) => close_container(&mut ui),
            None => {}
        }
        return;
    }

    if pressed {
        if let Some((close, _)) = closes.iter().find(|(_, r)| r.cursor_over()) {
            layout.drag = None;
            match close.0 {
                WindowId::Container => close_container(&mut ui),
                WindowId::Bag => {
                    // The chest window needs the bag next to it: closing the bag closes both.
                    ui.container = None;
                    ui.bag_open = false;
                }
            }
            return;
        }
        if let (Some((title, _)), Some(at)) = (titles.iter().find(|(_, r)| r.cursor_over()), cursor) {
            let origin = layout.pos.get(&title.0).copied().unwrap_or(at);
            layout.grab = Some((title.0, at - origin));
            return;
        }
        if let Some(slot) = hovered_slot.filter(|s| !layout.moving.contains_key(&s.item.name)) {
            layout.drag = Some(Drag { from: slot.side, item: slot.item.clone(), label: slot.label.clone() });
            return;
        }
        if container_open && !over_window(WindowId::Bag) && !over_window(WindowId::Container) {
            // Clicked out in the world while sorting a chest: close it (the click goes nowhere else).
            close_container(&mut ui);
            return;
        }
    }

    // Moving a window by its title bar.
    if let Some((id, grab)) = layout.grab {
        match (mouse.pressed(MouseButton::Left), cursor, windows.single()) {
            (true, Some(at), Ok(win)) => {
                let screen = Vec2::new(win.width(), win.height());
                layout.pos.insert(id, clamp_to_screen(at - grab, screen));
            }
            _ => layout.grab = None,
        }
        return;
    }

    if !released {
        return;
    }
    let Some(drag) = layout.drag.take() else {
        return;
    };
    let target = if over_window(WindowId::Bag) {
        Some(Side::Bag)
    } else if container_open && over_window(WindowId::Container) {
        Some(Side::Other)
    } else {
        None
    };
    let planned = match (target, &ui.container) {
        (Some(to), Some(view)) => {
            let shift = keys.pressed(KeyCode::ShiftLeft) || keys.pressed(KeyCode::ShiftRight);
            plan_move(&world, &view.other, drag.from, to, &drag.item, shift)
        }
        (Some(_), None) => Err(String::new()), // dropped back into the bag
        (None, _) => plan_drop_outside(&world, drag.from, container_open, &drag.item).ok_or_default(),
    };
    match planned {
        Err(why) => {
            if !why.is_empty() {
                ui.toast(why);
            }
        }
        Ok(_) if !world.online => ui.toast("Offline - start the AITown3 server first."),
        Ok(mv) => {
            layout.moving.insert(drag.item.name.clone(), Instant::now());
            send(&net, mv);
        }
    }
}

trait OkOrDefault<T> {
    fn ok_or_default(self) -> Result<T, String>;
}

impl<T> OkOrDefault<T> for Option<T> {
    fn ok_or_default(self) -> Result<T, String> {
        self.ok_or_else(String::new)
    }
}

// ---------------------------------------------------------------------------
// Drawing
// ---------------------------------------------------------------------------

pub fn setup_item_windows(mut commands: Commands, skin: Res<UiSkin>) {
    for (id, z) in [(WindowId::Bag, 20), (WindowId::Container, 21)] {
        commands.spawn((
            Node {
                position_type: PositionType::Absolute,
                flex_direction: FlexDirection::Column,
                padding: UiSkin::window_padding(),
                row_gap: px(6),
                width: px(window_width()),
                border_radius: crate::skin::rounded(),
                ..default()
            },
            skin.window_node(),
            crate::skin::drop_shadow(),
            Interaction::default(),
            FocusPolicy::Block,
            RelativeCursorPosition::default(),
            GlobalZIndex(z),
            Visibility::Hidden,
            ItemWindow(id),
        ));
    }
    commands
        .spawn((
            Node {
                position_type: PositionType::Absolute,
                flex_direction: FlexDirection::Row,
                align_items: AlignItems::Center,
                column_gap: px(4),
                padding: UiRect::all(px(4)),
                ..default()
            },
            skin.slot_node(true),
            GlobalZIndex(40),
            Visibility::Hidden,
            DragGhost,
        ))
        .with_children(|g| {
            g.spawn((ImageNode::default(), Node { width: px(ICON), height: px(ICON), ..default() }, DragGhostIcon));
            g.spawn((Text::new(""), TextFont { font_size: 14.0, ..default() }, TextColor(TEXT)));
        });
    commands.spawn((
        Text::new(""),
        TextFont { font_size: 13.0, ..default() },
        TextColor(TEXT),
        Node {
            position_type: PositionType::Absolute,
            padding: UiRect::axes(px(10), px(6)),
            max_width: px(320),
            border: UiRect::all(px(crate::skin::PANEL_BORDER)),
            border_radius: crate::skin::rounded(),
            ..default()
        },
        crate::skin::panel(),
        GlobalZIndex(41),
        Visibility::Hidden,
        Tooltip,
    ));
}

fn icon_of(icons: &IconAtlas, item: &ItemInfo) -> Handle<Image> {
    icons.item(icon_for_text(&format!("{} {} {}", item.name, item.item_kind, item.archetype)))
}

struct Contents {
    title: String,
    subtitle: String,
    side: Side,
    items: Vec<ItemInfo>,
    hint: String,
}

fn contents(world: &WorldSnapshot, id: WindowId, other: Option<&Other>) -> Contents {
    let me = world.player.name.clone();
    match (id, other) {
        (WindowId::Bag, other) => Contents {
            title: format!("{me}'s bag"),
            subtitle: format!("{} coins", world.player.coins),
            side: Side::Bag,
            items: world.bag(),
            hint: if other.is_some() {
                "Drag things across. Shift onto a trader = give instead of sell.".into()
            } else {
                "Drag out of the bag to drop it here. Right-click to use.".into()
            },
        },
        (WindowId::Container, Some(Other::Container(n))) => {
            let owner = world.container(n).map(|c| c.owner.clone()).unwrap_or_default();
            Contents {
                title: n.clone(),
                subtitle: if owner.is_empty() || owner == me { String::new() } else { format!("{owner}'s") },
                side: Side::Other,
                items: other_items(world, &Other::Container(n.clone())),
                hint: "Red = taking it is stealing (hover to see who would mind).".into(),
            }
        }
        (WindowId::Container, Some(Other::Person(n))) => {
            let actor = world.person_here(n);
            let (subtitle, hint) = match actor {
                Some(a) if !a.alive => ("down".to_string(), format!("Drag things off {n} into your bag.")),
                Some(a) if a.trader => (format!("trader · {} coins", a.coins), format!("Drag {n}'s goods to buy, your things to sell.")),
                _ => (String::new(), format!("Drag your things onto {n} to give them. What {n} carries stays theirs.")),
            };
            Contents { title: n.clone(), subtitle, side: Side::Other, items: other_items(world, &Other::Person(n.clone())), hint }
        }
        (WindowId::Container, None) => Contents { title: String::new(), subtitle: String::new(), side: Side::Other, items: Vec::new(), hint: String::new() },
    }
}

fn signature(c: &Contents, moving: &HashMap<String, Instant>, dragged: Option<&str>) -> String {
    let items = c.items.iter().map(|i| format!("{}:{}:{}:{}", i.name, i.owner, i.for_sale, i.stealing)).collect::<Vec<_>>().join(",");
    let mut moving: Vec<&String> = moving.keys().collect();
    moving.sort();
    format!("{}|{}|{}|{}|{:?}|{:?}", c.title, c.subtitle, c.hint, items, moving, dragged)
}

#[allow(clippy::too_many_arguments)]
pub fn update_item_windows(
    mut commands: Commands,
    ui: Res<UiState>,
    world: Res<WorldSnapshot>,
    icons: Res<IconAtlas>,
    skin: Res<UiSkin>,
    windows: Query<&Window>,
    mut layout: ResMut<ItemWindows>,
    mut roots: Query<(Entity, &ItemWindow, &mut Node, &mut Visibility, &mut ImageNode, &RelativeCursorPosition)>,
    mut slots: Query<(&Slot, &RelativeCursorPosition, &mut ImageNode), Without<ItemWindow>>,
    mut ghost: Query<(&mut Node, &mut Visibility), (With<DragGhost>, Without<ItemWindow>, Without<Tooltip>)>,
    mut ghost_icon: Query<&mut ImageNode, (With<DragGhostIcon>, Without<ItemWindow>, Without<Slot>)>,
    mut ghost_text: Query<(&mut Text, &ChildOf), Without<Tooltip>>,
    ghost_root: Query<Entity, With<DragGhost>>,
    mut tooltip: Query<(&mut Text, &mut Node, &mut Visibility), (With<Tooltip>, Without<ItemWindow>, Without<DragGhost>)>,
    mut shown: Local<HashMap<WindowId, String>>,
) {
    let screen = windows.single().map(|w| Vec2::new(w.width(), w.height())).unwrap_or(Vec2::new(1280.0, 760.0));
    let cursor = windows.single().ok().and_then(|w| w.cursor_position());
    let other = ui.container.as_ref().map(|v| v.other.clone());
    let me = world.player.name.clone();
    let dragged = layout.drag.as_ref().map(|d| d.item.name.clone());

    for (entity, window, mut node, mut vis, mut frame, rel) in &mut roots {
        let id = window.0;
        let open = match id {
            WindowId::Bag => ui.bag_open || ui.container.is_some(),
            WindowId::Container => ui.container.is_some(),
        };
        if !open {
            *vis = Visibility::Hidden;
            if shown.remove(&id).is_some() {
                commands.entity(entity).despawn_related::<Children>();
            }
            continue;
        }
        *vis = Visibility::Inherited;
        if !layout.pos.contains_key(&id) {
            let at = default_pos(id, &layout, screen);
            layout.pos.insert(id, at);
        }
        let at = clamp_to_screen(layout.pos[&id], screen);
        node.left = px(at.x);
        node.top = px(at.y);
        // A window lights up while something from the other one is dragged over it.
        let target = layout.drag.as_ref().is_some_and(|d| d.from != id.side()) && rel.cursor_over();
        let tint = if target { Color::srgb(1.15, 1.10, 0.85) } else { Color::WHITE };
        if frame.color != tint {
            frame.color = tint;
        }

        let c = contents(&world, id, other.as_ref());
        let sig = signature(&c, &layout.moving, dragged.as_deref());
        if shown.get(&id) == Some(&sig) {
            continue;
        }
        shown.insert(id, sig);
        commands.entity(entity).despawn_related::<Children>();
        let moving = layout.moving.clone();
        let me = me.clone();
        commands.entity(entity).with_children(|p| {
            title_bar(p, &skin, id, &c.title, &c.subtitle);
            grid(p, &skin, &icons, &c, &me, &moving, dragged.as_deref());
            p.spawn((Text::new(c.hint.clone()), TextFont { font_size: 12.0, ..default() }, TextColor(MUTED)));
        });
    }

    // Hover: light the slot under the mouse; a tooltip says what it is and what the rules say.
    let mut hovered: Option<(Side, ItemInfo)> = None;
    for (slot, rel, mut image) in &mut slots {
        let lit = rel.cursor_over() && layout.drag.is_none();
        if lit {
            hovered = Some((slot.side, slot.item.clone()));
        }
        let want = if lit { skin.slot_lit.clone() } else { skin.slot.clone() };
        if image.image != want {
            image.image = want;
        }
        let tint = if slot.stealing { Color::srgb(1.0, 0.55, 0.50) } else { Color::WHITE };
        if image.color != tint {
            image.color = tint;
        }
    }
    if let Ok((mut text, mut node, mut vis)) = tooltip.single_mut() {
        match (&hovered, cursor) {
            (Some((side, item)), Some(at)) => {
                let line = describe(item, &me, *side);
                if text.0 != line {
                    text.0 = line;
                }
                node.left = px((at.x + 18.0).min(screen.x - 330.0).max(4.0));
                node.top = px((at.y + 16.0).min(screen.y - 90.0).max(4.0));
                *vis = Visibility::Inherited;
            }
            _ => *vis = Visibility::Hidden,
        }
    }

    // The thing being dragged follows the mouse.
    if let Ok((mut node, mut vis)) = ghost.single_mut() {
        match (&layout.drag, cursor) {
            (Some(d), Some(at)) => {
                *vis = Visibility::Inherited;
                node.left = px(at.x - ICON * 0.5 - 4.0);
                node.top = px(at.y - ICON * 0.5 - 4.0);
                if let Ok(mut icon) = ghost_icon.single_mut() {
                    let want = icon_of(&icons, &d.item);
                    if icon.image != want {
                        icon.image = want;
                    }
                }
                if let Ok(root) = ghost_root.single() {
                    for (mut text, parent) in &mut ghost_text {
                        if parent.parent() == root && text.0 != d.label {
                            text.0 = d.label.clone();
                        }
                    }
                }
            }
            _ => *vis = Visibility::Hidden,
        }
    }
}

fn title_bar(p: &mut ChildSpawnerCommands, skin: &UiSkin, id: WindowId, title: &str, subtitle: &str) {
    p.spawn((
        Node {
            flex_direction: FlexDirection::Row,
            align_items: AlignItems::Center,
            justify_content: JustifyContent::SpaceBetween,
            padding: UiRect::new(px(10), px(4), px(4), px(4)),
            column_gap: px(8),
            ..default()
        },
        skin.title_node(),
        RelativeCursorPosition::default(),
        TitleBar(id),
    ))
    .with_children(|bar| {
        bar.spawn(Node { flex_direction: FlexDirection::Row, align_items: AlignItems::Baseline, column_gap: px(8), ..default() })
            .with_children(|t| {
                t.spawn((Text::new(title.to_string()), TextFont { font_size: 17.0, ..default() }, TextColor(TITLE)));
                if !subtitle.is_empty() {
                    t.spawn((Text::new(subtitle.to_string()), TextFont { font_size: 12.0, ..default() }, TextColor(MUTED)));
                }
            });
        bar.spawn((
            Node { width: px(22), height: px(22), justify_content: JustifyContent::Center, align_items: AlignItems::Center, ..default() },
            skin.button_node(false),
            RelativeCursorPosition::default(),
            CloseButton(id),
        ))
        .with_children(|b| {
            b.spawn((Text::new("x"), TextFont { font_size: 14.0, ..default() }, TextColor(TEXT)));
        });
    });
}

#[allow(clippy::too_many_arguments)]
fn grid(
    p: &mut ChildSpawnerCommands,
    skin: &UiSkin,
    icons: &IconAtlas,
    c: &Contents,
    me: &str,
    moving: &HashMap<String, Instant>,
    dragged: Option<&str>,
) {
    let groups = stacks(&c.items);
    let rows = groups.len().div_ceil(COLUMNS).max(MIN_ROWS);
    p.spawn(Node {
        flex_direction: FlexDirection::Row,
        flex_wrap: FlexWrap::Wrap,
        column_gap: px(GAP),
        row_gap: px(GAP),
        align_content: AlignContent::FlexStart,
        ..default()
    })
    .with_children(|g| {
        for i in 0..rows * COLUMNS {
            let Some(stack) = groups.get(i) else {
                // Empty slots fill the grid, so the bag looks like a bag.
                g.spawn((Node { width: px(SLOT), height: px(SLOT), ..default() }, skin.slot_node(false)));
                continue;
            };
            let item = stack.items.iter().find(|i| !moving.contains_key(&i.name)).unwrap_or(&stack.items[0]).clone();
            let busy = moving.contains_key(&item.name) || dragged == Some(item.name.as_str());
            let stealing = match c.side {
                Side::Other => item.stealing,
                Side::Bag => !item.owner.is_empty() && item.owner != me, // carrying someone else's
            };
            let n = stack.items.len();
            let label = if n > 1 { format!("{} x{n}", stack.label) } else { stack.label.clone() };
            g.spawn((
                Node { width: px(SLOT), height: px(SLOT), justify_content: JustifyContent::Center, align_items: AlignItems::Center, ..default() },
                skin.slot_node(false),
                RelativeCursorPosition::default(),
                Slot { side: c.side, item: item.clone(), label, stealing },
            ))
            .with_children(|s| {
                s.spawn((
                    ImageNode::new(icon_of(icons, &item)).with_color(Color::srgba(1.0, 1.0, 1.0, if busy { 0.3 } else { 1.0 })),
                    Node { width: px(ICON), height: px(ICON), ..default() },
                ));
                if n > 1 {
                    s.spawn((
                        Text::new(n.to_string()),
                        TextFont { font_size: 12.0, ..default() },
                        TextColor(TEXT),
                        TextShadow::default(),
                        Node { position_type: PositionType::Absolute, right: px(5), bottom: px(2), ..default() },
                    ));
                }
                if item.for_sale && item.price > 0 {
                    s.spawn((
                        Text::new(format!("{}c", item.price)),
                        TextFont { font_size: 11.0, ..default() },
                        TextColor(GOOD),
                        TextShadow::default(),
                        Node { position_type: PositionType::Absolute, left: px(5), top: px(2), ..default() },
                    ));
                }
                if stealing {
                    s.spawn((
                        Text::new("!"),
                        TextFont { font_size: 13.0, ..default() },
                        TextColor(WARN),
                        TextShadow::default(),
                        Node { position_type: PositionType::Absolute, left: px(6), top: px(2), ..default() },
                    ));
                }
            });
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::net::{Actor, ContainerInfo};

    fn world() -> WorldSnapshot {
        let mut w = WorldSnapshot::offline();
        w.player.name = "Hero".into();
        w.current_location.name = "Inn".into();
        w.containers = vec![ContainerInfo { name: "Chest1".into(), items: vec![item("Bread1", "")], ..default() }];
        w.people_here = vec![
            Actor { name: "Tom".into(), alive: true, ..default() },
            Actor { name: "Mara".into(), alive: true, trader: true, ..default() },
            Actor { name: "Bandit".into(), alive: false, ..default() },
        ];
        w
    }

    fn item(name: &str, owner: &str) -> ItemInfo {
        ItemInfo { name: name.into(), owner: owner.into(), ..default() }
    }

    fn act(mv: Result<Move, String>) -> (&'static str, Vec<(&'static str, String)>) {
        match mv {
            Ok(Move::Act { action, params }) => (action, params),
            other => panic!("expected an action, got {other:?}"),
        }
    }

    #[test]
    fn bag_to_chest_puts_in_and_back_takes_out() {
        let w = world();
        let chest = Other::Container("Chest1".into());
        let (a, p) = act(plan_move(&w, &chest, Side::Bag, Side::Other, &item("Knife", "Hero"), false));
        assert_eq!(a, "put_in");
        assert_eq!(p, vec![("c", "Hero".into()), ("i", "Knife".into()), ("box", "Chest1".into()), ("l", "Inn".into())]);
        let (a, _) = act(plan_move(&w, &chest, Side::Other, Side::Bag, &item("Bread1", "Tom"), false));
        assert_eq!(a, "take_out", "someone else's goes to the server too: it decides it is theft");
    }

    #[test]
    fn dropping_on_the_same_side_does_nothing() {
        let w = world();
        let chest = Other::Container("Chest1".into());
        assert_eq!(plan_move(&w, &chest, Side::Bag, Side::Bag, &item("Knife", ""), false), Err(String::new()));
    }

    #[test]
    fn people_get_gifts_traders_buy_and_sell_bodies_are_looted() {
        let w = world();
        let (a, _) = act(plan_move(&w, &Other::Person("Tom".into()), Side::Bag, Side::Other, &item("Knife", ""), false));
        assert_eq!(a, "give");
        assert!(plan_move(&w, &Other::Person("Tom".into()), Side::Other, Side::Bag, &item("Pipe", "Tom"), false).is_err(),
            "you can't just take from the living");
        let mara = Other::Person("Mara".into());
        assert_eq!(
            plan_move(&w, &mara, Side::Bag, Side::Other, &item("Knife", ""), false),
            Ok(Move::Do { action: "sell", target: "Knife".into(), other: "Mara".into() })
        );
        assert_eq!(act(plan_move(&w, &mara, Side::Bag, Side::Other, &item("Knife", ""), true)).0, "give");
        let goods = ItemInfo { for_sale: true, price: 5, ..item("Fish1", "Mara") };
        assert_eq!(
            plan_move(&w, &mara, Side::Other, Side::Bag, &goods, false),
            Ok(Move::Do { action: "buy", target: "Fish1".into(), other: "Mara".into() })
        );
        assert!(plan_move(&w, &mara, Side::Other, Side::Bag, &item("Ring", "Mara"), false).is_err(), "not for sale");
        let (a, p) = act(plan_move(&w, &Other::Person("Bandit".into()), Side::Other, Side::Bag, &item("Dagger", ""), false));
        assert_eq!(a, "loot");
        assert_eq!(p[2], ("body", "Bandit".into()));
        assert!(plan_move(&w, &Other::Person("Bandit".into()), Side::Bag, Side::Other, &item("Knife", ""), false).is_err());
    }

    #[test]
    fn hover_text_shows_what_the_rules_say() {
        let cup = ItemInfo {
            stealing: true,
            forecast: vec!["taking it is stealing".into(), "then Tom would turn hostile (hatred)".into()],
            ..item("SilverCup", "Tom")
        };
        let text = describe(&cup, "Hero", Side::Other);
        assert!(text.contains("Tom's") && text.contains("taking it is stealing; then Tom would turn hostile"));
        // An ally's thing: the rules say it's fine, so no stealing line even though it isn't yours.
        let ally = ItemInfo { forecast: vec!["you may take it (not stealing)".into()], ..item("Rope", "Sage") };
        assert!(!describe(&ally, "Hero", Side::Other).contains("is stealing"));
        assert!(describe(&cup, "Hero", Side::Bag).lines().count() == 1, "in your bag the taking hints don't apply");
    }

    #[test]
    fn stacks_keep_owners_apart() {
        let items = vec![item("Berry1", ""), item("Berry2", ""), item("Berry3", "Tom"), item("Knife", "")];
        let s = stacks(&items);
        assert_eq!(s.len(), 3);
        assert_eq!((s[0].label.as_str(), s[0].items.len()), ("Berry", 2));
        assert_eq!(s[1].items[0].owner, "Tom");
    }

    #[test]
    fn dropping_outside_puts_bag_things_on_the_ground_only_without_a_chest_open() {
        let w = world();
        let knife = item("Knife", "Hero");
        match plan_drop_outside(&w, Side::Bag, false, &knife) {
            Some(Move::Act { action, params }) => {
                assert_eq!(action, "drop");
                assert_eq!(params, vec![("c", "Hero".into()), ("i", "Knife".into()), ("l", "Inn".into())]);
            }
            other => panic!("expected a drop, got {other:?}"),
        }
        assert_eq!(plan_drop_outside(&w, Side::Bag, true, &knife), None, "a slip while sorting a chest throws nothing away");
        assert_eq!(plan_drop_outside(&w, Side::Other, false, &knife), None);
        assert_eq!(
            plan_use(&w, &knife),
            Move::Act { action: "use_item", params: vec![("c", "Hero".into()), ("i", "Knife".into())] }
        );
    }

    #[test]
    fn the_other_column_reads_the_snapshot() {
        let mut w = world();
        assert_eq!(other_items(&w, &Other::Container("Chest1".into()))[0].name, "Bread1");
        assert!(other_items(&w, &Other::Container("Nope".into())).is_empty());
        w.people_here[0].held_items = vec!["Pipe".into()];
        assert_eq!(other_items(&w, &Other::Person("Tom".into()))[0].name, "Pipe");
    }
}
