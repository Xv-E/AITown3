//! The dialogue window: a chat with an NPC, or a text to read. A cartoon window you move by its
//! title bar and resize by the grip in its bottom-right corner. Each line is a speech bubble
//! (theirs on the left in cream, yours on the right in caramel); "when, where" notes and asides sit
//! small and grey in the middle. The log scrolls (mouse wheel, PgUp / PgDn) and follows the newest
//! line unless you have scrolled back.
//!
//! The input line is a real edit box (text_edit.rs): click to put the caret anywhere, drag or
//! double-click to select. Send and Leave are buttons too.
//!
//! Under a bubble, a small tag says what the line is about and how much of what they know went into that line: point at it
//! for a glance, click it to unfold all of it (and again to fold it). A deal just made is a small
//! card under the line, which folds the same way.

use bevy::prelude::*;
use bevy::text::ComputedTextBlock;
use bevy::ui::{FocusPolicy, UiGlobalTransform};

use crate::net::{read_sources, Source, WorldSnapshot};
use crate::skin;
use crate::ui::{UiAction, UiButton, UiState, ASIDE, DEAL, FINE_PRINT, SOURCES};

const DEFAULT_SIZE: Vec2 = Vec2::new(720.0, 360.0);
const MIN_SIZE: Vec2 = Vec2::new(380.0, 220.0);
/// Space kept free under a freshly placed window, for the toolbar.
const BOTTOM_GAP: f32 = 64.0;
/// How much of the window must stay on screen when it is dragged off an edge.
const KEEP_VISIBLE: f32 = 80.0;
const GRIP: f32 = 22.0;

const PLAYER_BUBBLE: Color = Color::srgb(0.96, 0.77, 0.48);
const INK: Color = Color::srgb(0.16, 0.10, 0.08);
const NOTE: Color = Color::srgba(0.80, 0.72, 0.62, 0.85);
/// The sources tag and its unfolded box.
const TAG: Color = Color::srgba(0.0, 0.0, 0.0, 0.28);
const TAG_LIT: Color = Color::srgba(0.84, 0.58, 0.31, 0.45);
const SELECTED: Color = Color::srgba(0.84, 0.58, 0.31, 0.55);
/// The input box grows with what is typed up to this, then scrolls.
const INPUT_MAX: f32 = 96.0;
const INPUT_LINES: usize = 12;
/// Two clicks this close together (seconds) are a double click.
const DOUBLE_CLICK: f32 = 0.35;
const THUMB: Color = Color::srgb(0.84, 0.58, 0.31);

/// Where the chat window is: its top-left corner and size in logical pixels. Kept while the
/// client runs, so the window opens where and how big it was left.
#[derive(Resource, Default)]
pub struct ChatLayout {
    pub rect: Option<Rect>,
    /// Bottom of the caret in the input line, in logical window pixels.
    pub caret: Option<Vec2>,
}

impl ChatLayout {
    /// Where the input method's candidate box goes: just under the caret.
    pub fn input_at(&self) -> Option<Vec2> {
        self.caret.or(self.rect.map(|r| Vec2::new(r.min.x + 30.0, r.max.y - 34.0)))
    }
}

#[derive(Component)]
pub struct ChatWindow;
#[derive(Component)]
pub struct ChatTitle;
#[derive(Component)]
pub struct ChatSubtitle;
#[derive(Component)]
pub struct ChatDragBar;
#[derive(Component)]
pub struct ChatGrip;
#[derive(Component)]
pub struct ChatLog;
#[derive(Component)]
pub struct ChatTrack;
#[derive(Component)]
pub struct ChatThumb;
/// The input box with its buttons.
#[derive(Component)]
pub struct ChatInputRow;
#[derive(Component)]
pub struct ChatInputBox;
#[derive(Component)]
pub struct ChatInput;
#[derive(Component)]
pub struct ChatPlaceholder;
#[derive(Component)]
pub struct ChatCaret;
/// A selected stretch of the input, one per line of it.
#[derive(Component)]
pub struct ChatSelection(usize);
#[derive(Component)]
pub struct ChatFooter;
/// The tag under a bubble, or a deal's card: which line it is for (see `DialogueView::unfolded`) and what
/// the hover panel says (nothing: no panel).
#[derive(Component)]
pub struct SourceTag {
    line: isize,
    glance: String,
}

impl SourceTag {
    pub fn is_card(&self) -> bool {
        self.glance.is_empty()
    }
}
/// The panel by the mouse while it points at a [`SourceTag`].
#[derive(Component)]
pub struct SourceGlance;
#[derive(Component)]
pub struct SourceGlanceText;

const GLANCE_WIDTH: f32 = 360.0;
/// The hover panel shows this many sources, each cut to this many characters.
const GLANCE_ROWS: usize = 4;
const GLANCE_CHARS: usize = 60;

fn font(size: f32) -> TextFont {
    TextFont { font_size: size, ..default() }
}

