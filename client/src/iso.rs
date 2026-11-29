//! Elin-style view: the world grid seen from an angle, so cells are diamonds, while people,
//! things, walls and trees stand up out of the ground.
//!
//! Game logic never sees this. Positions stay in flat world space (`scene::cell_center`);
//! the camera's transform carries the view (turned 45°, squashed to half height), so the
//! ground and anything drawn flat on it (floors, water, gizmos) comes out as a diamond grid.
//! Entities marked [`Upright`] carry the exact inverse of that turn and squash, so they are
//! drawn face-on and full height at their projected spot, and so are their children: child
//! offsets (a name under a person, a bubble above) are plain screen pixels.
//! [`DepthSorted`] entities get their z from how far "back" they stand, so nearer things
//! cover farther ones.

use bevy::asset::RenderAssetUsages;
use bevy::image::ImageSampler;
use bevy::prelude::*;
use bevy::render::render_resource::{Extent3d, TextureDimension, TextureFormat};
use bevy::sprite::Anchor;
use std::f32::consts::{FRAC_PI_4, SQRT_2};

use crate::scene::TILE;

/// How far the grid is turned (cells become diamonds).
const ANGLE: f32 = FRAC_PI_4;
/// Screen height of the ground relative to its width.
const SQUASH: f32 = 0.5;
/// z change per cell of depth; children of a sorted entity stay within this.
const Z_PER_CELL: f32 = 0.5;

/// Floors / regions of ground.
pub const GROUND_Z: f32 = -900.0;
/// Paths, cobbles, fields painted over the ground.
pub const DECOR_Z: f32 = -899.5;
/// Water and doorways lying on the ground.
pub const GROUND_DETAIL_Z: f32 = -899.0;
/// Shadows under fixtures.
pub const SHADOW_Z: f32 = -898.0;
/// Place names written over the ground.
pub const GROUND_LABEL_Z: f32 = -897.0;

/// Added to the z of names and icons hanging off a standing thing, so walls and trees in
/// front never hide them (still under speech bubbles and the world map).
pub const LABEL_LIFT: f32 = 600.0;

/// Screen width of one cell's diamond.
pub const CELL_W: f32 = TILE * SQRT_2;

/// The camera's rotation: the view turns the world the other way.
pub fn rotation() -> Quat {
    Quat::from_rotation_z(-ANGLE)
}

/// The camera's scale: the view squashes the world by the inverse.
pub fn scale() -> Vec3 {
    Vec3::new(1.0, 1.0 / SQUASH, 1.0)
}

/// The camera, looking at the ground from an angle.
pub fn camera_transform() -> Transform {
    Transform { rotation: rotation(), scale: scale(), ..default() }
}

/// A flat world offset as it appears on screen.
pub fn to_screen(v: Vec2) -> Vec2 {
    let r = Vec2::from_angle(ANGLE).rotate(v);
    Vec2::new(r.x, r.y * SQUASH)
}

/// The flat world offset that appears on screen as `v`.
pub fn from_screen(v: Vec2) -> Vec2 {
    Vec2::from_angle(-ANGLE).rotate(Vec2::new(v.x, v.y / SQUASH))
}

/// Drawn face-on to the viewer instead of lying on the ground.
#[derive(Component, Default)]
pub struct Upright;

/// z follows how far back the entity stands (plus a small bias for ties, e.g. a person in
/// front of the item on the same cell).
#[derive(Component, Default)]
pub struct DepthSorted(pub f32);

/// The z for something standing at `pos`: farther back (higher on screen) is lower.
pub fn depth_z(pos: Vec2) -> f32 {
    -(pos.x + pos.y) / TILE * Z_PER_CELL
}

pub fn stand_up(mut query: Query<&mut Transform, With<Upright>>) {
    let (r, s) = (rotation(), scale());
    for mut t in &mut query {
        if t.rotation != r || t.scale != s {
            t.rotation = r;
            t.scale = s;
        }
    }
}

pub fn sort_by_depth(mut query: Query<(&mut Transform, &DepthSorted)>) {
    for (mut t, bias) in &mut query {
        let z = depth_z(t.translation.truncate()) + bias.0;
        if t.translation.z != z {
            t.translation.z = z;
        }
    }
}

/// An anchor that puts the point `from_bottom` (fraction of the sprite's height) on the spot.
pub fn feet(from_bottom: f32) -> Anchor {
    Anchor(Vec2::new(0.0, -0.5 + from_bottom))
}

// ---------------------------------------------------------------------------
// Standing blocks: walls, hedges and trees, drawn once as small pixel images
// ---------------------------------------------------------------------------

