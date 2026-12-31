mod adapter;
mod art;
mod anim;
mod cartoon;
mod chat_window;
mod circle_cards;
mod container;
mod hud;
mod i18n;
mod icons;
mod iso;
mod mutter;
mod net;
mod hover;
mod occlude;
mod panel_edge;
mod people_list;
mod player_card;
mod props;
mod relation_cards;
mod scene;
mod skin;
mod speech;
mod terrain;
mod text_edit;
mod ui;
mod world_map;

use bevy::prelude::*;

use adapter::NpcDirector;
use net::{ClientConfig, NetBridge, SimClock, WorldSnapshot};
use scene::{PlayerSync, SceneState, WalkGrid};
use ui::{NearbyInteract, UiState};
use world_map::WorldMapState;

fn main() {
    i18n::setup_language();
    let config = ClientConfig::from_args();
    let net = NetBridge::new(&config.server);

    App::new()
        .insert_resource(config)
        .insert_resource(net)
        .insert_resource(WorldSnapshot::offline())
        .insert_resource(SceneState::default())
        .insert_resource(terrain::RegionImages::default())
        .insert_resource(terrain::StructureImage::default())
        .insert_resource(terrain::DecorImage::default())
        .insert_resource(art::TileArt::default())
        .insert_resource(icons::PersonIcons::default())
        .insert_resource(props::Props::default())
        .insert_resource(hover::HoverTile::default())
        .insert_resource(ClearColor(terrain::WILDERNESS))
        .insert_resource(WalkGrid::default())
        .insert_resource(PlayerSync::default())
        .insert_resource(speech::SpeechPlayer::default())
        .insert_resource(mutter::MutterBoard::default())
        .insert_resource(SimClock::default())
        .insert_resource(NpcDirector::default())
        .insert_resource(NearbyInteract::default())
        .insert_resource(UiState::default())
        .insert_resource(chat_window::ChatLayout::default())
        .insert_resource(container::ItemWindows::default())
        .insert_resource(WorldMapState::default())
        .add_plugins(DefaultPlugins.set(WindowPlugin {
            primary_window: Some(Window {
                title: "AITown3 Bevy Client".to_string(),
                resolution: (1280, 760).into(),
                ..default()
            }),
            ..default()
        }))
        .add_systems(Startup, (icons::setup_icons, mutter::setup_mood_icons, icons::use_cjk_font, scene::setup_scene, anim::setup_anim))
        .add_systems(Startup, (skin::setup_skin, ui::setup_ui, people_list::setup_people_list, panel_edge::setup_panel_edge, player_card::setup_player_card, chat_window::setup_chat_window, relation_cards::setup_relations_window, circle_cards::setup_circles_window, hud::setup_hud, container::setup_item_windows, hover::setup_hover).chain())
        .add_systems(
            Update,
            (
                net::schedule_state_sync,
                net::receive_network_messages,
                speech::update_speech,
                mutter::update_mutters,
                terrain::sync_region_images,
                terrain::sync_structure_image,
                ui::ui_buttons,
                ui::chat_typing,
                ui::npc_chat_requests,
                scene::rebuild_walk_grid,
                scene::render_scene,
                scene::sync_player_from_server,
                adapter::sync_npcs,
                adapter::run_npc_behaviour,
                scene::player_input,
                scene::report_player_position,
                (scene::camera_pan, scene::camera_follow).chain(),
                ui::detect_nearby,
                ui::interaction_input,
                container::item_windows_input,
            )
                .chain(),
        )
        .add_systems(Update, terrain::sync_decor_image.before(scene::render_scene))
        .add_systems(Update, art::sync_art_images.after(net::receive_network_messages).before(scene::render_scene))
        .add_systems(
            Update,
            (
                speech::render_speech_bubbles,
                adapter::update_npc_bubbles,
                mutter::render_mood_icons,
                scene::draw_world_gizmos,
                world_map::render_world_map,
                world_map::draw_world_map_gizmos,
                ui::update_status,
                ui::update_clock,
                ui::update_history_panel,
                ui::poll_history,
                ui::history_wheel,
                ui::update_prompt,
                ui::update_toast,
                (ui::scroll_cards, ui::update_menu_panel).chain(),
                ui::update_toolbar,
                ui::button_hover,
                chat_window::update_chat_window,
                ui::update_debug_hud,
                ui::update_night_overlay,
            )
                .after(ui::interaction_input),
        )
        .add_systems(
            Update,
            (chat_window::chat_window_drag, chat_window::chat_input_mouse, chat_window::chat_input_marks, chat_window::source_tags, chat_window::update_chat_log, chat_window::scroll_chat_log)
                .chain()
                .after(ui::interaction_input)
                .before(chat_window::update_chat_window),
        )
        .add_systems(
            Update,
            (
                ui::poll_mind,
                scene::player_look,
                ui::mind_search_typing,
                container::update_item_windows,
                container::update_slot_menu,
                container::update_info_card,
                player_card::update_player_card,
                people_list::sync_follow,
                people_list::update_people_list,
                hud::update_vitals,
                hud::update_status_effects,
                hud::update_danger_overlay,
            )
                .after(container::item_windows_input),
        )
        .add_systems(
            Update,
            (
                anim::attach_figure_parts,
                anim::npc_doing,
                anim::player_doing,
                anim::animate_figures,
                anim::pop_items,
                occlude::see_through,
            )
                .chain()
                .after(adapter::run_npc_behaviour)
                .after(scene::player_input)
                .after(scene::render_scene),
        )
        .add_systems(Update, (auto_screenshot.before(chat_window::chat_input_mouse), scene::camera_zoom))
        .add_systems(Update, panel_edge::drag_panel_edge.after(ui::interaction_input).before(ui::update_history_panel))
        .add_systems(Update, hover::hover_tile.after(ui::interaction_input))
        .add_systems(Update, (relation_cards::update_relations_window, circle_cards::update_circles_window, relation_cards::light_relations_tiles).after(ui::interaction_input))
        .add_systems(
            PostUpdate,
            (iso::stand_up, iso::sort_by_depth).before(bevy::transform::TransformSystems::Propagate),
        )
        .add_systems(
            PostUpdate,
            i18n::localize_texts.before(bevy::ui::UiSystems::Prepare).before(bevy::text::Text2dUpdateSystems),
        )
        .run();
}


