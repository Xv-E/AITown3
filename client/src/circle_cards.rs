//! The Circles window (Debug): every circle as a card with the faces of who is in it and what is
//! only theirs, then the closest pairs. Click a face for that person's People panel; their Knows
//! page has the same circles as small cards, which lead back here.
//! State lives in `UiState::circles_view` / `UiState::circles`; this module only draws it.

use bevy::prelude::*;

use crate::icons::{PersonIcons, Pose};
use crate::net::{trim_line, CircleInfo, CirclesData, ClosePair, WorldSnapshot};
use crate::relation_cards::{font, scroll_body, spawn_window, text, RelationsTile, PORTRAIT_BG};
use crate::skin;
use crate::ui::{UiAction, UiButton, UiState};

/// Two circle cards side by side in the window; three pairs.
const CARD_WIDTH: f32 = 408.0;
const PAIR_WIDTH: f32 = 267.0;
/// A figure's height on a circle's card, in a pair, and on the People panel's small cards.
const FACE: f32 = 84.0;
const PAIR_FACE: f32 = 56.0;
const SMALL_FACE: f32 = 44.0;
/// Things of their own listed on a card (the rest as a number).
const THINGS: usize = 6;

/// The open Circles window.
#[derive(Default)]
pub struct CirclesView {
    /// The circle it was opened on (its members): lit, and first in its group.
    pub picked: Option<Vec<String>>,
    /// Pixels the wheel asked to scroll (applied and cleared by the window).
    pub scroll: f32,
}

#[derive(Component)]
pub struct CirclesOverlay;
#[derive(Component)]
pub struct CirclesSubtitle;
#[derive(Component)]
pub struct CirclesBody;

pub fn setup_circles_window(mut commands: Commands) {
    spawn_window(&mut commands, UiAction::CloseCircles, CirclesOverlay, CirclesBody, |t| {
        t.spawn((text("Circles", 22.0, skin::TITLE), skin::text_shadow()));
        t.spawn((text("", 12.0, skin::MUTED), Node { flex_grow: 1.0, ..default() }, CirclesSubtitle));
    });
}

/// The circles `name` is in: (a circle already, its members). Those not quite one yet come last.
pub fn circles_of<'a>(data: Option<&'a CirclesData>, name: &str) -> Vec<(bool, &'a [String])> {
    let Some(d) = data else { return Vec::new() };
    let all = d.circles.iter().map(|c| (true, c)).chain(d.almost.iter().map(|c| (false, c)));
    all.filter(|(_, c)| c.members.iter().any(|m| m == name)).map(|(real, c)| (real, c.members.as_slice())).collect()
}

/// Every card in order: (a circle already, the one picked, the circle). The picked one leads.
fn in_order<'a>(data: &'a CirclesData, picked: Option<&[String]>) -> Vec<(bool, bool, &'a CircleInfo)> {
    let all = data.circles.iter().map(|c| (true, c)).chain(data.almost.iter().map(|c| (false, c)));
    let mut cards: Vec<_> = all.map(|(real, c)| (real, picked == Some(c.members.as_slice()), c)).collect();
    cards.sort_by_key(|(_, on, _)| !on);
    cards
}

