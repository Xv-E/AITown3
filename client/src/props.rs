//! Solid things: every item, wall, hedge and tree in the world is a little 3D model (boxes,
//! slanted roofs, cylinders, balls) rendered once at startup into a picture seen from the
//! game's own camera angle, so it stands on its cell like a real object instead of a flat
//! icon. Faces are lit from the upper left (tops brightest, west faces lit, south faces in
//! shade), creases get a thin dark line and the silhouette a cartoon ink outline.
//!
//! Model space: x east, y north (world axes), z up; one unit is one cell. The origin is the
//! middle of the footprint on the ground, which is where the sprite's anchor goes.

use bevy::prelude::*;
use bevy::sprite::Anchor;
use std::collections::HashMap;
use std::f32::consts::SQRT_2;

use crate::cartoon::{line_for, rgba_image, Rgb, INK};
use crate::icons::Icon;
use crate::scene::TILE;

/// Texture pixels per cell side.
const P: f32 = 44.0;
/// Screen height of one unit of height, relative to a unit along the ground (a camera
/// 30 degrees above the ground: the 2:1 diamonds of the floor).
pub const RISE: f32 = 0.866;
/// Ray direction into the scene (away from the viewer and down); every point on one such
/// ray lands on the same pixel.
const VIEW: Vec3 = Vec3::new(1.0, 1.0, -0.8165);
const OUTLINE_PX: f32 = 1.8;

/// Where a point of model space lands in the picture (x right, y up; texture pixels).
fn project(p: Vec3) -> Vec2 {
    Vec2::new((p.x - p.y) / SQRT_2, (p.x + p.y) / SQRT_2 * 0.5 + RISE * p.z) * P
}

#[derive(Clone, Copy, Debug)]
pub enum Paint {
    Solid,
    /// Wooden boards: grooves across the sides and the top.
    Planks,
    /// Brick courses.
    Bricks,
    /// Leafy speckles.
    Leaves,
    /// Alternating bands of this second colour along x (awnings).
    Stripes(Rgb),
    /// Small irregular speckle (stone, soil, bread crust).
    Grain,
}

#[derive(Clone, Debug)]
pub enum Shape {
    /// Convex solid: points with n·p <= d for every plane.
    Hull(Vec<(Vec3, f32)>),
    /// Upright cylinder: centre, radius, bottom and top height.
    Cylinder(Vec2, f32, f32, f32),
    /// Ellipsoid: centre and radii.
    Ball(Vec3, Vec3),
}

#[derive(Clone, Debug)]
pub struct Part {
    pub shape: Shape,
    pub color: Rgb,
    pub paint: Paint,
}

// --- building blocks -------------------------------------------------------

fn hull_box(min: Vec3, max: Vec3) -> Shape {
    Shape::Hull(vec![
        (Vec3::X, max.x), (Vec3::NEG_X, -min.x),
        (Vec3::Y, max.y), (Vec3::NEG_Y, -min.y),
        (Vec3::Z, max.z), (Vec3::NEG_Z, -min.z),
    ])
}

/// A box from its centre on the ground (x, y), its half sizes and its height span.
pub fn cube(x: f32, y: f32, hx: f32, hy: f32, z0: f32, z1: f32, color: Rgb) -> Part {
    Part { shape: hull_box(Vec3::new(x - hx, y - hy, z0), Vec3::new(x + hx, y + hy, z1)), color, paint: Paint::Solid }
}

/// A gable roof over a box: walls from `z0` to `eave`, ridge along x at `ridge`.
pub fn roof(x: f32, y: f32, hx: f32, hy: f32, eave: f32, ridge: f32, color: Rgb) -> Part {
    let rise = ridge - eave;
    // Slopes: from the eave at y ± hy up to the ridge at y.
    let n1 = Vec3::new(0.0, rise, hy).normalize();
    let n2 = Vec3::new(0.0, -rise, hy).normalize();
    let p1 = Vec3::new(x, y + hy, eave);
    let p2 = Vec3::new(x, y - hy, eave);
    Part {
        shape: Shape::Hull(vec![
            (Vec3::X, x + hx), (Vec3::NEG_X, -(x - hx)),
            (Vec3::NEG_Z, -eave), (Vec3::Z, ridge),
            (Vec3::Y, y + hy), (Vec3::NEG_Y, -(y - hy)),
            (n1, n1.dot(p1)), (n2, n2.dot(p2)),
        ]),
        color,
        paint: Paint::Planks,
    }
}

/// A four-sided pyramid (tents, spires).
pub fn pyramid(x: f32, y: f32, h: f32, z0: f32, z1: f32, color: Rgb) -> Part {
    let rise = z1 - z0;
    let mut planes = vec![
        (Vec3::NEG_Z, -z0), (Vec3::Z, z1),
        (Vec3::X, x + h), (Vec3::NEG_X, -(x - h)), (Vec3::Y, y + h), (Vec3::NEG_Y, -(y - h)),
    ];
    for (dx, dy) in [(1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)] {
        let n = Vec3::new(dx * rise, dy * rise, h).normalize();
        let p = Vec3::new(x + dx * h, y + dy * h, z0);
        planes.push((n, n.dot(p)));
    }
    Part { shape: Shape::Hull(planes), color, paint: Paint::Solid }
}

pub fn cyl(x: f32, y: f32, r: f32, z0: f32, z1: f32, color: Rgb) -> Part {
    Part { shape: Shape::Cylinder(Vec2::new(x, y), r, z0, z1), color, paint: Paint::Solid }
}

pub fn ball(x: f32, y: f32, z: f32, r: f32, color: Rgb) -> Part {
    Part { shape: Shape::Ball(Vec3::new(x, y, z), Vec3::splat(r)), color, paint: Paint::Solid }
}

pub fn blob(x: f32, y: f32, z: f32, r: Vec3, color: Rgb) -> Part {
    Part { shape: Shape::Ball(Vec3::new(x, y, z), r), color, paint: Paint::Solid }
}

impl Part {
    pub fn paint(mut self, paint: Paint) -> Self {
        self.paint = paint;
        self
    }

