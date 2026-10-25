//! The run (three nights, agent/street_arc.py): what you need today and what you can do here
//! (left panel), the choice card someone brings you, and the ending screen with "because of you".

use bevy::prelude::*;
use bevy::ui::FocusPolicy;

use crate::net::{ArcLogEntry, ArcView, WorldSnapshot};
use crate::ui::{button, line, section, UiAction, UiState, MUTED, TEXT, TITLE};

const GOOD: Color = Color::srgb(0.55, 0.86, 0.55);
const BAD: Color = Color::srgb(0.96, 0.52, 0.42);
const WARN: Color = Color::srgb(0.98, 0.78, 0.36);
const PANEL_WIDTH: f32 = 370.0;
/// "Because of you" entries in the small panel / the journal / the ending screen.
const LOG_SHORT: usize = 4;
const LOG_LONG: usize = 12;

#[derive(Component)]
pub struct ArcPanel;

#[derive(Component)]
pub struct ChoicePanel;

#[derive(Component)]
pub struct EndingPanel;

pub fn setup_arc_ui(mut commands: Commands) {
    commands.spawn((
        Node {
            position_type: PositionType::Absolute,
            top: px(44),
            left: px(16),
            width: px(PANEL_WIDTH),
            max_height: percent(80),
            flex_direction: FlexDirection::Column,
            row_gap: px(2),
            padding: UiRect::all(px(10)),
            border: UiRect::all(px(2)),
            overflow: Overflow::clip(),
            ..default()
        },
        BackgroundColor(Color::srgba(0.04, 0.05, 0.07, 0.88)),
        BorderColor::all(Color::srgb(0.85, 0.42, 0.34)),
        Interaction::default(),
        FocusPolicy::Block,
        GlobalZIndex(4),
        Visibility::Hidden,
        ArcPanel,
    ));
    commands.spawn((
        Node {
            position_type: PositionType::Absolute,
            top: percent(12),
            left: percent(22),
            width: percent(56),
            flex_direction: FlexDirection::Column,
            row_gap: px(4),
            padding: UiRect::all(px(18)),
            border: UiRect::all(px(3)),
            ..default()
        },
        BackgroundColor(Color::srgba(0.07, 0.05, 0.04, 0.97)),
        BorderColor::all(Color::srgb(0.90, 0.70, 0.30)),
        Interaction::default(),
        FocusPolicy::Block,
        GlobalZIndex(12),
        Visibility::Hidden,
        ChoicePanel,
    ));
    commands.spawn((
        Node {
            position_type: PositionType::Absolute,
            top: px(0),
            left: px(0),
            width: percent(100),
            height: percent(100),
            flex_direction: FlexDirection::Column,
            align_items: AlignItems::Center,
            row_gap: px(6),
            padding: UiRect::axes(percent(18), px(40)),
            overflow: Overflow::clip(),
            ..default()
        },
        BackgroundColor(Color::srgba(0.0, 0.0, 0.0, 0.93)),
        Interaction::default(),
        FocusPolicy::Block,
        GlobalZIndex(20),
        Visibility::Hidden,
        EndingPanel,
    ));
}

fn short_clock(clock: &str) -> &str {
    clock.strip_prefix("Day ").unwrap_or(clock)
}

fn log_entries(p: &mut ChildSpawnerCommands, log: &[ArcLogEntry], limit: usize, size: f32) {
    if log.is_empty() {
        line(p, "Nothing yet. Everything you do here is remembered.".into(), MUTED, size);
    }
    for e in log.iter().take(limit) {
        line(p, format!("{}  {}", short_clock(&e.clock), e.text), TEXT, size);
        if !e.effects.is_empty() {
            line(p, format!("    -> {}", e.effects.join(" · ")), WARN, size - 1.0);
        }
    }
}

fn arc_signature(arc: &ArcView, ui: &UiState) -> String {
    format!("{arc:?}|{}|{:?}", ui.arc_journal, ui.arc_later)
}

