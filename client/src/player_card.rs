//! The card in the top-left corner: your portrait, name, where you are, health, and a lamp
//! that says whether the NPCs are running.

use bevy::prelude::*;

use crate::icons::{person_tint, PersonIcons, Pose};
use crate::net::WorldSnapshot;
use crate::ui::{UiState, MUTED, TEXT, TITLE};

const HP: Color = Color::srgb(0.82, 0.22, 0.20);
const RUNNING: Color = Color::srgb(0.45, 0.82, 0.42);
const PAUSED: Color = Color::srgb(0.96, 0.74, 0.30);

#[derive(Component)]
pub struct PlayerCard;

#[derive(Component)]
pub struct Portrait;

#[derive(Component)]
pub struct HealthFill;

#[derive(Component)]
pub struct HealthRow;

#[derive(Component)]
pub struct Lamp;

#[derive(Component, Clone, Copy)]
pub enum CardText {
    Name,
    Place,
    Health,
    Npcs,
}

pub fn setup_player_card(mut commands: Commands) {
    let text = |size: f32, color: Color, which: CardText| {
        (Text::new(""), TextFont { font_size: size, ..default() }, TextColor(color), crate::skin::text_shadow(), which)
    };
    let row = |gap: f32| Node { align_items: AlignItems::Center, column_gap: px(gap), ..default() };
    commands
        .spawn((
            Node {
                position_type: PositionType::Absolute,
                top: px(10),
                left: px(16),
                align_items: AlignItems::Center,
                column_gap: px(10),
                padding: UiRect::new(px(8), px(14), px(5), px(5)),
                border: UiRect::all(px(crate::skin::PANEL_BORDER)),
                border_radius: crate::skin::rounded(),
                ..default()
            },
            crate::skin::panel(),
            Visibility::Hidden,
            PlayerCard,
        ))
        .with_children(|card| {
            card.spawn((
                Node { width: px(52), height: px(52), padding: UiRect::all(px(3)), flex_shrink: 0.0, ..default() },
                crate::skin::get().slot_node(false),
            ))
            .with_children(|slot| {
                slot.spawn((ImageNode::default(), Node { width: px(46), height: px(46), ..default() }, Portrait));
            });
            card.spawn(Node { flex_direction: FlexDirection::Column, row_gap: px(2), ..default() }).with_children(|c| {
                c.spawn(row(10.0)).with_children(|r| {
                    r.spawn(text(17.0, TITLE, CardText::Name));
                    r.spawn(text(13.0, TEXT, CardText::Place));
                });
                c.spawn((row(8.0), HealthRow)).with_children(|r| {
                    r.spawn((
                        Node {
                            width: px(120),
                            height: px(12),
                            border: UiRect::all(px(2)),
                            border_radius: BorderRadius::MAX,
                            overflow: Overflow::clip(),
                            ..default()
                        },
                        BackgroundColor(Color::srgba(0.0, 0.0, 0.0, 0.5)),
                        BorderColor::all(Color::srgb_u8(46, 30, 26)),
                    ))
                    .with_children(|track| {
                        track.spawn((
                            Node { width: percent(100), height: percent(100), border_radius: BorderRadius::MAX, ..default() },
                            BackgroundColor(HP),
                            HealthFill,
                        ));
                    });
                    r.spawn(text(12.0, TEXT, CardText::Health));
                });
                c.spawn(row(6.0)).with_children(|r| {
                    r.spawn((
                        Node { width: px(8), height: px(8), border_radius: BorderRadius::MAX, ..default() },
                        BackgroundColor(PAUSED),
                        Lamp,
                    ));
                    r.spawn(text(12.0, MUTED, CardText::Npcs));
                });
            });
        });
}

#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn update_player_card(
    world: Res<WorldSnapshot>,
    ui: Res<UiState>,
    mut card: Query<&mut Visibility, With<PlayerCard>>,
    mut portrait: Query<&mut ImageNode, With<Portrait>>,
    mut health: Query<&mut Node, (With<HealthRow>, Without<HealthFill>)>,
    mut fill: Query<&mut Node, (With<HealthFill>, Without<HealthRow>)>,
    mut lamp: Query<&mut BackgroundColor, With<Lamp>>,
    mut texts: Query<(&CardText, &mut Text)>,
    mut icons: ResMut<PersonIcons>,
    mut images: ResMut<Assets<Image>>,
) {
    let p = &world.player;
    let shown = world.online && !ui.debug_visible;
    for mut vis in &mut card {
        vis.set_if_neq(if shown { Visibility::Inherited } else { Visibility::Hidden });
    }
    if !shown {
        return;
    }
    if let Ok(mut image) = portrait.single_mut() {
        let look = icons.look(&p.name, false, true, &mut images).get(Pose::Stand);
        let tint = person_tint(p.alive).with_alpha(if p.invisible { 0.4 } else { 1.0 });
        if image.image != look || image.color != tint {
            image.image = look;
            image.color = tint;
        }
    }
    // Survival worlds already show health with food and water, under the clock (crate::hud).
    let display = if p.survival.is_some() { Display::None } else { Display::Flex };
    for mut node in &mut health {
        if node.display != display {
            node.display = display;
        }
    }
    let width = percent((p.hp.max(0) as f32 / p.max_hp().max(1) as f32 * 100.0).min(100.0));
    for mut node in &mut fill {
        if node.width != width {
            node.width = width;
        }
    }
    for mut color in &mut lamp {
        color.set_if_neq(BackgroundColor(if ui.sim_running { RUNNING } else { PAUSED }));
    }
    for (which, mut text) in &mut texts {
        let value = match which {
            CardText::Name => p.name.clone(),
            CardText::Place => world.current_location.name.clone(),
            CardText::Health => format!("{}/{}", p.hp.max(0), p.max_hp()),
            CardText::Npcs if ui.sim_running => "NPCs running".to_string(),
            CardText::Npcs => "NPCs paused".to_string(),
        };
        if crate::i18n::differs(&text.0, &value) {
            text.0 = value;
        }
    }
}