    fn corners(&self) -> Vec<Vec3> {
        let (min, max) = match &self.shape {
            Shape::Cylinder(c, r, z0, z1) => (Vec3::new(c.x - r, c.y - r, *z0), Vec3::new(c.x + r, c.y + r, *z1)),
            Shape::Ball(c, r) => (*c - *r, *c + *r),
            Shape::Hull(planes) => {
                // Axis planes bound every hull we build; slopes stay within them.
                let get = |axis: Vec3| planes.iter().find(|(n, _)| *n == axis).map(|(_, d)| *d);
                let max = Vec3::new(get(Vec3::X).unwrap_or(1.0), get(Vec3::Y).unwrap_or(1.0), get(Vec3::Z).unwrap_or(3.0));
                let min = Vec3::new(-get(Vec3::NEG_X).unwrap_or(1.0), -get(Vec3::NEG_Y).unwrap_or(1.0), -get(Vec3::NEG_Z).unwrap_or(0.0));
                (min, max)
            }
        };
        let mut out = Vec::with_capacity(8);
        for x in [min.x, max.x] {
            for y in [min.y, max.y] {
                for z in [min.z, max.z] {
                    out.push(Vec3::new(x, y, z));
                }
            }
        }
        out
    }

    /// Nearest hit along the ray: distance and surface normal.
    fn hit(&self, o: Vec3, d: Vec3) -> Option<(f32, Vec3)> {
        match &self.shape {
            Shape::Hull(planes) => {
                let (mut enter, mut exit, mut normal) = (f32::MIN, f32::MAX, Vec3::Z);
                for (n, dist) in planes {
                    let denom = n.dot(d);
                    let num = dist - n.dot(o);
                    if denom.abs() < 1e-7 {
                        if num < 0.0 {
                            return None;
                        }
                        continue;
                    }
                    let t = num / denom;
                    if denom < 0.0 {
                        if t > enter {
                            enter = t;
                            normal = *n;
                        }
                    } else if t < exit {
                        exit = t;
                    }
                }
                (enter <= exit && enter > 0.0).then_some((enter, normal))
            }
            Shape::Cylinder(c, r, z0, z1) => {
                let mut best: Option<(f32, Vec3)> = None;
                // Top cap.
                if d.z.abs() > 1e-7 {
                    let t = (z1 - o.z) / d.z;
                    let p = o + d * t;
                    if t > 0.0 && (p.truncate() - *c).length_squared() <= r * r {
                        best = Some((t, Vec3::Z));
                    }
                }
                // Side.
                let oc = o.truncate() - *c;
                let dd = d.truncate();
                let a = dd.length_squared();
                let b = 2.0 * oc.dot(dd);
                let k = oc.length_squared() - r * r;
                let disc = b * b - 4.0 * a * k;
                if disc >= 0.0 {
                    let t = (-b - disc.sqrt()) / (2.0 * a);
                    let p = o + d * t;
                    if t > 0.0 && p.z >= *z0 && p.z <= *z1 && best.is_none_or(|(bt, _)| t < bt) {
                        best = Some((t, ((p.truncate() - *c) / r).extend(0.0)));
                    }
                }
                best
            }
            Shape::Ball(c, r) => {
                let oo = (o - *c) / *r;
                let dd = d / *r;
                let a = dd.length_squared();
                let b = 2.0 * oo.dot(dd);
                let k = oo.length_squared() - 1.0;
                let disc = b * b - 4.0 * a * k;
                if disc < 0.0 {
                    return None;
                }
                let t = (-b - disc.sqrt()) / (2.0 * a);
                if t <= 0.0 {
                    return None;
                }
                let p = o + d * t;
                Some((t, ((p - *c) / (*r * *r)).normalize()))
            }
        }
    }
}

fn hash(p: Vec3, scale: f32) -> u32 {
    let q = (p * scale).floor();
    let mut h = (q.x as i32 as u32).wrapping_mul(374761393) ^ (q.y as i32 as u32).wrapping_mul(668265263) ^ (q.z as i32 as u32).wrapping_mul(2246822519);
    h = (h ^ (h >> 13)).wrapping_mul(1274126177);
    h ^ (h >> 16)
}

fn scale(c: Rgb, k: f32) -> Rgb {
    let f = |v: u8| (v as f32 * k).clamp(0.0, 255.0) as u8;
    [f(c[0]), f(c[1]), f(c[2])]
}

/// The surface colour at a point, before lighting.
fn surface(part: &Part, p: Vec3, n: Vec3) -> Rgb {
    let c = part.color;
    match part.paint {
        Paint::Solid => c,
        Paint::Planks => {
            let along = if n.z > 0.7 { p.x + p.y } else { p.z };
            if (along * 6.0).rem_euclid(1.0) < 0.12 { scale(c, 0.78) } else if hash(p, 7.0) % 7 == 0 { scale(c, 0.92) } else { c }
        }
        Paint::Bricks => {
            if n.z > 0.7 {
                return scale(c, 1.12);
            }
            let row = (p.z * 7.0).floor();
            let run = if n.x.abs() > n.y.abs() { p.y } else { p.x };
            let offset = if row as i32 % 2 == 0 { 0.0 } else { 0.5 };
            let mortar = (p.z * 7.0).rem_euclid(1.0) < 0.14 || ((run * 3.5 + offset).rem_euclid(1.0)) < 0.07;
            if mortar { scale(c, 0.72) } else if hash(Vec3::new(run * 3.5 + offset, row, 0.0), 1.0) % 5 == 0 { scale(c, 0.9) } else { c }
        }
        Paint::Leaves => match hash(p, 9.0) % 6 {
            0 => scale(c, 1.3),
            1 => scale(c, 0.75),
            _ => c,
        },
        Paint::Stripes(other) => {
            if ((p.x - p.y) * 4.0).rem_euclid(1.0) < 0.5 { c } else { other }
        }
        Paint::Grain => match hash(p, 14.0) % 5 {
            0 => scale(c, 1.15),
            1 => scale(c, 0.85),
            _ => c,
        },
    }
}

/// Light from the upper left: tops brightest, west faces lit, south faces in shade.
fn light(c: Rgb, n: Vec3) -> Rgb {
    let l = Vec3::new(-0.5, -0.22, 0.84).normalize();
    scale(c, 0.46 + 0.62 * n.dot(l).max(0.0))
}

/// Anime cel shading for items: flat light and shadow bands instead of a smooth falloff
/// (the shadow cooled towards violet, the lit band warmed), and a white glint where a round
/// surface faces the light.
fn cel(c: Rgb, n: Vec3) -> Rgb {
    let l = Vec3::new(-0.5, -0.22, 0.84).normalize();
    let half = (l - VIEW.normalize()).normalize();
    if n.dot(half) > 0.975 {
        return [255, 255, 255];
    }
    let d = n.dot(l);
    let mix = |a: Rgb, b: Rgb, t: f32| [0, 1, 2].map(|i| (a[i] as f32 + (b[i] as f32 - a[i] as f32) * t).round() as u8);
    if d > 0.78 {
        mix(c, [255, 250, 235], 0.22)
    } else if d > 0.3 {
        c
    } else {
        mix(scale(c, 0.72), [72, 58, 140], 0.22)
    }
}