pub fn setup_chat_window(mut commands: Commands) {
    let skin = skin::get();
    commands.spawn((
        Node {
            position_type: PositionType::Absolute,
            padding: UiRect::axes(px(10), px(6)),
            max_width: px(GLANCE_WIDTH),
            border: UiRect::all(px(skin::PANEL_BORDER)),
            border_radius: skin::rounded(),
            ..default()
        },
        skin::panel(),
        GlobalZIndex(41),
        Visibility::Hidden,
        SourceGlance,
        children![(Text::new(""), font(13.0), TextColor(skin::TEXT), SourceGlanceText)],
    ));
    commands
        .spawn((
            Node {
                position_type: PositionType::Absolute,
                left: px(0),
                top: px(0),
                width: px(DEFAULT_SIZE.x),
                height: px(DEFAULT_SIZE.y),
                flex_direction: FlexDirection::Column,
                row_gap: px(8),
                padding: skin::UiSkin::window_padding(),
                ..default()
            },
            skin.window_node(),
            skin::drop_shadow(),
            Button,
            UiButton(UiAction::CloseDialogue),
            FocusPolicy::Block,
            GlobalZIndex(8),
            Visibility::Hidden,
            ChatWindow,
        ))
        .with_children(|w| {
            // Title bar: who you are talking to; drag it to move the window.
            w.spawn((
                Node {
                    flex_direction: FlexDirection::Row,
                    align_items: AlignItems::Center,
                    justify_content: JustifyContent::SpaceBetween,
                    column_gap: px(12),
                    padding: UiRect::axes(px(14), px(5)),
                    min_height: px(34),
                    ..default()
                },
                skin.title_node(),
                Interaction::default(),
                ChatDragBar,
            ))
            .with_children(|t| {
                t.spawn((Text::new(""), font(20.0), TextColor(skin::TITLE), skin::text_shadow(), ChatTitle));
                t.spawn((Text::new(""), font(12.0), TextColor(skin::MUTED), ChatSubtitle));
            });
            // The log, with a thin scrollbar on its right.
            w.spawn(Node { flex_grow: 1.0, min_height: px(0), ..default() }).with_children(|area| {
                area.spawn((
                    Node {
                        position_type: PositionType::Absolute,
                        left: px(0),
                        right: px(14),
                        top: px(0),
                        bottom: px(0),
                        flex_direction: FlexDirection::Column,
                        row_gap: px(7),
                        padding: UiRect::axes(px(4), px(4)),
                        overflow: Overflow::scroll_y(),
                        ..default()
                    },
                    ScrollPosition::default(),
                    ChatLog,
                ));
                area.spawn((
                    Node {
                        position_type: PositionType::Absolute,
                        right: px(3),
                        top: px(2),
                        bottom: px(2),
                        width: px(6),
                        border_radius: BorderRadius::all(px(3)),
                        ..default()
                    },
                    BackgroundColor(Color::srgba(0.0, 0.0, 0.0, 0.28)),
                    Visibility::Hidden,
                    ChatTrack,
                ))
                .with_children(|track| {
                    track.spawn((
                        Node {
                            position_type: PositionType::Absolute,
                            left: px(0),
                            right: px(0),
                            top: percent(0),
                            height: percent(100),
                            border_radius: BorderRadius::all(px(3)),
                            ..default()
                        },
                        BackgroundColor(THUMB),
                        ChatThumb,
                    ));
                });
            });
            // What you are typing, in a recessed box.
            w.spawn((
                Node { align_items: AlignItems::Center, column_gap: px(8), flex_shrink: 0.0, ..default() },
                ChatInputRow,
            ))
            .with_children(|row| {
                row.spawn((
                    Node {
                        flex_grow: 1.0,
                        flex_basis: px(0),
                        min_width: px(0),
                        min_height: px(40),
                        max_height: px(INPUT_MAX),
                        padding: UiRect::axes(px(14), px(9)),
                        overflow: Overflow::scroll_y(),
                        ..default()
                    },
                    skin.slot_node(false),
                    ScrollPosition::default(),
                    Interaction::default(),
                    FocusPolicy::Block,
                    ChatInputBox,
                ))
                .with_children(|i| {
                    i.spawn(Node { width: percent(100), min_height: px(22), flex_shrink: 0.0, ..default() }).with_children(|area| {
                        let mark = || Node { position_type: PositionType::Absolute, ..default() };
                        for line in 0..INPUT_LINES {
                            area.spawn((mark(), BackgroundColor(SELECTED), Visibility::Hidden, ChatSelection(line)));
                        }
                        // What the player types is theirs: never translated.
                        area.spawn((
                            Text::new(""),
                            font(17.0),
                            TextColor(skin::TEXT),
                            Node { width: percent(100), ..default() },
                            crate::i18n::Verbatim,
                            ChatInput,
                        ));
                        area.spawn((Text::new("Say something…"), font(17.0), TextColor(skin::MUTED), mark(), ChatPlaceholder));
                        area.spawn((mark(), BackgroundColor(skin::TEXT), ChatCaret));
                    });
                });
                crate::ui::button(row, "Send", UiAction::SendChat, 15.0, true, false);
                crate::ui::button(row, "Leave", UiAction::LeaveChat, 15.0, false, false);
            });
            w.spawn((
                Text::new(""),
                font(12.0),
                TextColor(skin::MUTED),
                Node { margin: UiRect::right(px(GRIP)), ..default() },
                ChatFooter,
            ));
            // Resize grip: a little staircase of dots in the corner.
            w.spawn((
                Node {
                    position_type: PositionType::Absolute,
                    right: px(6),
                    bottom: px(6),
                    width: px(GRIP),
                    height: px(GRIP),
                    ..default()
                },
                Interaction::default(),
                ChatGrip,
            ))
            .with_children(|g| {
                for (x, y) in [(2, 0), (1, 1), (2, 1), (0, 2), (1, 2), (2, 2)] {
                    g.spawn((
                        Node {
                            position_type: PositionType::Absolute,
                            left: px(3 + x * 6),
                            top: px(3 + y * 6),
                            width: px(4),
                            height: px(4),
                            border_radius: BorderRadius::all(px(2)),
                            ..default()
                        },
                        BackgroundColor(THUMB),
                    ));
                }
            });
        });
}

