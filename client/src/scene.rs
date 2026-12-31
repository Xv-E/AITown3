//! The seamless world: one big grid of cells. Regions (Forest, Clearing, a tavern's taproom…)
//! are patches of it that fit into each other; rooms sit inside walled buildings. Walls and
//! fences block the way, doorways let you through; the player walks anywhere that is open.

use bevy::{math::Isometry2d, prelude::*};
use std::collections::{BinaryHeap, HashMap, HashSet, VecDeque};
use std::cmp::Reverse;
use std::time::{Duration, Instant};

use crate::icons::icon_for;
use crate::iso::{self, DepthSorted, Upright};
use crate::props::Props;
use crate::art::TileArt;
use crate::terrain::{DecorImage, RegionImages, StructureImage};
use crate::net::{NetBridge, Thing, WorldSnapshot};
use crate::occlude::Occluder;
use crate::ui::{NearbyInteract, UiState};

/// Pixels per world cell.
pub const TILE: f32 = 32.0;
pub const PLAYER_SPEED: f32 = 8.0 * TILE;
/// Longest frame the player's movement takes into account (seconds).
const MAX_FRAME_STEP: f32 = 1.0 / 20.0;
/// Half the player's body (pixels): all four corners must be on open cells.
const BODY_HALF: f32 = TILE * 0.3;
/// How often the player's cell is reported to the server while walking.
const REPORT_EVERY: Duration = Duration::from_millis(200);
/// The server put the player further than this (cells) from anywhere we reported recently:
/// it moved them on purpose (world reload, a story teleport), so follow it.
const SNAP_CELLS: i32 = 4;
/// Pushed state can lag our reports by a second or more; positions we reported within this
/// window are echoes of our own walking, not the server moving us.
const ECHO_WINDOW: Duration = Duration::from_secs(5);
const CAMERA_FOLLOW: f32 = 6.0;

const REGION_COLORS: [(f32, f32, f32); 6] = [
    (0.13, 0.17, 0.13),
    (0.15, 0.14, 0.11),
    (0.11, 0.15, 0.17),
    (0.16, 0.12, 0.14),
    (0.12, 0.13, 0.17),
    (0.14, 0.16, 0.11),
];
/// Floors of indoor rooms: warm wood, a little different per room.
const FLOOR_COLORS: [(f32, f32, f32); 3] = [(0.30, 0.22, 0.15), (0.27, 0.20, 0.14), (0.32, 0.24, 0.17)];

#[derive(Component)]
pub struct PlayerAvatar;

/// Static world decoration (floors, items, labels); rebuilt on every state sync.
#[derive(Component)]
pub struct SceneEntity;

#[derive(Component, Clone)]
pub struct Interactive {
    pub kind: TargetKind,
    pub prompt: String,
    pub name: String,
    pub radius: f32,
}

#[derive(Clone)]
pub enum TargetKind {
    Person { name: String },
    Item { thing: Thing },
}

/// Centre of a world cell in screen space (cell y grows downwards, screen y upwards).
pub fn cell_center(cell: IVec2) -> Vec2 {
    Vec2::new((cell.x as f32 + 0.5) * TILE, -(cell.y as f32 + 0.5) * TILE)
}

pub fn cell_at(pos: Vec2) -> IVec2 {
    IVec2::new((pos.x / TILE).floor() as i32, (-pos.y / TILE).floor() as i32)
}

fn footprint_center(cell: IVec2, size: IVec2) -> Vec2 {
    Vec2::new(
        (cell.x as f32 + size.x as f32 * 0.5) * TILE,
        -(cell.y as f32 + size.y as f32 * 0.5) * TILE,
    )
}

// ---------------------------------------------------------------------------
// Walkable cells (mirrors the server: all regions minus fixtures)
// ---------------------------------------------------------------------------

#[derive(Resource, Default)]
pub struct WalkGrid {
    revision: Option<u64>,
    walkable: HashSet<IVec2>,
}

impl WalkGrid {
    /// Offline / no layout yet: let the player roam freely.
    pub fn is_open(&self, cell: IVec2) -> bool {
        self.walkable.is_empty() || self.walkable.contains(&cell)
    }

    pub fn has_layout(&self) -> bool {
        !self.walkable.is_empty()
    }

    /// The player's body (a square around `pos`) stands only on open cells.
    pub fn body_fits(&self, pos: Vec2) -> bool {
        [(-1.0, -1.0), (1.0, -1.0), (-1.0, 1.0), (1.0, 1.0)]
            .iter()
            .all(|(sx, sy)| self.is_open(cell_at(pos + Vec2::new(sx * BODY_HALF, sy * BODY_HALF))))
    }

    /// The closest open cell within `radius` cells.
    pub fn nearest_open(&self, from: IVec2, radius: i32) -> Option<IVec2> {
        (-radius..=radius)
            .flat_map(|dx| (-radius..=radius).map(move |dy| from + IVec2::new(dx, dy)))
            .filter(|c| self.walkable.contains(c))
            .min_by_key(|c| ((*c - from).length_squared(), c.x, c.y))
    }

    #[cfg(test)]
    pub fn from_cells(cells: impl IntoIterator<Item = IVec2>) -> Self {
        Self { revision: None, walkable: cells.into_iter().collect() }
    }

