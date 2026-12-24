//! The top edge of the People panel: drag it to give the game or the panel more of the window.
//! (Its own node over the edge: the panel's children are rebuilt whenever what they show changes.)

use bevy::prelude::*;
use bevy::ui::FocusPolicy;
use bevy::window::{CursorIcon, SystemCursorIcon};

use crate::people_list::LIST_RIGHT;
use crate::ui::UiState;

/// What stays of the game above the panel, and of the panel above the toolbar (pixels).
const MIN_GAME: f32 = 130.0;
const MIN_PANEL: f32 = 130.0;
/// Under the panel: the toolbar.
pub const PANEL_BOTTOM: f32 = 64.0;
const GRAB: f32 = 14.0;
const PILL: Color = Color::srgb(0.84, 0.58, 0.31);
const PILL_LIT: Color = Color::srgb(1.0, 0.86, 0.55);

#[derive(Component)]
pub struct PanelEdge;
#[derive(Component)]
pub struct EdgePill;

pub fn setup_panel_edge(mut commands: Commands) {
    commands
        .spawn((
            Node {
                position_type: PositionType::Absolute,
                left: px(LIST_RIGHT + 8.0),
                right: px(16),
                height: px(GRAB),
                margin: UiRect::top(px(-GRAB / 2.0)),
                align_items: AlignItems::Center,
                justify_content: JustifyContent::Center,
                ..default()
            },
            Interaction::default(),
            FocusPolicy::Block,
            GlobalZIndex(7),
            Visibility::Hidden,
            PanelEdge,
        ))
        .with_child((
            Node { width: px(64), height: px(6), border_radius: BorderRadius::MAX, ..default() },
            BackgroundColor(PILL),
            EdgePill,
        ));
}

/// Where the panel may start (% of the window height) in a window this high.
fn fit(top: f32, height: f32) -> f32 {
    let lowest = (height - PANEL_BOTTOM - MIN_PANEL).max(MIN_GAME);
    top.clamp(MIN_GAME / height * 100.0, lowest / height * 100.0)
}

#[allow(clippy::type_complexity)]
pub fn drag_panel_edge(
    mut commands: Commands,
    mouse: Res<ButtonInput<MouseButton>>,
    windows: Query<(Entity, &Window)>,
    mut ui: ResMut<UiState>,
    mut edge: Query<(&Interaction, &mut Node, &mut Visibility), With<PanelEdge>>,
    mut panel: Query<&mut Node, (With<crate::ui::HistoryPanel>, Without<PanelEdge>)>,
    mut pill: Query<&mut BackgroundColor, With<EdgePill>>,
    // While dragging: how far the edge is below the mouse.
    mut held: Local<Option<f32>>,
    mut lit: Local<bool>,
) {
    let (Ok((id, window)), Ok((at, mut node, mut vis))) = (windows.single(), edge.single_mut()) else { return };
    let height = window.height();
    if height <= 0.0 {
        return; // minimised
    }
    let open = ui.history.is_some();
    vis.set_if_neq(if open { Visibility::Visible } else { Visibility::Hidden });
    let mut top = fit(ui.people_top, height);
    if !open || !mouse.pressed(MouseButton::Left) {
        *held = None;
    } else if let Some(cursor) = window.cursor_position() {
        if mouse.just_pressed(MouseButton::Left) && *at == Interaction::Pressed {
            *held = Some(top / 100.0 * height - cursor.y);
        }
        if let Some(off) = *held {
            top = fit((cursor.y + off) / height * 100.0, height);
        }
    }
    if ui.people_top != top {
        ui.people_top = top;
    }
    if node.top != percent(top) {
        node.top = percent(top);
    }
    for mut node in &mut panel {
        if node.top != percent(top) {
            node.top = percent(top);
        }
    }
    let now = open && (held.is_some() || *at != Interaction::None);
    if *lit != now {
        *lit = now;
        let icon = if now { SystemCursorIcon::NsResize } else { SystemCursorIcon::Default };
        commands.entity(id).insert(CursorIcon::System(icon));
        for mut color in &mut pill {
            color.0 = if now { PILL_LIT } else { PILL };
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dragging_the_edge_moves_the_panel_and_stops_before_it_or_the_game_is_gone() {
        let mut app = App::new();
        let mut ui = UiState::default();
        ui.open_people("Ada", "plan");
        app.insert_resource(ui).init_resource::<ButtonInput<MouseButton>>().add_systems(Update, drag_panel_edge);
        let window = app.world_mut().spawn(Window { resolution: (1000, 1000).into(), ..default() }).id();
        let edge = app.world_mut().spawn((PanelEdge, Node::default(), Interaction::Pressed, Visibility::Hidden)).id();
        let panel = app.world_mut().spawn((crate::ui::HistoryPanel, Node::default())).id();
        let mouse_at = |app: &mut App, y: f32| {
            app.world_mut().get_mut::<Window>(window).unwrap().set_cursor_position(Some(Vec2::new(500.0, y)));
            app.update();
            app.world_mut().resource_mut::<ButtonInput<MouseButton>>().clear();
            app.world().resource::<UiState>().people_top
        };
        let start = crate::ui::PEOPLE_TOP * 10.0;
        assert_eq!(mouse_at(&mut app, start + 3.0), crate::ui::PEOPLE_TOP, "pointing does nothing");
        app.world_mut().resource_mut::<ButtonInput<MouseButton>>().press(MouseButton::Left);
        assert!((mouse_at(&mut app, start + 3.0) - crate::ui::PEOPLE_TOP).abs() < 0.01, "no jump on the press");
        // The mouse runs ahead of the edge: it is still held.
        *app.world_mut().get_mut::<Interaction>(edge).unwrap() = Interaction::None;
        let top = mouse_at(&mut app, 703.0);
        assert!((top - 70.0).abs() < 0.01, "{top}");
        assert_eq!(app.world().get::<Node>(panel).unwrap().top, percent(top), "the panel goes along");
        assert!((mouse_at(&mut app, 5.0) - MIN_GAME / 10.0).abs() < 0.01);
        assert!((mouse_at(&mut app, 999.0) - (1000.0 - PANEL_BOTTOM - MIN_PANEL) / 10.0).abs() < 0.01);
        app.world_mut().resource_mut::<ButtonInput<MouseButton>>().release(MouseButton::Left);
        let left_at = mouse_at(&mut app, 400.0);
        assert!(left_at > 80.0, "let go: it stays");
    }
}