/// The window's rectangle, kept on screen (a window that got smaller pulls it back in).
fn fit(rect: Rect, screen: Vec2) -> Rect {
    let size = rect.size().max(MIN_SIZE).min((screen - Vec2::splat(16.0)).max(MIN_SIZE));
    let min = rect.min.clamp(
        Vec2::new(KEEP_VISIBLE - size.x, 0.0),
        (screen - Vec2::splat(KEEP_VISIBLE)).max(Vec2::ZERO),
    );
    Rect::from_corners(min, min + size)
}

/// Move the window by its title bar, resize it by the corner grip.
pub fn chat_window_drag(
    mouse: Res<ButtonInput<MouseButton>>,
    windows: Query<&Window>,
    bar: Query<&Interaction, With<ChatDragBar>>,
    grip: Query<&Interaction, With<ChatGrip>>,
    ui: Res<UiState>,
    mut layout: ResMut<ChatLayout>,
    mut drag: Local<Option<(bool, Vec2, Rect)>>,
) {
    let Ok(window) = windows.single() else { return };
    let screen = Vec2::new(window.width(), window.height());
    let placed = layout.rect.unwrap_or_else(|| {
        let size = DEFAULT_SIZE.min(screen - Vec2::new(40.0, BOTTOM_GAP + 20.0)).max(MIN_SIZE);
        let min = Vec2::new((screen.x - size.x) / 2.0, screen.y - size.y - BOTTOM_GAP);
        Rect::from_corners(min, min + size)
    });
    let fitted = fit(placed, screen);
    if layout.rect != Some(fitted) {
        layout.rect = Some(fitted);
    }
    if ui.dialogue.is_none() || !mouse.pressed(MouseButton::Left) {
        *drag = None;
        return;
    }
    let Some(cursor) = window.cursor_position() else { return };
    if mouse.just_pressed(MouseButton::Left) {
        if grip.iter().any(|i| *i == Interaction::Pressed) {
            *drag = Some((true, cursor, fitted));
        } else if bar.iter().any(|i| *i == Interaction::Pressed) {
            *drag = Some((false, cursor, fitted));
        }
    }
    let Some((resize, start, from)) = *drag else { return };
    let moved = cursor - start;
    let rect = if resize {
        Rect::from_corners(from.min, from.min + (from.size() + moved).max(MIN_SIZE))
    } else {
        Rect::from_corners(from.min + moved, from.max + moved)
    };
    layout.rect = Some(fit(rect, screen));
}

/// Show the window where the layout says, and fill the title, input line and footer.
pub fn update_chat_window(
    ui: Res<UiState>,
    layout: Res<ChatLayout>,
    mut window: Query<(&mut Node, &mut Visibility), With<ChatWindow>>,
    mut texts: ParamSet<(
        Query<&mut Text, With<ChatTitle>>,
        Query<&mut Text, With<ChatSubtitle>>,
        Query<&mut Text, With<ChatInput>>,
        Query<&mut Text, With<ChatFooter>>,
    )>,
    mut input_row: Query<&mut Node, (With<ChatInputRow>, Without<ChatWindow>)>,
    mut footer: Query<&mut Node, (With<ChatFooter>, Without<ChatInputRow>, Without<ChatWindow>)>,
) {
    let Ok((mut node, mut vis)) = window.single_mut() else { return };
    let Some(view) = &ui.dialogue else {
        if *vis != Visibility::Hidden {
            *vis = Visibility::Hidden;
        }
        return;
    };
    if *vis != Visibility::Visible {
        *vis = Visibility::Visible;
    }
    if let Some(rect) = layout.rect {
        let (left, top, width, height) = (px(rect.min.x), px(rect.min.y), px(rect.width()), px(rect.height()));
        if node.left != left || node.top != top || node.width != width || node.height != height {
            node.left = left;
            node.top = top;
            node.width = width;
            node.height = height;
        }
    }
    set(&mut texts.p0(), if view.partner.is_empty() { "…".to_string() } else { view.partner.clone() });
    let subtitle = if view.chat { "drag here to move · corner to resize" } else { "" };
    set(&mut texts.p1(), subtitle.to_string());
    if let Ok(mut input) = input_row.single_mut() {
        let display = if view.chat { Display::Flex } else { Display::None };
        if input.display != display {
            input.display = display;
        }
    }
    if view.chat {
        let (typed, _) = view.typed();
        if let Ok(mut text) = texts.p2().single_mut() {
            if text.0 != typed {
                text.0 = typed;
            }
        }
    }
    // Only a text to read has a line under it; a chat has its buttons.
    if let Ok(mut footer) = footer.single_mut() {
        let display = if view.chat { Display::None } else { Display::Flex };
        if footer.display != display {
            footer.display = display;
        }
    }
    set(&mut texts.p3(), if view.waiting { "" } else { "click to close" }.to_string());
}

