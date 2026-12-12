//! Elin-style view: the world grid seen from an angle, so cells are diamonds, while people,
//! things, walls and trees stand up out of the ground (drawn as solid models: `crate::props`).
//!
//! Game logic never sees this. Positions stay in flat world space (`scene::cell_center`);
//! the camera's transform carries the view (turned 45°, squashed to half height), so the
//! ground and anything drawn flat on it (floors, water, gizmos) comes out as a diamond grid.
//! Entities marked [`Upright`] carry the exact inverse of that turn and squash, so they are
//! drawn face-on and full height at their projected spot, and so are their children: child
//! offsets (a name under a person, a bubble above) are plain screen pixels.
//! [`DepthSorted`] entities get their z from how far "back" they stand, so nearer things
//! cover farther ones.

use bevy::prelude::*;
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
#[cfg_attr(not(test), allow(dead_code))]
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
}