    /// A* over open cells (8 directions, no corner cutting); path excludes `from`.
    pub fn path(&self, from: IVec2, goals: &HashSet<IVec2>) -> Option<Vec<IVec2>> {
        let goals: HashSet<IVec2> = goals.iter().copied().filter(|g| self.is_open(*g)).collect();
        if goals.is_empty() {
            return None;
        }
        let h = |c: IVec2| goals.iter().map(|g| octile(c, *g)).fold(f32::MAX, f32::min);
        let key = |f: f32| (f * 1000.0) as i64;
        let mut open = BinaryHeap::from([Reverse((key(h(from)), from.x, from.y))]);
        let mut came: HashMap<IVec2, IVec2> = HashMap::new();
        let mut cost: HashMap<IVec2, f32> = HashMap::from([(from, 0.0)]);
        while let Some(Reverse((_, x, y))) = open.pop() {
            let cur = IVec2::new(x, y);
            if goals.contains(&cur) {
                let mut path = vec![cur];
                while let Some(prev) = came.get(path.last().unwrap()) {
                    if *prev == from {
                        break;
                    }
                    path.push(*prev);
                }
                path.reverse();
                return Some(path);
            }
            let g = cost[&cur];
            for (dx, dy) in [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)] {
                let next = IVec2::new(cur.x + dx, cur.y + dy);
                if !self.is_open(next) {
                    continue;
                }
                if dx != 0 && dy != 0
                    && (!self.is_open(IVec2::new(cur.x + dx, cur.y)) || !self.is_open(IVec2::new(cur.x, cur.y + dy)))
                {
                    continue;
                }
                let ng = g + if dx != 0 && dy != 0 { 1.4142 } else { 1.0 };
                if ng < *cost.get(&next).unwrap_or(&f32::MAX) {
                    cost.insert(next, ng);
                    came.insert(next, cur);
                    open.push(Reverse((key(ng + h(next)), next.x, next.y)));
                }
            }
            if cost.len() > 20_000 {
                break;
            }
        }
        None
    }
}

fn octile(a: IVec2, b: IVec2) -> f32 {
    let d = (a - b).abs();
    d.x.max(d.y) as f32 + 0.4142 * d.x.min(d.y) as f32
}

pub fn rebuild_walk_grid(world: Res<WorldSnapshot>, mut grid: ResMut<WalkGrid>) {
    if grid.revision == Some(world.revision) {
        return;
    }
    grid.revision = Some(world.revision);
    let mut open = HashSet::new();
    for r in &world.world.regions {
        for x in r.x..r.x + r.w {
            for y in r.y..r.y + r.h {
                let cell = IVec2::new(x, y);
                if r.contains(cell) {
                    open.insert(cell);
                }
            }
        }
    }
    for item in &world.world.items {
        let Some(cell) = item.cell() else { continue };
        // Things on the ground don't block; an open door is a doorway you walk through.
        if item.portable || (item.is_door() && !item.locked) {
            continue;
        }
        let size = item.footprint();
        for dx in 0..size.x {
            for dy in 0..size.y {
                open.remove(&(cell + IVec2::new(dx, dy)));
            }
        }
    }
    grid.walkable = open;
}

// ---------------------------------------------------------------------------
// Build placement grid: the region the player stands in (item cells are local to it)
// ---------------------------------------------------------------------------

const DEFAULT_GRID: IVec2 = IVec2::new(20, 12);
/// Border cells kept free (must match the server's EDGE_MARGIN).
const GRID_MARGIN: i32 = 1;

#[derive(Clone, Copy)]
pub struct ZoneGrid {
    pub size: IVec2,
    pub tile: f32,
    origin: Vec2,
}

impl ZoneGrid {
    pub fn of(world: &WorldSnapshot) -> Self {
        match world.region(&world.current_location.name) {
            Some(r) => Self {
                size: IVec2::new(r.w, r.h),
                tile: TILE,
                origin: Vec2::new(r.x as f32 * TILE, -(r.y as f32) * TILE),
            },
            None => Self {
                size: DEFAULT_GRID,
                tile: TILE,
                origin: Vec2::ZERO,
            },
        }
    }

    pub fn pixel_size(&self) -> Vec2 {
        self.size.as_vec2() * self.tile
    }

    pub fn center_of(&self, cell: IVec2, footprint: IVec2) -> Vec2 {
        let c = cell.as_vec2() + footprint.as_vec2() * 0.5;
        self.origin + Vec2::new(c.x * self.tile, -c.y * self.tile)
    }

    pub fn cell_at(&self, pos: Vec2) -> IVec2 {
        let rel = (pos - self.origin) / self.tile;
        IVec2::new(rel.x.floor() as i32, (-rel.y).floor() as i32)
    }

    /// Where a building of `footprint` would go: centred just above the player.
    pub fn build_cell(&self, player: Vec2, footprint: IVec2) -> IVec2 {
        let at = self.cell_at(player);
        let cell = IVec2::new(at.x - (footprint.x - 1) / 2, at.y - footprint.y);
        cell.clamp(
            IVec2::splat(GRID_MARGIN),
            (self.size - footprint - IVec2::splat(GRID_MARGIN)).max(IVec2::splat(GRID_MARGIN)),
        )
    }