/// Where a byte of the input stands in its laid-out text: x, top and height, in physical pixels.
/// The end of a wrapped line is the start of the next.
fn spot(block: &ComputedTextBlock, at: usize) -> Option<(f32, f32, f32)> {
    let mut found = None;
    for run in block.buffer().layout_runs() {
        let first = run.glyphs.first().map_or(0, |g| g.start);
        if found.is_some() && at < first {
            break;
        }
        let x = match run.glyphs.iter().find(|g| at < g.end) {
            Some(g) if at > g.start => g.x + g.w * (at - g.start) as f32 / (g.end - g.start) as f32,
            Some(g) => g.x,
            None => run.glyphs.last().map_or(0.0, |g| g.x + g.w),
        };
        found = Some((x, run.line_top, run.line_height));
    }
    found
}

/// The byte `lines` lines above (negative) or below the one at `at`, about as far along.
pub fn line_away(block: &ComputedTextBlock, at: usize, lines: f32) -> Option<usize> {
    let (x, top, height) = spot(block, at)?;
    let bottom = block.buffer().layout_runs().last().map_or(0.0, |r| r.line_top + r.line_height);
    let y = top + height * (lines + 0.5);
    if y < 0.0 {
        return Some(0);
    }
    if y > bottom {
        return Some(usize::MAX);
    }
    block.buffer().hit(x, y).map(|c| c.index)
}

/// The mouse in the input line: a click puts the caret there, dragging selects, a double click takes the word.
pub fn chat_input_mouse(
    time: Res<Time>,
    mouse: Res<ButtonInput<MouseButton>>,
    windows: Query<&Window>,
    boxes: Query<&Interaction, With<ChatInputBox>>,
    line: Query<(&ComputedTextBlock, &ComputedNode, &UiGlobalTransform), With<ChatInput>>,
    mut ui: ResMut<UiState>,
    mut dragging: Local<bool>,
    mut last_click: Local<Option<(f32, usize)>>,
) {
    if !mouse.pressed(MouseButton::Left) {
        *dragging = false;
        return;
    }
    let first = mouse.just_pressed(MouseButton::Left);
    if first {
        *dragging = boxes.iter().any(|i| *i != Interaction::None);
    }
    // While the input method is composing, the caret is its own.
    if !*dragging || !ui.dialogue.as_ref().is_some_and(|d| d.chat && d.preedit.is_empty()) {
        return;
    }
    let (Ok((block, node, place)), Some(mouse_at)) = (line.single(), windows.single().ok().and_then(|w| Some(crate::ui::screen_cursor(w)? * w.scale_factor()))) else { return };
    let at = mouse_at - (place.translation - node.size() / 2.0);
    let Some(view) = ui.dialogue.as_mut() else { return };
    let byte = block.buffer().hit(at.x, at.y).map_or(view.input.text().len(), |c| c.index);
    if !first {
        // A double click keeps its word until the mouse really moves on.
        if last_click.is_some_and(|(_, was)| was != byte) {
            view.input.move_to(byte, true);
        }
        return;
    }
    let now = time.elapsed_secs();
    if last_click.is_some_and(|(t, was)| was == byte && now - t < DOUBLE_CLICK) {
        view.input.select_word(byte);
    } else {
        view.input.move_to(byte, false);
    }
    *last_click = Some((now, byte));
}