/// Texture pixels across a cell's diamond (the diamond is half as high).
const BLOCK_W: usize = 32;
const DIAMOND_H: usize = BLOCK_W / 2;
const WALL_H: usize = 16;
const HEDGE_H: usize = 10;
const TREE_H: usize = 44;

#[derive(Resource, Default, Clone)]
pub struct BlockImages {
    pub wall: Handle<Image>,
    pub hedge: Handle<Image>,
    pub tree: Handle<Image>,
}

/// One standing block: its image, screen size and the anchor that sets it on its cell.
pub struct Block {
    pub image: Handle<Image>,
    pub size: Vec2,
    pub anchor: Anchor,
}

impl BlockImages {
    pub fn for_tile(&self, kind: u8) -> Option<Block> {
        let (image, height) = match kind {
            b'#' => (&self.wall, WALL_H + DIAMOND_H),
            b'%' => (&self.hedge, HEDGE_H + DIAMOND_H),
            b'^' => (&self.tree, TREE_H),
            _ => return None,
        };
        let px = CELL_W / BLOCK_W as f32;
        Some(Block {
            image: image.clone(),
            size: Vec2::new(CELL_W, height as f32 * px),
            // The centre of the bottom diamond sits on the cell's centre.
            anchor: feet((DIAMOND_H as f32 / 2.0) / height as f32),
        })
    }
}

pub fn setup_blocks(mut commands: Commands, mut images: ResMut<Assets<Image>>) {
    commands.insert_resource(BlockImages {
        wall: images.add(to_image(BLOCK_W, WALL_H + DIAMOND_H, &prism(WALL_H, wall_px))),
        hedge: images.add(to_image(BLOCK_W, HEDGE_H + DIAMOND_H, &prism(HEDGE_H, hedge_px))),
        tree: images.add(to_image(BLOCK_W, TREE_H, &tree())),
    });
}

/// Which face of a block a pixel is on.
#[derive(Clone, Copy, PartialEq, Debug)]
enum Face {
    Top,
    Left,
    Right,
}

/// A diamond-topped block `height` pixels tall; `paint(face, x, y_on_face)` colours it.
fn prism(height: usize, paint: fn(Face, usize, usize) -> [u8; 4]) -> Vec<u8> {
    let (w, h) = (BLOCK_W, height + DIAMOND_H);
    let half_w = BLOCK_W as f32 / 2.0;
    let half_h = DIAMOND_H as f32 / 2.0;
    let mut data = vec![0u8; w * h * 4];
    for x in 0..w {
        let dx = (x as f32 + 0.5 - half_w).abs() / half_w;
        let reach = half_h * (1.0 - dx); // half the diamond's height in this column
        for y in 0..h {
            let fy = y as f32 + 0.5;
            let face = if (fy - half_h).abs() <= reach {
                Face::Top
            } else if fy > half_h + reach && fy <= half_h + height as f32 + reach {
                if x < BLOCK_W / 2 { Face::Left } else { Face::Right }
            } else {
                continue;
            };
            let on_face = (fy - half_h - reach).max(0.0) as usize;
            let i = (y * w + x) * 4;
            data[i..i + 4].copy_from_slice(&paint(face, x, on_face));
        }
    }
    data
}

/// Stone: a lighter cap, brick courses down the lit (left) and shaded (right) sides.
fn wall_px(face: Face, x: usize, y: usize) -> [u8; 4] {
    match face {
        Face::Top => [150, 140, 128, 255],
        side => {
            let offset = if (y / 4) % 2 == 0 { 0 } else { 4 };
            let mortar = y % 4 == 3 || (x + offset) % 8 == 0;
            let base: [u8; 3] = if side == Face::Left { [124, 114, 104] } else { [92, 84, 78] };
            let k = if mortar { 0.7 } else { 1.0 };
            [(base[0] as f32 * k) as u8, (base[1] as f32 * k) as u8, (base[2] as f32 * k) as u8, 255]
        }
    }
}

/// Clipped hedge: leafy top, darker sides, lighter flecks.
fn hedge_px(face: Face, x: usize, y: usize) -> [u8; 4] {
    let fleck = (x * 7 + y * 13) % 9 == 0;
    match (face, fleck) {
        (Face::Top, true) => [104, 158, 78, 255],
        (Face::Top, false) => [62, 112, 52, 255],
        (Face::Left, true) => [74, 120, 58, 255],
        (Face::Left, false) => [44, 82, 40, 255],
        (_, true) => [56, 96, 46, 255],
        (_, false) => [30, 60, 30, 255],
    }
}

