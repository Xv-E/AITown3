//! What is on the tile under the mouse. Names are not written over the world all the time:
//! pointing at a tile outlines it and lists everyone and everything on it in a small panel by
//! the mouse. A tile with several things stacked on it lets you pick which one to use (see
//! `ui::interaction_input`).

use bevy::prelude::*;

use crate::adapter::NpcAvatar;
use crate::net::WorldSnapshot;
use crate::scene::{cell_at, cell_center, item_label, Interactive, TargetKind, TILE};
use crate::ui::UiState;

/// The tile under the mouse and what stands on it.
#[derive(Resource, Default)]
pub struct HoverTile {
    pub cell: Option<IVec2>,
    /// Names of the people and things on it (people first).
    pub names: Vec<String>,
}

impl HoverTile {
    pub fn shows(&self, name: &str) -> bool {
        self.names.iter().any(|n| n == name)
    }
}

/// The hover panel by the mouse.
#[derive(Component)]
pub struct HoverPanel;

/// Does this person / thing (standing at `pos`) occupy `cell`?
fn covers(target: &Interactive, pos: Vec2, cell: IVec2) -> bool {
    match &target.kind {
        TargetKind::Item { thing } => match thing.cell() {
            Some(at) => {
                let fp = thing.footprint();
                cell.x >= at.x && cell.y >= at.y && cell.x < at.x + fp.x && cell.y < at.y + fp.y
            }
            None => cell_at(pos) == cell,
        },
        TargetKind::Person { .. } => cell_at(pos) == cell,
    }
}

/// Everyone and everything on `cell`: people first, then things by name.
pub fn tile_contents<'a>(cell: IVec2, targets: impl Iterator<Item = (Vec2, &'a Interactive)>) -> Vec<(Vec2, &'a Interactive)> {
    let mut here: Vec<(Vec2, &Interactive)> = targets.filter(|(pos, t)| covers(t, *pos, cell)).collect();
    here.sort_by(|a, b| {
        let person = |t: &Interactive| !matches!(t.kind, TargetKind::Person { .. });
        (person(a.1), &a.1.name).cmp(&(person(b.1), &b.1.name))
    });
    here
}

/// One line about a person or thing, as the hover panel and the chooser show it.
pub fn describe(target: &Interactive) -> String {
    match &target.kind {
        TargetKind::Person { .. } => target.prompt.clone(),
        TargetKind::Item { thing } => item_label(thing),
    }
}

pub fn setup_hover(mut commands: Commands) {
    commands.spawn((
        Text::new(""),
        TextFont { font_size: 13.0, ..default() },
        TextColor(Color::srgb(0.98, 0.94, 0.86)),
        crate::skin::text_shadow(),
        Node {
            position_type: PositionType::Absolute,
            padding: UiRect::axes(px(10), px(6)),
            max_width: px(320),
            border: UiRect::all(px(crate::skin::PANEL_BORDER)),
            border_radius: crate::skin::rounded(),
            ..default()
        },
        crate::skin::panel(),
        GlobalZIndex(40),
        Visibility::Hidden,
        HoverPanel,
    ));
}

