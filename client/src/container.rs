//! Container panel: the player's bag on the left, a chest (or someone's pockets) on the
//! right; drag things between the two with the mouse.
//!
//! Every move is a server action, so ownership and theft follow the server rules:
//!   bag -> chest      put_in          chest -> bag     take_out (someone else's = stealing)
//!   bag -> person     give / sell     person -> bag    buy (trader's goods) / loot (a body)
//! The panel never moves anything itself; it shows the server state after each refresh.

use bevy::prelude::*;
use bevy::ui::{FocusPolicy, RelativeCursorPosition};
use std::collections::HashMap;
use std::time::{Duration, Instant};

use crate::icons::{icon_for, IconAtlas};
use crate::net::{ItemInfo, NetBridge, Thing, WorldSnapshot};
use crate::ui::UiState;

const SLOT: f32 = 62.0;
const COLUMNS: usize = 5;
const MIN_ROWS: usize = 4;
const TITLE: Color = Color::srgb(0.98, 0.92, 0.70);
const TEXT: Color = Color::srgb(0.90, 0.92, 0.95);
const MUTED: Color = Color::srgb(0.62, 0.66, 0.72);
const THEIRS: Color = Color::srgb(0.85, 0.30, 0.25);
const SLOT_BG: Color = Color::srgb(0.10, 0.12, 0.16);
const SLOT_HOVER: Color = Color::srgb(0.20, 0.27, 0.36);
const DROP_HINT: Color = Color::srgb(0.16, 0.30, 0.20);
/// A moved item stays greyed out until the server's answer (or this long) has come back.
const MOVE_TIMEOUT: Duration = Duration::from_secs(4);

/// What the right-hand column shows.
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

pub struct ContainerView {
    pub other: Other,
    /// Opened this frame: the key / click that opened it must not also close it.
    fresh: bool,
    drag: Option<Drag>,
    /// Items sent to the server and not yet back in a fresh state (greyed out).
    moving: HashMap<String, Instant>,
    revision: u64,
}

#[derive(Clone, Debug)]
struct Drag {
    from: Side,
    item: ItemInfo,
    label: String,
}