    pub fn can_place(&self, world: &WorldSnapshot, cell: IVec2, footprint: IVec2) -> bool {
        let max = cell + footprint;
        if cell.x < GRID_MARGIN
            || cell.y < GRID_MARGIN
            || max.x > self.size.x - GRID_MARGIN
            || max.y > self.size.y - GRID_MARGIN
        {
            return false;
        }
        // Every cell of it on the region's ground, not in a cut-away corner.
        if let Some(region) = world.region(&world.current_location.name) {
            let corner = IVec2::new(region.x, region.y) + cell;
            let on_ground = (0..footprint.x)
                .all(|dx| (0..footprint.y).all(|dy| region.contains(corner + IVec2::new(dx, dy))));
            if !on_ground {
                return false;
            }
        }
        world.items_here.iter().filter(|t| t.is_fixture()).all(|t| {
            let Some(other) = t.cell() else {
                return true;
            };
            let other_max = other + t.footprint();
            max.x <= other.x || other_max.x <= cell.x || max.y <= other.y || other_max.y <= cell.y
        })
    }
}

// ---------------------------------------------------------------------------
// Rendering the world
// ---------------------------------------------------------------------------

#[derive(Resource, Default)]
pub struct SceneState {
    revision: Option<u64>,
    /// The artist's tiles drawn last (`crate::art`): the scene is redrawn when they arrive.
    art: String,
}

/// Where on a person's sprite (fraction of its height, from the bottom) their feet are.
pub const PERSON_FEET: f32 = 0.05;
/// How close the camera starts (smaller is closer) and how far the wheel may zoom.
const CAMERA_SCALE: f32 = 0.7;
const ZOOM_RANGE: (f32, f32) = (0.4, 1.4);

pub fn setup_scene(mut commands: Commands) {
    commands.spawn((
        Camera2d,
        Projection::Orthographic(OrthographicProjection { scale: CAMERA_SCALE, ..OrthographicProjection::default_2d() }),
        iso::camera_transform(),
    ));
    commands.spawn((
        Sprite {
            color: Color::srgb(0.25, 0.72, 1.0),
            custom_size: Some(Vec2::splat(crate::anim::FIGURE_SIZE)),
            ..default()
        },
        iso::feet(PERSON_FEET),
        Transform::from_xyz(0.0, 0.0, 10.0),
        Upright,
        DepthSorted(0.2),
        PlayerAvatar,
        crate::anim::Figure::new("player"),
    ));
}

pub fn render_scene(
    mut commands: Commands,
    world: Res<WorldSnapshot>,
    mut scene: ResMut<SceneState>,
    ground: Res<RegionImages>,
    structures: Res<StructureImage>,
    decor: Res<DecorImage>,
    art: Res<TileArt>,
    mut props: ResMut<Props>,
    mut images: ResMut<Assets<Image>>,
    existing: Query<Entity, With<SceneEntity>>,
) {
    if scene.revision == Some(world.revision) && scene.art == art.ready_version() {
        return;
    }
    scene.revision = Some(world.revision);
    scene.art = art.ready_version().to_string();
    for entity in &existing {
        commands.entity(entity).despawn();
    }

    if world.world.regions.is_empty() {
        render_offline_room(&mut commands, &world, &mut props, &mut images);
        return;
    }

    // A world drawn in Tiled: its own tiles instead of the ground, paths, water and walls painted here.
    let artist = art.ready(&world.world.art_version);
    if artist {
        crate::art::spawn_tiles(&mut commands, &art);
    }
    for (i, region) in world.world.regions.iter().enumerate().filter(|_| !artist) {
        let size = Vec2::new(region.w as f32, region.h as f32) * TILE;
        let center = Vec2::new(region.x as f32 * TILE, -(region.y as f32) * TILE) + Vec2::new(size.x, -size.y) * 0.5;
        // Textured grass / wooden floor; the flat tint only while the texture is not there yet.
        let (image, color) = match ground.textured(&region.name) {
            Some(image) => (image, Color::WHITE),
            None => {
                let (r, g, b) = if region.indoor {
                    FLOOR_COLORS[i % FLOOR_COLORS.len()]
                } else {
                    REGION_COLORS[i % REGION_COLORS.len()]
                };
                (Handle::default(), Color::srgb(r, g, b))
            }
        };
        commands.spawn((
            Sprite {
                image,
                color,
                custom_size: Some(size),
                ..default()
            },
            Transform::from_xyz(center.x, center.y, iso::GROUND_Z),
            SceneEntity,
        ));
        // (No name written on the ground: the status bar says where the player is.)
    }

    // Paths, cobbles, fields: painted over the ground.
    if let Some(image) = decor.get().filter(|_| !artist) {
        let size = Vec2::new(world.world.width as f32, world.world.height as f32) * TILE;
        commands.spawn((
            Sprite { image, custom_size: Some(size), ..default() },
            Transform::from_xyz(size.x * 0.5, -size.y * 0.5, iso::DECOR_Z),
            SceneEntity,
        ));
    }
    // Water and doorways lie on the ground.
    if let Some(image) = structures.flat().filter(|_| !artist) {
        let size = Vec2::new(world.world.width as f32, world.world.height as f32) * TILE;
        commands.spawn((
            Sprite {
                image,
                custom_size: Some(size),
                ..default()
            },
            Transform::from_xyz(size.x * 0.5, -size.y * 0.5, iso::GROUND_DETAIL_Z),
            SceneEntity,
        ));
    }
    // Walls, hedges and trees stand up, one block per cell.
    for (y, row) in world.world.tiles.iter().enumerate().filter(|_| !artist) {
        for (x, kind) in row.bytes().enumerate() {
            let Some(block) = props.block(kind, &mut images) else { continue };
            let at = cell_center(IVec2::new(x as i32, y as i32));
            commands.spawn((
                Sprite { image: block.image, custom_size: Some(block.size), ..default() },
                block.anchor,
                Transform::from_xyz(at.x, at.y, iso::depth_z(at)),
                Upright,
                DepthSorted(0.0),
                SceneEntity,
                Occluder::wall(),
            ));
        }
    }

    let mut items = world.world.items.clone();
    items.sort_by(|a, b| a.name.cmp(&b.name));
    // Loose things on the same cell are spread a little, so a stack shows as a pile.
    let mut stacked: HashMap<IVec2, usize> = HashMap::new();
    for thing in &items {
        let Some(cell) = thing.cell() else { continue };
        let (position, size) = if thing.is_fixture() {
            let fp = thing.footprint();
            (footprint_center(cell, fp), fp.as_vec2() * TILE - Vec2::splat(4.0))
        } else {
            let n = stacked.entry(cell).or_default();
            let spot = pile_offset(*n);
            *n += 1;
            (cell_center(cell) + spot, Vec2::splat(TILE * 0.6))
        };
        spawn_thing(&mut commands, &mut props, &mut images, thing, position, size);
    }
}

