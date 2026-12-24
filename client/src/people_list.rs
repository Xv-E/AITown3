//! The strip of people cards on the left: everyone, one click to switch.
//!
//! Shown next to the People panel (Debug) and, on its own, while the camera follows someone
//! (`UiState::follow`): then a card moves the camera to that person instead.

use bevy::input::mouse::{AccumulatedMouseScroll, MouseScrollUnit};
use bevy::prelude::*;
use bevy::ui::FocusPolicy;

use crate::icons::{person_tint, PersonIcons, Pose};
use crate::net::{trim_line, NetBridge, WorldSnapshot};
use crate::ui::{button, line, npc_names, ButtonColors, UiAction, UiButton, UiState, MUTED, TEXT, TITLE};

/// Screen space the strip takes, so the People panel can sit beside it.
pub const LIST_LEFT: f32 = 16.0;
pub const LIST_WIDTH: f32 = 216.0;
pub const LIST_RIGHT: f32 = LIST_LEFT + LIST_WIDTH;
/// Under the clock in the corner.
pub const LIST_TOP: f32 = 92.0;
const CARD_HEIGHT: f32 = 54.0;
const CARD_GAP: f32 = 4.0;

#[derive(Component)]
pub struct PeopleList;

#[derive(Component)]
pub struct PeopleCards;

#[derive(Component)]
pub struct PeopleFoot;

pub fn setup_people_list(mut commands: Commands) {
    commands
        .spawn((
            Node {
                position_type: PositionType::Absolute,
                top: px(LIST_TOP),
                left: px(LIST_LEFT),
                width: px(LIST_WIDTH),
                bottom: px(64),
                flex_direction: FlexDirection::Column,
                row_gap: px(6),
                padding: UiRect::all(px(8)),
                border: UiRect::all(px(crate::skin::PANEL_BORDER)),
                border_radius: crate::skin::rounded(),
                ..default()
            },
            crate::skin::panel(),
            Interaction::default(),
            FocusPolicy::Block,
            GlobalZIndex(5),
            Visibility::Hidden,
            PeopleList,
        ))
        .with_children(|p| {
            p.spawn((
                Node {
                    flex_grow: 1.0,
                    min_height: px(0),
                    flex_direction: FlexDirection::Column,
                    row_gap: px(CARD_GAP),
                    overflow: Overflow::scroll_y(),
                    ..default()
                },
                ScrollPosition::default(),
                PeopleCards,
            ));
            p.spawn((Node { flex_direction: FlexDirection::Column, flex_shrink: 0.0, ..default() }, PeopleFoot));
        });
}

/// Whose card is lit: the person followed, else the one the People panel shows.
fn picked(ui: &UiState) -> Option<&str> {
    ui.history.as_ref().map(|v| v.name.as_str()).or(ui.follow.as_deref())
}

/// The mouse is over the strip (its wheel then scrolls the cards, not the panel beside it).
pub fn pointer_on_list(windows: &Query<&Window>, ui: &UiState) -> bool {
    let shown = ui.world_map.is_none() && picked(ui).is_some();
    let Some(at) = windows.single().ok().and_then(crate::ui::screen_cursor) else { return false };
    shown && (LIST_LEFT..LIST_RIGHT).contains(&at.x) && at.y > LIST_TOP
}

/// Where to scroll so card `index` is in view.
fn reveal(at: f32, index: usize, seen: f32) -> f32 {
    let top = index as f32 * (CARD_HEIGHT + CARD_GAP);
    at.min(top).max(top + CARD_HEIGHT - seen)
}

#[derive(Default)]
pub struct Shown {
    cards: String,
    foot: String,
    picked: String,
}

