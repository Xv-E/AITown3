//! The UI look: wooden window frames, title bars, recessed item slots and buttons, all drawn
//! in code as small pixel textures (no asset files) and stretched with 9-slicing, so every
//! panel can share them at any size.

use bevy::asset::RenderAssetUsages;
use bevy::image::ImageSampler;
use bevy::prelude::*;
use bevy::render::render_resource::{Extent3d, TextureDimension, TextureFormat};

/// Texture pixels are drawn this many screen pixels wide (chunky, readable pixel art).
pub const SCALE: f32 = 2.0;

pub const TEXT: Color = Color::srgb(0.95, 0.91, 0.82);
pub const TITLE: Color = Color::srgb(1.0, 0.88, 0.58);
pub const MUTED: Color = Color::srgb(0.70, 0.64, 0.55);
pub const WARN: Color = Color::srgb(0.95, 0.42, 0.34);
pub const GOOD: Color = Color::srgb(0.55, 0.85, 0.50);

#[derive(Resource, Clone, Default)]
pub struct UiSkin {
    /// Window: dark wooden frame with brass corners around a dark cloth fill.
    pub window: Handle<Image>,
    /// Title strip across the top of a window.
    pub title: Handle<Image>,
    /// Recessed item slot, and the same lit up (hover / drop target).
    pub slot: Handle<Image>,
    pub slot_lit: Handle<Image>,
    /// Plank button and its hovered look.
    pub button: Handle<Image>,
    pub button_lit: Handle<Image>,
}

/// Slice widths (texture pixels) of each texture.
const WINDOW_BORDER: f32 = 7.0;
const TITLE_BORDER: f32 = 4.0;
const SLOT_BORDER: f32 = 3.0;
const BUTTON_BORDER: f32 = 3.0;

impl UiSkin {
    fn sliced(image: &Handle<Image>, border: f32) -> ImageNode {
        ImageNode::new(image.clone()).with_mode(NodeImageMode::Sliced(TextureSlicer {
            border: BorderRect::all(border),
            center_scale_mode: SliceScaleMode::Stretch,
            sides_scale_mode: SliceScaleMode::Stretch,
            max_corner_scale: SCALE,
        }))
    }

    pub fn window_node(&self) -> ImageNode {
        Self::sliced(&self.window, WINDOW_BORDER)
    }

    pub fn title_node(&self) -> ImageNode {
        Self::sliced(&self.title, TITLE_BORDER)
    }

    pub fn slot_node(&self, lit: bool) -> ImageNode {
        Self::sliced(if lit { &self.slot_lit } else { &self.slot }, SLOT_BORDER)
    }

    pub fn button_node(&self, lit: bool) -> ImageNode {
        Self::sliced(if lit { &self.button_lit } else { &self.button }, BUTTON_BORDER)
    }

    /// Padding that keeps content inside a window's frame.
    pub fn window_padding() -> UiRect {
        UiRect::all(Val::Px(WINDOW_BORDER * SCALE + 4.0))
    }
}

type Rgb = [u8; 3];

struct Canvas {
    w: usize,
    h: usize,
    data: Vec<u8>,
}

impl Canvas {
    fn new(w: usize, h: usize) -> Self {
        Self { w, h, data: vec![0; w * h * 4] }
    }

    fn set(&mut self, x: usize, y: usize, c: Rgb, a: u8) {
        if x < self.w && y < self.h {
            let i = (y * self.w + x) * 4;
            self.data[i..i + 4].copy_from_slice(&[c[0], c[1], c[2], a]);
        }
    }

    fn fill(&mut self, x0: usize, y0: usize, x1: usize, y1: usize, c: Rgb, a: u8) {
        for y in y0..y1.min(self.h) {
            for x in x0..x1.min(self.w) {
                self.set(x, y, c, a);
            }
        }
    }

    fn image(self) -> Image {
        let mut image = Image::new(
            Extent3d { width: self.w as u32, height: self.h as u32, depth_or_array_layers: 1 },
            TextureDimension::D2,
            self.data,
            TextureFormat::Rgba8UnormSrgb,
            RenderAssetUsages::RENDER_WORLD,
        );
        image.sampler = ImageSampler::nearest();
        image
    }
}

fn noise(x: usize, y: usize, seed: u32) -> u32 {
    let mut h = (x as u32).wrapping_mul(374761393) ^ (y as u32).wrapping_mul(668265263) ^ seed.wrapping_mul(2246822519);
    h = (h ^ (h >> 13)).wrapping_mul(1274126177);
    h ^ (h >> 16)
}

fn tint(c: Rgb, k: f32) -> Rgb {
    let f = |v: u8| ((v as f32) * k).clamp(0.0, 255.0) as u8;
    [f(c[0]), f(c[1]), f(c[2])]
}