/// A little four-pointed sparkle in the top right corner of a square item picture.
fn sparkle(data: &mut [u8], w: usize, h: usize) {
    let r = (w.min(h) as f32 * 0.11).max(4.0);
    let c = Vec2::new(w as f32 - r - 2.0, r + 2.0);
    for y in 0..h {
        for x in 0..w {
            let d = (Vec2::new(x as f32 + 0.5, y as f32 + 0.5) - c).abs();
            // A star: thin along both axes, pinched in the middle.
            let star = (d.x / r).sqrt() + (d.y / r).sqrt();
            let a = ((1.0 - star) * 4.0).clamp(0.0, 1.0);
            if a > 0.0 {
                let i = (y * w + x) * 4;
                let under = data[i + 3] as f32 / 255.0;
                let glow = [255.0, 246.0, 196.0];
                for k in 0..3 {
                    data[i + k] = (glow[k] * a + data[i + k] as f32 * under * (1.0 - a)).min(255.0) as u8;
                }
                data[i + 3] = ((a + under * (1.0 - a)) * 255.0) as u8;
            }
        }
    }
}

/// A rendered model: its picture, where its origin is in the picture, and its screen size.
pub struct Rendered {
    pub image: Image,
    /// Fraction of the picture (from its middle, y up) where the model's origin is.
    pub anchor: Vec2,
    /// Size on screen (world pixels).
    pub size: Vec2,
}

/// Render parts seen from the game camera. `outline`: ink around the silhouette (walls go
/// without, so neighbouring blocks join up seamlessly).
pub fn render(parts: &[Part], outline: bool, square: bool) -> Rendered {
    render_in(parts, outline, square, false)
}

/// Render an item in the anime icon style: cel shaded with glints, outlined in its own
/// colours, and (square pictures) a sparkle in the corner.
pub fn render_anime(parts: &[Part], square: bool) -> Rendered {
    render_in(parts, true, square, true)
}

fn render_in(parts: &[Part], outline: bool, square: bool, anime: bool) -> Rendered {
    let pts: Vec<Vec2> = parts.iter().flat_map(|p| p.corners()).map(project).collect();
    let pad = if outline { OUTLINE_PX.ceil() + 2.0 } else { 1.0 };
    let mut min = pts.iter().fold(Vec2::splat(f32::MAX), |a, p| a.min(*p)) - Vec2::splat(pad);
    let mut max = pts.iter().fold(Vec2::splat(f32::MIN), |a, p| a.max(*p)) + Vec2::splat(pad);
    if square {
        // For inventory slots: the model centred in a square picture.
        let side = (max - min).max_element();
        let mid = (min + max) * 0.5;
        min = mid - Vec2::splat(side * 0.5);
        max = mid + Vec2::splat(side * 0.5);
    }
    let (w, h) = ((max.x - min.x).ceil() as usize, (max.y - min.y).ceil() as usize);
    let dir = VIEW.normalize();
    // hit[i] = (part index, normal) for the pixel.
    let mut hits: Vec<Option<(usize, Vec3, Rgb)>> = vec![None; w * h];
    for row in 0..h {
        for col in 0..w {
            let sx = (min.x + col as f32 + 0.5) / P;
            let sy = (max.y - row as f32 - 0.5) / P;
            // The point on this pixel's ray at height `top`, well above everything.
            let top = 12.0;
            let s = 2.0 * SQRT_2 * (sy - RISE * top);
            let a = sx * SQRT_2;
            let o = Vec3::new((s + a) / 2.0, (s - a) / 2.0, top);
            let mut best: Option<(f32, usize, Vec3)> = None;
            for (i, part) in parts.iter().enumerate() {
                if let Some((t, n)) = part.hit(o, dir) {
                    if best.is_none_or(|(bt, _, _)| t < bt) {
                        best = Some((t, i, n));
                    }
                }
            }
            if let Some((t, i, n)) = best {
                let p = o + dir * t;
                let base = surface(&parts[i], p, n);
                hits[row * w + col] = Some((i, n, if anime { cel(base, n) } else { light(base, n) }));
            }
        }
    }
    let mut data = vec![0u8; w * h * 4];
    let reach = OUTLINE_PX.ceil() as isize + 1;
    for row in 0..h as isize {
        for col in 0..w as isize {
            let at = |c: isize, r: isize| {
                if c < 0 || r < 0 || c >= w as isize || r >= h as isize { None } else { hits[r as usize * w + c as usize] }
            };
            let i = (row as usize * w + col as usize) * 4;
            match at(col, row) {
                Some((part, n, color)) => {
                    // A crease: the pixel above or to the left is another part or face.
                    let crease = [(-1, 0), (0, -1)].iter().any(|(dc, dr)| match at(col + dc, row + dr) {
                        Some((other, m, _)) => other != part && m.dot(n) < 0.98 || m.dot(n) < 0.8,
                        None => false,
                    });
                    let c = match (crease, anime) {
                        (false, _) => color,
                        (true, false) => scale(color, 0.62),
                        (true, true) => line_for(color),
                    };
                    data[i..i + 4].copy_from_slice(&[c[0], c[1], c[2], 255]);
                }
                None if outline => {
                    let mut nearest = f32::MAX;
                    let mut near_color = INK;
                    for dr in -reach..=reach {
                        for dc in -reach..=reach {
                            if let Some((_, _, c)) = at(col + dc, row + dr) {
                                let d = ((dc * dc + dr * dr) as f32).sqrt();
                                if d < nearest {
                                    nearest = d;
                                    near_color = c;
                                }
                            }
                        }
                    }
                    let a = (OUTLINE_PX + 0.5 - nearest).clamp(0.0, 1.0);
                    let ink = if anime { line_for(near_color) } else { INK };
                    if a > 0.0 {
                        data[i..i + 4].copy_from_slice(&[ink[0], ink[1], ink[2], (a * 255.0) as u8]);
                    }
                }
                None => {}
            }
        }
    }
    if anime && square {
        sparkle(&mut data, w, h);
    }
    let size = Vec2::new(w as f32, h as f32);
    // The origin's spot: x from the left, y from the bottom.
    let origin = -min;
    Rendered {
        image: rgba_image(w, h, data, true),
        anchor: origin / size - Vec2::splat(0.5),
        size: size * (TILE / P),
    }
}

// ---------------------------------------------------------------------------
// The models
// ---------------------------------------------------------------------------

