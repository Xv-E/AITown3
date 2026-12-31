//! The Relations window: everyone in town as a card (their figure, what they do, who you are
//! to them). Click a card to turn it over: how that person sees the others, one row each.
//! State lives in `UiState::relations` (crate::ui::RelationsView); this module only draws it.

use bevy::prelude::*;
use bevy::ui::FocusPolicy;

use crate::icons::{PersonIcons, Pose};
use crate::net::{trim_line, DossierCard, PersonCard};
use crate::skin;
use crate::ui::{RelationsView, UiAction, UiButton, UiState};

const WINDOW: Vec2 = Vec2::new(900.0, 600.0);
const CARD: Vec2 = Vec2::new(164.0, 244.0);
pub const PORTRAIT_BG: Color = Color::srgba(0.10, 0.07, 0.06, 0.55);

#[derive(Component)]
pub struct RelationsOverlay;
#[derive(Component)]
pub struct RelationsTitle;
#[derive(Component)]
pub struct RelationsSubtitle;
#[derive(Component)]
pub struct RelationsBackButton;
#[derive(Component)]
pub struct RelationsBody;
/// A card or row that lights up under the mouse.
#[derive(Component)]
pub struct RelationsTile;

pub fn font(size: f32) -> TextFont {
    TextFont { font_size: size, ..default() }
}

pub fn text(value: impl Into<String>, size: f32, color: Color) -> impl Bundle {
    (Text::new(value), font(size), TextColor(color))
}

pub fn setup_relations_window(mut commands: Commands) {
    spawn_window(&mut commands, UiAction::CloseRelations, RelationsOverlay, RelationsBody, |t| {
        t.spawn((
            Node { padding: UiRect::axes(px(12), px(3)), display: Display::None, ..default() },
            skin::get().button_node(false),
            Button,
            UiButton(UiAction::RelationsBack),
            RelationsBackButton,
        ))
        .with_children(|b| {
            b.spawn(text("Back", 14.0, skin::TEXT));
        });
        t.spawn((text("", 22.0, skin::TITLE), skin::text_shadow(), RelationsTitle));
        t.spawn((text("", 12.0, skin::MUTED), Node { flex_grow: 1.0, ..default() }, RelationsSubtitle));
    });
}

/// A hidden window of cards over the darkened game: a title bar (`title` fills it, Close comes
/// last) and a body that scrolls. A click beside it does what Close does.
pub fn spawn_window(commands: &mut Commands, close: UiAction, overlay: impl Bundle, body: impl Bundle, title: impl FnOnce(&mut ChildSpawnerCommands)) {
    let skin = skin::get();
    commands
        .spawn((
            Node {
                position_type: PositionType::Absolute,
                width: percent(100),
                height: percent(100),
                justify_content: JustifyContent::Center,
                align_items: AlignItems::Center,
                ..default()
            },
            BackgroundColor(Color::srgba(0.0, 0.0, 0.0, 0.45)),
            Button,
            UiButton(close.clone()),
            GlobalZIndex(9),
            Visibility::Hidden,
            overlay,
        ))
        .with_children(|o| {
            o.spawn((
                Node {
                    width: px(WINDOW.x),
                    height: px(WINDOW.y),
                    max_width: percent(96),
                    max_height: percent(92),
                    flex_direction: FlexDirection::Column,
                    row_gap: px(10),
                    padding: skin::UiSkin::window_padding(),
                    ..default()
                },
                skin.window_node(),
                skin::drop_shadow(),
                Interaction::default(),
                FocusPolicy::Block,
            ))
            .with_children(|w| {
                w.spawn((
                    Node {
                        flex_direction: FlexDirection::Row,
                        align_items: AlignItems::Center,
                        column_gap: px(12),
                        padding: UiRect::axes(px(14), px(6)),
                        min_height: px(38),
                        ..default()
                    },
                    skin.title_node(),
                ))
                .with_children(|t| {
                    title(t);
                    t.spawn((
                        Node { padding: UiRect::axes(px(12), px(3)), ..default() },
                        skin.button_node(false),
                        Button,
                        UiButton(close),
                    ))
                    .with_children(|b| {
                        b.spawn(text("Close", 14.0, skin::TEXT));
                    });
                });
                w.spawn((
                    Node {
                        flex_grow: 1.0,
                        min_height: px(0),
                        overflow: Overflow::scroll_y(),
                        padding: UiRect::all(px(6)),
                        ..default()
                    },
                    ScrollPosition::default(),
                    body,
                ));
            });
        });
}