/// `AITOWN_SCREENSHOT=out.png`: save a screenshot a few seconds after start (for checking
/// how the game looks without a person at the screen). `AITOWN_SCREENSHOT_WALK=wd` holds those
/// move keys first, so the shot shows people walking.
fn auto_screenshot(
    mut commands: Commands,
    time: Res<Time>,
    mut done: Local<u32>,
    mut menu_opened: Local<bool>,
    mut keys: ResMut<ButtonInput<KeyCode>>,
    mut ui: ResMut<UiState>,
    mut world: ResMut<net::WorldSnapshot>,
    mut items: ResMut<container::ItemWindows>,
    mut camera: Query<&mut Projection, With<Camera2d>>,
    mut tags: Query<(&mut Interaction, &chat_window::SourceTag), Without<chat_window::ChatInputBox>>,
    mut input: Query<&mut Interaction, With<chat_window::ChatInputBox>>,
    mut mouse: ResMut<ButtonInput<MouseButton>>,
) {
    use bevy::render::view::screenshot::{save_to_disk, Screenshot};
    let Ok(path) = std::env::var("AITOWN_SCREENSHOT") else { return };
    let t = time.elapsed_secs();
    // AITOWN_SCREENSHOT_BAG=1 (offline): a bag of sample things, one stack split, the menu open on the cash.
    if std::env::var("AITOWN_SCREENSHOT_BAG").is_ok() && !world.online && t > 5.0 {
        container::screenshot_bag(&mut world, &mut ui, &mut items, t > 5.5);
    }
    // AITOWN_SCREENSHOT_CHAT=1 (offline): a sample chat; "hover" points at its sources tag
    // (AITOWN_SCREENSHOT_CURSOR says where the mouse is), "click" clicks it once,
    // "card" clicks the deal's card, "edit" clicks into the input line and types "<here>" there.
    if let (true, Ok(how)) = (t > 5.0, std::env::var("AITOWN_SCREENSHOT_CHAT")) {
        if ui.dialogue.is_none() {
            chat_window::screenshot_chat(&mut ui);
        }
        if how == "edit" && t > 6.0 {
            if !*menu_opened {
                *menu_opened = true;
                mouse.press(MouseButton::Left);
                input.iter_mut().for_each(|mut i| *i = Interaction::Pressed);
            } else if mouse.pressed(MouseButton::Left) {
                mouse.release(MouseButton::Left);
                if let Some(view) = ui.dialogue.as_mut() {
                    view.input.insert("<here>", 200);
                }
            }
        }
        for (mut tag, about) in &mut tags {
            if how == "hover" {
                *tag = Interaction::Hovered;
            } else if t > 6.0 && !*menu_opened && how == if about.is_card() { "card" } else { "click" } {
                *menu_opened = true;
                *tag = Interaction::Pressed;
            }
        }
    }
    // AITOWN_SCREENSHOT_MENU=relations | requests | debug | settings | factions | circles (or circles:Ada,Bo,Cleo) | quests | build, "/1" opens its first entry too.
    if let Ok(which) = std::env::var("AITOWN_SCREENSHOT_MENU") {
        let (name, pick) = which.split_once('/').unwrap_or((which.as_str(), ""));
        if t > 5.0 && !*menu_opened {
            *menu_opened = true;
            ui.queued_action = match name {
                "relations" => Some(ui::UiAction::Relations),
                "requests" => Some(ui::UiAction::Requests),
                "debug" => Some(ui::UiAction::DebugMenu),
                "settings" => Some(ui::UiAction::SettingsMenu),
                // No toolbar button for these three: only opened from here.
                "factions" => Some(ui::UiAction::Factions),
                "circles" => Some(ui::UiAction::Circles),
                _ if name.starts_with("circles:") => Some(ui::UiAction::Circle(name[8..].split(',').map(str::to_string).collect())),
                "quests" => Some(ui::UiAction::Quests),
                "build" => Some(ui::UiAction::Build),
                _ => None,
            };
        }
        if pick == "1" && t > 6.5 && t < 6.6 {
            keys.press(KeyCode::Digit1);
        }
    }
    // AITOWN_SCREENSHOT_PERSON=Mara: the menu on that person; "Mara/2" picks its second entry,
    // then d = the next commission card, e = its first button ("Mara/2/d/e").
    if let Ok(person) = std::env::var("AITOWN_SCREENSHOT_PERSON") {
        let (name, pick) = person.split_once('/').unwrap_or((person.as_str(), ""));
        if t > 5.0 && !*menu_opened {
            *menu_opened = true;
            ui.open_person_menu(&world, name);
        }
        for (i, digit) in pick.split('/').enumerate() {
            let at = 5.6 + i as f32 * 0.5;
            let key = match digit {
                "1" => KeyCode::Digit1,
                "2" => KeyCode::Digit2,
                "3" => KeyCode::Digit3,
                "d" => KeyCode::KeyD,
                "e" => KeyCode::KeyE,
                _ => continue,
            };
            if t > at && t < at + 0.1 {
                keys.press(key);
            } else if t >= at + 0.1 && t < at + 0.3 {
                keys.release(key);
            }
        }
    }
    // AITOWN_SCREENSHOT_PANEL=Name/page: the People panel open on that person and page.
    if let Ok(panel) = std::env::var("AITOWN_SCREENSHOT_PANEL") {
        if t > 5.0 && ui.history.is_none() {
            let (name, page) = panel.split_once('/').unwrap_or((panel.as_str(), "activity"));
            ui.open_people(name, page);
        }
        // AITOWN_SCREENSHOT_ZOOM=0: the first goal box of the Plan page shown large.
        if let Some(n) = std::env::var("AITOWN_SCREENSHOT_ZOOM").ok().and_then(|n| n.parse().ok()) {
            if t > 7.0 && t < 8.0 {
                ui.zoom_plan_card(n);
            }
        }
    }
    // AITOWN_SCREENSHOT_ZOOM=0.4..1.4: how far the camera is zoomed (smaller is closer).
    if let Some(zoom) = std::env::var("AITOWN_SCREENSHOT_ZOOM").ok().and_then(|z| z.parse().ok()) {
        if let Ok(Projection::Orthographic(ortho)) = camera.single_mut().map(|p| p.into_inner()) {
            ortho.scale = zoom;
        }
    }
    // AITOWN_SCREENSHOT_PAN=wasd: those keys held with Shift, so the camera has looked away.
    if let (true, Ok(pan)) = (t > 5.5 && t < 6.5, std::env::var("AITOWN_SCREENSHOT_PAN")) {
        keys.press(KeyCode::ShiftLeft);
        for (c, key) in [('w', KeyCode::KeyW), ('a', KeyCode::KeyA), ('s', KeyCode::KeyS), ('d', KeyCode::KeyD)] {
            if pan.contains(c) {
                keys.press(key);
            }
        }
    } else if t >= 6.5 && t < 6.7 && std::env::var("AITOWN_SCREENSHOT_PAN").is_ok() {
        keys.release_all();
    }
    // AITOWN_SCREENSHOT_HOME=1: then Home, back to the player.
    if t > 7.7 && t < 7.8 && std::env::var("AITOWN_SCREENSHOT_HOME").is_ok() {
        keys.press(KeyCode::Home);
    }
    // AITOWN_SCREENSHOT_FOLLOW=Name: the camera on that person; AITOWN_SCREENSHOT_MAP=1: the world map.
    if t > 5.0 && !*menu_opened {
        if let Ok(name) = std::env::var("AITOWN_SCREENSHOT_FOLLOW") {
            *menu_opened = true;
            ui.queued_action = Some(ui::UiAction::Follow(name));
        } else if std::env::var("AITOWN_SCREENSHOT_MAP").is_ok() {
            *menu_opened = true;
            ui.queued_action = Some(ui::UiAction::Map);
        }
    }
    let walk = std::env::var("AITOWN_SCREENSHOT_WALK").unwrap_or_default();
    if t > 6.0 && t < 7.6 {
        for c in walk.chars() {
            let key = match c {
                'w' => KeyCode::KeyW,
                'a' => KeyCode::KeyA,
                's' => KeyCode::KeyS,
                'd' => KeyCode::KeyD,
                _ => continue,
            };
            keys.press(key);
        }
    }
    let shots = [7.4_f32, 7.55, 9.0];
    if let Some(at) = shots.get(*done as usize) {
        if t > *at {
            let file = path.replace(".png", &format!("_{}.png", *done));
            commands.spawn(Screenshot::primary_window()).observe(save_to_disk(file));
            *done += 1;
        }
    } else if t > 10.5 {
        std::process::exit(0);
    }
}