const WOOD: Rgb = [156, 104, 60];
const WOOD_DARK: Rgb = [110, 70, 40];
const WOOD_LIGHT: Rgb = [206, 160, 104];
const STONE: Rgb = [150, 146, 140];
const STONE_DARK: Rgb = [106, 102, 98];
const IRON: Rgb = [86, 90, 100];
const LEAF: Rgb = [74, 146, 66];
const LEAF_DARK: Rgb = [46, 104, 48];
const RED: Rgb = [206, 60, 56];
const CREAM: Rgb = [244, 232, 204];
const GOLD: Rgb = [244, 196, 64];
const WATER: Rgb = [70, 140, 214];
const SOIL: Rgb = [112, 76, 48];

/// A table-like top on four legs.
fn legs(hx: f32, hy: f32, z: f32, r: f32, color: Rgb) -> Vec<Part> {
    [(-1.0, -1.0), (1.0, -1.0), (-1.0, 1.0), (1.0, 1.0)]
        .iter()
        .map(|(sx, sy)| cube(sx * (hx - r), sy * (hy - r), r, r, 0.0, z, color))
        .collect()
}

/// The model of a thing with this icon, sized to a `fp` (cells) footprint for fixtures, or
/// small and loose for things lying on the ground.
pub fn model(icon: Icon, fp: Vec2, loose: bool) -> Vec<Part> {
    // Half the footprint, a little inside the cell edges.
    let hx = fp.x * 0.5 - 0.08;
    let hy = fp.y * 0.5 - 0.08;
    // Loose things lie on their cell at a little over half their full size.
    let s = if loose { 0.62 } else { 1.0 };
    let mut m: Vec<Part> = match icon {
        Icon::Tree => vec![
            cyl(0.0, 0.0, 0.1, 0.0, 0.8, WOOD_DARK),
            blob(0.0, 0.0, 1.15, Vec3::new(0.42, 0.42, 0.5), LEAF).paint(Paint::Leaves),
        ],
        Icon::Berry => vec![
            blob(0.0, 0.0, 0.22, Vec3::new(0.3, 0.3, 0.24), LEAF_DARK).paint(Paint::Leaves),
            ball(-0.12, -0.14, 0.3, 0.07, RED),
            ball(0.12, -0.08, 0.36, 0.07, RED),
            ball(-0.02, -0.2, 0.18, 0.07, RED),
        ],
        Icon::Fire => vec![
            cube(0.0, 0.0, 0.3, 0.07, 0.0, 0.1, WOOD_DARK),
            cube(0.0, 0.0, 0.07, 0.3, 0.06, 0.16, WOOD),
            blob(0.0, 0.0, 0.3, Vec3::new(0.16, 0.16, 0.26), [250, 150, 40]),
            blob(0.0, -0.03, 0.3, Vec3::new(0.09, 0.09, 0.18), [255, 226, 110]),
        ],
        Icon::Wood => vec![
            cyl(-0.12, 0.0, 0.11, 0.0, 0.22, WOOD).paint(Paint::Planks),
            cyl(0.12, 0.0, 0.11, 0.0, 0.22, WOOD).paint(Paint::Planks),
            cyl(0.0, 0.0, 0.11, 0.2, 0.42, WOOD_LIGHT),
        ],
        Icon::Coin => vec![cyl(0.0, 0.0, 0.2, 0.0, 0.06, GOLD), cyl(0.06, 0.04, 0.2, 0.06, 0.12, GOLD), cyl(-0.02, 0.0, 0.2, 0.12, 0.18, [255, 220, 100])],
        Icon::Stone => vec![blob(0.0, 0.0, 0.16, Vec3::new(0.34, 0.28, 0.22), STONE).paint(Paint::Grain), blob(0.2, -0.16, 0.08, Vec3::splat(0.13), STONE_DARK)],
        Icon::Door => vec![
            cube(0.0, 0.0, hx.max(0.42), 0.06, 0.0, 1.7, WOOD).paint(Paint::Planks),
            cube(0.25, -0.07, 0.04, 0.02, 0.8, 0.9, GOLD),
        ],
        Icon::Key => vec![cyl(-0.14, 0.0, 0.12, 0.0, 0.05, GOLD), cube(0.1, 0.0, 0.18, 0.03, 0.0, 0.05, GOLD), cube(0.24, -0.05, 0.03, 0.05, 0.0, 0.05, GOLD)],
        Icon::Herb => {
            // A bed of soil over the whole footprint, a clump of herbs on every cell of it.
            let mut v = vec![cube(0.0, 0.0, hx, hy, 0.0, 0.12, SOIL).paint(Paint::Grain)];
            for (cx, cy) in cells(fp) {
                v.push(blob(cx - 0.15, cy - 0.15, 0.26, Vec3::new(0.15, 0.15, 0.18), LEAF).paint(Paint::Leaves));
                v.push(blob(cx + 0.17, cy - 0.05, 0.24, Vec3::new(0.14, 0.14, 0.16), [96, 170, 80]).paint(Paint::Leaves));
                v.push(blob(cx - 0.02, cy + 0.17, 0.25, Vec3::new(0.15, 0.15, 0.17), LEAF).paint(Paint::Leaves));
            }
            v
        }
        Icon::Potion => vec![
            ball(0.0, 0.0, 0.18, 0.17, [170, 84, 214]),
            cyl(0.0, 0.0, 0.06, 0.28, 0.44, [220, 230, 240]),
            cyl(0.0, 0.0, 0.07, 0.44, 0.5, WOOD),
        ],
        Icon::Document | Icon::Scroll => vec![cube(0.0, 0.0, 0.26, 0.2, 0.0, 0.05, CREAM), cube(0.0, 0.0, 0.24, 0.18, 0.05, 0.08, [252, 246, 228]), cube(0.1, -0.08, 0.05, 0.05, 0.08, 0.1, RED)],
        Icon::Tool => vec![cube(0.0, 0.0, 0.32, 0.03, 0.0, 0.06, WOOD), cube(0.3, 0.0, 0.05, 0.14, 0.0, 0.1, IRON)],
        Icon::Lantern => vec![
            cube(0.0, 0.0, 0.13, 0.13, 0.0, 0.05, IRON),
            cube(0.0, 0.0, 0.11, 0.11, 0.05, 0.3, [255, 214, 110]),
            pyramid(0.0, 0.0, 0.14, 0.3, 0.42, IRON),
        ],
        Icon::Tent => vec![pyramid(0.0, 0.0, hx.max(0.42), 0.0, 1.2, [222, 150, 80]), cube(0.0, -hx.max(0.42) * 0.5, 0.12, 0.02, 0.0, 0.45, [60, 40, 30])],
        Icon::Stall => vec![
            cube(0.0, 0.0, hx, hy * 0.6, 0.0, 0.75, WOOD).paint(Paint::Planks),
            cube(-hx + 0.05, hy * 0.6, 0.04, 0.04, 0.0, 1.5, WOOD_DARK),
            cube(hx - 0.05, hy * 0.6, 0.04, 0.04, 0.0, 1.5, WOOD_DARK),
            roof(0.0, 0.05, hx + 0.05, hy * 0.85, 1.4, 1.65, RED).paint(Paint::Stripes(CREAM)),
            ball(-0.18, -0.05, 0.8, 0.07, [240, 140, 40]),
            ball(0.05, -0.08, 0.8, 0.07, [120, 190, 70]),
            ball(0.25, -0.02, 0.8, 0.07, RED),
        ],
        Icon::Board | Icon::Signpost => vec![
            cube(-hx.min(0.4) + 0.08, 0.0, 0.04, 0.04, 0.0, 1.2, WOOD_DARK),
            cube(hx.min(0.4) - 0.08, 0.0, 0.04, 0.04, 0.0, 1.2, WOOD_DARK),
            cube(0.0, 0.0, hx.min(0.4), 0.05, 0.6, 1.15, WOOD).paint(Paint::Planks),
            cube(-0.12, -0.06, 0.1, 0.01, 0.8, 1.0, CREAM),
            cube(0.14, -0.06, 0.08, 0.01, 0.72, 0.92, CREAM),
        ],
        Icon::Stove => vec![
            // As wide as its footprint (a long kitchen hearth on two cells).
            cube(0.0, 0.0, hx, hy.min(0.42), 0.0, 0.8, [176, 92, 64]).paint(Paint::Bricks),
            cube(0.0, -hy.min(0.42) - 0.005, 0.18 * fp.x, 0.01, 0.15, 0.45, [40, 26, 22]),
            cube(0.0, -hy.min(0.42) - 0.01, 0.12 * fp.x, 0.01, 0.18, 0.32, [250, 150, 40]),
            cyl(hx - 0.2, 0.22, 0.1, 0.8, 1.4, STONE_DARK),
        ],
        Icon::Field | Icon::Plot => {
            let mut v = vec![cube(0.0, 0.0, hx, hy, 0.0, 0.1, SOIL).paint(Paint::Grain)];
            let mut y = -hy + 0.2;
            while y < hy {
                let mut x = -hx + 0.2;
                while x < hx {
                    v.push(blob(x, y, 0.2, Vec3::new(0.09, 0.09, 0.12), if icon == Icon::Field { GOLD } else { LEAF }).paint(Paint::Leaves));
                    x += 0.33;
                }
                y += 0.33;
            }
            v
        }
        Icon::Dial => vec![cyl(0.0, 0.0, 0.36, 0.0, 0.5, STONE).paint(Paint::Grain), cyl(0.0, 0.0, 0.16, 0.5, 0.58, GOLD), cube(0.0, 0.0, 0.03, 0.25, 0.5, 0.6, STONE_DARK)],
        Icon::Crate if fp.min_element() >= 2.0 => {
            // A store on a big footprint: a pile of crates, a barrel and sacks.
            let (ex, ey) = (hx - 0.35, hy - 0.35);
            vec![
                cube(-ex, ey, 0.33, 0.33, 0.0, 0.62, WOOD).paint(Paint::Planks),
                cube(-ex, ey, 0.27, 0.27, 0.62, 1.1, WOOD_LIGHT).paint(Paint::Planks),
                cube(ex, ey, 0.33, 0.33, 0.0, 0.62, WOOD_LIGHT).paint(Paint::Planks),
                cyl(-ex, -ey, 0.28, 0.0, 0.7, WOOD).paint(Paint::Planks),
                cyl(-ex, -ey, 0.29, 0.1, 0.16, IRON),
                cyl(-ex, -ey, 0.29, 0.54, 0.6, IRON),
                blob(ex - 0.08, -ey + 0.05, 0.2, Vec3::new(0.26, 0.22, 0.2), [214, 190, 140]).paint(Paint::Grain),
                blob(ex + 0.12, -ey - 0.12, 0.17, Vec3::new(0.2, 0.18, 0.17), [196, 170, 120]).paint(Paint::Grain),
                ball(0.05, 0.0, 0.1, 0.1, [240, 140, 40]),
                ball(0.18, 0.08, 0.1, 0.1, [120, 190, 70]),
            ]
        }
        Icon::Crate => crates(fp),
        Icon::Fish => vec![blob(0.0, 0.0, 0.08, Vec3::new(0.26, 0.1, 0.08), [96, 150, 200]), blob(0.3, 0.0, 0.08, Vec3::new(0.08, 0.1, 0.06), [70, 120, 170])],
        Icon::Water => vec![cyl(0.0, 0.0, hx.max(0.42), 0.0, 0.06, WATER), cyl(-0.1, -0.1, 0.15, 0.06, 0.07, [150, 210, 240])],
        Icon::Drop => vec![
            cyl(0.0, 0.0, 0.17, 0.0, 0.35, WOOD).paint(Paint::Planks),
            cyl(0.0, 0.0, 0.14, 0.35, 0.36, WATER),
        ],
        Icon::Site => vec![
            cube(0.0, 0.0, hx, hy, 0.0, 0.06, [196, 170, 120]).paint(Paint::Grain),
            cube(-hx + 0.06, -hy + 0.06, 0.04, 0.04, 0.0, 0.6, WOOD_DARK),
            cube(hx - 0.06, -hy + 0.06, 0.04, 0.04, 0.0, 0.6, WOOD_DARK),
            cube(-hx + 0.06, hy - 0.06, 0.04, 0.04, 0.0, 0.6, WOOD_DARK),
            cube(hx - 0.06, hy - 0.06, 0.04, 0.04, 0.0, 0.6, WOOD_DARK),
            cube(0.1, 0.0, 0.3, 0.1, 0.06, 0.2, WOOD_LIGHT).paint(Paint::Planks),
        ],
        Icon::Bowl => vec![blob(0.0, 0.0, 0.1, Vec3::new(0.24, 0.24, 0.12), [236, 230, 214]), cyl(0.0, 0.0, 0.2, 0.12, 0.16, [214, 120, 60])],
        Icon::Veg => vec![ball(0.0, 0.0, 0.2, 0.2, [120, 190, 90]).paint(Paint::Leaves), ball(0.05, -0.05, 0.3, 0.12, [160, 214, 120])],
        Icon::Bread => vec![blob(0.0, 0.0, 0.12, Vec3::new(0.28, 0.18, 0.14), [214, 150, 80]).paint(Paint::Grain)],
        Icon::Bed => vec![
            cube(0.0, 0.0, hx.min(0.42), hy, 0.0, 0.32, WOOD).paint(Paint::Planks),
            cube(0.0, -0.05, hx.min(0.42) - 0.04, hy - 0.1, 0.32, 0.42, RED),
            cube(0.0, hy - 0.22, hx.min(0.42) - 0.06, 0.13, 0.42, 0.5, CREAM),
            cube(0.0, hy - 0.03, hx.min(0.42), 0.04, 0.0, 0.75, WOOD_DARK),
        ],
        Icon::Chest => vec![
            cube(0.0, 0.0, 0.34, 0.24, 0.0, 0.36, WOOD).paint(Paint::Planks),
            cube(0.0, 0.0, 0.35, 0.25, 0.36, 0.5, WOOD_DARK),
            cube(0.0, -0.255, 0.05, 0.01, 0.28, 0.42, GOLD),
        ],
        Icon::Barrel => vec![
            cyl(0.0, 0.0, 0.3, 0.0, 0.75, WOOD).paint(Paint::Planks),
            cyl(0.0, 0.0, 0.31, 0.12, 0.18, IRON),
            cyl(0.0, 0.0, 0.31, 0.57, 0.63, IRON),
        ],
        Icon::Table => {
            let mut v = legs(0.4, 0.4, 0.55, 0.05, WOOD_DARK);
            v.push(cube(0.0, 0.0, 0.42, 0.42, 0.55, 0.64, WOOD).paint(Paint::Planks));
            v
        }
        Icon::Chair => {
            let mut v = legs(0.22, 0.22, 0.4, 0.035, WOOD_DARK);
            v.push(cyl(0.0, 0.0, 0.24, 0.4, 0.48, WOOD));
            v
        }
        Icon::Bookshelf => {
            let mut v = vec![cube(0.0, 0.08, 0.42, 0.25, 0.0, 1.6, WOOD_DARK)];
            let colors = [RED, [70, 120, 190], [90, 160, 80], GOLD, [150, 90, 170]];
            for (shelf, z) in [0.12f32, 0.62, 1.12].iter().enumerate() {
                let mut x = -0.36;
                let mut i = shelf;
                while x < 0.34 {
                    v.push(cube(x, -0.12, 0.045, 0.06, *z, z + 0.34 - (i % 3) as f32 * 0.04, colors[i % colors.len()]));
                    x += 0.1;
                    i += 2;
                }
            }
            v
        }
        Icon::FlowerPot => vec![
            cyl(0.0, 0.0, 0.2, 0.0, 0.3, [196, 98, 62]),
            cyl(0.0, 0.0, 0.17, 0.3, 0.31, SOIL),
            blob(0.0, 0.0, 0.42, Vec3::new(0.18, 0.18, 0.12), LEAF).paint(Paint::Leaves),
            ball(-0.08, -0.06, 0.52, 0.07, RED),
            ball(0.09, -0.02, 0.5, 0.07, GOLD),
            ball(0.0, 0.1, 0.55, 0.07, [240, 150, 170]),
        ],
        Icon::LampPost => vec![
            cyl(0.0, 0.0, 0.12, 0.0, 0.12, IRON),
            cyl(0.0, 0.0, 0.04, 0.12, 1.7, IRON),
            cube(0.0, 0.0, 0.12, 0.12, 1.7, 1.95, [255, 222, 120]),
            pyramid(0.0, 0.0, 0.15, 1.95, 2.1, IRON),
        ],
        Icon::Cauldron => vec![
            blob(0.0, 0.0, 0.3, Vec3::new(0.32, 0.32, 0.28), IRON),
            cyl(0.0, 0.0, 0.26, 0.5, 0.52, [100, 180, 90]),
            cyl(0.0, 0.0, 0.3, 0.46, 0.5, IRON),
        ],
        Icon::Bench | Icon::Stump => {
            if icon == Icon::Stump {
                vec![
                    cyl(0.0, 0.0, 0.3, 0.0, 0.4, WOOD_DARK),
                    cyl(0.0, 0.0, 0.27, 0.4, 0.42, WOOD_LIGHT),
                    cube(0.05, 0.0, 0.02, 0.15, 0.42, 0.6, IRON),
                ]
            } else {
                let mut v = legs(hx.min(0.42), 0.28, 0.5, 0.05, WOOD_DARK);
                v.push(cube(0.0, 0.0, hx.min(0.42), 0.3, 0.5, 0.6, WOOD).paint(Paint::Planks));
                v.push(cube(-0.15, 0.05, 0.12, 0.08, 0.6, 0.7, IRON));
                v
            }
        }
        Icon::Scarecrow => vec![
            cube(0.0, 0.0, 0.04, 0.04, 0.0, 1.5, WOOD_DARK),
            cube(0.0, 0.0, 0.4, 0.04, 1.0, 1.08, WOOD_DARK),
            cube(0.0, 0.0, 0.18, 0.1, 0.7, 1.15, [200, 70, 60]),
            ball(0.0, 0.0, 1.32, 0.15, [230, 200, 140]),
            cyl(0.0, 0.0, 0.25, 1.42, 1.46, [214, 170, 70]),
            cyl(0.0, 0.0, 0.12, 1.46, 1.62, [214, 170, 70]),
        ],
        Icon::Cart => vec![
            cube(0.0, 0.0, hx.min(0.42), 0.3, 0.3, 0.75, WOOD).paint(Paint::Planks),
            Part { shape: Shape::Ball(Vec3::new(0.0, -0.32, 0.2), Vec3::new(0.2, 0.04, 0.2)), color: WOOD_DARK, paint: Paint::Solid },
            cube(-0.4, 0.0, 0.03, 0.03, 0.75, 1.4, WOOD_DARK),
            cube(0.4, 0.0, 0.03, 0.03, 0.75, 1.4, WOOD_DARK),
            roof(0.0, 0.0, 0.45, 0.35, 1.35, 1.55, RED).paint(Paint::Stripes(CREAM)),
        ],
        Icon::Bell => vec![
            cube(-0.3, 0.0, 0.04, 0.04, 0.0, 1.3, WOOD_DARK),
            cube(0.3, 0.0, 0.04, 0.04, 0.0, 1.3, WOOD_DARK),
            cube(0.0, 0.0, 0.34, 0.05, 1.3, 1.38, WOOD_DARK),
            blob(0.0, 0.0, 1.05, Vec3::new(0.17, 0.17, 0.22), GOLD),
        ],
        Icon::Mushroom => vec![cyl(0.0, 0.0, 0.07, 0.0, 0.18, CREAM), blob(0.0, 0.0, 0.2, Vec3::new(0.2, 0.2, 0.1), RED), ball(-0.07, -0.08, 0.27, 0.035, [255, 255, 255])],
        Icon::Meat => vec![blob(0.0, 0.0, 0.12, Vec3::new(0.22, 0.17, 0.12), [176, 82, 56]), cyl(0.24, 0.0, 0.03, 0.05, 0.2, CREAM)],
        Icon::Cup => vec![cyl(0.0, 0.0, 0.12, 0.0, 0.26, CREAM), cyl(0.0, 0.0, 0.1, 0.26, 0.27, [150, 100, 60]), blob(0.14, 0.0, 0.14, Vec3::new(0.05, 0.02, 0.07), CREAM)],
        Icon::Bottle => vec![cyl(0.0, 0.0, 0.11, 0.0, 0.3, [90, 160, 90]), cyl(0.0, 0.0, 0.04, 0.3, 0.45, [90, 160, 90]), cyl(0.0, 0.0, 0.05, 0.45, 0.5, WOOD)],
        Icon::Toy => vec![ball(0.0, 0.0, 0.18, 0.18, RED), blob(0.0, 0.0, 0.18, Vec3::new(0.185, 0.185, 0.06), GOLD)],
        Icon::Figure => vec![cyl(0.0, 0.0, 0.12, 0.0, 0.05, WOOD_DARK), blob(0.0, 0.0, 0.18, Vec3::new(0.08, 0.06, 0.14), WOOD_LIGHT), ball(0.0, 0.0, 0.36, 0.07, WOOD_LIGHT)],
        Icon::Rubble => vec![
            blob(-0.15, 0.05, 0.1, Vec3::new(0.2, 0.18, 0.14), STONE).paint(Paint::Grain),
            blob(0.18, -0.1, 0.08, Vec3::new(0.16, 0.14, 0.11), STONE_DARK).paint(Paint::Grain),
            cube(0.05, 0.2, 0.12, 0.05, 0.0, 0.08, WOOD_DARK),
        ],
        Icon::Can => vec![cyl(0.0, 0.0, 0.12, 0.0, 0.28, [214, 70, 60]), cyl(0.0, 0.0, 0.122, 0.08, 0.2, CREAM), cyl(0.0, 0.0, 0.12, 0.28, 0.3, [200, 204, 210])],
        Icon::Sword => vec![cube(0.05, 0.0, 0.3, 0.03, 0.0, 0.03, [214, 218, 226]), cube(-0.28, 0.0, 0.03, 0.1, 0.0, 0.05, GOLD), cube(-0.36, 0.0, 0.07, 0.025, 0.0, 0.04, WOOD_DARK)],
        Icon::Axe => vec![cube(0.0, 0.0, 0.32, 0.03, 0.0, 0.05, WOOD), cube(0.28, -0.07, 0.07, 0.12, 0.0, 0.06, IRON)],
        Icon::Tap => vec![
            cube(0.0, 0.0, 0.1, 0.1, 0.0, 0.9, STONE).paint(Paint::Bricks),
            cube(0.0, -0.18, 0.04, 0.1, 0.7, 0.76, IRON),
            cyl(0.0, -0.3, 0.2, 0.0, 0.12, STONE_DARK),
            cyl(0.0, -0.3, 0.16, 0.12, 0.13, WATER),
        ],
        Icon::House => vec![
            cube(0.0, 0.0, hx, hy, 0.0, 1.1, [220, 200, 160]).paint(Paint::Planks),
            roof(0.0, 0.0, hx + 0.08, hy + 0.08, 1.1, 1.7, [170, 70, 56]),
            cube(0.1, -hy - 0.005, 0.14, 0.01, 0.0, 0.6, WOOD_DARK),
        ],
        Icon::Well => vec![
            cyl(0.0, 0.0, hx.min(0.85) * 0.75, 0.0, 0.5, STONE).paint(Paint::Bricks),
            cyl(0.0, 0.0, hx.min(0.85) * 0.6, 0.5, 0.51, WATER),
            cube(-hx.min(0.85) * 0.7, 0.0, 0.05, 0.05, 0.4, 1.3, WOOD_DARK),
            cube(hx.min(0.85) * 0.7, 0.0, 0.05, 0.05, 0.4, 1.3, WOOD_DARK),
            roof(0.0, 0.0, hx.min(0.85) * 0.85, 0.35, 1.25, 1.55, [170, 70, 56]),
            cyl(0.1, 0.0, 0.1, 0.7, 0.88, WOOD),
        ],
        Icon::Rug => vec![cube(0.0, 0.0, hx, hy, 0.0, 0.03, RED).paint(Paint::Stripes(GOLD))],
        _ => crates(fp),
    };
    if loose || s != 1.0 {
        // Loose things are smaller; models are drawn at full size around the origin.
        m = m.into_iter().map(|p| shrink(p, s)).collect();
    }
    m
}