#[allow(clippy::too_many_arguments)]
pub fn update_circles_window(
    mut commands: Commands,
    mut ui: ResMut<UiState>,
    world: Res<WorldSnapshot>,
    mut overlay: Query<&mut Visibility, With<CirclesOverlay>>,
    mut subtitle: Query<&mut Text, With<CirclesSubtitle>>,
    mut body: Query<(Entity, &mut ScrollPosition, &ComputedNode), With<CirclesBody>>,
    mut icons: ResMut<PersonIcons>,
    mut images: ResMut<Assets<Image>>,
    mut shown: Local<Option<String>>,
) {
    let Ok(mut vis) = overlay.single_mut() else { return };
    let Ok((body, mut scroll, computed)) = body.single_mut() else { return };
    let ui = ui.bypass_change_detection();
    let Some(view) = ui.circles_view.as_mut() else {
        vis.set_if_neq(Visibility::Hidden);
        *shown = None;
        return;
    };
    vis.set_if_neq(Visibility::Inherited);
    scroll_body(&mut view.scroll, &mut scroll, computed);

    let key = format!("{:?}|{:?}|{}", view.picked, ui.circles, crate::i18n::language());
    if shown.as_ref() == Some(&key) {
        return;
    }
    *shown = Some(key);
    scroll.0 = Vec2::ZERO;

    if let Ok(mut t) = subtitle.single_mut() {
        t.0 = ui.circles.as_ref().map_or(String::new(), |d| {
            format!("{} circles among {} people  ·  {} things told from one to another", d.circles.len(), d.people, d.shared)
        });
    }
    let mut face = |name: &str| face_of(name, &world, &mut icons, &mut images);
    commands.entity(body).despawn_related::<Children>();
    commands.entity(body).with_children(|b| {
        b.spawn(Node { flex_direction: FlexDirection::Column, row_gap: px(12), width: percent(100), ..default() }).with_children(|b| {
            let Some(data) = &ui.circles else {
                b.spawn(text("Loading...", 15.0, skin::MUTED));
                return;
            };
            let cards = in_order(data, view.picked.as_deref());
            if cards.is_empty() {
                b.spawn(text("No circles yet: they grow when people tell each other things.", 15.0, skin::MUTED));
            }
            b.spawn(grid()).with_children(|g| {
                for (real, on, circle) in cards {
                    circle_card(g, circle, real, on, data.own, &mut face);
                }
            });
            if !data.pairs.is_empty() {
                b.spawn((text("Closest pairs", 17.0, skin::TITLE), skin::text_shadow()));
                b.spawn(text(format!("Both need {}: times closer than usual, each way", data.link), 12.0, skin::MUTED));
                b.spawn(grid()).with_children(|g| {
                    for pair in &data.pairs {
                        pair_card(g, pair, &mut face);
                    }
                });
            }
        });
    });
}

/// The person's figure, the same as in town.
pub fn face_of(name: &str, world: &WorldSnapshot, icons: &mut PersonIcons, images: &mut Assets<Image>) -> Handle<Image> {
    let trader = world.character(name).is_some_and(|c| c.trader);
    icons.look(name, trader, name == world.player.name, images).get(Pose::Stand)
}

fn grid() -> Node {
    Node { flex_wrap: FlexWrap::Wrap, column_gap: px(12), row_gap: px(12), align_items: AlignItems::Stretch, width: percent(100), ..default() }
}

/// One person: figure over name. Lights up under the mouse; a click opens their People panel.
fn face_tile(p: &mut ChildSpawnerCommands, name: &str, image: Handle<Image>, height: f32) {
    p.spawn((
        Node {
            width: px(height + 6.0),
            flex_shrink: 0.0,
            flex_direction: FlexDirection::Column,
            align_items: AlignItems::Center,
            row_gap: px(3),
            padding: UiRect::all(px(6)),
            ..default()
        },
        skin::get().slot_node(false),
        Button,
        UiButton(UiAction::Person(name.to_string())),
        RelationsTile,
    ))
    .with_children(|t| {
        portrait(t, image, height);
        t.spawn((text(trim_line(name, 12), 14.0, skin::TITLE), skin::text_shadow()));
    });
}

fn portrait(p: &mut ChildSpawnerCommands, image: Handle<Image>, height: f32) {
    p.spawn((
        Node { width: percent(100), justify_content: JustifyContent::Center, padding: UiRect::vertical(px(3)), border_radius: skin::rounded(), ..default() },
        BackgroundColor(PORTRAIT_BG),
    ))
    .with_children(|b| {
        b.spawn((ImageNode::new(image), Node { height: px(height), ..default() }));
    });
}

fn circle_card(g: &mut ChildSpawnerCommands, c: &CircleInfo, real: bool, on: bool, own: usize, face: &mut impl FnMut(&str) -> Handle<Image>) {
    g.spawn((
        Node { width: px(CARD_WIDTH), flex_direction: FlexDirection::Column, row_gap: px(5), padding: UiRect::all(px(12)), ..default() },
        skin::get().slot_node(on),
    ))
    .with_children(|card| {
        if !real {
            card.spawn(text("Not a circle yet", 13.0, skin::WARN));
        }
        card.spawn(Node { flex_wrap: FlexWrap::Wrap, column_gap: px(6), row_gap: px(6), margin: UiRect::bottom(px(4)), ..default() })
            .with_children(|row| {
                for name in &c.members {
                    face_tile(row, name, face(name), FACE);
                }
            });
        card.spawn(text(format!("Only theirs: {}, of {own} needed", c.ours.len()), 13.0, skin::MUTED));
        for o in c.ours.iter().take(THINGS) {
            let what = if o.text.is_empty() { &o.name } else { &o.text };
            card.spawn(text(trim_line(what, 110), 14.0, skin::TEXT));
            if o.outside > 0 {
                card.spawn((text(format!("{} outside know it too", o.outside), 12.0, skin::MUTED), Node { margin: UiRect::left(px(12)), ..default() }));
            }
        }
        if c.ours.len() > THINGS {
            card.spawn(text(format!("+{} more", c.ours.len() - THINGS), 13.0, skin::MUTED));
        }
    });
}