/// A tree: shadow on the ground, a trunk, a round canopy lit from the upper left.
fn tree() -> Vec<u8> {
    let (w, h) = (BLOCK_W, TREE_H);
    let mut data = vec![0u8; w * h * 4];
    let ground = (h - DIAMOND_H / 2) as f32; // the cell's centre, from the top
    let canopy = Vec2::new(w as f32 / 2.0, 15.0);
    for y in 0..h {
        for x in 0..w {
            let p = Vec2::new(x as f32 + 0.5, y as f32 + 0.5);
            let c = p - canopy;
            let r2 = c.x * c.x / (13.0 * 13.0) + c.y * c.y / (14.0 * 14.0);
            let rgba = if r2 <= 1.0 {
                if c.x + c.y < -9.0 {
                    [104, 164, 80, 255]
                } else if r2 > 0.72 || c.x + c.y > 10.0 {
                    [30, 72, 36, 255]
                } else if (x * 5 + y * 3) % 11 == 0 {
                    [80, 140, 64, 255]
                } else {
                    [52, 110, 50, 255]
                }
            } else if (14..=17).contains(&x) && p.y > canopy.y && p.y <= ground {
                if x == 14 { [110, 78, 48, 255] } else { [80, 54, 34, 255] }
            } else if ((p.x - w as f32 / 2.0) / 11.0).powi(2) + ((p.y - ground) / 4.5).powi(2) <= 1.0 {
                [0, 0, 0, 70]
            } else {
                continue;
            };
            let i = (y * w + x) * 4;
            data[i..i + 4].copy_from_slice(&rgba);
        }
    }
    data
}

fn to_image(w: usize, h: usize, data: &[u8]) -> Image {
    let mut image = Image::new(
        Extent3d { width: w as u32, height: h as u32, depth_or_array_layers: 1 },
        TextureDimension::D2,
        data.to_vec(),
        TextureFormat::Rgba8UnormSrgb,
        RenderAssetUsages::RENDER_WORLD,
    );
    image.sampler = ImageSampler::nearest();
    image
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn screen_and_world_offsets_round_trip() {
        for v in [Vec2::new(10.0, 0.0), Vec2::new(-3.0, 7.0), Vec2::new(0.0, -40.0)] {
            assert!(from_screen(to_screen(v)).distance(v) < 1e-3);
        }
    }

    #[test]
    fn the_camera_and_upright_things_cancel_out() {
        // What the camera's view does to a flat offset must match `to_screen`, and an
        // upright entity's own turn and squash must undo it.
        let view = camera_transform().to_matrix().inverse();
        let v = Vec2::new(12.0, -5.0);
        let seen = view.transform_vector3(v.extend(0.0)).truncate();
        assert!(seen.distance(to_screen(v)) < 1e-3);
        let upright = Transform { rotation: rotation(), scale: scale(), ..default() }.to_matrix();
        let face_on = view * upright;
        assert!(face_on.abs_diff_eq(Mat4::IDENTITY, 1e-5));
    }

    #[test]
    fn a_cell_is_a_flat_diamond_and_back_is_lower() {
        let east = to_screen(Vec2::new(TILE, 0.0));
        let north = to_screen(Vec2::new(0.0, TILE));
        assert!(east.x > 0.0 && north.x < 0.0, "east goes right, north goes left");
        assert!((east.y - north.y).abs() < 1e-3 && east.y > 0.0, "both go up the screen equally");
        assert!(depth_z(Vec2::new(TILE, TILE)) < depth_z(Vec2::ZERO), "farther back is drawn first");
        assert!((to_screen(Vec2::new(TILE, -TILE)).x - CELL_W).abs() < 1e-3, "a cell is CELL_W across");
    }

    #[test]
    fn blocks_have_a_top_two_sides_and_clear_corners() {
        let data = prism(WALL_H, wall_px);
        let px = |x: usize, y: usize| &data[(y * BLOCK_W + x) * 4..(y * BLOCK_W + x) * 4 + 4];
        assert_eq!(px(0, 0)[3], 0, "corner above the diamond is clear");
        assert_eq!(px(16, DIAMOND_H / 2), &[150, 140, 128, 255], "middle of the top");
        assert!(px(8, DIAMOND_H + 4)[0] > px(24, DIAMOND_H + 4)[0], "left side is lit, right side shaded");
        let tree = tree();
        assert!(tree[(15 * BLOCK_W + 16) * 4 + 3] > 0, "canopy");
    }
}
