//! In-game HUD: vitals (HP / food / water + status effects), hotbar, zone banner,
//! danger vignette and death screen. Developer details live in the debug panel (ui.rs).

use bevy::prelude::*;
use std::time::{Duration, Instant};

use crate::net::WorldSnapshot;
use crate::ui::UiState;

pub const HOTBAR_SLOTS: usize = 8;
const BAR_WIDTH: f32 = 190.0;
const BANNER_DURATION: Duration = Duration::from_millis(3200);

const PANEL_BG: Color = Color::srgba(0.05, 0.06, 0.07, 0.82);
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
pub struct VitalRow(Vital);

#[derive(Component)]
pub struct VitalFill(Vital);

#[derive(Component)]
pub struct VitalValue(Vital);

#[derive(Component)]
pub struct VitalsHeader;

#[derive(Component)]
pub struct StatusEffects;

#[derive(Component)]
pub struct HotbarSlot(usize);

#[derive(Component)]
pub struct HotbarText(usize);

#[derive(Component)]
pub struct ZoneBanner;

#[derive(Component)]
pub struct DangerOverlay;

#[derive(Component)]
pub struct DeathScreen;

#[derive(Component)]
pub struct KeyHints;

/// Shows the zone name for a moment whenever the player arrives somewhere new.
#[derive(Resource, Default)]
pub struct ZoneBannerState {
    zone: String,
    since: Option<Instant>,
}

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

    // Vitals panel (top-left).
    commands
        .spawn((
            Node {
                position_type: PositionType::Absolute,
                top: px(12),
                left: px(12),
                flex_direction: FlexDirection::Column,
                row_gap: px(5),
                padding: UiRect::all(px(10)),
                border: UiRect::all(px(1)),
                ..default()
            },
            BackgroundColor(PANEL_BG),
            BorderColor::all(PANEL_BORDER),
        ))
        .with_children(|panel| {
            panel.spawn((
                Text::new(""),
                TextFont {
                    font_size: 17.0,
                    ..default()
                },
                TextColor(Color::srgb(0.96, 0.92, 0.80)),
                VitalsHeader,
            ));
            for vital in [Vital::Health, Vital::Food, Vital::Water] {
                panel
                    .spawn((
                        Node {
                            flex_direction: FlexDirection::Row,
                            align_items: AlignItems::Center,
                            column_gap: px(8),
                            ..default()
                        },
                        VitalRow(vital),
                    ))
                    .with_children(|row| {
                        row.spawn((
                            Text::new(vital.label()),
                            TextFont {
                                font_size: 12.0,
                                ..default()
                            },
                            TextColor(TEXT_DIM),
                            Node {
                                width: px(46),
                                ..default()
                            },
                        ));
                        row.spawn((
                            Node {
                                width: px(BAR_WIDTH),
                                height: px(12),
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
                                width: px(58),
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

    // Hotbar (bottom-centre).
    commands
        .spawn(Node {
            position_type: PositionType::Absolute,
            bottom: px(14),
            width: percent(100),
            justify_content: JustifyContent::Center,
            column_gap: px(6),
            ..default()
        })
        .with_children(|bar| {
            for i in 0..HOTBAR_SLOTS {
                bar.spawn((
                    Node {
                        width: px(76),
                        height: px(56),
                        padding: UiRect::all(px(4)),
                        border: UiRect::all(px(2)),
                        justify_content: JustifyContent::Center,
                        align_items: AlignItems::Center,
                        ..default()
                    },
                    BackgroundColor(PANEL_BG),
                    BorderColor::all(Color::srgba(1.0, 1.0, 1.0, 0.15)),
                    HotbarSlot(i),
                ))
                .with_children(|slot| {
                    slot.spawn((
                        Text::new(""),
                        TextFont {
                            font_size: 11.0,
                            ..default()
                        },
                        TextColor(Color::srgb(0.92, 0.92, 0.88)),
                        TextLayout::new_with_justify(Justify::Center),
                        HotbarText(i),
                    ));
                });
            }
        });

    // Key hints (bottom-right).
    commands.spawn((
        Text::new("[E] Interact   [I] Bag   [1-8] Hotbar   [B] Build   [M] Map   [~] Debug"),
        TextFont {
            font_size: 12.0,
            ..default()
        },
        TextColor(Color::srgba(0.85, 0.85, 0.80, 0.55)),
        Node {
            position_type: PositionType::Absolute,
            bottom: px(80),
            right: px(16),
            ..default()
        },
        KeyHints,
    ));

    // Zone banner (top-centre).
    commands.spawn((
        Text::new(""),
        TextFont {
            font_size: 34.0,
            ..default()
        },
        TextColor(Color::srgba(0.98, 0.93, 0.78, 0.0)),
        TextLayout::new_with_justify(Justify::Center),
        Node {
            position_type: PositionType::Absolute,
            top: px(70),
            width: percent(100),
            justify_content: JustifyContent::Center,
            ..default()
        },
        ZoneBanner,
    ));

    // Death screen.
    commands.spawn((
        Text::new("YOU DIED"),
        TextFont {
            font_size: 64.0,
            ..default()
        },
        TextColor(DANGER),
        TextLayout::new_with_justify(Justify::Center),
        Node {
            position_type: PositionType::Absolute,
            width: percent(100),
            height: percent(100),
            justify_content: JustifyContent::Center,
            align_items: AlignItems::Center,
            ..default()
        },
        BackgroundColor(Color::srgba(0.08, 0.0, 0.0, 0.72)),
        GlobalZIndex(20),
        Visibility::Hidden,
        DeathScreen,
    ));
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
    mut rows: Query<(&VitalRow, &mut Node), Without<VitalFill>>,
    mut fills: Query<(&VitalFill, &mut Node, &mut BackgroundColor), Without<VitalRow>>,
    mut values: Query<(&VitalValue, &mut Text)>,
) {
    let survival = has_survival(&world);
    for (row, mut node) in &mut rows {
        let show = row.0 == Vital::Health || survival;
        let display = if show { Display::Flex } else { Display::None };
        if node.display != display {
            node.display = display;
        }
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

pub fn update_vitals_header(
    world: Res<WorldSnapshot>,
    mut header: Query<&mut Text, (With<VitalsHeader>, Without<StatusEffects>)>,
    mut effects: Query<(&mut Text, &mut TextColor), (With<StatusEffects>, Without<VitalsHeader>)>,
) {
    if let Ok(mut text) = header.single_mut() {
        let value = if !world.online {
            "Connecting...".to_string()
        } else if !world.found {
            "No world loaded".to_string()
        } else {
            format!("{}  |  {}", world.player.name, world.current_location.name)
        };
        set_text(&mut text, value);
    }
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

/// The player's items in hotbar order (stable: same order as the bag).
pub fn hotbar_items(world: &WorldSnapshot) -> Vec<String> {
    world.held_items().into_iter().take(HOTBAR_SLOTS).collect()
}

pub fn update_hotbar(
    world: Res<WorldSnapshot>,
    mut slots: Query<(&HotbarSlot, &mut BorderColor)>,
    mut texts: Query<(&HotbarText, &mut Text)>,
) {
    let items = hotbar_items(&world);
    for (slot, mut border) in &mut slots {
        let item = items.get(slot.0);
        let consumable = item
            .and_then(|n| world.held_thing(n))
            .and_then(|t| t.consume_verb())
            .is_some();
        let next = match (item, consumable) {
            (Some(_), true) => BorderColor::all(Color::srgba(0.55, 0.80, 0.45, 0.8)),
            (Some(_), false) => BorderColor::all(PANEL_BORDER),
            (None, _) => BorderColor::all(Color::srgba(1.0, 1.0, 1.0, 0.12)),
        };
        if *border != next {
            *border = next;
        }
    }
    for (slot, mut text) in &mut texts {
        let value = match items.get(slot.0) {
            Some(name) => format!("{}\n{}", slot.0 + 1, short_name(name, 10)),
            None => format!("{}", slot.0 + 1),
        };
        set_text(&mut text, value);
    }
}

fn short_name(name: &str, max: usize) -> String {
    if name.chars().count() <= max {
        name.to_string()
    } else {
        let mut s: String = name.chars().take(max - 1).collect();
        s.push('.');
        s
    }
}

pub fn update_zone_banner(
    world: Res<WorldSnapshot>,
    mut state: ResMut<ZoneBannerState>,
    mut query: Query<(&mut Text, &mut TextColor), With<ZoneBanner>>,
) {
    let Ok((mut text, mut color)) = query.single_mut() else {
        return;
    };
    if world.online && world.found && world.current_location.name != state.zone {
        state.zone = world.current_location.name.clone();
        state.since = Some(Instant::now());
        set_text(&mut text, state.zone.clone());
    }
    let alpha = match state.since {
        Some(since) if since.elapsed() < BANNER_DURATION => {
            let t = since.elapsed().as_secs_f32() / BANNER_DURATION.as_secs_f32();
            // Fade in quickly, hold, fade out.
            (t / 0.12).min(1.0) * ((1.0 - t) / 0.35).min(1.0)
        }
        _ => 0.0,
    };
    let next = Color::srgba(0.98, 0.93, 0.78, alpha);
    if color.0 != next {
        color.0 = next;
    }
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

pub fn update_death_screen(
    world: Res<WorldSnapshot>,
    ui: Res<UiState>,
    mut query: Query<&mut Visibility, With<DeathScreen>>,
) {
    let Ok(mut vis) = query.single_mut() else {
        return;
    };
    let dead = world.online && world.found && !world.player.alive && !ui.debug_visible;
    let next = if dead {
        Visibility::Visible
    } else {
        Visibility::Hidden
    };
    if *vis != next {
        *vis = next;
    }
}

fn time_secs() -> f32 {
    use std::sync::OnceLock;
    static START: OnceLock<Instant> = OnceLock::new();
    START.get_or_init(Instant::now).elapsed().as_secs_f32()
}
