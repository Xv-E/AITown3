//! The UI look, one cartoon style for every panel: rounded cocoa-brown windows with a thick
//! dark ink outline and a caramel rim, candy-like rounded buttons, soft recessed item slots,
//! and a drop shadow under each window. Frames are drawn in code as small smooth textures
//! (no asset files) and stretched with 9-slicing; panels that are a single text use the same
//! colours through [`panel`], so both kinds look alike.

use bevy::prelude::*;
use std::sync::OnceLock;

use crate::cartoon::{rgba_image, Rgb, INK};

pub const TEXT: Color = Color::srgb(0.98, 0.94, 0.86);
pub const TITLE: Color = Color::srgb(1.0, 0.86, 0.50);
pub const MUTED: Color = Color::srgb(0.78, 0.70, 0.60);
pub const WARN: Color = Color::srgb(1.0, 0.50, 0.40);
pub const GOOD: Color = Color::srgb(0.60, 0.90, 0.52);

/// Window fill, rim and outline (also used by [`panel`]).
const COCOA: Rgb = [62, 43, 36];
const COCOA_LIGHT: Rgb = [80, 57, 46];
const CARAMEL: Rgb = [214, 148, 78];
const CARAMEL_LIGHT: Rgb = [246, 196, 122];
/// Corner radius of windows and panels (screen pixels).
pub const RADIUS: f32 = 12.0;

#[derive(Resource, Clone, Default)]
pub struct UiSkin {
    /// Window: cocoa fill, caramel rim, ink outline, rounded corners.
    pub window: Handle<Image>,
    /// Title strip across the top of a window.
    pub title: Handle<Image>,
    /// Recessed item slot, and the same lit up (hover / drop target).
    pub slot: Handle<Image>,
    pub slot_lit: Handle<Image>,
    /// Rounded button, hovered, and picked (the selected menu entry / active tab).
    pub button: Handle<Image>,
    pub button_lit: Handle<Image>,
    pub button_on: Handle<Image>,
    /// Comic speech bubble (cream with an ink outline) and its tail.
    pub bubble: Handle<Image>,
    pub bubble_tail: Handle<Image>,
}

/// Slice width of the speech bubble.
pub const BUBBLE_BORDER: f32 = 12.0;
/// Ink-on-cream text colour for speech bubbles.
pub const BUBBLE_TEXT: Color = Color::srgb(0.18, 0.12, 0.10);

static SKIN: OnceLock<UiSkin> = OnceLock::new();

/// The skin, for code that builds UI without the resource at hand (set up at startup).
pub fn get() -> &'static UiSkin {
    SKIN.get().expect("skin is set up at startup")
}

/// Slice widths (texture pixels) of each texture.
pub const WINDOW_BORDER: f32 = 16.0;
const TITLE_BORDER: f32 = 9.0;
const SLOT_BORDER: f32 = 9.0;
const BUTTON_BORDER: f32 = 10.0;

impl UiSkin {
    fn sliced(image: &Handle<Image>, border: f32) -> ImageNode {
        ImageNode::new(image.clone()).with_mode(NodeImageMode::Sliced(TextureSlicer {
            border: BorderRect::all(border),
            center_scale_mode: SliceScaleMode::Stretch,
            sides_scale_mode: SliceScaleMode::Stretch,
            max_corner_scale: 1.0,
        }))
    }

    pub fn window_node(&self) -> ImageNode {
        Self::sliced(&self.window, WINDOW_BORDER)
    }

    pub fn title_node(&self) -> ImageNode {
        Self::sliced(&self.title, TITLE_BORDER)
    }

    /// The comic speech bubble as a UI frame (chat lines).
    pub fn bubble_node(&self) -> ImageNode {
        Self::sliced(&self.bubble, BUBBLE_BORDER)
    }

    pub fn slot_node(&self, lit: bool) -> ImageNode {
        Self::sliced(if lit { &self.slot_lit } else { &self.slot }, SLOT_BORDER)
    }

    pub fn button_node(&self, lit: bool) -> ImageNode {
        Self::sliced(if lit { &self.button_lit } else { &self.button }, BUTTON_BORDER)
    }

    /// A button's look: picked ones stay lit, any is lit while hovered.
    pub fn button_image(&self, picked: bool, hovered: bool) -> Handle<Image> {
        match (picked, hovered) {
            (_, true) => self.button_lit.clone(),
            (true, false) => self.button_on.clone(),
            (false, false) => self.button.clone(),
        }
    }

    pub fn button_node_for(&self, picked: bool) -> ImageNode {
        Self::sliced(&self.button_image(picked, false), BUTTON_BORDER)
    }

    /// Padding that keeps content inside a window's frame.
    pub fn window_padding() -> UiRect {
        UiRect::all(Val::Px(WINDOW_BORDER + 2.0))
    }
}

/// A small ink drop shadow under light text on buttons and panels.
pub fn text_shadow() -> TextShadow {
    TextShadow { offset: Vec2::new(0.0, 1.5), color: rgb(INK).with_alpha(0.85) }
}

