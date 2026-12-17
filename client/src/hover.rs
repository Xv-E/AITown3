//! What is on the tile under the mouse. Things' names are not written over the world (people
//! keep theirs, place names are not shown): pointing at a tile outlines it and lists everyone
//! and everything on it in a small panel by the mouse. A tile with several things stacked on
//! it lets you pick which one to use (see `ui::interaction_input`).

use bevy::prelude::*;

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

/// Does a person standing at `pos` cover `cursor` on screen? Their figure stands up from their
/// cell over the cells behind it, so pointing at their body counts, not only at their feet.
fn on_figure(pos: Vec2, cursor: Vec2) -> bool {
    let d = crate::iso::to_screen(cursor - pos);
    let size = crate::anim::FIGURE_SIZE;
    d.x.abs() <= size * 0.22 && d.y >= -size * 0.08 && d.y <= size * 0.92
}

/// What the mouse points at: everything on its tile; on an empty tile, the person whose
/// figure is under the mouse. Never a thing on a neighbouring tile.
pub fn under_cursor<'a>(cursor: Vec2, targets: impl Iterator<Item = (Vec2, &'a Interactive)>) -> Vec<(Vec2, &'a Interactive)> {
    let all: Vec<(Vec2, &Interactive)> = targets.collect();
    let here = tile_contents(cell_at(cursor), all.iter().copied());
    if !here.is_empty() {
        return here;
    }
    all.into_iter()
        .filter(|(pos, t)| matches!(t.kind, TargetKind::Person { .. }) && on_figure(*pos, cursor))
        .min_by(|a, b| a.0.distance(cursor).total_cmp(&b.0.distance(cursor)))
        .into_iter()
        .collect()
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
    let here = match (cell, ui.cursor_world) {
        (Some(_), Some(cursor)) => under_cursor(cursor, targets.iter().map(|(t, i)| (t.translation.truncate(), i))),
        _ => Vec::new(),
    };
    let names: Vec<String> = here.iter().map(|(_, t)| t.name.clone()).collect();
    if hover.cell != cell || hover.names != names {
        hover.cell = cell;
        hover.names = names;
    }
    if let Some(c) = cell {
        let color = if here.is_empty() { Color::srgba(1.0, 1.0, 1.0, 0.25) } else { Color::srgba(1.0, 0.86, 0.45, 0.8) };
        gizmos.rect_2d(Isometry2d::from_translation(cell_center(c)), Vec2::splat(TILE), color);
        // A thing on several cells: outline all of them, so its whole size shows.
        for (pos, target) in &here {
            if let TargetKind::Item { thing } = &target.kind {
                let fp = thing.footprint();
                if thing.is_fixture() && fp != IVec2::ONE {
                    gizmos.rect_2d(Isometry2d::from_translation(*pos), fp.as_vec2() * TILE, color);
                }
            }
        }
    }
    let Ok((mut text, mut node, mut vis)) = panel.single_mut() else { return };
    match (screen_cursor, window, here.is_empty()) {
        (Some(at), Some(window), false) => {
            let mut lines: Vec<String> = here.iter().map(|(_, t)| describe(t)).collect();
            if here.len() > 1 {
                lines.push("(click to pick one)".into());
            }
            let line = lines.join("\n");
            if crate::i18n::differs(&text.0, &line) {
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

    #[test]
    fn a_click_next_to_a_thing_is_not_on_it_but_a_click_on_someone_is() {
        let kale = item("Kale", 3, 4, 1, 1, true);
        let ada = Interactive { kind: TargetKind::Person { name: "Ada".into() }, prompt: "Ada".into(), name: "Ada".into(), radius: TILE };
        let ada_at = cell_center(IVec2::new(8, 8));
        let all = [(cell_center(IVec2::new(3, 4)), &kale), (ada_at, &ada)];
        let names = |cursor| under_cursor(cursor, all.iter().copied()).iter().map(|(_, t)| t.name.clone()).collect::<Vec<_>>();
        assert_eq!(names(cell_center(IVec2::new(3, 4))), ["Kale"]);
        for side in [IVec2::X, IVec2::NEG_X, IVec2::Y, IVec2::NEG_Y, IVec2::ONE] {
            assert!(names(cell_center(IVec2::new(3, 4) + side)).is_empty(), "next to the kale: {side}");
        }
        // Ada's head, straight up the screen from her feet (over the cells behind her).
        let head = ada_at + crate::iso::from_screen(Vec2::new(0.0, crate::anim::FIGURE_SIZE * 0.8));
        assert_ne!(cell_at(head), IVec2::new(8, 8));
        assert_eq!(names(head), ["Ada"]);
        assert!(names(ada_at + crate::iso::from_screen(Vec2::new(crate::anim::FIGURE_SIZE, 0.0))).is_empty());
    }
}