const OUTLINE: Rgb = [24, 15, 9];
const WOOD: Rgb = [112, 74, 44];
const WOOD_DARK: Rgb = [78, 50, 29];
const WOOD_LIGHT: Rgb = [150, 104, 64];
const BRASS: Rgb = [214, 172, 84];
const BRASS_DARK: Rgb = [134, 98, 40];
const CLOTH: Rgb = [38, 30, 25];

/// 24x24: outline, wood frame with grain and a lit top edge, brass studs, cloth middle.
fn window_image() -> Image {
    let n = 24;
    let b = WINDOW_BORDER as usize;
    let mut c = Canvas::new(n, n);
    for y in 0..n {
        for x in 0..n {
            let edge = x.min(y).min(n - 1 - x).min(n - 1 - y);
            let col = if edge == 0 {
                OUTLINE
            } else if edge < b - 1 {
                // Wood: horizontal grain on top / bottom, vertical on the sides.
                let along = if x.min(n - 1 - x) < y.min(n - 1 - y) { y } else { x };
                let grain = noise(along, edge, 3) % 5 == 0;
                let base = if edge == 1 { WOOD_LIGHT } else if edge == b - 2 { WOOD_DARK } else { WOOD };
                if grain { tint(base, 0.85) } else { base }
            } else if edge == b - 1 {
                OUTLINE
            } else {
                let k = 0.94 + (noise(x, y, 9) % 10) as f32 / 100.0;
                tint(CLOTH, k)
            };
            c.set(x, y, col, if edge >= b { 242 } else { 255 });
        }
    }
    // Brass studs in the corners.
    for (cx, cy) in [(2, 2), (n - 5, 2), (2, n - 5), (n - 5, n - 5)] {
        c.fill(cx, cy, cx + 3, cy + 3, BRASS_DARK, 255);
        c.fill(cx, cy, cx + 2, cy + 2, BRASS, 255);
    }
    c.image()
}

/// 12x10: a darker plank strip with a lit top line.
fn title_image() -> Image {
    let (w, h) = (12, 10);
    let mut c = Canvas::new(w, h);
    for y in 0..h {
        for x in 0..w {
            let edge = x.min(y).min(w - 1 - x).min(h - 1 - y);
            let col = if edge == 0 {
                OUTLINE
            } else if y == 1 {
                WOOD_LIGHT
            } else if y == h - 2 {
                tint(WOOD_DARK, 0.8)
            } else {
                tint(WOOD_DARK, if noise(x, y, 5) % 4 == 0 { 0.9 } else { 1.0 })
            };
            c.set(x, y, col, 255);
        }
    }
    c.image()
}

/// 10x10 recessed slot: shadow top-left, light bottom-right, dark middle.
fn slot_image(lit: bool) -> Image {
    let n = 10;
    let mut c = Canvas::new(n, n);
    let fill: Rgb = if lit { [70, 58, 36] } else { [24, 19, 15] };
    for y in 0..n {
        for x in 0..n {
            let col = if x == 0 || y == 0 {
                [10, 7, 5]
            } else if x == n - 1 || y == n - 1 {
                if lit { BRASS } else { [92, 70, 48] }
            } else if x == 1 || y == 1 {
                tint(fill, 0.6)
            } else {
                fill
            };
            c.set(x, y, col, 255);
        }
    }
    c.image()
}

/// 10x10 raised plank button.
fn button_image(lit: bool) -> Image {
    let n = 10;
    let mut c = Canvas::new(n, n);
    let base = if lit { WOOD_LIGHT } else { WOOD };
    for y in 0..n {
        for x in 0..n {
            let col = if x == 0 || y == 0 || x == n - 1 || y == n - 1 {
                OUTLINE
            } else if y == 1 || x == 1 {
                tint(base, 1.25)
            } else if y == n - 2 || x == n - 2 {
                tint(base, 0.7)
            } else {
                base
            };
            c.set(x, y, col, 255);
        }
    }
    c.image()
}

pub fn setup_skin(mut commands: Commands, mut images: ResMut<Assets<Image>>) {
    commands.insert_resource(UiSkin {
        window: images.add(window_image()),
        title: images.add(title_image()),
        slot: images.add(slot_image(false)),
        slot_lit: images.add(slot_image(true)),
        button: images.add(button_image(false)),
        button_lit: images.add(button_image(true)),
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn frames_are_opaque_wood_around_a_cloth_middle() {
        let img = window_image();
        let d = img.data.as_ref().unwrap();
        let px = |x: usize, y: usize| &d[(y * 24 + x) * 4..(y * 24 + x) * 4 + 4];
        assert_eq!(px(0, 0)[3], 255);
        assert!(px(3, 12)[0] > px(3, 12)[2], "the frame is brown wood");
        assert!(px(12, 12)[0] < 60, "the middle is dark cloth");
    }
}