#[allow(clippy::too_many_arguments)]
pub fn update_people_list(
    mut commands: Commands,
    ui: Res<UiState>,
    world: Res<WorldSnapshot>,
    windows: Query<&Window>,
    wheel: Res<AccumulatedMouseScroll>,
    mut list: Query<&mut Visibility, With<PeopleList>>,
    mut cards: Query<(Entity, &mut ScrollPosition, &ComputedNode), With<PeopleCards>>,
    foot: Query<Entity, With<PeopleFoot>>,
    mut icons: ResMut<PersonIcons>,
    mut images: ResMut<Assets<Image>>,
    mut shown: Local<Shown>,
) {
    let (Ok(mut vis), Ok((cards, mut scroll, node)), Ok(foot)) = (list.single_mut(), cards.single_mut(), foot.single())
    else {
        return;
    };
    let Some(name) = picked(&ui).filter(|_| ui.world_map.is_none()) else {
        vis.set_if_neq(Visibility::Hidden);
        return;
    };
    vis.set_if_neq(Visibility::Visible);

    let people: Vec<_> = npc_names(&world)
        .into_iter()
        .map(|n| {
            let c = world.character(&n);
            let doing = world.activity(&n).map(|a| if a.doing.is_empty() { a.state_label.clone() } else { a.doing.clone() });
            let place = c.and_then(|c| c.location.clone()).unwrap_or_default();
            (n, c.is_none_or(|c| c.alive), c.is_some_and(|c| c.trader), place, trim_line(&doing.unwrap_or_default(), 26))
        })
        .collect();

    let scale = node.inverse_scale_factor();
    let seen = node.size().y * scale;
    let max = (people.len() as f32 * (CARD_HEIGHT + CARD_GAP) - CARD_GAP - seen).max(0.0);
    if wheel.delta.y != 0.0 && pointer_on_list(&windows, &ui) {
        let step = if wheel.unit == MouseScrollUnit::Line { 58.0 } else { 1.0 };
        scroll.0.y = (scroll.0.y - wheel.delta.y * step).clamp(0.0, max);
    }
    if shown.picked != name && seen > 0.0 {
        shown.picked = name.to_string();
        if let Some(i) = people.iter().position(|p| p.0 == name) {
            scroll.0.y = reveal(scroll.0.y, i, seen).clamp(0.0, max);
        }
    }

    let signature = format!("{name}|{people:?}");
    if shown.cards != signature {
        shown.cards = signature;
        commands.entity(cards).despawn_related::<Children>();
        commands.entity(cards).with_children(|p| {
            for (n, alive, trader, place, doing) in &people {
                let on = n == name;
                let base = if on { Color::srgba(1.0, 0.80, 0.45, 0.30) } else { Color::srgba(0.0, 0.0, 0.0, 0.22) };
                p.spawn((
                    Button,
                    UiButton(UiAction::PickPerson(n.clone())),
                    ButtonColors { base, hover: Color::srgba(1.0, 0.80, 0.5, 0.40) },
                    Node {
                        height: px(CARD_HEIGHT),
                        flex_shrink: 0.0,
                        align_items: AlignItems::Center,
                        column_gap: px(8),
                        padding: UiRect::horizontal(px(6)),
                        border_radius: BorderRadius::all(px(8)),
                        overflow: Overflow::clip(),
                        ..default()
                    },
                    BackgroundColor(base),
                ))
                .with_children(|b| {
                    let image = icons.look(n, *trader, false, &mut images).get(Pose::Stand);
                    b.spawn((
                        ImageNode { image, color: person_tint(*alive), ..default() },
                        Node { width: px(42), height: px(42), flex_shrink: 0.0, ..default() },
                    ));
                    b.spawn(Node { flex_direction: FlexDirection::Column, ..default() }).with_children(|t| {
                        line(t, n.clone(), if on { TITLE } else { TEXT }, 14.0);
                        line(t, place.clone(), MUTED, 11.0);
                        if !doing.is_empty() {
                            line(t, doing.clone(), MUTED, 11.0);
                        }
                    });
                });
            }
        });
    }

    // What can be done with the picked person.
    let foot_key = format!("{name}|{}|{:?}|{}", ui.history.is_some(), ui.follow, world.player.invisible);
    if shown.foot != foot_key {
        shown.foot = foot_key;
        commands.entity(foot).despawn_related::<Children>();
        commands.entity(foot).with_children(|p| {
            if ui.follow.is_none() {
                let label = if world.player.invisible { "Follow with the camera" } else { "Go invisible and follow" };
                button(p, label, UiAction::Follow(name.to_string()), 14.0, false, true);
            } else if ui.history.is_none() {
                button(p, "Details", UiAction::FollowDetails, 14.0, false, true);
            }
            if ui.follow.is_some() {
                button(p, "Stop following", UiAction::StopFollowing, 14.0, false, true);
            }
        });
    }
}

/// Ends the following when the person is gone, and tells the server whom the camera is on:
/// people far from the player are not simulated, except around them (agent/lod.py).
pub fn sync_follow(mut ui: ResMut<UiState>, world: Res<WorldSnapshot>, net: Res<NetBridge>, mut sent: Local<Option<String>>) {
    if !world.online {
        return;
    }
    if ui.follow.as_ref().is_some_and(|n| world.character(n).is_none()) {
        ui.follow = None;
        ui.toast("The person you were following is gone.");
    }
    let now = ui.follow.clone().unwrap_or_default();
    // Also once at the start: an earlier client may have quit while following someone.
    if sent.as_ref() != Some(&now) {
        net.watch(&now);
        *sent = Some(now);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_card_switches_the_panel_and_the_camera() {
        let mut ui = UiState::default();
        ui.open_people("Ada", "plan");
        ui.pick_person("Bea".into());
        let view = ui.history.as_ref().unwrap();
        assert_eq!(view.name, "Bea");
        assert!(view.page == crate::ui::NpcPage::Plan, "the page stays");
        assert_eq!(ui.follow, None, "looking someone up does not move the camera");
        ui.follow = Some("Ada".into());
        ui.pick_person("Bea".into());
        assert_eq!(ui.follow.as_deref(), Some("Bea"));
    }

    #[test]
    fn the_picked_card_is_scrolled_into_view() {
        let step = CARD_HEIGHT + CARD_GAP;
        assert_eq!(reveal(0.0, 1, 300.0), 0.0, "already in view");
        assert_eq!(reveal(0.0, 10, 300.0), 10.0 * step + CARD_HEIGHT - 300.0, "below: just far enough");
        assert_eq!(reveal(900.0, 2, 300.0), 2.0 * step, "above: its top");
    }
}