/// Draw the caret and the selection where the laid-out text has them, and keep the caret in sight.
pub fn chat_input_marks(
    time: Res<Time>,
    ui: Res<UiState>,
    mut layout: ResMut<ChatLayout>,
    line: Query<(&ComputedTextBlock, &ComputedNode, &UiGlobalTransform), With<ChatInput>>,
    mut boxes: Query<(&mut ScrollPosition, &ComputedNode), With<ChatInputBox>>,
    mut caret: Query<(&mut Node, &mut Visibility), (With<ChatCaret>, Without<ChatSelection>, Without<ChatPlaceholder>)>,
    mut hint: Query<&mut Visibility, (With<ChatPlaceholder>, Without<ChatCaret>, Without<ChatSelection>)>,
    mut marks: Query<(&mut Node, &mut Visibility, &ChatSelection), Without<ChatCaret>>,
    mut last: Local<(usize, f32)>,
) {
    let Some(view) = ui.dialogue.as_ref().filter(|d| d.chat) else {
        // Hidden with the window, whatever they said themselves.
        for (_, mut vis, _) in &mut marks {
            vis.set_if_neq(Visibility::Hidden);
        }
        layout.caret = None;
        return;
    };
    let (Ok((block, node, place)), Ok((mut caret, mut caret_vis)), Ok(mut hint)) = (line.single(), caret.single_mut(), hint.single_mut()) else {
        return;
    };
    let (typed, at) = view.typed();
    hint.set_if_neq(if typed.is_empty() { Visibility::Inherited } else { Visibility::Hidden });
    let scale = node.inverse_scale_factor();
    let (x, top, height) = spot(block, at).filter(|_| !typed.is_empty()).map_or((0.0, 0.0, 21.0), |(x, t, h)| (x * scale, t * scale, h * scale));

    // Steady while it moves, then blinking.
    if last.0 != at {
        *last = (at, time.elapsed_secs());
    }
    let lit = (time.elapsed_secs() - last.1) % 1.0 < 0.55;
    caret_vis.set_if_neq(if lit { Visibility::Inherited } else { Visibility::Hidden });
    put(&mut caret, Rect::new(x, top, x + 2.0, top + height));

    let corner = (place.translation - node.size() / 2.0) * scale;
    let below = corner + Vec2::new(x, top + height);
    if layout.caret != Some(below) {
        layout.caret = Some(below);
    }
    if let Ok((mut scroll, outer)) = boxes.single_mut() {
        let room = (outer.size().y * outer.inverse_scale_factor() - 18.0).max(height);
        let want = scroll.y.clamp((top + height - room).max(0.0), top);
        if scroll.y != want {
            scroll.y = want;
        }
    }

    let picked = if view.preedit.is_empty() { view.input.selection() } else { 0..0 };
    let mut stretches = Vec::new();
    if !picked.is_empty() {
        for run in block.buffer().layout_runs() {
            let inside = run.glyphs.iter().filter(|g| g.start < picked.end && g.end > picked.start);
            let (from, to) = inside.fold((f32::MAX, f32::MIN), |(a, b), g| (a.min(g.x), b.max(g.x + g.w)));
            if from < to {
                stretches.push(Rect::new(from * scale, run.line_top * scale, to * scale, (run.line_top + run.line_height) * scale));
            }
        }
    }
    for (mut node, mut vis, mark) in &mut marks {
        let stretch = stretches.get(mark.0);
        vis.set_if_neq(if stretch.is_some() { Visibility::Inherited } else { Visibility::Hidden });
        if let Some(rect) = stretch {
            put(&mut node, *rect);
        }
    }
}

fn put(node: &mut Mut<Node>, rect: Rect) {
    let (left, top, width, height) = (px(rect.min.x), px(rect.min.y), px(rect.width()), px(rect.height()));
    if node.left != left || node.top != top || node.width != width || node.height != height {
        node.left = left;
        node.top = top;
        node.width = width;
        node.height = height;
    }
}

fn set(query: &mut Query<&mut Text, impl bevy::ecs::query::QueryFilter>, value: String) {
    if let Ok(mut text) = query.single_mut() {
        if crate::i18n::differs(&text.0, &value) {
            text.0 = value;
        }
    }
}

/// Rebuild the bubbles when the lines change.
pub fn update_chat_log(
    mut commands: Commands,
    ui: Res<UiState>,
    world: Res<WorldSnapshot>,
    log: Query<Entity, With<ChatLog>>,
    mut shown: Local<String>,
) {
    let Ok(log) = log.single() else { return };
    let Some(view) = &ui.dialogue else {
        shown.clear();
        return;
    };
    let lines = view.all_lines();
    let me = world.player.name.as_str();
    let mut unfolded: Vec<isize> = view.unfolded.iter().copied().collect();
    unfolded.sort_unstable();
    let signature = format!("{}|{}|{}|{}|{:?}|{:?}", view.partner, view.chat, view.waiting, me, unfolded, lines);
    if *shown == signature {
        return;
    }
    *shown = signature;
    commands.entity(log).despawn_related::<Children>();
    commands.entity(log).with_children(|p| {
        let mut last_speaker = "";
        // Counted from the first line of this chat, so it stays put when the earlier ones arrive.
        let first = lines.len() as isize - view.lines.len() as isize;
        for (i, (speaker, line)) in lines.iter().enumerate() {
            if speaker == SOURCES {
                let at = i as isize - first;
                source_tag(p, at, line, view.unfolded.contains(&at));
            } else if speaker == FINE_PRINT {
                p.spawn((Text::new(line.to_string()), font(10.0), TextColor(NOTE), crate::i18n::Verbatim));
            } else if speaker == DEAL {
                let at = i as isize - first;
                deal_card(p, at, line, view.unfolded.contains(&at));
            } else if speaker == ASIDE {
                if line == "now" {
                    divider(p, "now");
                } else {
                    note(p, line);
                }
                last_speaker = "";
            } else if speaker.is_empty() {
                note(p, line);
                last_speaker = "";
            } else {
                let mine = view.chat && speaker == me;
                // Name over their bubble when the speaker changes (or isn't the one you're talking to).
                let name = (!mine && (speaker != &view.partner || !view.chat) && speaker != last_speaker).then_some(speaker.as_str());
                bubble(p, mine, name, line, false);
                last_speaker = speaker;
            }
        }
        if view.chat && lines.is_empty() && !view.waiting {
            note(p, "Type what you want to say, then press Enter.");
        }
        if view.waiting {
            bubble(p, false, None, &format!("{} is thinking…", if view.partner.is_empty() { "…" } else { &view.partner }), true);
        }
    });
}