/// The middle of every cell of a footprint, from the footprint's middle.
fn cells(fp: Vec2) -> Vec<(f32, f32)> {
    let (w, h) = (fp.x.max(1.0) as i32, fp.y.max(1.0) as i32);
    (0..w)
        .flat_map(|x| (0..h).map(move |y| (x as f32 - (w as f32 - 1.0) * 0.5, y as f32 - (h as f32 - 1.0) * 0.5)))
        .collect()
}

/// A crate on every cell of the footprint (things with no model of their own).
fn crates(fp: Vec2) -> Vec<Part> {
    cells(fp).into_iter().map(|(x, y)| cube(x, y, 0.4, 0.4, 0.0, 0.7, WOOD).paint(Paint::Planks)).collect()
}

fn shrink(p: Part, k: f32) -> Part {
    let shape = match p.shape {
        Shape::Hull(planes) => Shape::Hull(planes.into_iter().map(|(n, d)| (n, d * k)).collect()),
        Shape::Cylinder(c, r, z0, z1) => Shape::Cylinder(c * k, r * k, z0 * k, z1 * k),
        Shape::Ball(c, r) => Shape::Ball(c * k, r * k),
    };
    Part { shape, ..p }
}

/// Walls, hedges and trees on the tile map.
pub fn block_model(kind: u8) -> Option<(Vec<Part>, bool)> {
    let h = 0.5;
    Some(match kind {
        b'#' => (vec![cube(0.0, 0.0, h, h, 0.0, WALL_HEIGHT, [196, 120, 92]).paint(Paint::Bricks)], false),
        b'%' => (vec![cube(0.0, 0.0, h - 0.04, h - 0.04, 0.0, 0.75, LEAF_DARK).paint(Paint::Leaves)], false),
        b'^' => (
            vec![
                cyl(0.0, 0.0, 0.12, 0.0, 1.2, WOOD_DARK),
                blob(0.0, 0.0, 1.75, Vec3::new(0.62, 0.62, 0.72), LEAF).paint(Paint::Leaves),
                blob(0.18, 0.12, 2.35, Vec3::new(0.38, 0.38, 0.4), [96, 168, 78]).paint(Paint::Leaves),
            ],
            true,
        ),
        _ => return None,
    })
}