/// Rounded corners matching the window frames.
pub fn rounded() -> BorderRadius {
    BorderRadius::all(Val::Px(RADIUS))
}

/// The soft drop shadow under every window and panel.
pub fn drop_shadow() -> BoxShadow {
    BoxShadow::new(Color::srgba(0.0, 0.0, 0.0, 0.38), Val::Px(0.0), Val::Px(5.0), Val::Px(0.0), Val::Px(8.0))
}

fn rgb(c: Rgb) -> Color {
    Color::srgb_u8(c[0], c[1], c[2])
}

/// A panel drawn by the UI itself (for text-only panels such as the clock or a toast), in the
/// window colours: cocoa fill, caramel rim, an ink ring and the drop shadow. Give its node
/// `border: UiRect::all(px(3))` and `border_radius: skin::rounded()`.
pub fn panel() -> (BackgroundColor, BorderColor, BoxShadow) {
    (
        BackgroundColor(rgb(COCOA).with_alpha(0.95)),
        BorderColor::all(rgb(CARAMEL)),
        BoxShadow(vec![
            ShadowStyle {
                color: rgb(INK),
                x_offset: Val::Px(0.0),
                y_offset: Val::Px(0.0),
                spread_radius: Val::Px(2.5),
                blur_radius: Val::Px(0.0),
            },
            ShadowStyle {
                color: Color::srgba(0.0, 0.0, 0.0, 0.38),
                x_offset: Val::Px(0.0),
                y_offset: Val::Px(6.0),
                spread_radius: Val::Px(0.0),
                blur_radius: Val::Px(8.0),
            },
        ]),
    )
}

/// The border width [`panel`] expects.
pub const PANEL_BORDER: f32 = 3.0;

// ---------------------------------------------------------------------------
// Drawing the frames: rounded rectangles in layers, edges smoothed
// ---------------------------------------------------------------------------

fn mix(a: Rgb, b: Rgb, t: f32) -> Rgb {
    let t = t.clamp(0.0, 1.0);
    let f = |x: u8, y: u8| (x as f32 + (y as f32 - x as f32) * t).round() as u8;
    [f(a[0], b[0]), f(a[1], b[1]), f(a[2], b[2])]
}

fn shade(c: Rgb, k: f32) -> Rgb {
    let f = |v: u8| (v as f32 * k).clamp(0.0, 255.0) as u8;
    [f(c[0]), f(c[1]), f(c[2])]
}

/// Signed distance from `p` to a rounded rectangle centred at `c` (negative inside).
fn rounded_rect(p: Vec2, c: Vec2, half: Vec2, r: f32) -> f32 {
    let q = (p - c).abs() - (half - Vec2::splat(r));
    q.max(Vec2::ZERO).length() + q.x.max(q.y).min(0.0) - r
}

/// Draw a `w` x `h` rounded frame; `paint(depth, y)` colours a pixel `depth` pixels in from
/// the edge at row `y` (rgb, alpha).
fn frame(w: usize, h: usize, radius: f32, paint: impl Fn(f32, f32) -> (Rgb, f32)) -> Image {
    let mut data = vec![0u8; w * h * 4];
    let c = Vec2::new(w as f32, h as f32) / 2.0;
    let half = c - Vec2::splat(0.5);
    for y in 0..h {
        for x in 0..w {
            let p = Vec2::new(x as f32 + 0.5, y as f32 + 0.5);
            let d = rounded_rect(p, c, half, radius);
            let coverage = (0.5 - d).clamp(0.0, 1.0);
            if coverage <= 0.0 {
                continue;
            }
            let (col, a) = paint(-d, y as f32 / (h - 1) as f32);
            let i = (y * w + x) * 4;
            data[i..i + 4].copy_from_slice(&[col[0], col[1], col[2], (coverage * a * 255.0) as u8]);
        }
    }
    rgba_image(w, h, data, true)
}

/// Blend between two layers around `edge` (one pixel wide), for smooth rings.
fn layer(depth: f32, edge: f32, outer: Rgb, inner: Rgb) -> Rgb {
    mix(outer, inner, depth - edge + 0.5)
}

/// Window: ink ring, caramel rim lit at the top, a thin dark line, cocoa fill.
fn window_image() -> Image {
    frame(48, 48, 13.0, |d, y| {
        let rim = mix(CARAMEL_LIGHT, CARAMEL, y * 2.0);
        let fill = mix(COCOA_LIGHT, COCOA, y * 3.0);
        let col = if d < 3.0 {
            layer(d, 2.5, INK, rim)
        } else if d < 7.0 {
            layer(d, 6.5, rim, shade(COCOA, 0.6))
        } else {
            layer(d, 8.0, shade(COCOA, 0.6), fill)
        };
        (col, if d > 8.0 { 0.96 } else { 1.0 })
    })
}

