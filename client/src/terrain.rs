//! Terrain drawing. Each region's ground is one sprite from its shape mask
//! (`RegionView::rows`), so places look like patches of land that fit into each other.
//! Walls, fences, water and doorways (`WorldView::tiles`) are one more sprite on top.

use bevy::asset::RenderAssetUsages;
use bevy::image::ImageSampler;
use bevy::prelude::*;
use bevy::render::render_resource::{Extent3d, TextureDimension, TextureFormat};
use std::collections::HashMap;

use crate::net::{RegionView, WorldSnapshot};

/// Texture pixels per world cell (the edge darkening is one pixel wide).
const PX_PER_CELL: usize = 4;
/// Open space between regions (wilderness).
pub const WILDERNESS: Color = Color::srgb(0.07, 0.10, 0.09);
/// Texture pixels per world cell for walls / fences (enough for a brick pattern).
const STRUCT_PX: usize = 8;

/// Texture pixels per world cell for the textured ground of the world view.
pub const GROUND_PX: usize = 16;

/// Per region: the plain mask (tinted on the world map) and the textured ground (world view),
/// rebuilt only when a shape changes.
#[derive(Resource, Default)]
pub struct RegionImages {
    images: HashMap<String, (Vec<String>, Handle<Image>, Handle<Image>)>,
}

impl RegionImages {
    /// White shape with a darker rim, for tinting (the world map).
    pub fn get(&self, region: &str) -> Option<Handle<Image>> {
        self.images.get(region).map(|(_, h, _)| h.clone())
    }

    /// Grass / wooden floor in its own colours (the world view; drawn untinted).
    pub fn textured(&self, region: &str) -> Option<Handle<Image>> {
        self.images.get(region).map(|(_, _, t)| t.clone())
    }
}

/// Cheap integer hash: the same pixel always gets the same "random" look.
fn hash(x: i64, y: i64, seed: u64) -> u32 {
    let mut h = (x as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15)
        ^ (y as u64).wrapping_mul(0xC2B2_AE3D_27D4_EB4F)
        ^ seed.wrapping_mul(0x1656_67B1_9E37_79F9);
    h ^= h >> 31;
    h = h.wrapping_mul(0xBF58_476D_1CE4_E5B9);
    h ^= h >> 29;
    (h & 0xFFFF_FFFF) as u32
}

fn unit(x: i64, y: i64, seed: u64) -> f32 {
    hash(x, y, seed) as f32 / u32::MAX as f32
}

/// Smooth value noise in [0, 1] with blobs about `scale` pixels wide.
fn value_noise(x: i64, y: i64, scale: i64, seed: u64) -> f32 {
    let (gx, gy) = (x.div_euclid(scale), y.div_euclid(scale));
    let fx = x.rem_euclid(scale) as f32 / scale as f32;
    let fy = y.rem_euclid(scale) as f32 / scale as f32;
    let s = |t: f32| t * t * (3.0 - 2.0 * t);
    let (sx, sy) = (s(fx), s(fy));
    let a = unit(gx, gy, seed) + (unit(gx + 1, gy, seed) - unit(gx, gy, seed)) * sx;
    let b = unit(gx, gy + 1, seed) + (unit(gx + 1, gy + 1, seed) - unit(gx, gy + 1, seed)) * sx;
    a + (b - a) * sy
}

