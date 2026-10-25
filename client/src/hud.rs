//! Survival HUD: HP / food / water bars with status effects (top-right, under the clock)
//! and a red vignette when the player is in danger. Hidden in worlds without survival.

use bevy::prelude::*;
use std::time::Instant;

use crate::net::WorldSnapshot;

const BAR_WIDTH: f32 = 170.0;

const PANEL_BG: Color = Color::srgba(0.04, 0.05, 0.07, 0.85);
const PANEL_BORDER: Color = Color::srgba(0.55, 0.50, 0.38, 0.9);
const TEXT_DIM: Color = Color::srgb(0.70, 0.70, 0.64);
const WARN: Color = Color::srgb(0.96, 0.74, 0.30);
const DANGER: Color = Color::srgb(0.95, 0.32, 0.28);

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Vital {
    Health,
    Food,
    Water,
}

impl Vital {
    fn label(self) -> &'static str {
        match self {
            Vital::Health => "HP",
            Vital::Food => "FOOD",
            Vital::Water => "WATER",
        }
    }

    fn color(self) -> Color {
        match self {
            Vital::Health => Color::srgb(0.82, 0.22, 0.20),
            Vital::Food => Color::srgb(0.86, 0.58, 0.20),
            Vital::Water => Color::srgb(0.25, 0.58, 0.90),
        }
    }

    /// (current, max) for the player, None if this vital isn't tracked.
    fn read(self, world: &WorldSnapshot) -> Option<(f32, f32)> {
        let p = &world.player;
        match self {
            Vital::Health => Some((p.hp.max(0) as f32, p.max_hp() as f32)),
            Vital::Food => p.survival.as_ref().map(|s| (s.satiety, s.satiety_max)),
            Vital::Water => p.survival.as_ref().map(|s| (s.hydration, s.hydration_max)),
        }
    }
}

#[derive(Component)]
pub struct VitalsPanel;

#[derive(Component)]
pub struct VitalFill(Vital);

#[derive(Component)]
pub struct VitalValue(Vital);

#[derive(Component)]
pub struct StatusEffects;

#[derive(Component)]
pub struct DangerOverlay;

pub fn setup_hud(mut commands: Commands) {
    // Danger vignette (red, pulses when low on health / starving).
    commands.spawn((
        Node {
            position_type: PositionType::Absolute,
            width: percent(100),
            height: percent(100),
            border: UiRect::all(px(28)),
            ..default()
        },
        BorderColor::all(Color::NONE),
        GlobalZIndex(-5),
        DangerOverlay,
    ));

    commands
        .spawn((
            Node {
                position_type: PositionType::Absolute,
                top: px(104),
                right: px(16),
                flex_direction: FlexDirection::Column,
                row_gap: px(4),
                padding: UiRect::all(px(8)),
                border: UiRect::all(px(1)),
                display: Display::None,
                ..default()
            },
            BackgroundColor(PANEL_BG),
            BorderColor::all(PANEL_BORDER),
            VitalsPanel,
        ))
        .with_children(|panel| {
            for vital in [Vital::Health, Vital::Food, Vital::Water] {
                panel
                    .spawn(Node {
                        flex_direction: FlexDirection::Row,
                        align_items: AlignItems::Center,
                        column_gap: px(8),
                        ..default()
                    })
                    .with_children(|row| {
                        row.spawn((
                            Text::new(vital.label()),
                            TextFont {
                                font_size: 12.0,
                                ..default()
                            },
                            TextColor(TEXT_DIM),
                            Node {
                                width: px(44),
                                ..default()
                            },
                        ));
                        row.spawn((
                            Node {
                                width: px(BAR_WIDTH),
                                height: px(11),
                                border: UiRect::all(px(1)),
                                ..default()
                            },
                            BackgroundColor(Color::srgba(0.0, 0.0, 0.0, 0.6)),
                            BorderColor::all(Color::srgba(1.0, 1.0, 1.0, 0.18)),
                        ))
                        .with_children(|track| {
                            track.spawn((
                                Node {
                                    width: percent(100),
                                    height: percent(100),
                                    ..default()
                                },
                                BackgroundColor(vital.color()),
                                VitalFill(vital),
                            ));
                        });
                        row.spawn((
                            Text::new(""),
                            TextFont {
                                font_size: 12.0,
                                ..default()
                            },
                            TextColor(Color::srgb(0.90, 0.90, 0.86)),
                            Node {
                                width: px(56),
                                ..default()
                            },
                            VitalValue(vital),
                        ));
                    });
            }
            panel.spawn((
                Text::new(""),
                TextFont {
                    font_size: 13.0,
                    ..default()
                },
                TextColor(WARN),
                StatusEffects,
            ));
        });
}