/// Where the n-th loose thing on a cell lies, from the cell's middle (still on the cell).
fn pile_offset(n: usize) -> Vec2 {
    const SPOTS: [(f32, f32); 6] = [(0.0, 0.0), (0.22, 0.12), (-0.2, -0.14), (-0.14, 0.22), (0.16, -0.22), (0.0, 0.3)];
    let (x, y) = SPOTS[n % SPOTS.len()];
    Vec2::new(x, y) * TILE
}

/// Offline demo: no world layout from the server, just the snapshot's items in a row.
fn render_offline_room(commands: &mut Commands, world: &WorldSnapshot, props: &mut Props, images: &mut Assets<Image>) {
    let size = DEFAULT_GRID.as_vec2() * TILE;
    commands.spawn((
        Sprite {
            color: Color::srgb(0.12, 0.15, 0.18),
            custom_size: Some(size),
            ..default()
        },
        Transform::from_xyz(0.0, 0.0, iso::GROUND_Z),
        SceneEntity,
    ));
    for (i, thing) in world.items_here.iter().enumerate() {
        let pos = Vec2::new(-size.x * 0.4 + i as f32 * TILE * 2.5, -TILE * 3.0);
        spawn_thing(commands, props, images, thing, pos, Vec2::splat(TILE * 0.8));
    }
}

fn spawn_thing(commands: &mut Commands, props: &mut Props, images: &mut Assets<Image>, thing: &Thing, position: Vec2, size: Vec2) {
    // Fixtures keep a faint footprint (where they stand); locked things get a red one.
    let footing = if thing.locked {
        Some(Color::srgba(0.74, 0.31, 0.18, 0.55))
    } else if thing.is_fixture() && size.max_element() > TILE {
        Some(Color::srgba(0.0, 0.0, 0.0, 0.18))
    } else {
        None
    };
    if let Some(color) = footing {
        commands.spawn((
            Sprite { color, custom_size: Some(size), ..default() },
            Transform::from_xyz(position.x, position.y, iso::SHADOW_Z),
            SceneEntity,
        ));
    }
    // A solid model standing on its footprint (loose things are small models).
    let prop = props.thing(icon_for(thing), thing.footprint(), !thing.is_fixture(), images);
    let mut entity = commands.spawn((
        Sprite {
            image: prop.image.clone(),
            custom_size: Some(prop.size),
            ..default()
        },
        prop.anchor,
        Transform::from_xyz(position.x, position.y, iso::depth_z(position)),
        Upright,
        DepthSorted(0.0),
        SceneEntity,
        Interactive {
            kind: TargetKind::Item { thing: thing.clone() },
            prompt: thing.name.clone(),
            name: thing.name.clone(),
            radius: size.max_element() * 0.5 + TILE * 1.3,
        },
    ));
    entity.insert(crate::anim::ItemPop { name: thing.name.clone(), base: prop.size });
    // Big standing things fade out while someone is behind them.
    if thing.is_fixture() {
        entity.insert(Occluder::new());
    }
}

/// One line about a thing: its name, and what kind / state it is in.
pub fn item_label(thing: &Thing) -> String {
    if !thing.needs.is_empty() {
        return format!("{} (needs {})", thing.name, thing.needs);
    }
    if let Some(stock) = thing.stock {
        return format!("{} ({stock} left)", thing.name);
    }
    if thing.is_fixture() || thing.item_kind.is_empty() {
        thing.name.clone()
    } else if thing.locked {
        format!("{} ({}, locked)", thing.name, thing.item_kind)
    } else {
        format!("{} ({})", thing.name, thing.item_kind)
    }
}

// ---------------------------------------------------------------------------
// Player: free walking, auto-walk, position sync, camera
// ---------------------------------------------------------------------------