/// Walls are this many cells tall.
pub const WALL_HEIGHT: f32 = 2.0;

/// A rendered model ready to place: its image, the anchor that sets its origin on the spot,
/// and its size on screen.
#[derive(Clone)]
pub struct Prop {
    pub image: Handle<Image>,
    pub anchor: Anchor,
    pub size: Vec2,
}

impl Prop {
    fn from(r: Rendered, images: &mut Assets<Image>) -> Self {
        Self { image: images.add(r.image), anchor: Anchor(r.anchor), size: r.size }
    }
}

/// Models rendered so far (made the first time each is needed).
#[derive(Resource, Default)]
pub struct Props {
    things: HashMap<(Icon, i32, i32, bool), Prop>,
    blocks: HashMap<u8, Prop>,
}

impl Props {
    pub fn thing(&mut self, icon: Icon, footprint: IVec2, loose: bool, images: &mut Assets<Image>) -> Prop {
        let fp = footprint.max(IVec2::ONE);
        self.things
            .entry((icon, fp.x, fp.y, loose))
            .or_insert_with(|| {
                // Loose things are items: they keep the anime item look on the ground too.
                let parts = model(icon, fp.as_vec2(), loose);
                Prop::from(if loose { render_anime(&parts, false) } else { render(&parts, true, false) }, images)
            })
            .clone()
    }