/// Left panel: day, money, today's needs, debts, what you can do here, the latest "because of you".
pub fn update_arc_panel(
    mut commands: Commands,
    world: Res<WorldSnapshot>,
    ui: Res<UiState>,
    mut panel: Query<(Entity, &mut Visibility), With<ArcPanel>>,
    mut shown: Local<String>,
) {
    let Ok((entity, mut vis)) = panel.single_mut() else { return };
    let arc = &world.arc;
    let visible = world.online && arc.active && !ui.debug_visible;
    *vis = if visible { Visibility::Inherited } else { Visibility::Hidden };
    if !visible {
        return;
    }
    let signature = arc_signature(arc, &ui);
    if *shown == signature {
        return;
    }
    *shown = signature;
    commands.entity(entity).despawn_related::<Children>();
    commands.entity(entity).with_children(|p| {
        line(p, format!("{}  ·  Day {} of {}", arc.title, arc.day, arc.days), TITLE, 17.0);
        line(p, format!("${}   HP {}   Showdown: {}", arc.cash, arc.hp, arc.showdown_at), TEXT, 14.0);
        if arc.held && arc.ending.is_none() {
            line(p, "TIME HAS STOPPED: make your choice.".into(), BAD, 15.0);
        }
        section(p, "Today");
        for need in &arc.needs {
            let (mark, color) = match (need.done, need.urgent) {
                (true, _) => ("[x]", GOOD),
                (false, true) => ("[!]", BAD),
                (false, false) => ("[ ]", WARN),
            };
            line(p, format!("{mark} {}", need.label), color, 15.0);
            if !need.done {
                line(p, format!("    {}", need.hint), MUTED, 13.0);
            }
        }
        for debt in arc.debts.iter().filter(|d| !d.label.is_empty()) {
            let text = match debt.status.as_str() {
                "open" => format!("{}: ${} by {}", debt.label, debt.owed, debt.due),
                "paid" => format!("{}: paid off", debt.label),
                _ => format!("{}: not paid — the cart was smashed", debt.label),
            };
            line(p, text, if debt.status == "open" { WARN } else { MUTED }, 14.0);
        }
        if let Some(choice) = arc.choice.as_ref().filter(|c| ui.arc_later.as_deref() == Some(c.scene.as_str())) {
            button(p, format!("Decision waiting: {}", choice.title), UiAction::ArcReopen, 14.0, true, true);
        }
        if !arc.actions.is_empty() {
            section(p, "Here you can");
            for a in &arc.actions {
                if a.available {
                    button(p, a.label.clone(), UiAction::ArcAct(a.id.clone()), 14.0, false, true);
                } else {
                    line(p, format!("· {} — {}", a.label, a.reason), MUTED, 13.0);
                }
            }
        }
        if ui.arc_journal {
            section(p, "Ways to get by");
            for path in &arc.paths {
                line(p, path.title.clone(), TEXT, 14.0);
                if !path.status.is_empty() {
                    line(p, format!("    {}", path.status), WARN, 13.0);
                }
                line(p, format!("    {}", path.how), MUTED, 12.5);
                let pleases = if path.pleases.is_empty() { "nobody in particular".to_string() } else { path.pleases.join(", ") };
                let angers = if path.angers.is_empty() { "nobody".to_string() } else { path.angers.join(", ") };
                line(p, format!("    pleases {pleases}; angers {angers}"), MUTED, 12.5);
            }
        }
        section(p, "Because of you");
        log_entries(p, &arc.log, if ui.arc_journal { LOG_LONG } else { LOG_SHORT }, 13.0);
        line(p, format!("J: {}", if ui.arc_journal { "close journal" } else { "journal (ways to get by, full log)" }), MUTED, 12.0);
    });
}

/// The choice card: someone came to you with a decision (or night three's showdown stopped time).
pub fn update_choice_panel(
    mut commands: Commands,
    world: Res<WorldSnapshot>,
    mut ui: ResMut<UiState>,
    mut panel: Query<(Entity, &mut Visibility), With<ChoicePanel>>,
    mut shown: Local<String>,
) {
    let Ok((entity, mut vis)) = panel.single_mut() else { return };
    let arc = &world.arc;
    let card = arc
        .choice
        .as_ref()
        .filter(|c| arc.ending.is_none() && world.online && (c.showdown || ui.arc_later.as_deref() != Some(c.scene.as_str())));
    ui.arc_card_open = card.is_some();
    let Some(choice) = card else {
        *vis = Visibility::Hidden;
        shown.clear();
        return;
    };
    *vis = Visibility::Inherited;
    let signature = format!("{choice:?}");
    if *shown == signature {
        return;
    }
    *shown = signature;
    commands.entity(entity).despawn_related::<Children>();
    commands.entity(entity).with_children(|p| {
        line(p, choice.title.clone(), TITLE, 23.0);
        if !choice.who.is_empty() && !choice.showdown {
            line(p, format!("{} came to you", choice.who), MUTED, 14.0);
        }
        p.spawn(Node { height: px(4), ..default() });
        line(p, choice.prompt.clone(), TEXT, 17.0);
        if !choice.odds.is_empty() {
            section(p, "How the sides stand");
            for o in &choice.odds {
                line(p, o.clone(), WARN, 14.0);
            }
        }
        p.spawn(Node { height: px(8), ..default() });
        for o in &choice.options {
            if o.available {
                button(p, o.label.clone(), UiAction::ArcChoose(choice.scene.clone(), o.id.clone()), 16.0, false, true);
            } else {
                line(p, format!("{}  —  {}", o.label, o.reason), MUTED, 14.0);
            }
        }
        if !choice.showdown {
            p.spawn(Node { height: px(6), ..default() });
            button(p, "Decide later", UiAction::ArcLater, 14.0, false, false);
        }
    });
}