#[derive(Resource)]
pub struct PlayerSync {
    /// Which world the avatar was placed in (rebuilding the world re-places it).
    placed_in: Option<String>,
    last_sent_cell: Option<IVec2>,
    last_sent_at: Instant,
    /// Cells reported recently (newest last), to recognise the server echoing them back.
    recent: VecDeque<(IVec2, Instant)>,
    /// Only compare when a new state arrives, not every frame against the same old one.
    revision: Option<u64>,
}

impl Default for PlayerSync {
    fn default() -> Self {
        Self {
            placed_in: None,
            last_sent_cell: None,
            last_sent_at: Instant::now(),
            recent: VecDeque::new(),
            revision: None,
        }
    }
}

impl PlayerSync {
    fn remember(&mut self, cell: IVec2) {
        self.recent.push_back((cell, Instant::now()));
        while self.recent.front().is_some_and(|(_, at)| at.elapsed() > ECHO_WINDOW) {
            self.recent.pop_front();
        }
    }

    /// Is `server` just one of our own recent positions coming back (possibly late)?
    fn is_echo(&self, server: IVec2) -> bool {
        self.recent
            .iter()
            .any(|(cell, at)| at.elapsed() <= ECHO_WINDOW && (*cell - server).abs().max_element() <= SNAP_CELLS)
    }
}

fn world_key(world: &WorldSnapshot) -> String {
    let mut names: Vec<&str> = world.world.regions.iter().map(|r| r.name.as_str()).collect();
    names.sort();
    format!("{}|{}", world.player.name, names.join(","))
}

/// Put the avatar where the server says: on (re)load, or when the server moved the player.
pub fn sync_player_from_server(
    world: Res<WorldSnapshot>,
    mut sync: ResMut<PlayerSync>,
    mut player: Query<&mut Transform, With<PlayerAvatar>>,
) {
    if !world.online || !world.found {
        return;
    }
    if sync.revision == Some(world.revision) {
        return;
    }
    sync.revision = Some(world.revision);
    let Some(server) = world.player_cell() else { return };
    let Ok(mut transform) = player.single_mut() else { return };
    let key = world_key(&world);
    let here = cell_at(transform.translation.truncate());
    let moved_by_server = (here - server).abs().max_element() > SNAP_CELLS && !sync.is_echo(server);
    if sync.placed_in.as_deref() != Some(key.as_str()) || moved_by_server {
        let pos = cell_center(server);
        transform.translation = pos.extend(10.0);
        sync.placed_in = Some(key);
        sync.last_sent_cell = Some(server);
        sync.recent.clear();
        sync.remember(server);
    }
}

pub fn player_input(
    keys: Res<ButtonInput<KeyCode>>,
    time: Res<Time>,
    grid: Res<WalkGrid>,
    mut ui: ResMut<UiState>,
    mut query: Query<&mut Transform, With<PlayerAvatar>>,
    mut was_travelling: Local<bool>,
) {
    // Setting off somewhere brings the camera back; looking around on the way is fine.
    let set_off = ui.travelling() && !*was_travelling;
    *was_travelling = ui.travelling();
    if set_off {
        ui.camera_home();
    }
    if ui.blocks_movement() {
        return;
    }
    let Ok(mut transform) = query.single_mut() else {
        return;
    };
    let pos = transform.translation.truncate();
    let mut direction = Vec2::ZERO;
    if keys.pressed(KeyCode::KeyA) || keys.pressed(KeyCode::ArrowLeft) {
        direction.x -= 1.0;
    }
    if keys.pressed(KeyCode::KeyD) || keys.pressed(KeyCode::ArrowRight) {
        direction.x += 1.0;
    }
    if keys.pressed(KeyCode::KeyW) || keys.pressed(KeyCode::ArrowUp) {
        direction.y += 1.0;
    }
    if keys.pressed(KeyCode::KeyS) || keys.pressed(KeyCode::ArrowDown) {
        direction.y -= 1.0;
    }
    if keys.any_pressed([KeyCode::ShiftLeft, KeyCode::ShiftRight]) {
        direction = Vec2::ZERO; // Shift + move keys: the camera moves instead (camera_pan)
    }
    if direction != Vec2::ZERO {
        ui.camera_home(); // walking again: the camera comes back
    }
    if direction != Vec2::ZERO {
        // Keys mean screen directions: up is up the screen, i.e. diagonally across the grid.
        direction = iso::from_screen(direction);
        ui.cancel_travel();
    } else if let Some(next) = ui.auto_walk.first().copied() {
        let target = cell_center(next);
        if pos.distance(target) < 3.0 {
            ui.auto_walk.remove(0);
            if ui.auto_walk.is_empty() {
                if let Some(dest) = ui.travel_to.take() {
                    ui.toast(format!("Arrived at {dest}."));
                }
            }
            return;
        }
        direction = target - pos;
    }
    if direction == Vec2::ZERO {
        return;
    }
    // Stuck inside a wall (a door locked behind you, a wall just built): step out to the nearest open cell.
    if grid.has_layout() && !grid.body_fits(pos) {
        if let Some(cell) = grid.nearest_open(cell_at(pos), 4) {
            let to = cell_center(cell);
            transform.translation.x = to.x;
            transform.translation.y = to.y;
        }
        return;
    }
    // A slow frame must not turn into a jump (that is how one-cell walls got skipped).
    let dt = time.delta_secs().min(MAX_FRAME_STEP);
    let total = direction.normalize() * PLAYER_SPEED * dt;
    // Small sub-steps, each axis on its own (slide along walls), the whole body must fit.
    let pieces = (total.length() / (TILE * 0.25)).ceil().max(1.0) as i32;
    let step = total / pieces as f32;
    let mut next = pos;
    for _ in 0..pieces {
        for delta in [Vec2::new(step.x, 0.0), Vec2::new(0.0, step.y)] {
            if delta == Vec2::ZERO {
                continue;
            }
            if grid.body_fits(next + delta) {
                next += delta;
            } else if let Some(nudged) = corner_assist(&grid, next, delta) {
                next = nudged; // brushing a corner: slide toward the middle of the lane / doorway
            }
        }
    }
    transform.translation.x = next.x;
    transform.translation.y = next.y;
}

