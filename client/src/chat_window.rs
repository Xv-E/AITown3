//! The dialogue window: a chat with an NPC, or a text to read. A cartoon window you move by its
//! title bar and resize by the grip in its bottom-right corner. Each line is a speech bubble
//! (theirs on the left in cream, yours on the right in caramel); "when, where" notes and asides sit
//! small and grey in the middle. The log scrolls (mouse wheel, PgUp / PgDn) and follows the newest
//! line unless you have scrolled back.

use bevy::prelude::*;
use bevy::ui::FocusPolicy;

use crate::net::WorldSnapshot;
use crate::skin;
use crate::ui::{UiAction, UiButton, UiState, ASIDE, FINE_PRINT};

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
const THUMB: Color = Color::srgb(0.84, 0.58, 0.31);

/// Where the chat window is: its top-left corner and size in logical pixels. Kept while the
/// client runs, so the window opens where and how big it was left.
#[derive(Resource, Default)]
pub struct ChatLayout {
    pub rect: Option<Rect>,
}

impl ChatLayout {
    /// Where the input method's candidate box goes: just under the input line.
    pub fn input_at(&self) -> Option<Vec2> {
        self.rect.map(|r| Vec2::new(r.min.x + 30.0, r.max.y - 34.0))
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
#[derive(Component)]
pub struct ChatInputBox;
#[derive(Component)]
pub struct ChatInput;
#[derive(Component)]
pub struct ChatFooter;

fn font(size: f32) -> TextFont {
    TextFont { font_size: size, ..default() }
}

pub fn setup_chat_window(mut commands: Commands) {
    let skin = skin::get();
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
                Node {
                    min_height: px(40),
                    padding: UiRect::axes(px(14), px(9)),
                    align_items: AlignItems::Center,
                    ..default()
                },
                skin.slot_node(false),
                ChatInputBox,
            ))
            .with_children(|i| {
                i.spawn((Text::new(""), font(17.0), TextColor(skin::TEXT), ChatInput));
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
    time: Res<Time>,
    ui: Res<UiState>,
    layout: Res<ChatLayout>,
    mut window: Query<(&mut Node, &mut Visibility), With<ChatWindow>>,
    mut texts: ParamSet<(
        Query<&mut Text, With<ChatTitle>>,
        Query<&mut Text, With<ChatSubtitle>>,
        Query<(&mut Text, &mut TextColor), With<ChatInput>>,
        Query<&mut Text, With<ChatFooter>>,
    )>,
    mut input_box: Query<&mut Node, (With<ChatInputBox>, Without<ChatWindow>)>,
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
    if let Ok(mut input) = input_box.single_mut() {
        let display = if view.chat { Display::Flex } else { Display::None };
        if input.display != display {
            input.display = display;
        }
    }
    if view.chat {
        let caret = if time.elapsed_secs().fract() < 0.5 { "|" } else { " " };
        let typed = format!("{}{}", view.input, view.preedit);
        let mut input = texts.p2();
        if let Ok((mut text, mut color)) = input.single_mut() {
            let (line, tint) = if typed.is_empty() {
                (format!("{caret} Say something…"), skin::MUTED)
            } else {
                (format!("{typed}{caret}"), skin::TEXT)
            };
            if crate::i18n::differs(&text.0, &line) {
                text.0 = line;
            }
            if color.0 != tint {
                color.0 = tint;
            }
        }
    }
    let footer = if view.chat {
        "Enter  say      Esc / right-click  leave      Wheel / PgUp / PgDn  scroll"
    } else if view.waiting {
        ""
    } else {
        "click to close"
    };
    set(&mut texts.p3(), footer.to_string());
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
    let signature = format!("{}|{}|{}|{}|{:?}", view.partner, view.chat, view.waiting, me, lines);
    if *shown == signature {
        return;
    }
    *shown = signature;
    commands.entity(log).despawn_related::<Children>();
    commands.entity(log).with_children(|p| {
        let mut last_speaker = "";
        for (speaker, line) in &lines {
            if speaker == FINE_PRINT {
                p.spawn((Text::new(line.to_string()), font(10.0), TextColor(NOTE), crate::i18n::Verbatim));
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