fn mix(a: [f32; 3], b: [f32; 3], t: f32) -> [f32; 3] {
    [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
}

fn shade(c: [f32; 3], k: f32) -> [f32; 3] {
    [c[0] * k, c[1] * k, c[2] * k]
}

fn to_rgba(c: [f32; 3]) -> [u8; 4] {
    let q = |v: f32| (v.clamp(0.0, 1.0) * 255.0).round() as u8;
    [q(c[0]), q(c[1]), q(c[2]), 255]
}

/// A seed from a name, so each place keeps its look between runs.
pub fn name_seed(name: &str) -> u64 {
    name.bytes().fold(1469598103934665603u64, |h, b| (h ^ b as u64).wrapping_mul(1099511628211))
}

/// Outdoor ground: grass in a few shades with blades, dry patches, the odd flower and pebble.
fn grass_px(x: i64, y: i64, seed: u64) -> [f32; 3] {
    let hue = unit(0, 0, seed) - 0.5; // each place a little greener or drier
    let dark = [0.21 + hue * 0.05, 0.34, 0.17 - hue * 0.03];
    let light = [0.34 + hue * 0.08, 0.48, 0.23 - hue * 0.04];
    let dry = [0.45, 0.44, 0.26];
    let n = value_noise(x, y, 24, seed) * 0.7 + value_noise(x, y, 7, seed ^ 7) * 0.3;
    let patch = value_noise(x, y, 40, seed ^ 99);
    let mut c = mix(dark, light, n);
    if patch > 0.72 {
        c = mix(c, dry, ((patch - 0.72) * 3.0).min(0.6));
    }
    // Blades: short vertical strokes, lighter tips.
    let r = hash(x, y.div_euclid(3), seed ^ 0xB1);
    if r % 11 == 0 {
        c = shade(c, if y.rem_euclid(3) == 0 { 1.25 } else { 1.1 });
    } else if r % 13 == 0 {
        c = shade(c, 0.78);
    }
    // Flowers and pebbles, 2x2 pixels each.
    let f = hash(x.div_euclid(2), y.div_euclid(2), seed ^ 0xF10);
    if f % 997 == 0 {
        c = if f % 3 == 0 { [0.92, 0.86, 0.40] } else { [0.90, 0.90, 0.86] };
    } else if f % 1301 == 0 {
        c = [0.52, 0.50, 0.46];
    }
    c
}

/// Wooden planks (4 rows per cell): staggered seams, grain and the odd knot.
fn plank_px(x: i64, y: i64, seed: u64) -> [f32; 3] {
    let base = mix([0.47, 0.32, 0.19], [0.58, 0.42, 0.26], unit(1, 1, seed));
    let row = y.div_euclid(4);
    let len = 24 + (hash(row, 0, seed) % 3) as i64 * 8; // board length in px
    let offset = (hash(row, 1, seed) % len as u32) as i64;
    let board = (x + offset).div_euclid(len);
    let in_board = (x + offset).rem_euclid(len);
    let mut c = shade(base, 0.9 + unit(board, row, seed ^ 3) * 0.2);
    c = shade(c, 0.92 + value_noise(x, y * 6, 5, seed ^ board as u64) * 0.14);
    if y.rem_euclid(4) == 0 {
        c = shade(base, 0.55); // seam between rows
    } else if in_board == 0 {
        c = shade(base, 0.62); // end of a board
    } else if y.rem_euclid(4) == 3 {
        c = shade(c, 0.9);
    }
    if hash(board, row, seed ^ 0x4E07) % 9 == 0 && (in_board - len / 2).abs() <= 1 && y.rem_euclid(4) == 2 {
        c = shade(base, 0.6); // knot
    }
    c
}

/// The textured ground of one region: grass outdoors, planks indoors; clear outside its shape,
/// a soft darker rim along the edge. `origin` = the region's top-left world cell, so patterns
/// line up across neighbouring places.
pub fn ground_texture(rows: &[String], indoor: bool, seed: u64, origin: IVec2) -> Image {
    let h = rows.len().max(1);
    let w = rows.iter().map(|r| r.chars().count()).max().unwrap_or(1).max(1);
    let grid: Vec<Vec<bool>> = rows.iter().map(|r| r.chars().map(|c| c == '#').collect()).collect();
    let at = |x: isize, y: isize| -> bool {
        x >= 0 && y >= 0 && grid.get(y as usize).and_then(|r| r.get(x as usize)).copied().unwrap_or(false)
    };
    let (pw, ph) = (w * GROUND_PX, h * GROUND_PX);
    let mut data = vec![0u8; pw * ph * 4];
    let last = GROUND_PX - 1;
    for py in 0..ph {
        for px in 0..pw {
            let (cx, cy) = ((px / GROUND_PX) as isize, (py / GROUND_PX) as isize);
            if !at(cx, cy) {
                continue;
            }
            let wx = origin.x as i64 * GROUND_PX as i64 + px as i64;
            let wy = origin.y as i64 * GROUND_PX as i64 + py as i64;
            let mut c = if indoor { plank_px(wx, wy, seed) } else { grass_px(wx, wy, seed) };
            let (sx, sy) = (px % GROUND_PX, py % GROUND_PX);
            let edge = (sx < 2 && !at(cx - 1, cy))
                || (sx + 2 > last && !at(cx + 1, cy))
                || (sy < 2 && !at(cx, cy - 1))
                || (sy + 2 > last && !at(cx, cy + 1));
            if edge {
                c = shade(c, 0.72);
            }
            let i = (py * pw + px) * 4;
            data[i..i + 4].copy_from_slice(&to_rgba(c));
        }
    }
    pixel_image(pw, ph, data)
}

/// The decoration layer over the whole world: '=' dirt path, 'c' cobbles, 'p' planks (docks,
/// bridges), 'w' wheat, 'v' vegetable rows, 'f' flowers, 'g' gravel, 's' stall ground;
/// ' ' and anything else stays clear.
pub fn decor_texture(decor: &[String]) -> Image {
    let h = decor.len().max(1);
    let w = decor.iter().map(|r| r.len()).max().unwrap_or(1).max(1);
    let at = |x: isize, y: isize| -> u8 {
        if x < 0 || y < 0 {
            return b' ';
        }
        decor.get(y as usize).and_then(|r| r.as_bytes().get(x as usize)).copied().unwrap_or(b' ')
    };
    let (pw, ph) = (w * GROUND_PX, h * GROUND_PX);
    let mut data = vec![0u8; pw * ph * 4];
    let last = GROUND_PX as i64 - 1;
    for py in 0..ph {
        for px in 0..pw {
            let (cx, cy) = ((px / GROUND_PX) as isize, (py / GROUND_PX) as isize);
            let kind = at(cx, cy);
            if kind == b' ' {
                continue;
            }
            let (x, y) = (px as i64, py as i64);
            let (sx, sy) = ((px % GROUND_PX) as i64, (py % GROUND_PX) as i64);
            // Ragged edges where a path meets the grass.
            let depth = 1 + (hash(x, y, 5) % 3) as i64;
            let frayed = (at(cx - 1, cy) != kind && sx < depth)
                || (at(cx + 1, cy) != kind && last - sx < depth)
                || (at(cx, cy - 1) != kind && sy < depth)
                || (at(cx, cy + 1) != kind && last - sy < depth);
            let color: Option<[f32; 3]> = match kind {
                b'=' | b'g' | b's' if !frayed => {
                    let base = match kind {
                        b'=' => [0.50, 0.40, 0.27],
                        b'g' => [0.55, 0.53, 0.48],
                        _ => [0.56, 0.47, 0.34],
                    };
                    let mut c = shade(base, 0.88 + value_noise(x, y, 6, 21) * 0.2);
                    let r = hash(x / 2, y / 2, 31);
                    if r % 17 == 0 {
                        c = shade(base, 0.7);
                    } else if r % 23 == 0 {
                        c = shade(base, 1.18);
                    }
                    Some(c)
                }
                b'c' => {
                    // Cobbles: stones in staggered rows, dark joints, lit top-left edge.
                    let row = y.div_euclid(6);
                    let off = if row % 2 == 0 { 0 } else { 4 };
                    let (ix, iy) = ((x + off).rem_euclid(8), y.rem_euclid(6));
                    let joint = ix == 0 || iy == 0;
                    let stone = hash((x + off).div_euclid(8), row, 41);
                    let base = mix([0.47, 0.46, 0.44], [0.62, 0.60, 0.56], (stone % 100) as f32 / 100.0);
                    Some(if joint { shade(base, 0.55) } else if iy == 1 || ix == 1 { shade(base, 1.12) } else { base })
                }
                b'p' => Some(plank_px(y, x, 77)), // boards running the other way
                b'w' | b'v' => {
                    let soil = shade([0.36, 0.26, 0.17], 0.9 + value_noise(x, y, 5, 3) * 0.2);
                    let furrow = y.rem_euclid(5);
                    Some(if kind == b'w' {
                        if furrow <= 2 && hash(x, y, 51) % 3 != 0 {
                            mix([0.70, 0.60, 0.28], [0.86, 0.76, 0.40], unit(x, y, 52))
                        } else {
                            soil
                        }
                    } else if furrow == 1 && x.rem_euclid(4) != 0 {
                        mix([0.22, 0.46, 0.20], [0.36, 0.60, 0.28], unit(x / 2, y, 53))
                    } else {
                        soil
                    })
                }
                b'f' => match hash(x / 2, y / 2, 61) % 9 {
                    0 => Some([0.86, 0.36, 0.40]),
                    1 => Some([0.92, 0.82, 0.36]),
                    2 => Some([0.62, 0.52, 0.86]),
                    _ => None,
                },
                _ => None,
            };
            if let Some(c) = color {
                let i = (py * pw + px) * 4;
                data[i..i + 4].copy_from_slice(&to_rgba(c));
            }
        }
    }
    pixel_image(pw, ph, data)
}

fn pixel_image(w: usize, h: usize, data: Vec<u8>) -> Image {
    let mut image = Image::new(
        Extent3d { width: w as u32, height: h as u32, depth_or_array_layers: 1 },
        TextureDimension::D2,
        data,
        TextureFormat::Rgba8UnormSrgb,
        RenderAssetUsages::RENDER_WORLD,
    );
    image.sampler = ImageSampler::nearest();
    image
}

/// The decoration texture, rebuilt only when the decor layer changes.
#[derive(Resource, Default)]
pub struct DecorImage {
    decor: Vec<String>,
    handle: Option<Handle<Image>>,
}

impl DecorImage {
    pub fn get(&self) -> Option<Handle<Image>> {
        self.handle.clone()
    }
}

pub fn sync_decor_image(world: Res<WorldSnapshot>, mut cache: ResMut<DecorImage>, mut assets: ResMut<Assets<Image>>) {
    if !world.is_changed() || cache.decor == world.world.decor {
        return;
    }
    if let Some(old) = cache.handle.take() {
        assets.remove(old.id());
    }
    cache.decor = world.world.decor.clone();
    if cache.decor.iter().any(|r| r.bytes().any(|b| b != b' ')) {
        cache.handle = Some(assets.add(decor_texture(&cache.decor)));
    }
}

/// White ground with a darker rim (tinted per region by the sprite colour); clear outside.
pub fn region_image(rows: &[String]) -> Image {
    let h = rows.len().max(1);
    let w = rows.iter().map(|r| r.chars().count()).max().unwrap_or(1).max(1);
    let grid: Vec<Vec<bool>> = rows.iter().map(|r| r.chars().map(|c| c == '#').collect()).collect();
    let at = |x: isize, y: isize| -> bool {
        x >= 0 && y >= 0 && grid.get(y as usize).and_then(|r| r.get(x as usize)).copied().unwrap_or(false)
    };
    let (pw, ph) = (w * PX_PER_CELL, h * PX_PER_CELL);
    let mut data = vec![0u8; pw * ph * 4];
    for py in 0..ph {
        for px in 0..pw {
            let (cx, cy) = ((px / PX_PER_CELL) as isize, (py / PX_PER_CELL) as isize);
            if !at(cx, cy) {
                continue;
            }
            let (sx, sy) = (px % PX_PER_CELL, py % PX_PER_CELL);
            let last = PX_PER_CELL - 1;
            let rim = (sx == 0 && !at(cx - 1, cy))
                || (sx == last && !at(cx + 1, cy))
                || (sy == 0 && !at(cx, cy - 1))
                || (sy == last && !at(cx, cy + 1));
            let shade = if rim { 150 } else { 255 };
            let i = (py * pw + px) * 4;
            data[i..i + 4].copy_from_slice(&[shade, shade, shade, 255]);
        }
    }
    let mut image = Image::new(
        Extent3d { width: pw as u32, height: ph as u32, depth_or_array_layers: 1 },
        TextureDimension::D2,
        data,
        TextureFormat::Rgba8UnormSrgb,
        RenderAssetUsages::RENDER_WORLD,
    );
    image.sampler = ImageSampler::nearest();
    image
}

/// Walls, fences, trees, water and doorways over the whole world, as seen from straight above
/// (the world map); everything else clear. With `standing: false` only what lies flat on the
/// ground (water, doorways): walls, fences and trees stand up as blocks in the world view.
pub fn structure_image(tiles: &[String], standing: bool) -> Image {
    let h = tiles.len().max(1);
    let w = tiles.iter().map(|r| r.len()).max().unwrap_or(1).max(1);
    let at = |x: isize, y: isize| -> u8 {
        if x < 0 || y < 0 {
            return b' ';
        }
        tiles.get(y as usize).and_then(|r| r.as_bytes().get(x as usize)).copied().unwrap_or(b' ')
    };
    let (pw, ph) = (w * STRUCT_PX, h * STRUCT_PX);
    let mut data = vec![0u8; pw * ph * 4];
    let last = STRUCT_PX - 1;
    for cy in 0..h {
        for cx in 0..w {
            let kind = at(cx as isize, cy as isize);
            let flat = matches!(kind, b'~' | b'+');
            if !(flat || standing && matches!(kind, b'#' | b'%' | b'^')) {
                continue;
            }
            let (x, y) = (cx as isize, cy as isize);
            for sy in 0..STRUCT_PX {
                for sx in 0..STRUCT_PX {
                    let edge = |dx: isize, dy: isize| at(x + dx, y + dy) != kind;
                    let rim = (sx == 0 && edge(-1, 0))
                        || (sx == last && edge(1, 0))
                        || (sy == 0 && edge(0, -1))
                        || (sy == last && edge(0, 1));
                    let rgba: [u8; 4] = match kind {
                        // Stone wall: courses of bricks, darker mortar, dark outline.
                        b'#' => {
                            let row = (cy * STRUCT_PX + sy) / 4;
                            let offset = if row % 2 == 0 { 0 } else { 4 };
                            let mortar = sy % 4 == 3 || (cx * STRUCT_PX + sx + offset) % 8 == 0;
                            if rim {
                                [46, 42, 40, 255]
                            } else if mortar {
                                [92, 86, 80, 255]
                            } else {
                                [138, 128, 116, 255]
                            }
                        }
                        // Hedge / fence: dark leaves with lighter flecks.
                        b'%' => {
                            let fleck = (sx * 7 + sy * 13 + cx * 3 + cy * 5) % 9 == 0;
                            if rim {
                                [22, 44, 22, 255]
                            } else if fleck {
                                [74, 120, 58, 255]
                            } else {
                                [42, 78, 38, 255]
                            }
                        }
                        // Tree: a round canopy (lighter top-left), trunk shadow showing at the bottom.
                        b'^' => {
                            let (fx, fy) = (sx as f32 - 3.5, sy as f32 - 3.2);
                            let r2 = fx * fx + fy * fy;
                            if r2 <= 12.5 {
                                if fx + fy < -3.0 { [92, 150, 70, 255] } else if r2 > 9.0 { [30, 70, 34, 255] } else { [52, 108, 50, 255] }
                            } else if sy >= 6 && (3..=4).contains(&sx) {
                                [84, 58, 36, 255]
                            } else {
                                [0, 0, 0, 0]
                            }
                        }
                        // Water: blue with a few wave highlights.
                        b'~' => {
                            let wave = (sx + cx * 3 + (sy / 3) * 5) % 8 == 0 && sy % 3 == 1;
                            if wave {
                                [120, 170, 210, 255]
                            } else {
                                [38, 78, 124, 255]
                            }
                        }
                        // Doorway: a wooden threshold in the gap.
                        _ => {
                            let plank = sx % 3 == 2 || sy % 3 == 2;
                            if plank {
                                [96, 64, 34, 200]
                            } else {
                                [128, 88, 48, 200]
                            }
                        }
                    };
                    let i = ((cy * STRUCT_PX + sy) * pw + cx * STRUCT_PX + sx) * 4;
                    data[i..i + 4].copy_from_slice(&rgba);
                }
            }
        }
    }
    let mut image = Image::new(
        Extent3d { width: pw as u32, height: ph as u32, depth_or_array_layers: 1 },
        TextureDimension::D2,
        data,
        TextureFormat::Rgba8UnormSrgb,
        RenderAssetUsages::RENDER_WORLD,
    );
    image.sampler = ImageSampler::nearest();
    image
}

/// The structures textures (all of them for the map, the flat ones for the world view),
/// rebuilt only when the terrain changes.
#[derive(Resource, Default)]
pub struct StructureImage {
    tiles: Vec<String>,
    handle: Option<Handle<Image>>,
    flat: Option<Handle<Image>>,
}

impl StructureImage {
    /// Everything, seen from above (the world map).
    pub fn get(&self) -> Option<Handle<Image>> {
        self.handle.clone()
    }

    /// Only water and doorways (the rest stands up in the world view).
    pub fn flat(&self) -> Option<Handle<Image>> {
        self.flat.clone()
    }
}

pub fn sync_structure_image(world: Res<WorldSnapshot>, mut cache: ResMut<StructureImage>, mut assets: ResMut<Assets<Image>>) {
    if !world.is_changed() || cache.tiles == world.world.tiles {
        return;
    }
    for old in [cache.handle.take(), cache.flat.take()].into_iter().flatten() {
        assets.remove(old.id());
    }
    cache.tiles = world.world.tiles.clone();
    if !cache.tiles.is_empty() {
        cache.handle = Some(assets.add(structure_image(&cache.tiles, true)));
        cache.flat = Some(assets.add(structure_image(&cache.tiles, false)));
    }
}

/// Keep one texture per region in step with the server's shapes.
pub fn sync_region_images(world: Res<WorldSnapshot>, mut cache: ResMut<RegionImages>, mut assets: ResMut<Assets<Image>>) {
    if !world.is_changed() {
        return;
    }
    let regions: &[RegionView] = &world.world.regions;
    cache.images.retain(|name, (_, mask, textured)| {
        let keep = regions.iter().any(|r| r.name == *name && !r.rows.is_empty());
        if !keep {
            assets.remove(mask.id());
            assets.remove(textured.id());
        }
        keep
    });
    for region in regions.iter().filter(|r| !r.rows.is_empty()) {
        if cache.images.get(&region.name).is_some_and(|(rows, _, _)| *rows == region.rows) {
            continue;
        }
        let mask = assets.add(region_image(&region.rows));
        let textured = assets.add(ground_texture(
            &region.rows,
            region.indoor,
            name_seed(&region.name),
            IVec2::new(region.x, region.y),
        ));
        if let Some((_, old_mask, old_tex)) = cache.images.insert(region.name.clone(), (region.rows.clone(), mask, textured)) {
            assets.remove(old_mask.id());
            assets.remove(old_tex.id());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ground_has_a_rim_and_holes_stay_clear() {
        let rows = vec!["##".to_string(), "#.".to_string()];
        let image = region_image(&rows);
        let data = image.data.as_ref().unwrap();
        let w = 2 * PX_PER_CELL;
        let px = |x: usize, y: usize| &data[(y * w + x) * 4..(y * w + x) * 4 + 4];
        assert_eq!(px(1, 1), &[255, 255, 255, 255], "inside a cell");
        assert_eq!(px(0, 1)[0], 150, "edge of the land is darker");
        assert_eq!(px(w - 1, w - 1)[3], 0, "outside the shape is clear");
    }

    #[test]
    fn textured_ground_is_grass_outside_and_wood_inside() {
        let rows = vec!["##".to_string(), "#.".to_string()];
        let avg = |img: &Image| {
            let d = img.data.as_ref().unwrap();
            let (mut r, mut g, mut n) = (0u32, 0u32, 0u32);
            for p in d.chunks(4).filter(|p| p[3] == 255) {
                r += p[0] as u32;
                g += p[1] as u32;
                n += 1;
            }
            (r / n.max(1), g / n.max(1))
        };
        let grass = ground_texture(&rows, false, 1, IVec2::ZERO);
        let (r, g) = avg(&grass);
        assert!(g > r, "grass is green");
        let (r, g) = avg(&ground_texture(&rows, true, 1, IVec2::ZERO));
        assert!(r > g, "planks are brown");
        let d = grass.data.as_ref().unwrap();
        let w = 2 * GROUND_PX;
        assert_eq!(d[((w - 1) * w + w - 1) * 4 + 3], 0, "outside the shape is clear");
        assert_eq!(ground_texture(&rows, false, 1, IVec2::ZERO).data, grass.data, "the same place looks the same every time");
    }

    #[test]
    fn decor_paints_paths_and_leaves_the_rest_clear() {
        let decor = vec!["==  ".to_string(), "cc w".to_string()];
        let img = decor_texture(&decor);
        let d = img.data.as_ref().unwrap();
        let w = 4 * GROUND_PX;
        let px = |x: usize, y: usize| &d[(y * w + x) * 4..(y * w + x) * 4 + 4];
        assert_eq!(px(8, 8)[3], 255, "path is painted");
        assert_eq!(px(2 * GROUND_PX + 8, 8)[3], 0, "blank stays clear");
        assert_eq!(px(8, GROUND_PX + 8)[3], 255, "cobbles are painted");
    }

    #[test]
    fn walls_are_drawn_and_ground_stays_clear() {
        let tiles = vec!["#.".to_string(), "+%".to_string()];
        let image = structure_image(&tiles, true);
        let data = image.data.as_ref().unwrap();
        let w = 2 * STRUCT_PX;
        let px = |x: usize, y: usize| &data[(y * w + x) * 4..(y * w + x) * 4 + 4];
        assert_eq!(px(1, 1)[3], 255, "wall is opaque");
        assert_eq!(px(STRUCT_PX + 2, 2)[3], 0, "ground cell is clear");
        assert!(px(2, STRUCT_PX + 2)[3] > 0, "doorway has a threshold");
        assert!(px(STRUCT_PX + 3, STRUCT_PX + 3)[1] > px(STRUCT_PX + 3, STRUCT_PX + 3)[0], "hedge is green");
        let flat = structure_image(&tiles, false);
        let data = flat.data.as_ref().unwrap();
        assert_eq!(data[(w + 1) * 4 + 3], 0, "walls stand up instead of lying flat");
        assert!(data[((STRUCT_PX + 2) * w + 2) * 4 + 3] > 0, "the doorway still lies on the ground");
    }
}