/// Blocked going `delta`: if the cell straight ahead is open, shift sideways toward the
/// middle of the current row / column (at most as far as the step) so the body lines up with it.
fn corner_assist(grid: &WalkGrid, pos: Vec2, delta: Vec2) -> Option<Vec2> {
    let ahead = cell_at(pos + delta.normalize() * (BODY_HALF + 1.0));
    if !grid.is_open(ahead) {
        return None;
    }
    let mid = cell_center(cell_at(pos));
    let reach = delta.length();
    let side = if delta.x != 0.0 {
        Vec2::new(0.0, (mid.y - pos.y).clamp(-reach, reach))
    } else {
        Vec2::new((mid.x - pos.x).clamp(-reach, reach), 0.0)
    };
    (side != Vec2::ZERO && grid.body_fits(pos + side)).then_some(pos + side)
}

pub fn report_player_position(
    world: Res<WorldSnapshot>,
    grid: Res<WalkGrid>,
    net: Res<NetBridge>,
    mut sync: ResMut<PlayerSync>,
    player: Query<&Transform, With<PlayerAvatar>>,
) {
    if !world.online || !world.found || !grid.has_layout() || sync.placed_in.is_none() {
        return;
    }
    let Ok(transform) = player.single() else { return };
    let cell = cell_at(transform.translation.truncate());
    if sync.last_sent_cell == Some(cell) || sync.last_sent_at.elapsed() < REPORT_EVERY || !grid.is_open(cell) {
        return;
    }
    net.report_position(cell);
    sync.last_sent_cell = Some(cell);
    sync.last_sent_at = Instant::now();
    sync.remember(cell);
}

/// The mouse wheel zooms the camera while no panel that scrolls is open.
pub fn camera_zoom(
    scroll: Res<bevy::input::mouse::AccumulatedMouseScroll>,
    ui: Res<UiState>,
    mut camera: Query<&mut Projection, With<Camera2d>>,
) {
    if scroll.delta.y == 0.0 || ((ui.follow.is_some() || ui.history.is_some()) && ui.pointer_on_ui) || ui.dialogue.as_ref().is_some_and(|d| d.chat) || ui.world_map.is_some() || ui.menu.is_some() || ui.relations.is_some() || ui.circles_view.is_some() {
        return;
    }
    let Ok(mut projection) = camera.single_mut() else { return };
    if let Projection::Orthographic(ortho) = projection.as_mut() {
        let notches = match scroll.unit {
            bevy::input::mouse::MouseScrollUnit::Line => scroll.delta.y,
            bevy::input::mouse::MouseScrollUnit::Pixel => scroll.delta.y / 40.0,
        };
        ortho.scale = (ortho.scale * (1.0 - 0.1 * notches)).clamp(ZOOM_RANGE.0, ZOOM_RANGE.1);
    }
}

/// How fast Shift + move keys push the view (screen pixels per second).
const PAN_SPEED: f32 = 900.0;

/// Keep a view centre on the map (`cells` = its size): panning must not lose the world.
fn on_map(at: Vec2, cells: IVec2) -> Vec2 {
    let size = cells.as_vec2() * TILE;
    Vec2::new(at.x.clamp(0.0, size.x), at.y.clamp(-size.y, 0.0))
}

/// How far the camera stands from what it shows, so that this is in the middle of what the
/// People panel (below) and the people cards (left) leave free.
fn view_shift(ui: &UiState, window: Option<&Window>, zoom: f32) -> Vec2 {
    let Some(window) = window.filter(|_| ui.history.is_some()) else { return Vec2::ZERO };
    let left = crate::people_list::LIST_RIGHT;
    let below = window.height() * (1.0 - ui.people_top / 100.0);
    iso::from_screen(Vec2::new(-left, -below) / 2.0 * zoom)
}