fn set_text(text: &mut Text, value: String) {
    if text.0 != value {
        text.0 = value;
    }
}

fn has_survival(world: &WorldSnapshot) -> bool {
    world.online && world.found && world.player.survival.is_some()
}

pub fn update_vitals(
    world: Res<WorldSnapshot>,
    mut panel: Query<&mut Node, (With<VitalsPanel>, Without<VitalFill>)>,
    mut fills: Query<(&VitalFill, &mut Node, &mut BackgroundColor), Without<VitalsPanel>>,
    mut values: Query<(&VitalValue, &mut Text)>,
) {
    let shown = has_survival(&world);
    if let Ok(mut node) = panel.single_mut() {
        let display = if shown { Display::Flex } else { Display::None };
        if node.display != display {
            node.display = display;
        }
    }
    if !shown {
        return;
    }
    let t = time_secs();
    for (fill, mut node, mut bg) in &mut fills {
        let Some((cur, max)) = fill.0.read(&world) else {
            continue;
        };
        let ratio = (cur / max.max(1.0)).clamp(0.0, 1.0);
        let width = percent(ratio * 100.0);
        if node.width != width {
            node.width = width;
        }
        // Low bars blink.
        let base = fill.0.color();
        let next = if ratio < 0.15 && (t * 3.0).sin() > 0.0 {
            base.lighter(0.25)
        } else {
            base
        };
        if bg.0 != next {
            bg.0 = next;
        }
    }
    for (value, mut text) in &mut values {
        let label = value
            .0
            .read(&world)
            .map(|(cur, max)| format!("{:.0}/{:.0}", cur, max))
            .unwrap_or_default();
        set_text(&mut text, label);
    }
}

pub fn update_status_effects(
    world: Res<WorldSnapshot>,
    mut effects: Query<(&mut Text, &mut TextColor), With<StatusEffects>>,
) {
    let Ok((mut text, mut color)) = effects.single_mut() else {
        return;
    };
    let badges = world
        .player
        .survival
        .as_ref()
        .map(|s| s.status.clone())
        .unwrap_or_default();
    let line = badges
        .iter()
        .map(|b| format!("[{}]", b.label))
        .collect::<Vec<_>>()
        .join(" ");
    let next = if badges.iter().any(|b| b.level == "danger") {
        DANGER
    } else {
        WARN
    };
    if color.0 != next {
        color.0 = next;
    }
    set_text(&mut text, line);
}

pub fn update_danger_overlay(
    world: Res<WorldSnapshot>,
    mut query: Query<&mut BorderColor, With<DangerOverlay>>,
) {
    let Ok(mut border) = query.single_mut() else {
        return;
    };
    let p = &world.player;
    let hp_ratio = p.hp.max(0) as f32 / p.max_hp().max(1) as f32;
    let critical_need = p.survival.as_ref().is_some_and(|s| {
        ["critical", "empty"].contains(&s.satiety_level.as_str())
            || ["critical", "empty"].contains(&s.hydration_level.as_str())
    });
    let danger = world.online && world.found && p.alive && (hp_ratio < 0.3 || critical_need);
    let alpha = if danger {
        0.18 + 0.14 * (time_secs() * 2.4).sin().abs()
    } else {
        0.0
    };
    let next = BorderColor::all(Color::srgba(0.75, 0.05, 0.05, alpha));
    if *border != next {
        *border = next;
    }
}

fn time_secs() -> f32 {
    use std::sync::OnceLock;
    static START: OnceLock<Instant> = OnceLock::new();
    START.get_or_init(Instant::now).elapsed().as_secs_f32()
}