/// Title strip: a chestnut pill with a glossy top line.
fn title_image() -> Image {
    frame(28, 22, 9.0, |d, y| {
        let body = mix([170, 104, 58], [122, 72, 40], y);
        let col = if d < 2.5 {
            layer(d, 2.0, INK, body)
        } else if y < 0.28 && d < 5.0 {
            mix(body, [226, 160, 96], 0.6)
        } else {
            body
        };
        (col, 1.0)
    })
}

/// Recessed slot: ink ring, dark inset with a shadow along the top, light lip at the bottom.
fn slot_image(lit: bool) -> Image {
    let fill: Rgb = if lit { [104, 74, 40] } else { [38, 27, 23] };
    let lip: Rgb = if lit { [250, 204, 104] } else { [118, 84, 62] };
    frame(28, 28, 8.0, move |d, y| {
        let col = if d < 2.5 {
            layer(d, 2.0, INK, if y > 0.5 { lip } else { shade(fill, 0.6) })
        } else if d < 4.5 {
            if y > 0.5 { lip } else { shade(fill, 0.6) }
        } else if y < 0.3 {
            shade(fill, 0.8)
        } else {
            fill
        };
        (col, 1.0)
    })
}

/// Candy button: ink ring, a rounded body lit at the top, a darker lip at the bottom.
fn button_image(top: Rgb, bottom: Rgb) -> Image {
    frame(28, 28, 9.0, move |d, y| {
        let body = mix(top, bottom, y);
        let col = if d < 2.5 {
            layer(d, 2.0, INK, body)
        } else if y > 0.80 {
            shade(bottom, 0.72) // the lip
        } else if y < 0.26 && d < 5.5 {
            mix(body, [255, 236, 200], 0.35) // gloss
        } else {
            body
        };
        (col, 1.0)
    })
}

const CREAM: Rgb = [255, 249, 236];

fn bubble_image() -> Image {
    frame(32, 32, 11.0, |d, y| {
        let fill = mix([255, 253, 246], [246, 236, 214], y);
        (if d < 3.0 { layer(d, 2.5, INK, fill) } else { fill }, 1.0)
    })
}

/// The bubble's tail: a cream point with ink sides (its open top tucks under the bubble).
fn bubble_tail_image() -> Image {
    let (w, h) = (18usize, 14usize);
    let (top_l, top_r, tip) = (Vec2::new(2.0, 0.0), Vec2::new(16.0, 0.0), Vec2::new(7.0, 13.5));
    let side = |p: Vec2, a: Vec2, b: Vec2| {
        let e = b - a;
        (e.x * (p.y - a.y) - e.y * (p.x - a.x)) / e.length()
    };
    let mut data = vec![0u8; w * h * 4];
    for y in 0..h {
        for x in 0..w {
            let p = Vec2::new(x as f32 + 0.5, y as f32 + 0.5);
            // Distance inside each slanted side (positive inside).
            let l = -side(p, top_l, tip);
            let r = side(p, top_r, tip);
            let inside = l.min(r);
            let coverage = (inside + 0.5).clamp(0.0, 1.0);
            if coverage <= 0.0 {
                continue;
            }
            let col = layer(inside, 2.5, INK, CREAM);
            let i = (y * w + x) * 4;
            data[i..i + 4].copy_from_slice(&[col[0], col[1], col[2], (coverage * 255.0) as u8]);
        }
    }
    rgba_image(w, h, data, true)
}

pub fn setup_skin(mut commands: Commands, mut images: ResMut<Assets<Image>>) {
    let skin = UiSkin {
        window: images.add(window_image()),
        title: images.add(title_image()),
        slot: images.add(slot_image(false)),
        slot_lit: images.add(slot_image(true)),
        button: images.add(button_image([170, 106, 60], [124, 74, 42])),
        button_lit: images.add(button_image([236, 168, 86], [192, 120, 56])),
        button_on: images.add(button_image([214, 112, 64], [164, 74, 44])),
        bubble: images.add(bubble_image()),
        bubble_tail: images.add(bubble_tail_image()),
    };
    let _ = SKIN.set(skin.clone());
    commands.insert_resource(skin);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn windows_are_rounded_with_an_ink_ring_around_a_cocoa_middle() {
        let img = window_image();
        let d = img.data.as_ref().unwrap();
        let px = |x: usize, y: usize| &d[(y * 48 + x) * 4..(y * 48 + x) * 4 + 4];
        assert_eq!(px(0, 0)[3], 0, "rounded corner is clear");
        assert_eq!(&px(24, 1)[..3], &INK, "ink outline at the top edge");
        assert!(px(24, 4)[0] > 180, "caramel rim");
        let mid = px(24, 30);
        assert!(mid[0] < 90 && mid[0] > mid[2], "cocoa middle");
    }

    #[test]
    fn a_rounded_rect_is_negative_inside() {
        let c = Vec2::splat(10.0);
        assert!(rounded_rect(c, c, Vec2::splat(8.0), 3.0) < 0.0);
        assert!(rounded_rect(Vec2::ZERO, c, Vec2::splat(8.0), 3.0) > 0.0);
    }
}