impl ContainerView {
    pub fn new(other: Other) -> Self {
        Self { other, fresh: true, drag: None, moving: HashMap::new(), revision: 0 }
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

/// What dragging `item` from one column to the other asks the server to do.
/// Err = not something you can do (nothing is sent).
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

/// The items in the right-hand column.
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
    // Taking it: what the server's rules say (stealing? who would turn on you?), not a guess here.
    if side == Side::Other && !item.forecast.is_empty() {
        line.push_str(&format!("
{}", item.forecast.join("; ")));
    }
    if !item.description.is_empty() {
        line.push_str(&format!("\n{}", item.description));
    }
    line
}

// ---------------------------------------------------------------------------
// Opening
// ---------------------------------------------------------------------------

/// Open the panel on a chest / box (called when the player clicks it or presses E at it).
pub fn open_container(ui: &mut UiState, world: &WorldSnapshot, thing: &Thing) {
    if thing.locked || world.container(&thing.name).is_some_and(|c| c.locked) {
        ui.toast(format!("{} is locked.", thing.name));
        return;
    }
    ui.open_container_panel(Other::Container(thing.name.clone()));
}

// ---------------------------------------------------------------------------
// Input
// ---------------------------------------------------------------------------

#[derive(Component)]
pub struct ContainerPanel;

/// A column the player can drop into.
#[derive(Component)]
pub struct DropColumn(pub Side);

/// One slot: the stack's first item stands in for it.
#[derive(Component)]
pub struct Slot {
    side: Side,
    item: ItemInfo,
    label: String,
}

#[derive(Component)]
pub struct CloseButton;

#[derive(Component)]
pub struct InfoLine;

#[derive(Component)]
pub struct DragGhost;

#[allow(clippy::too_many_arguments)]
pub fn container_input(
    keys: Res<ButtonInput<KeyCode>>,
    mouse: Res<ButtonInput<MouseButton>>,
    world: Res<WorldSnapshot>,
    slots: Query<(&Slot, &RelativeCursorPosition)>,
    columns: Query<(&DropColumn, &RelativeCursorPosition)>,
    panel: Query<&RelativeCursorPosition, With<ContainerPanel>>,
    close: Query<&RelativeCursorPosition, With<CloseButton>>,
    mut ui: ResMut<UiState>,
    net: Res<NetBridge>,
) {
    let Some(view) = ui.container.as_mut() else {
        return;
    };
    if view.fresh {
        view.fresh = false;
        return;
    }
    // A new state from the server: what was moved is where the server says now.
    if view.revision != world.revision {
        view.revision = world.revision;
        view.moving.clear();
    }
    view.moving.retain(|_, at| at.elapsed() < MOVE_TIMEOUT);

    let over_panel = panel.iter().any(|r| r.cursor_over());
    let pressed = mouse.just_pressed(MouseButton::Left);
    let released = mouse.just_released(MouseButton::Left);
    let close_now = keys.just_pressed(KeyCode::Escape)
        || keys.just_pressed(KeyCode::KeyE)
        || keys.just_pressed(KeyCode::KeyI)
        || keys.just_pressed(KeyCode::Tab)
        || mouse.just_pressed(MouseButton::Right)
        || (pressed && (!over_panel || close.iter().any(|r| r.cursor_over())));
    if close_now {
        // Closing never moves anything: an unfinished drag is simply dropped.
        ui.container = None;
        return;
    }
    // The chest or person is gone (walked off, someone carried the box away).
    let gone = match &view.other {
        Other::Container(n) => world.online && world.container(n).is_none(),
        Other::Person(n) => world.online && world.person_here(n).is_none(),
    };
    if gone {
        let name = view.other.name().to_string();
        ui.container = None;
        ui.toast(format!("{name} is out of reach."));
        return;
    }

    if pressed {
        if let Some((slot, _)) = slots.iter().find(|(s, r)| r.cursor_over() && !view.moving.contains_key(&s.item.name)) {
            view.drag = Some(Drag { from: slot.side, item: slot.item.clone(), label: slot.label.clone() });
        }
    }
    if !released {
        return;
    }
    let Some(drag) = view.drag.take() else {
        return;
    };
    let Some(to) = columns.iter().find(|(_, r)| r.cursor_over()).map(|(c, _)| c.0) else {
        return; // dropped outside both columns: nothing happens
    };
    if to == drag.from {
        return;
    }
    let shift = keys.pressed(KeyCode::ShiftLeft) || keys.pressed(KeyCode::ShiftRight);
    let other = view.other.clone();
    match plan_move(&world, &other, drag.from, to, &drag.item, shift) {
        Err(why) => {
            if !why.is_empty() {
                ui.toast(why);
            }
        }
        Ok(_) if !world.online => ui.toast("Offline - start the AITown3 server first."),
        Ok(mv) => {
            if let Some(view) = ui.container.as_mut() {
                view.moving.insert(drag.item.name.clone(), Instant::now());
            }
            match mv {
                Move::Act { action, params } => {
                    net.execute(action, params.into_iter().map(|(k, v)| (k.to_string(), v)).collect());
                }
                Move::Do { action, target, other } => net.do_action(action, &target, &other),
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Drawing
// ---------------------------------------------------------------------------

pub fn setup_container_panel(mut commands: Commands) {
    commands.spawn((
        Node {
            position_type: PositionType::Absolute,
            left: percent(50),
            top: percent(50),
            flex_direction: FlexDirection::Column,
            padding: UiRect::all(px(14)),
            row_gap: px(8),
            ..default()
        },
        // Centred by its own size: shifted half a panel back in update_container_panel.
        BackgroundColor(Color::srgba(0.04, 0.05, 0.07, 0.94)),
        BorderColor::all(Color::srgb(0.30, 0.34, 0.40)),
        Interaction::default(),
        FocusPolicy::Block,
        RelativeCursorPosition::default(),
        GlobalZIndex(20),
        Visibility::Hidden,
        ContainerPanel,
    ));
    commands.spawn((
        Text::new(""),
        TextFont { font_size: 14.0, ..default() },
        TextColor(TEXT),
        Node { position_type: PositionType::Absolute, padding: UiRect::axes(px(6), px(3)), ..default() },
        BackgroundColor(Color::srgba(0.12, 0.16, 0.22, 0.92)),
        GlobalZIndex(30),
        Visibility::Hidden,
        DragGhost,
    ));
}

fn signature(world: &WorldSnapshot, view: &ContainerView) -> String {
    let names = |items: &[ItemInfo]| items.iter().map(|i| format!("{}:{}:{}", i.name, i.owner, i.for_sale)).collect::<Vec<_>>().join(",");
    let mut moving: Vec<&String> = view.moving.keys().collect();
    moving.sort();
    format!(
        "{:?}|{}|{}|{:?}|{:?}",
        view.other,
        names(&world.bag()),
        names(&other_items(world, &view.other)),
        moving,
        view.drag.as_ref().map(|d| (d.from, d.item.name.clone())),
    )
}

#[allow(clippy::too_many_arguments)]
pub fn update_container_panel(
    mut commands: Commands,
    ui: Res<UiState>,
    world: Res<WorldSnapshot>,
    icons: Res<IconAtlas>,
    windows: Query<&Window>,
    mut panel: Query<(Entity, &mut Node, &mut Visibility, &ComputedNode), With<ContainerPanel>>,
    mut ghost: Query<(&mut Text, &mut Node, &mut Visibility), (With<DragGhost>, Without<ContainerPanel>)>,
    mut slot_bg: Query<(&Slot, &RelativeCursorPosition, &mut BackgroundColor), Without<ContainerPanel>>,
    mut columns: Query<(&DropColumn, &RelativeCursorPosition, &mut BorderColor), Without<ContainerPanel>>,
    mut info: Query<&mut Text, (With<InfoLine>, Without<DragGhost>)>,
    mut shown: Local<String>,
) {
    let Ok((entity, mut node, mut vis, computed)) = panel.single_mut() else {
        return;
    };
    let Ok((mut ghost_text, mut ghost_node, mut ghost_vis)) = ghost.single_mut() else {
        return;
    };
    let Some(view) = &ui.container else {
        *vis = Visibility::Hidden;
        *ghost_vis = Visibility::Hidden;
        if !shown.is_empty() {
            shown.clear();
            commands.entity(entity).despawn_related::<Children>();
        }
        return;
    };
    *vis = Visibility::Inherited;
    // Centre the panel on screen by its own laid-out size.
    let size = computed.size() * computed.inverse_scale_factor();
    node.margin = UiRect { left: px(-size.x / 2.0), top: px(-size.y / 2.0), ..default() };

    let me = world.player.name.clone();
    let cursor = windows.single().ok().and_then(|w| w.cursor_position());

    // Every frame: hover highlight, drop-target hint, the info line and the drag ghost.
    let mut hovered: Option<(Side, ItemInfo)> = None;
    for (slot, rel, mut bg) in &mut slot_bg {
        let dragged = view.drag.as_ref().is_some_and(|d| d.item.name == slot.item.name);
        let moving = view.moving.contains_key(&slot.item.name);
        bg.0 = if moving || dragged {
            Color::srgb(0.06, 0.07, 0.09)
        } else if rel.cursor_over() {
            hovered = Some((slot.side, slot.item.clone()));
            SLOT_HOVER
        } else {
            SLOT_BG
        };
    }
    for (col, rel, mut border) in &mut columns {
        let target = view.drag.as_ref().is_some_and(|d| d.from != col.0) && rel.cursor_over();
        *border = BorderColor::all(if target { Color::srgb(0.45, 0.80, 0.50) } else { Color::srgb(0.22, 0.25, 0.30) });
    }
    if let Ok(mut text) = info.single_mut() {
        let line = match (&view.drag, &hovered) {
            (Some(d), _) => format!("Moving {} - drop it on the other side (release elsewhere to cancel)", d.label),
            (None, Some((side, item))) => describe(item, &me, *side),
            (None, None) => hint(&world, &view.other),
        };
        if text.0 != line {
            text.0 = line;
        }
    }
    match (&view.drag, cursor) {
        (Some(d), Some(at)) => {
            *ghost_vis = Visibility::Inherited;
            if ghost_text.0 != d.label {
                ghost_text.0 = d.label.clone();
            }
            ghost_node.left = px(at.x + 14.0);
            ghost_node.top = px(at.y + 10.0);
        }
        _ => *ghost_vis = Visibility::Hidden,
    }

    let sig = signature(&world, view);
    if *shown == sig {
        return;
    }
    *shown = sig;

    let bag = world.bag();
    let theirs = other_items(&world, &view.other);
    let other_title = match &view.other {
        Other::Container(n) => match world.container(n).map(|c| c.owner.as_str()) {
            Some(o) if !o.is_empty() && o != me => format!("{n}  ({o}'s)"),
            _ => n.clone(),
        },
        Other::Person(n) => match world.person_here(n) {
            Some(a) if !a.alive => format!("{n}  (down)"),
            Some(a) if a.trader => format!("{n}  (trader, {} coins)", a.coins),
            _ => n.clone(),
        },
    };
    commands.entity(entity).despawn_related::<Children>();
    commands.entity(entity).with_children(|p| {
        p.spawn(Node { flex_direction: FlexDirection::Row, justify_content: JustifyContent::SpaceBetween, ..default() })
            .with_children(|row| {
                row.spawn((Text::new(match &view.other {
                    Other::Container(_) => "Container",
                    Other::Person(_) => "Items",
                }), TextFont { font_size: 19.0, ..default() }, TextColor(TITLE)));
                row.spawn((
                    Button,
                    CloseButton,
                    RelativeCursorPosition::default(),
                    Node { padding: UiRect::axes(px(10), px(3)), ..default() },
                    BackgroundColor(Color::srgb(0.25, 0.12, 0.12)),
                ))
                .with_children(|b| {
                    b.spawn((Text::new("Close (Esc)"), TextFont { font_size: 13.0, ..default() }, TextColor(TEXT)));
                });
            });
        p.spawn(Node { flex_direction: FlexDirection::Row, column_gap: px(14), ..default() })
            .with_children(|row| {
                let moving = &view.moving;
                column(row, Side::Bag, &format!("{me} (you)  ·  {} coins", world.player.coins), &bag, &me, moving, &icons);
                column(row, Side::Other, &other_title, &theirs, &me, moving, &icons);
            });
        p.spawn((
            Text::new(hint(&world, &view.other)),
            TextFont { font_size: 13.0, ..default() },
            TextColor(MUTED),
            Node { max_width: px(2.0 * (COLUMNS as f32 * (SLOT + 4.0) + 16.0) + 14.0), min_height: px(34), ..default() },
            InfoLine,
        ));
    });
}

fn hint(world: &WorldSnapshot, other: &Other) -> String {
    match other {
        Other::Container(_) => "Drag things between your bag and the container. Red = taking it is stealing (hover to see who would mind).".into(),
        Other::Person(n) => match world.person_here(n) {
            Some(a) if !a.alive => format!("Drag things off {n} into your bag."),
            Some(a) if a.trader => format!("Drag {n}'s goods to buy, your things to sell (Shift = give as a gift)."),
            _ => format!("Drag your things onto {n} to give them. What {n} carries stays theirs."),
        },
    }
}

#[allow(clippy::too_many_arguments)]
fn column(
    p: &mut ChildSpawnerCommands,
    side: Side,
    title: &str,
    items: &[ItemInfo],
    me: &str,
    moving: &HashMap<String, Instant>,
    icons: &IconAtlas,
) {
    let groups = stacks(items);
    let width = COLUMNS as f32 * (SLOT + 4.0) + 16.0;
    p.spawn((
        Node {
            flex_direction: FlexDirection::Column,
            width: px(width),
            padding: UiRect::all(px(8)),
            border: UiRect::all(px(2)),
            row_gap: px(6),
            ..default()
        },
        BackgroundColor(Color::srgba(0.07, 0.08, 0.11, 0.9)),
        BorderColor::all(Color::srgb(0.22, 0.25, 0.30)),
        RelativeCursorPosition::default(),
        DropColumn(side),
    ))
    .with_children(|c| {
        c.spawn((Text::new(title.to_string()), TextFont { font_size: 14.0, ..default() }, TextColor(TEXT)));
        c.spawn(Node {
            flex_direction: FlexDirection::Row,
            flex_wrap: FlexWrap::Wrap,
            column_gap: px(4),
            row_gap: px(4),
            min_height: px(MIN_ROWS as f32 * (SLOT + 4.0)),
            align_content: AlignContent::FlexStart,
            ..default()
        })
        .with_children(|grid| {
            for stack in &groups {
                // Drag the first one that is not already on its way.
                let item = stack.items.iter().find(|i| !moving.contains_key(&i.name)).unwrap_or(&stack.items[0]).clone();
                // Red: taking it would be stealing (the server's rules say so), or - in your bag -
                // something that belongs to someone else.
                let theirs = match side {
                    Side::Other => item.stealing,
                    Side::Bag => !item.owner.is_empty() && item.owner != me,
                };
                let label = if stack.items.len() > 1 { format!("{} x{}", stack.label, stack.items.len()) } else { stack.label.clone() };
                let thing = Thing { name: item.name.clone(), item_kind: item.item_kind.clone(), ..default() };
                grid.spawn((
                    Node {
                        width: px(SLOT),
                        height: px(SLOT),
                        flex_direction: FlexDirection::Column,
                        align_items: AlignItems::Center,
                        justify_content: JustifyContent::Center,
                        border: UiRect::all(px(2)),
                        ..default()
                    },
                    BackgroundColor(SLOT_BG),
                    BorderColor::all(if theirs { THEIRS } else if item.for_sale { DROP_HINT } else { Color::srgb(0.18, 0.20, 0.25) }),
                    RelativeCursorPosition::default(),
                    Slot { side, item: item.clone(), label: label.clone() },
                ))
                .with_children(|s| {
                    s.spawn((ImageNode::new(icons.get(icon_for(&thing))), Node { width: px(30), height: px(30), ..default() }));
                    let short: String = if label.chars().count() > 9 { label.chars().take(8).chain(['…']).collect() } else { label.clone() };
                    s.spawn((Text::new(short), TextFont { font_size: 11.0, ..default() }, TextColor(if theirs { THEIRS } else { TEXT })));
                });
            }
            if groups.is_empty() {
                grid.spawn((Text::new("(empty)"), TextFont { font_size: 13.0, ..default() }, TextColor(MUTED)));
            }
        });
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
    fn the_other_column_reads_the_snapshot() {
        let mut w = world();
        assert_eq!(other_items(&w, &Other::Container("Chest1".into()))[0].name, "Bread1");
        assert!(other_items(&w, &Other::Container("Nope".into())).is_empty());
        w.people_here[0].held_items = vec!["Pipe".into()];
        assert_eq!(other_items(&w, &Other::Person("Tom".into()))[0].name, "Pipe");
    }
}