fn note(p: &mut ChildSpawnerCommands, text: &str) {
    p.spawn(Node { width: percent(100), justify_content: JustifyContent::Center, ..default() }).with_children(|r| {
        r.spawn((Text::new(text.to_string()), font(12.0), TextColor(NOTE), TextLayout::new_with_justify(Justify::Center)));
    });
}

fn divider(p: &mut ChildSpawnerCommands, label: &str) {
    p.spawn(Node {
        width: percent(100),
        align_items: AlignItems::Center,
        column_gap: px(10),
        margin: UiRect::vertical(px(4)),
        ..default()
    })
    .with_children(|r| {
        let rule = || (Node { flex_grow: 1.0, height: px(1), ..default() }, BackgroundColor(NOTE.with_alpha(0.45)));
        r.spawn(rule());
        r.spawn((Text::new(label.to_string()), font(12.0), TextColor(NOTE)));
        r.spawn(rule());
    });
}

fn bubble(p: &mut ChildSpawnerCommands, mine: bool, name: Option<&str>, text: &str, muted: bool) {
    p.spawn(Node {
        width: percent(100),
        flex_direction: FlexDirection::Column,
        align_items: if mine { AlignItems::FlexEnd } else { AlignItems::FlexStart },
        row_gap: px(2),
        ..default()
    })
    .with_children(|r| {
        if let Some(name) = name {
            r.spawn((
                Text::new(name.to_string()),
                font(13.0),
                TextColor(skin::TITLE),
                skin::text_shadow(),
                Node { margin: UiRect::horizontal(px(8)), ..default() },
            ));
        }
        let shape = Node {
            max_width: percent(82),
            padding: UiRect::axes(px(14), px(8)),
            border: if mine { UiRect::all(px(2)) } else { UiRect::ZERO },
            border_radius: BorderRadius::all(px(14)),
            ..default()
        };
        let words = (
            Text::new(text.to_string()),
            font(16.0),
            TextColor(if muted { skin::BUBBLE_TEXT.with_alpha(0.55) } else { skin::BUBBLE_TEXT }),
        );
        if mine {
            r.spawn((shape, BackgroundColor(PLAYER_BUBBLE), BorderColor::all(INK))).with_children(|b| {
                let mut w = b.spawn(words);
                if !muted {
                    w.insert(crate::i18n::Verbatim);
                }
            });
        } else {
            r.spawn((shape, skin::get().bubble_node())).with_children(|b| {
                let mut w = b.spawn(words);
                if !muted {
                    w.insert(crate::i18n::Verbatim);
                }
            });
        }
    });
}

/// "fact" → what the tag's rows call it.
fn kind_label(kind: &str) -> &str {
    match kind {
        "fact" => "Knows",
        "rumor" => "Rumour",
        "memory" => "Remembers",
        "lookup" => "Looked up",
        "recipe" => "Recipe",
        "way" => "Way to do it",
        "deal" => "Deal",
        "place" => "Place",
        "seen" => "Seen",
        "answer" => "Pointer",
        "ask" => "Question",
        "plan" => "Plan",
        "refuse" => "Refusal",
        "agree" => "Agreement",
        "offer" => "Price",
        "request" => "Request",
        _ => "Other",
    }
}

fn cut(text: &str, max: usize) -> String {
    let line = text.replace('\n', " ");
    if line.chars().count() <= max { line } else { line.chars().take(max).collect::<String>() + "…" }
}

/// What the hover panel says: the ones that came up in the line first, a row each.
fn glance(sources: &[Source]) -> String {
    let mut rows = Vec::new();
    let used: Vec<&Source> = sources.iter().filter(|s| s.used).collect();
    if used.is_empty() {
        rows.push("Nothing they know shows in this line".to_string());
    }
    rows.extend(used.iter().take(GLANCE_ROWS).map(|s| cut(&s.text, GLANCE_CHARS)));
    if used.len() > GLANCE_ROWS {
        rows.push(format!("and {} more", used.len() - GLANCE_ROWS));
    }
    let spare = sources.len() - used.len();
    if spare > 0 {
        rows.push(format!("At hand, not used: {spare}"));
    }
    rows.push("(click for all of it)".to_string());
    rows.join("\n")
}