/// Looking around: drag with the middle mouse button, or hold Shift with the move keys.
/// Starts from what the camera shows now (also when it was following someone).
#[allow(clippy::too_many_arguments)]
pub fn camera_pan(
    keys: Res<ButtonInput<KeyCode>>,
    mouse: Res<ButtonInput<MouseButton>>,
    time: Res<Time>,
    windows: Query<&Window>,
    world: Res<WorldSnapshot>,
    camera: Query<(&Transform, &Projection), With<Camera2d>>,
    mut ui: ResMut<UiState>,
    mut grabbed: Local<Option<Vec2>>,
) {
    let cursor = windows.single().ok().and_then(|w| w.cursor_position());
    if ui.covers_world() || ui.relations.is_some() || !mouse.pressed(MouseButton::Middle) {
        *grabbed = None;
    } else if mouse.just_pressed(MouseButton::Middle) && !ui.pointer_on_ui {
        *grabbed = cursor;
    }
    if ui.covers_world() || ui.relations.is_some() {
        return;
    }
    // Screen pixels, y up. The ground sticks to the mouse, so the view goes the other way.
    let mut moved = Vec2::ZERO;
    if let (Some(from), Some(to)) = (*grabbed, cursor) {
        moved += Vec2::new(from.x - to.x, to.y - from.y);
        *grabbed = Some(to);
    }
    // (With the People panel open the keys are its own.)
    if ui.history.is_none() && keys.any_pressed([KeyCode::ShiftLeft, KeyCode::ShiftRight]) {
        let held = |a, b| keys.any_pressed([a, b]) as i32 as f32;
        let push = Vec2::new(
            held(KeyCode::KeyD, KeyCode::ArrowRight) - held(KeyCode::KeyA, KeyCode::ArrowLeft),
            held(KeyCode::KeyW, KeyCode::ArrowUp) - held(KeyCode::KeyS, KeyCode::ArrowDown),
        );
        moved += push.normalize_or_zero() * PAN_SPEED * time.delta_secs().min(MAX_FRAME_STEP);
    }
    if moved == Vec2::ZERO {
        return;
    }
    let Ok((at, projection)) = camera.single() else { return };
    let zoom = crate::world_map::zoom(projection);
    let from = ui.look.unwrap_or(at.translation.truncate() - view_shift(&ui, windows.single().ok(), zoom));
    let to = from + iso::from_screen(moved * zoom);
    let tiles = &world.world.tiles;
    let cells = IVec2::new(tiles.iter().map(|r| r.chars().count()).max().unwrap_or(0) as i32, tiles.len() as i32);
    ui.follow = None;
    ui.look = Some(if tiles.is_empty() { to } else { on_map(to, cells) });
}

/// The camera stays on the player, or on the person picked to follow (Debug, People).
pub fn camera_follow(
    time: Res<Time>,
    ui: Res<UiState>,
    windows: Query<&Window>,
    npcs: Query<(&crate::adapter::NpcAvatar, &Transform), (Without<PlayerAvatar>, Without<Camera2d>)>,
    player: Query<&Transform, (With<PlayerAvatar>, Without<Camera2d>)>,
    mut camera: Query<(&mut Transform, &Projection), With<Camera2d>>,
) {
    let (Ok(player), Ok((mut camera, projection))) = (player.single(), camera.single_mut()) else {
        return;
    };
    let shift = view_shift(&ui, windows.single().ok(), crate::world_map::zoom(projection));
    if let Some(at) = ui.look {
        let at = at + shift;
        camera.translation.x = at.x;
        camera.translation.y = at.y;
        return;
    }
    let followed = ui.follow.as_ref().and_then(|name| npcs.iter().find(|(a, _)| a.name() == name));
    let target = followed.map_or(player.translation, |(_, t)| t.translation).truncate() + shift;
    let current = camera.translation.truncate();
    let t = (CAMERA_FOLLOW * time.delta_secs()).min(1.0);
    let next = if current.distance(target) > TILE * 20.0 { target } else { current.lerp(target, t) };
    camera.translation.x = next.x;
    camera.translation.y = next.y;
}