/// Scroll a window's body by the pixels the wheel `asked` for (then cleared), kept inside the content.
pub fn scroll_body(asked: &mut f32, scroll: &mut ScrollPosition, node: &ComputedNode) {
    if *asked != 0.0 {
        let max = ((node.content_size().y - node.size().y) * node.inverse_scale_factor()).max(0.0);
        scroll.0.y = (scroll.0.y + *asked).clamp(0.0, max);
        *asked = 0.0;
    }
}

/// Show / hide the window, set its title, and rebuild the cards when what they show changed.
#[allow(clippy::too_many_arguments)]
pub fn update_relations_window(
    mut commands: Commands,
    mut ui: ResMut<UiState>,
    mut overlay: Query<&mut Visibility, With<RelationsOverlay>>,
    mut title: Query<&mut Text, (With<RelationsTitle>, Without<RelationsSubtitle>)>,
    mut subtitle: Query<&mut Text, (With<RelationsSubtitle>, Without<RelationsTitle>)>,
    mut back: Query<&mut Node, (With<RelationsBackButton>, Without<RelationsBody>)>,
    mut body: Query<(Entity, &mut ScrollPosition, &ComputedNode), With<RelationsBody>>,
    mut icons: ResMut<PersonIcons>,
    mut images: ResMut<Assets<Image>>,
    mut shown: Local<Option<(u64, String)>>,
) {
    let Ok(mut vis) = overlay.single_mut() else { return };
    let Ok((body, mut scroll, computed)) = body.single_mut() else { return };
    let Some(view) = ui.relations.as_mut() else {
        vis.set_if_neq(Visibility::Hidden);
        *shown = None;
        return;
    };
    vis.set_if_neq(Visibility::Inherited);

    scroll_body(&mut view.scroll, &mut scroll, computed);

    let key = (view.rev, crate::i18n::language());
    if shown.as_ref() == Some(&key) {
        return;
    }
    *shown = Some(key);
    scroll.0 = Vec2::ZERO;

    let (head, sub) = match &view.detail {
        Some(name) => (format!("How {name} sees others"), String::new()),
        None => ("Relations".to_string(), "Everyone in town - click a card to see how they see the others".to_string()),
    };
    if let Ok(mut t) = title.single_mut() {
        t.0 = head;
    }
    if let Ok(mut t) = subtitle.single_mut() {
        t.0 = sub;
    }
    if let Ok(mut node) = back.single_mut() {
        node.display = if view.detail.is_some() { Display::Flex } else { Display::None };
    }

    commands.entity(body).despawn_related::<Children>();
    let mut portrait = |name: &str, trader: bool, player: bool| icons.look(name, trader, player, &mut images).get(Pose::Stand);
    match view.detail.clone() {
        None => spawn_cards(&mut commands, body, view, &mut portrait),
        Some(name) => spawn_back(&mut commands, body, view, &name, &mut portrait),
    }
}

/// Cards and rows light up under the mouse.
pub fn light_relations_tiles(mut tiles: Query<(&Interaction, &mut ImageNode), (With<RelationsTile>, Changed<Interaction>)>) {
    for (interaction, mut image) in &mut tiles {
        let lit = *interaction != Interaction::None;
        *image = skin::get().slot_node(lit);
    }
}