/// The ending: title, what happened, the epilogue and everything you did.
pub fn update_ending_panel(
    mut commands: Commands,
    world: Res<WorldSnapshot>,
    mut ui: ResMut<UiState>,
    mut panel: Query<(Entity, &mut Visibility), With<EndingPanel>>,
    mut shown: Local<String>,
) {
    let Ok((entity, mut vis)) = panel.single_mut() else { return };
    let Some(ending) = world.arc.ending.as_ref().filter(|_| world.online) else {
        // A new run: show the next ending again.
        ui.arc_ending_hidden = false;
        *vis = Visibility::Hidden;
        shown.clear();
        return;
    };
    if ui.arc_ending_hidden {
        *vis = Visibility::Hidden;
        return;
    }
    *vis = Visibility::Inherited;
    let signature = format!("{ending:?}|{}", world.arc.log.len());
    if *shown == signature {
        return;
    }
    *shown = signature;
    commands.entity(entity).despawn_related::<Children>();
    commands.entity(entity).with_children(|p| {
        line(p, format!("{}  ·  {}", world.arc.title, ending.clock), MUTED, 15.0);
        line(p, ending.title.clone(), TITLE, 36.0);
        p.spawn(Node { height: px(6), ..default() });
        line(p, ending.text.clone(), TEXT, 18.0);
        if !ending.reason.is_empty() {
            line(p, ending.reason.clone(), MUTED, 14.0);
        }
        for e in &ending.epilogue {
            line(p, e.clone(), TEXT, 16.0);
        }
        section(p, "Because of you");
        log_entries(p, &world.arc.log, LOG_LONG, 14.0);
        p.spawn(Node { height: px(10), ..default() });
        p.spawn(Node { flex_direction: FlexDirection::Row, column_gap: px(10), ..default() }).with_children(|row| {
            button(row, "Play again", UiAction::ArcRestart, 17.0, true, false);
            button(row, "Keep watching the street", UiAction::ArcHideEnding, 17.0, false, false);
        });
    });
}

#[cfg(test)]
mod tests {
    use crate::net::ArcView;
    use serde_json::json;

    #[test]
    fn reads_the_servers_run_view() {
        let arc: ArcView = serde_json::from_value(json!({
            "active": true, "title": "Three Nights in Sam Shui", "day": 2, "days": 3, "cash": 3, "hp": 85,
            "needs": [{"label": "Eat today", "done": false, "hint": "A bowl is $1", "urgent": true}],
            "paths": [{"id": "wharf", "title": "Porter", "how": "Haul", "pleases": ["Docker Ho"], "angers": [], "status": null}],
            "actions": [{"id": "haul", "label": "Haul", "available": false, "reason": "Ho isn't here", "hint": ""}],
            "debts": [{"id": "BigMasDebt", "label": "Big Ma owes", "owed": 4.0, "due": "Day 2 22:00", "status": "open"}],
            "choice": {"scene": "Showdown", "title": "Night Three", "who": "", "prompt": "Choose.",
                       "options": [{"id": "walk", "label": "Walk away", "available": true, "reason": ""}],
                       "showdown": true, "odds": ["Silver Dragons: 6"]},
            "held": true, "log": [{"clock": "Day 1 09:12", "text": "You gave Big Ma a dollar.",
                                   "effects": ["Big Ma +2 trust (now 6)"], "kind": "choice", "thread": "BigMasDebt"}],
            "ending": null, "showdown_at": "Day 3 21:00", "world": "triad_streets"
        }))
        .expect("arc view parses");
        assert!(arc.active && arc.held);
        assert_eq!(arc.debts[0].owed, 4);
        assert_eq!(arc.choice.as_ref().map(|c| c.options.len()), Some(1));
        assert_eq!(arc.log[0].effects, vec!["Big Ma +2 trust (now 6)".to_string()]);
        assert_eq!(arc.world, "triad_streets");
        assert!(arc.paths[0].status.is_empty());
    }
}