pub fn draw_world_gizmos(
    mut gizmos: Gizmos,
    nearby: Res<NearbyInteract>,
    ui: Res<UiState>,
    world: Res<WorldSnapshot>,
    player: Query<&Transform, With<PlayerAvatar>>,
) {
    if ui.world_map.is_some() {
        return;
    }
    for cell in &ui.auto_walk {
        gizmos.circle_2d(Isometry2d::from_translation(cell_center(*cell)), 3.0, Color::srgba(0.98, 0.80, 0.30, 0.6));
    }
    if let (Some(build), Ok(player)) = (ui.build.as_ref(), player.single()) {
        let grid = ZoneGrid::of(&world);
        let line = Color::srgba(0.5, 0.6, 0.7, 0.22);
        let top_left = grid.center_of(IVec2::ZERO, IVec2::ZERO);
        let span = grid.pixel_size();
        for x in 0..=grid.size.x {
            let px = top_left.x + x as f32 * grid.tile;
            gizmos.line_2d(Vec2::new(px, top_left.y), Vec2::new(px, top_left.y - span.y), line);
        }
        for y in 0..=grid.size.y {
            let py = top_left.y - y as f32 * grid.tile;
            gizmos.line_2d(Vec2::new(top_left.x, py), Vec2::new(top_left.x + span.x, py), line);
        }
        let fp = build.footprint();
        let cell = grid.build_cell(ui.build_anchor(player.translation.truncate()), fp);
        let color = if grid.can_place(&world, cell, fp) {
            Color::srgb(0.35, 0.95, 0.45)
        } else {
            Color::srgb(0.95, 0.30, 0.25)
        };
        let size = fp.as_vec2() * grid.tile;
        let center = grid.center_of(cell, fp);
        gizmos.rect_2d(Isometry2d::from_translation(center), size, color);
        gizmos.rect_2d(Isometry2d::from_translation(center), size - Vec2::splat(6.0), color);
        return;
    }
    if nearby.target.is_some() && !ui.blocks_movement() {
        gizmos.circle_2d(
            Isometry2d::from_translation(nearby.position),
            TILE * 1.1,
            Color::srgb(0.96, 0.78, 0.28),
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_the_camera_shows_is_in_the_middle_of_the_free_part() {
        let window = Window { resolution: (1280, 760).into(), ..default() };
        let mut ui = UiState::default();
        assert_eq!(view_shift(&ui, Some(&window), 1.0), Vec2::ZERO, "nothing in the way");
        ui.open_people("Ada", "plan");
        // Where the target is drawn, from the window's middle (y up).
        let drawn = iso::to_screen(-view_shift(&ui, Some(&window), 0.5)) / 0.5;
        let free_x = (crate::people_list::LIST_RIGHT + 1280.0) / 2.0 - 640.0;
        let free_y = 380.0 - 760.0 * crate::ui::PEOPLE_TOP / 200.0;
        assert!(drawn.distance(Vec2::new(free_x, free_y)) < 0.01, "{drawn}");
    }

    #[test]
    fn looking_around_stays_on_the_map() {
        let cells = IVec2::new(10, 5);
        let inside = cell_center(IVec2::new(3, 2));
        assert_eq!(on_map(inside, cells), inside);
        assert_eq!(on_map(Vec2::new(-50.0, 80.0), cells), Vec2::ZERO);
        assert_eq!(on_map(Vec2::new(1e6, -1e6), cells), Vec2::new(10.0 * TILE, -5.0 * TILE));
    }

    fn grid_of(cells: &[(i32, i32)]) -> WalkGrid {
        WalkGrid {
            revision: None,
            walkable: cells.iter().map(|(x, y)| IVec2::new(*x, *y)).collect(),
        }
    }

    #[test]
    fn late_echoes_of_our_own_walk_do_not_pull_the_player_back() {
        let mut sync = PlayerSync::default();
        for x in 10..30 {
            sync.remember(IVec2::new(x, 5)); // walked 20 cells east
        }
        assert!(sync.is_echo(IVec2::new(12, 5)), "an old position coming back late");
        assert!(!sync.is_echo(IVec2::new(50, 30)), "somewhere we never were: the server moved us");
    }

    #[test]
    fn cell_and_pixel_round_trip() {
        for cell in [IVec2::new(0, 0), IVec2::new(37, 12), IVec2::new(59, 39)] {
            assert_eq!(cell_at(cell_center(cell)), cell);
        }
    }

    #[test]
    fn the_body_does_not_poke_into_walls_and_finds_its_way_out() {
        // A corridor one cell high (y = 0) from x = 0 to 4.
        let grid = WalkGrid::from_cells((0..5).map(|x| IVec2::new(x, 0)));
        let mid = cell_center(IVec2::new(2, 0));
        assert!(grid.body_fits(mid));
        assert!(!grid.body_fits(mid + Vec2::new(0.0, TILE * 0.3)), "half a body into the wall above");
        assert_eq!(grid.nearest_open(IVec2::new(2, 2), 4), Some(IVec2::new(2, 0)));
        // Pushing right while a bit off-centre: the assist slides back toward the middle.
        let off = mid + Vec2::new(0.0, TILE * 0.15);
        let nudged = corner_assist(&grid, off, Vec2::new(4.0, 0.0)).unwrap();
        assert!(nudged.y < off.y && grid.body_fits(nudged));
    }

    #[test]
    fn path_goes_around_blocked_cells() {
        // 3x3 room with the middle blocked: from left-middle to right-middle.
        let open: Vec<(i32, i32)> = (0..3)
            .flat_map(|x| (0..3).map(move |y| (x, y)))
            .filter(|c| *c != (1, 1))
            .collect();
        let grid = grid_of(&open);
        let path = grid.path(IVec2::new(0, 1), &HashSet::from([IVec2::new(2, 1)])).unwrap();
        assert_eq!(path.last(), Some(&IVec2::new(2, 1)));
        assert!(!path.contains(&IVec2::new(1, 1)));
    }
}

/// The player's figure (blue outfit), once we know their name.
pub fn player_look(
    world: Res<WorldSnapshot>,
    mut looks: ResMut<crate::icons::PersonIcons>,
    mut images: ResMut<Assets<Image>>,
    mut player: Query<(&mut Sprite, &mut crate::anim::Figure), With<PlayerAvatar>>,
    mut drawn_as: Local<String>,
) {
    // Invisible to NPCs (Debug menu): see-through, so it isn't forgotten.
    let alpha = if world.player.invisible { 0.4 } else { 1.0 };
    if let Ok((mut sprite, _)) = player.single_mut() {
        if sprite.color.alpha() != alpha {
            sprite.color = sprite.color.with_alpha(alpha);
        }
    }
    let name = &world.player.name;
    if name.is_empty() || *drawn_as == *name {
        return;
    }
    let Ok((mut sprite, mut figure)) = player.single_mut() else { return };
    figure.look = looks.look(name, false, true, &mut images);
    sprite.image = figure.look.get(crate::icons::Pose::Stand);
    sprite.color = Color::WHITE.with_alpha(alpha);
    *drawn_as = name.clone();
}