/// Find the tile under the mouse, outline it, and list what is on it by the mouse.
#[allow(clippy::type_complexity)]
pub fn hover_tile(
    ui: Res<UiState>,
    world: Res<WorldSnapshot>,
    windows: Query<&Window>,
    targets: Query<(&Transform, &Interactive)>,
    mut hover: ResMut<HoverTile>,
    mut panel: Query<(&mut Text, &mut Node, &mut Visibility), With<HoverPanel>>,
    mut gizmos: Gizmos,
) {
    let busy = ui.pointer_on_ui
        || ui.menu.is_some()
        || ui.dialogue.is_some()
        || ui.container.is_some()
        || ui.history.is_some()
        || ui.director.is_some()
        || ui.world_map.is_some()
        || ui.build.is_some();
    let window = windows.single().ok();
    let screen_cursor = window.and_then(crate::ui::screen_cursor);
    let cell = if busy || !world.online { None } else { ui.cursor_world.map(cell_at) };
    let here = cell.map(|c| tile_contents(c, targets.iter().map(|(t, i)| (t.translation.truncate(), i)))).unwrap_or_default();
    let names: Vec<String> = here.iter().map(|(_, t)| t.name.clone()).collect();
    if hover.cell != cell || hover.names != names {
        hover.cell = cell;
        hover.names = names;
    }
    if let Some(c) = cell {
        let color = if here.is_empty() { Color::srgba(1.0, 1.0, 1.0, 0.25) } else { Color::srgba(1.0, 0.86, 0.45, 0.8) };
        gizmos.rect_2d(Isometry2d::from_translation(cell_center(c)), Vec2::splat(TILE), color);
    }
    let Ok((mut text, mut node, mut vis)) = panel.single_mut() else { return };
    match (screen_cursor, window, here.is_empty()) {
        (Some(at), Some(window), false) => {
            let mut lines: Vec<String> = here.iter().map(|(_, t)| describe(t)).collect();
            if here.len() > 1 {
                lines.push("(click to pick one)".into());
            }
            let line = lines.join("\n");
            if text.0 != line {
                text.0 = line;
            }
            node.left = px((at.x + 18.0).min(window.width() - 330.0).max(4.0));
            node.top = px((at.y + 16.0).min(window.height() - 24.0 * lines.len() as f32 - 20.0).max(4.0));
            vis.set_if_neq(Visibility::Inherited);
        }
        _ => {
            vis.set_if_neq(Visibility::Hidden);
        }
    }
}

/// People's names show only while their tile is pointed at.
pub fn show_npc_names(
    hover: Res<HoverTile>,
    avatars: Query<&NpcAvatar>,
    mut names: Query<(&crate::adapter::NpcName, &mut Visibility)>,
) {
    for (label, mut vis) in &mut names {
        let shown = avatars.get(label.owner).is_ok_and(|a| hover.shows(a.name()));
        vis.set_if_neq(if shown { Visibility::Inherited } else { Visibility::Hidden });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::net::Thing;

    fn item(name: &str, x: i32, y: i32, w: i32, h: i32, portable: bool) -> Interactive {
        let thing: Thing = serde_json::from_value(serde_json::json!({
            "name": name, "x": x, "y": y, "w": w, "h": h, "portable": portable
        }))
        .unwrap();
        Interactive { kind: TargetKind::Item { thing }, prompt: name.into(), name: name.into(), radius: TILE }
    }

    #[test]
    fn a_tile_lists_everything_stacked_on_it_and_big_fixtures_cover_all_their_cells() {
        let a = item("Cabbage2", 3, 4, 1, 1, true);
        let b = item("Cabbage1", 3, 4, 1, 1, true);
        let pile = item("Stockpile", 0, 0, 2, 2, false);
        let far = item("Kale", 7, 7, 1, 1, true);
        let ada = Interactive { kind: TargetKind::Person { name: "Ada".into() }, prompt: "Ada".into(), name: "Ada".into(), radius: TILE };
        let all = [(Vec2::ZERO, &a), (Vec2::ZERO, &b), (Vec2::ZERO, &pile), (Vec2::ZERO, &far), (cell_center(IVec2::new(3, 4)), &ada)];
        let names = |cell| tile_contents(cell, all.iter().copied()).iter().map(|(_, t)| t.name.clone()).collect::<Vec<_>>();
        assert_eq!(names(IVec2::new(3, 4)), ["Ada", "Cabbage1", "Cabbage2"]);
        assert_eq!(names(IVec2::new(1, 1)), ["Stockpile"]);
        assert_eq!(names(IVec2::new(0, 1)), ["Stockpile"]);
        assert!(names(IVec2::new(2, 1)).is_empty());
        assert!(names(IVec2::new(5, 5)).is_empty());
    }
}