    pub fn block(&mut self, kind: u8, images: &mut Assets<Image>) -> Option<Prop> {
        if let Some(p) = self.blocks.get(&kind) {
            return Some(p.clone());
        }
        let (parts, outline) = block_model(kind)?;
        let prop = Prop::from(render(&parts, outline, false), images);
        self.blocks.insert(kind, prop.clone());
        Some(prop)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::icons::ALL;

    #[test]
    fn a_box_is_seen_from_above_with_a_lit_left_and_shaded_right() {
        let r = render(&[cube(0.0, 0.0, 0.5, 0.5, 0.0, 1.0, [200, 200, 200])], false, false);
        let (w, h) = (r.image.width() as usize, r.image.height() as usize);
        let d = r.image.data.as_ref().unwrap();
        let px = |x: usize, y: usize| &d[(y * w + x) * 4..(y * w + x) * 4 + 4];
        let top = px(w / 2, h / 8);
        let left = px(w / 4, h * 2 / 3);
        let right = px(w * 3 / 4, h * 2 / 3);
        assert!(top[3] == 255 && left[3] == 255 && right[3] == 255, "solid");
        assert!(top[0] > left[0] && left[0] > right[0], "top {top:?} > left {left:?} > right {right:?}");
        // The model's origin (ground centre) is the bottom-ish middle of the picture.
        assert!(r.anchor.x.abs() < 0.05 && r.anchor.y < -0.1, "{:?}", r.anchor);
        assert!((r.size.x - TILE * SQRT_2).abs() < 4.0, "one cell wide on screen: {}", r.size.x);
    }

    #[test]
    fn every_item_has_a_model_that_renders() {
        for icon in ALL {
            for loose in [false, true] {
                let parts = model(icon, Vec2::ONE, loose);
                assert!(!parts.is_empty(), "{icon:?}");
                let r = render(&parts, true, false);
                let d = r.image.data.as_ref().unwrap();
                assert!(d.chunks(4).filter(|p| p[3] == 255).count() > 20, "{icon:?} loose={loose} draws something");
            }
        }
        assert!(block_model(b'#').is_some() && block_model(b'.').is_none());
    }

    #[test]
    fn rays_hit_cylinders_and_balls() {
        let d = VIEW.normalize();
        let c = cyl(0.0, 0.0, 0.3, 0.0, 1.0, [0, 0, 0]);
        let o = Vec3::new(0.0, 0.0, 0.5) - d * 10.0;
        assert!(c.hit(o, d).is_some());
        assert!(ball(0.0, 0.0, 0.5, 0.3, [0, 0, 0]).hit(Vec3::new(0.0, 0.0, 0.5) - d * 10.0, d).is_some());
        assert!(ball(5.0, 5.0, 0.5, 0.3, [0, 0, 0]).hit(o, d).is_none());
    }
}

/// A square picture of an item's model, for bag slots and things held in hand.
pub fn item_picture(icon: Icon) -> Image {
    render_anime(&model(icon, Vec2::ONE, false), true).image
}

#[cfg(test)]
mod sheet {
    use super::*;
    use crate::icons::ALL;