/// Two people and how many times closer than usual each feels to the other.
fn pair_card(g: &mut ChildSpawnerCommands, p: &ClosePair, face: &mut impl FnMut(&str) -> Handle<Image>) {
    g.spawn((
        Node { width: px(PAIR_WIDTH), align_items: AlignItems::Center, justify_content: JustifyContent::SpaceBetween, padding: UiRect::all(px(8)), ..default() },
        skin::get().slot_node(false),
    ))
    .with_children(|card| {
        face_tile(card, &p.a, face(&p.a), PAIR_FACE);
        card.spawn(Node { flex_direction: FlexDirection::Column, align_items: AlignItems::Center, row_gap: px(3), ..default() }).with_children(|m| {
            m.spawn((
                Text::new(format!("{:.1} / {:.1}", p.ab, p.ba)),
                font(17.0),
                TextColor(if p.linked { skin::GOOD } else { skin::MUTED }),
            ));
            m.spawn(text(if p.linked { "close" } else { "not close enough" }, 12.0, skin::MUTED));
        });
        face_tile(card, &p.b, face(&p.b), PAIR_FACE);
    });
}

/// The People panel's circles: a small card each, with everyone's face; a click opens the window on it.
pub fn small_cards(p: &mut ChildSpawnerCommands, mine: &[(bool, &[String])], face: &mut impl FnMut(&str) -> Handle<Image>) {
    p.spawn(Node { flex_shrink: 0.0, margin: UiRect::top(px(4)), ..grid() }).with_children(|row| {
        for (real, members) in mine {
            row.spawn((
                Node { flex_direction: FlexDirection::Column, row_gap: px(4), padding: UiRect::all(px(8)), ..default() },
                skin::get().slot_node(false),
                Button,
                UiButton(UiAction::Circle(members.to_vec())),
                RelationsTile,
            ))
            .with_children(|card| {
                if !real {
                    card.spawn(text("Not a circle yet", 12.0, skin::WARN));
                }
                card.spawn(Node { flex_wrap: FlexWrap::Wrap, column_gap: px(6), row_gap: px(4), ..default() }).with_children(|faces| {
                    for name in members.iter() {
                        faces
                            .spawn(Node { width: px(SMALL_FACE + 18.0), flex_direction: FlexDirection::Column, align_items: AlignItems::Center, ..default() })
                            .with_children(|t| {
                                portrait(t, face(name), SMALL_FACE);
                                t.spawn(text(trim_line(name, 10), 12.0, skin::TEXT));
                            });
                    }
                });
            });
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn town() -> CirclesData {
        let who = |names: &[&str]| CircleInfo { members: names.iter().map(|n| n.to_string()).collect(), ours: Vec::new() };
        CirclesData { circles: vec![who(&["Ada", "Bo", "Cleo"])], almost: vec![who(&["Cleo", "Dan", "Eve"])], ..Default::default() }
    }

    #[test]
    fn a_person_leads_to_every_circle_they_are_in() {
        let data = town();
        let found = |name: &str| circles_of(Some(&data), name).iter().map(|(real, m)| (*real, m[0].clone())).collect::<Vec<_>>();
        assert_eq!(found("Ada"), [(true, "Ada".to_string())]);
        assert_eq!(found("Cleo"), [(true, "Ada".to_string()), (false, "Cleo".to_string())]);
        assert!(found("Finn").is_empty());
    }

    #[test]
    fn the_circle_it_was_opened_on_leads_and_is_lit() {
        let data = town();
        let order = |picked: Option<&[String]>| in_order(&data, picked).iter().map(|(real, on, c)| (*real, *on, c.members[0].clone())).collect::<Vec<_>>();
        assert_eq!(order(None), [(true, false, "Ada".to_string()), (false, false, "Cleo".to_string())]);
        assert_eq!(order(Some(&data.almost[0].members)), [(false, true, "Cleo".to_string()), (true, false, "Ada".to_string())]);
    }
}