fn source_tag(p: &mut ChildSpawnerCommands, line: isize, packed: &str, open: bool) {
    let (topic, sources) = read_sources(packed);
    let used = sources.iter().filter(|s| s.used).count();
    p.spawn((
        Node {
            align_self: AlignSelf::FlexStart,
            flex_shrink: 0.0,
            margin: UiRect::left(px(8)),
            padding: UiRect::axes(px(9), px(2)),
            border_radius: BorderRadius::all(px(9)),
            ..default()
        },
        BackgroundColor(TAG),
        Button,
        SourceTag { line, glance: glance(&sources) },
    ))
    .with_children(|t| {
        let mark = if open { "-" } else { "+" };
        let label = if topic.is_empty() {
            format!("{mark} Sources: {used}")
        } else {
            format!("{mark} Topic: {topic}  ·  Sources: {used}")
        };
        t.spawn((Text::new(label), font(12.0), TextColor(skin::TITLE)));
    });
    if !open {
        return;
    }
    p.spawn((
        Node {
            flex_direction: FlexDirection::Column,
            flex_shrink: 0.0,
            max_width: percent(92),
            margin: UiRect::left(px(8)),
            padding: UiRect::axes(px(12), px(8)),
            row_gap: px(6),
            border_radius: BorderRadius::all(px(10)),
            ..default()
        },
        BackgroundColor(TAG),
    ))
    .with_children(|b| {
        for (used, title) in [(true, "In this line"), (false, "At hand, not used")] {
            let group: Vec<&Source> = sources.iter().filter(|s| s.used == used).collect();
            if group.is_empty() {
                continue;
            }
            b.spawn((Text::new(title), font(12.0), TextColor(skin::TITLE)));
            for s in group {
                b.spawn(Node { column_gap: px(8), ..default() }).with_children(|r| {
                    r.spawn((
                        Text::new(kind_label(&s.kind)),
                        font(12.0),
                        TextColor(NOTE),
                        Node { width: px(72), flex_shrink: 0.0, ..default() },
                    ));
                    r.spawn(Node { flex_direction: FlexDirection::Column, flex_shrink: 1.0, min_width: px(0), ..default() })
                        .with_children(|c| {
                            c.spawn((Text::new(s.text.clone()), font(13.0), TextColor(if used { skin::TEXT } else { skin::MUTED })));
                            if !s.from.is_empty() {
                                c.spawn((Text::new(format!("heard from {}", s.from)), font(11.0), TextColor(NOTE)));
                            }
                        });
                });
            }
        }
    });
}

/// The row beside a folded card's title: the first term, with "…" when there is more to unfold.
fn deal_brief(text: &str) -> Option<(&str, bool)> {
    let mut rows = text.lines().skip(1);
    rows.next().map(|row| (row, rows.next().is_some()))
}

/// A deal made in this chat: its title and first term, and all the terms once unfolded. The whole card is the button.
fn deal_card(p: &mut ChildSpawnerCommands, line: isize, text: &str, open: bool) {
    p.spawn((
        Node {
            align_self: AlignSelf::Center,
            flex_direction: FlexDirection::Column,
            flex_shrink: 0.0,
            max_width: percent(82),
            padding: UiRect::axes(px(12), px(5)),
            row_gap: px(3),
            border_radius: BorderRadius::all(px(10)),
            ..default()
        },
        BackgroundColor(TAG),
        Button,
        SourceTag { line, glance: String::new() },
    ))
    .with_children(|card| {
        // A text of its own per piece: each is translated by itself.
        card.spawn(Node { column_gap: px(6), ..default() }).with_children(|r| {
            r.spawn((Text::new(if open { "-" } else { "+" }), font(12.0), TextColor(skin::TITLE)));
            r.spawn((Text::new(text.lines().next().unwrap_or_default()), font(12.0), TextColor(skin::TITLE)));
            if let (false, Some((row, more))) = (open, deal_brief(text)) {
                r.spawn((Text::new(row), font(12.0), TextColor(NOTE)));
                if more {
                    r.spawn((Text::new("…"), font(12.0), TextColor(NOTE)));
                }
            }
        });
        if open {
            for row in text.lines().skip(1) {
                card.spawn((Text::new(row), font(12.0), TextColor(NOTE), Node { margin: UiRect::left(px(14)), ..default() }));
            }
        }
    });
}

/// Pointing at a tag shows the glance by the mouse; a click unfolds or folds its sources (or the deal's card).
#[allow(clippy::type_complexity)]
pub fn source_tags(
    windows: Query<&Window>,
    mut ui: ResMut<UiState>,
    mut tags: Query<(Ref<Interaction>, &SourceTag, &mut BackgroundColor)>,
    mut panel: Query<(&mut Node, &mut Visibility, &ComputedNode), With<SourceGlance>>,
    mut words: Query<&mut Text, With<SourceGlanceText>>,
) {
    let mut pointed = None;
    let mut clicked = None;
    for (interaction, tag, mut fill) in &mut tags {
        let over = *interaction != Interaction::None;
        fill.set_if_neq(BackgroundColor(if over { TAG_LIT } else { TAG }));
        if over && !tag.is_card() {
            pointed = Some(tag);
        }
        if *interaction == Interaction::Pressed && interaction.is_changed() {
            clicked = Some((tag.line, tag.is_card()));
        }
    }
    let (Ok((mut node, mut vis, size)), Ok(mut text)) = (panel.single_mut(), words.single_mut()) else { return };
    let at = windows.single().ok().and_then(|w| Some((crate::ui::screen_cursor(w)?, Vec2::new(w.width(), w.height()))));
    match (pointed, at, &ui.dialogue) {
        (Some(tag), Some((at, screen)), Some(_)) => {
            if crate::i18n::differs(&text.0, &tag.glance) {
                text.0 = tag.glance.clone();
            }
            let size = size.size() * size.inverse_scale_factor();
            node.left = px((at.x + 16.0).min(screen.x - size.x - 6.0).max(4.0));
            node.top = px((at.y - size.y - 12.0).max(4.0));
            vis.set_if_neq(Visibility::Inherited);
        }
        _ => {
            vis.set_if_neq(Visibility::Hidden);
        }
    }
    if let (Some((line, card)), Some(view)) = (clicked, ui.dialogue.as_mut()) {
        if !view.unfolded.remove(&line) {
            view.unfolded.insert(line);
            // A card is short: at the bottom of the log, keep following so its terms come into view.
            view.hold = !card;
        }
    }
}