fn spawn_cards(
    commands: &mut Commands,
    body: Entity,
    view: &RelationsView,
    portrait: &mut impl FnMut(&str, bool, bool) -> Handle<Image>,
) {
    let skin = skin::get();
    let cards: Vec<(PersonCard, Handle<Image>)> =
        view.data.cards.iter().map(|c| (c.clone(), portrait(&c.name, c.trader, false))).collect();
    commands.entity(body).with_children(|b| {
        b.spawn(Node {
            flex_direction: FlexDirection::Row,
            flex_wrap: FlexWrap::Wrap,
            column_gap: px(14),
            row_gap: px(14),
            justify_content: JustifyContent::Center,
            width: percent(100),
            ..default()
        })
        .with_children(|grid| {
            if cards.is_empty() {
                grid.spawn(text("Nobody else lives here.", 15.0, skin::MUTED));
            }
            for (card, image) in cards {
                grid.spawn((
                    Node {
                        width: px(CARD.x),
                        height: px(CARD.y),
                        flex_direction: FlexDirection::Column,
                        align_items: AlignItems::Center,
                        row_gap: px(3),
                        padding: UiRect::all(px(10)),
                        ..default()
                    },
                    skin.slot_node(false),
                    Button,
                    UiButton(UiAction::RelationCard(card.name.clone())),
                    RelationsTile,
                ))
                .with_children(|c| {
                    c.spawn((
                        Node {
                            width: percent(100),
                            height: px(112),
                            justify_content: JustifyContent::Center,
                            align_items: AlignItems::FlexEnd,
                            padding: UiRect::bottom(px(4)),
                            margin: UiRect::bottom(px(4)),
                            border_radius: skin::rounded(),
                            ..default()
                        },
                        BackgroundColor(PORTRAIT_BG),
                    ))
                    .with_children(|p| {
                        p.spawn((ImageNode::new(image), Node { height: px(100), ..default() }));
                    });
                    c.spawn((text(card.name.clone(), 18.0, skin::TITLE), skin::text_shadow()));
                    let role = match (card.work.is_empty(), card.at.is_empty()) {
                        (false, false) => format!("{}  ·  {}", card.work, card.at),
                        (false, true) => card.work.clone(),
                        (true, false) => card.at.clone(),
                        (true, true) => String::new(),
                    };
                    c.spawn(text(role, 12.0, skin::MUTED));
                    let (line, color) = match &card.to_you {
                        Some(d) if !d.label.is_empty() => (format!("To you: {}", trim_line(&d.label, 30)), skin::TEXT),
                        _ => ("Hasn't dealt with you yet".to_string(), skin::MUTED),
                    };
                    c.spawn((
                        text(line, 13.0, color),
                        TextLayout::new_with_justify(Justify::Center),
                        Node { margin: UiRect::top(px(4)), ..default() },
                    ));
                });
            }
        });
    });
}

fn spawn_back(
    commands: &mut Commands,
    body: Entity,
    view: &RelationsView,
    name: &str,
    portrait: &mut impl FnMut(&str, bool, bool) -> Handle<Image>,
) {
    let skin = skin::get();
    let card = view.data.cards.iter().find(|c| c.name == name).cloned().unwrap_or_else(|| PersonCard { name: name.to_string(), ..default() });
    let big = portrait(&card.name, card.trader, false);
    let rows: Option<Result<Vec<(DossierCard, Handle<Image>)>, String>> = view.views.get(name).map(|r| {
        r.clone().map(|views| {
            views
                .into_iter()
                .map(|d| {
                    let image = portrait(&d.who, false, d.is_player);
                    (d, image)
                })
                .collect()
        })
    });
    commands.entity(body).with_children(|b| {
        b.spawn(Node { flex_direction: FlexDirection::Row, column_gap: px(16), width: percent(100), align_items: AlignItems::FlexStart, ..default() })
            .with_children(|row| {
                // The card itself, bigger.
                row.spawn((
                    Node {
                        width: px(240),
                        flex_shrink: 0.0,
                        flex_direction: FlexDirection::Column,
                        align_items: AlignItems::Center,
                        row_gap: px(4),
                        padding: UiRect::all(px(12)),
                        ..default()
                    },
                    skin.slot_node(false),
                ))
                .with_children(|c| {
                    c.spawn((
                        Node { width: percent(100), height: px(170), justify_content: JustifyContent::Center, align_items: AlignItems::FlexEnd, padding: UiRect::bottom(px(6)), margin: UiRect::bottom(px(6)), border_radius: skin::rounded(), ..default() },
                        BackgroundColor(PORTRAIT_BG),
                    ))
                    .with_children(|p| {
                        p.spawn((ImageNode::new(big), Node { height: px(156), ..default() }));
                    });
                    c.spawn((text(card.name.clone(), 24.0, skin::TITLE), skin::text_shadow()));
                    if !card.work.is_empty() {
                        c.spawn(text(card.work.clone(), 14.0, skin::TEXT));
                    }
                    if !card.at.is_empty() {
                        c.spawn(text(format!("In {}", card.at), 13.0, skin::MUTED));
                    }
                    if !card.mood.is_empty() {
                        c.spawn(text(format!("Mood: {}", card.mood), 13.0, skin::MUTED));
                    }
                    if let Some(d) = &card.to_you {
                        c.spawn((text("What you are to them", 13.0, skin::MUTED), Node { margin: UiRect::top(px(10)), ..default() }));
                        c.spawn((text(quoted(&d.label), 15.0, skin::TITLE), TextLayout::new_with_justify(Justify::Center)));
                        if !d.summary.is_empty() {
                            c.spawn((text(trim_line(&d.summary, 200), 13.0, skin::TEXT), TextLayout::new_with_justify(Justify::Center)));
                        }
                    }
                });
                // How they see everyone else.
                row.spawn(Node { flex_grow: 1.0, flex_direction: FlexDirection::Column, row_gap: px(10), min_width: px(0), ..default() })
                    .with_children(|list| match rows {
                        None => {
                            list.spawn(text("Loading...", 15.0, skin::MUTED));
                        }
                        Some(Err(err)) => {
                            list.spawn(text(format!("Error: {err}"), 15.0, skin::WARN));
                        }
                        Some(Ok(rows)) if rows.is_empty() => {
                            list.spawn(text(format!("{name} has no impressions of anyone yet."), 15.0, skin::MUTED));
                        }
                        Some(Ok(rows)) => {
                            for (d, image) in rows {
                                view_row(list, &d, image);
                            }
                        }
                    });
            });
    });
}