    /// Writes every model's picture (raw RGBA with its size) to AITOWN_PROP_SHEET for a look.
    #[test]
    #[ignore]
    fn dump_contact_sheet() {
        let Ok(dir) = std::env::var("AITOWN_PROP_SHEET") else { return };
        let mut all: Vec<(String, Rendered)> = ALL.iter().map(|&i| (format!("{i:?}"), render(&model(i, Vec2::ONE, false), true, false))).collect();
        all.push(("Well2".into(), render(&model(Icon::Well, Vec2::splat(2.0), false), true, false)));
        all.push(("Herb2x1".into(), render(&model(Icon::Herb, Vec2::new(2.0, 1.0), false), true, false)));
        all.push(("Hearth2x1".into(), render(&model(Icon::Stove, Vec2::new(2.0, 1.0), false), true, false)));
        all.push(("Store2".into(), render(&model(Icon::Crate, Vec2::splat(2.0), false), true, false)));
        all.push(("Stall2".into(), render(&model(Icon::Stall, Vec2::new(2.0, 1.0), false), true, false)));
        for k in [b'#', b'%', b'^'] {
            let (p, o) = block_model(k).unwrap();
            all.push((format!("block{}", k as char), render(&p, o, false)));
        }
        for (name, r) in all {
            let d = r.image.data.as_ref().unwrap();
            std::fs::write(format!("{dir}/{name}_{}x{}_{:.3}_{:.3}.raw", r.image.width(), r.image.height(), r.anchor.x, r.anchor.y), d).unwrap();
        }
    }
}