/// For the screenshot hook: a chat with sources of every sort.
pub fn screenshot_chat(ui: &mut UiState) {
    let source = |kind: &str, text: &str, from: &str, used| Source { kind: kind.into(), text: text.into(), from: from.into(), used };
    let sources = [
        source("fact", "The iron key hangs on a hook in the mill.", "Bo", true),
        source("lookup", "where is: IronKey was at Mill, day 2 09:30.", "", true),
        source("rumor", "Somebody saw lights near the old well after midnight, and nobody has been able to say whose they were.", "", false),
        source("memory", "[day 1 18:20] You told Traveller at Diner: come back when you are hungry.", "", false),
    ];
    let mut view = crate::ui::DialogueView::shown("Marta", Vec::new());
    view.chat = true;
    view.lines.push(("Traveller".into(), "Where is the iron key?".into()));
    view.lines.push(("Marta".into(), "On a hook in the mill, love. Bo told me so.".into()));
    view.lines.extend(crate::net::sources_line("the iron key", &sources));
    view.lines.push((DEAL.into(), "New commission\nMarta will meet Traveller at Mill\nTraveller will meet Marta at Mill\nat Day 1 23:00".into()));
    // A line being edited, with a word in the middle of it selected.
    view.input.insert("Could you bring me the iron key from the mill? 我在厨房等你，记得带上密室的钥匙，别忘了。", 200);
    view.input.select_word("Could you br".len());
    ui.dialogue = Some(view);
}

/// Scroll the log: the wheel and PgUp / PgDn ask for it (DialogueView::scroll_request); it follows
/// the newest line while you are at the bottom. Also sizes the scrollbar.
pub fn scroll_chat_log(
    mut ui: ResMut<UiState>,
    mut log: Query<(&mut ScrollPosition, &ComputedNode), With<ChatLog>>,
    mut track: Query<&mut Visibility, With<ChatTrack>>,
    mut thumb: Query<&mut Node, With<ChatThumb>>,
    mut follow: Local<bool>,
    mut was_open: Local<bool>,
) {
    let Ok((mut scroll, computed)) = log.single_mut() else { return };
    let Some(view) = ui.dialogue.as_mut() else {
        *was_open = false;
        return;
    };
    if !*was_open {
        *was_open = true;
        *follow = true;
    }
    let scale = computed.inverse_scale_factor();
    let visible = computed.size().y * scale;
    let content = computed.content_size().y * scale;
    let max = (content - visible).max(0.0);
    if view.hold {
        view.hold = false;
        *follow = false;
    }
    if view.to_bottom {
        view.to_bottom = false;
        *follow = true;
    }
    let mut y = scroll.y.clamp(0.0, max);
    if view.scroll_request != 0.0 {
        y = (y - view.scroll_request).clamp(0.0, max);
        view.scroll_request = 0.0;
        *follow = y >= max - 2.0;
    }
    if *follow {
        y = max;
    }
    if scroll.y != y {
        scroll.y = y;
    }
    if let Ok(mut vis) = track.single_mut() {
        let want = if max > 1.0 { Visibility::Inherited } else { Visibility::Hidden };
        if *vis != want {
            *vis = want;
        }
    }
    if max > 1.0 {
        if let Ok(mut node) = thumb.single_mut() {
            let size = (visible / content * 100.0).clamp(8.0, 100.0);
            let top = y / max * (100.0 - size);
            let (h, t) = (percent(size), percent(top));
            if node.height != h || node.top != t {
                node.height = h;
                node.top = t;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn source(text: &str, used: bool) -> Source {
        Source { kind: "fact".into(), text: text.into(), from: String::new(), used }
    }

    #[test]
    fn the_glance_lists_what_was_said_and_only_counts_the_rest() {
        let mut all: Vec<Source> = (0..6).map(|i| source(&format!("said {i}"), true)).collect();
        all.push(source("unsaid", false));
        let text = glance(&all);
        assert!(text.contains("said 3") && !text.contains("said 4") && text.contains("and 2 more"));
        assert!(!text.contains("unsaid") && text.contains("At hand, not used: 1"));
    }

    #[test]
    fn a_folded_deal_shows_its_first_term_and_that_there_is_more() {
        assert_eq!(deal_brief("New commission\nBo pays Ada 3 cash"), Some(("Bo pays Ada 3 cash", false)));
        assert_eq!(deal_brief("New commission\nAda will meet Bo at Mill\nat Day 1 23:00"), Some(("Ada will meet Bo at Mill", true)));
        assert_eq!(deal_brief("New commission"), None);
    }

    #[test]
    fn sources_survive_the_trip_through_a_chat_line() {
        let all = vec![source("the key is in the mill", true)];
        let (who, packed) = crate::net::sources_line("the key", &all).unwrap();
        assert_eq!(who, SOURCES);
        assert_eq!(read_sources(&packed), ("the key".to_string(), all));
        assert!(crate::net::sources_line("", &[]).is_none());
    }
}