fn view_row(list: &mut ChildSpawnerCommands, d: &DossierCard, image: Handle<Image>) {
    let skin = skin::get();
    list.spawn((
        Node { flex_direction: FlexDirection::Row, column_gap: px(12), padding: UiRect::all(px(10)), align_items: AlignItems::FlexStart, ..default() },
        skin.slot_node(false),
        Interaction::default(),
        RelationsTile,
    ))
    .with_children(|r| {
        r.spawn((
            Node { width: px(64), height: px(72), flex_shrink: 0.0, justify_content: JustifyContent::Center, align_items: AlignItems::FlexEnd, border_radius: skin::rounded(), ..default() },
            BackgroundColor(PORTRAIT_BG),
        ))
        .with_children(|p| {
            let tint = if d.dead { Color::srgba(0.6, 0.6, 0.6, 0.6) } else { Color::WHITE };
            p.spawn((ImageNode::new(image).with_color(tint), Node { height: px(66), ..default() }));
        });
        r.spawn(Node { flex_direction: FlexDirection::Column, row_gap: px(3), flex_grow: 1.0, min_width: px(0), ..default() })
            .with_children(|t| {
                let who = match (d.is_player, d.dead) {
                    (true, _) => format!("{} (you)", d.who),
                    (_, true) => format!("{} (dead)", d.who),
                    _ => d.who.clone(),
                };
                t.spawn(Node { flex_direction: FlexDirection::Row, column_gap: px(10), align_items: AlignItems::Baseline, ..default() })
                    .with_children(|h| {
                        h.spawn((text(who, 17.0, skin::TITLE), skin::text_shadow()));
                        if !d.label.is_empty() {
                            h.spawn(text(quoted(&d.label), 15.0, skin::TEXT));
                        }
                    });
                if !d.summary.is_empty() {
                    t.spawn(text(trim_line(&d.summary, 260), 13.0, skin::TEXT));
                }
                let tail = dealings(&d.counts, &d.last);
                if !tail.is_empty() {
                    t.spawn((text(trim_line(&tail, 160), 12.0, skin::MUTED), crate::i18n::Verbatim));
                }
            });
    });
}

/// A label in quotes, translated first (the quotes would keep the whole from matching).
fn quoted(label: &str) -> String {
    format!("\u{201c}{}\u{201d}", crate::i18n::tr(label))
}

/// "talked with you 2×, gave you something 1×" and when they last met, each piece translated on
/// its own: run together, a loose template could grab the whole line.
fn dealings(counts: &str, last: &str) -> String {
    let mut parts: Vec<String> = counts
        .split(", ")
        .filter(|p| !p.trim().is_empty())
        .map(|p| match p.rsplit_once(' ') {
            Some((phrase, n)) if n.ends_with('\u{d7}') => format!("{} {n}", crate::i18n::tr(phrase)),
            _ => crate::i18n::tr(p),
        })
        .collect();
    if !last.is_empty() {
        parts.push(crate::i18n::tr(&format!("last {last}")));
    }
    parts.join("  \u{b7}  ")
}
