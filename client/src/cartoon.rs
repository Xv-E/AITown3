//! One look for every little picture in the game: items, people, moods and the toolbar.
//!
//! Pictures are still drawn as tiny grids of palette letters (easy to write in code), then
//! turned into an anime-style sticker here: smoothed up 4x (Scale2x twice, so steps become
//! curves), cel shaded (a bright lit rim upper left, a flat cool shadow band lower right)
//! and outlined in each part's own colour, darkened towards the ink. Everything goes
//! through [`cartoon`], so nothing can end up in a different style.

use bevy::asset::RenderAssetUsages;
use bevy::image::ImageSampler;
use bevy::prelude::*;
use bevy::render::render_resource::{Extent3d, TextureDimension, TextureFormat};

pub type Rgb = [u8; 3];
/// Rows of colours; `None` is see-through.
pub type Grid = Vec<Vec<Option<Rgb>>>;

/// The outline colour shared by every picture (and the UI frames).
pub const INK: Rgb = [46, 30, 26];
/// Transparent margin kept around the smoothed picture for its outline.
const PAD: usize = 4;
/// Outline thickness in output pixels.
const OUTLINE: f32 = 2.6;

fn scale2x(g: &Grid) -> Grid {
    let h = g.len();
    let w = g.first().map_or(0, |r| r.len());
    let at = |x: isize, y: isize| -> Option<Rgb> {
        if x < 0 || y < 0 || x >= w as isize || y >= h as isize { None } else { g[y as usize][x as usize] }
    };
    let mut out = vec![vec![None; w * 2]; h * 2];
    for y in 0..h {
        for x in 0..w {
            let (xi, yi) = (x as isize, y as isize);
            let e = g[y][x];
            let (b, d, f, hh) = (at(xi, yi - 1), at(xi - 1, yi), at(xi + 1, yi), at(xi, yi + 1));
            let (mut e0, mut e1, mut e2, mut e3) = (e, e, e, e);
            if b != hh && d != f {
                if d == b {
                    e0 = d;
                }
                if b == f {
                    e1 = f;
                }
                if d == hh {
                    e2 = d;
                }
                if hh == f {
                    e3 = f;
                }
            }
            out[2 * y][2 * x] = e0;
            out[2 * y][2 * x + 1] = e1;
            out[2 * y + 1][2 * x] = e2;
            out[2 * y + 1][2 * x + 1] = e3;
        }
    }
    out
}

fn shade(c: Rgb, k: f32) -> Rgb {
    let f = |v: u8| (v as f32 * k).clamp(0.0, 255.0) as u8;
    [f(c[0]), f(c[1]), f(c[2])]
}

fn lighten(c: Rgb, k: f32) -> Rgb {
    let f = |v: u8| (v as f32 + (255.0 - v as f32) * k).clamp(0.0, 255.0) as u8;
    [f(c[0]), f(c[1]), f(c[2])]
}

fn mix(a: Rgb, b: Rgb, t: f32) -> Rgb {
    [0, 1, 2].map(|i| (a[i] as f32 + (b[i] as f32 - a[i] as f32) * t).round() as u8)
}

/// The line colour next to a colour: its own hue, darkened, leaning to the ink.
pub fn line_for(c: Rgb) -> Rgb {
    mix(shade(c, 0.42), INK, 0.5)
}

/// A cel shadow: darker and cooled towards violet.
fn cel_shadow(c: Rgb) -> Rgb {
    mix(shade(c, 0.74), [72, 58, 140], 0.2)
}

fn luma(c: Rgb) -> f32 {
    0.3 * c[0] as f32 + 0.59 * c[1] as f32 + 0.11 * c[2] as f32
}

/// RGBA pixels (row-major) of the cartoon version of `grid`, and its size.
pub fn cartoon_pixels(grid: &Grid) -> (usize, usize, Vec<u8>) {
    let s = scale2x(&scale2x(grid));
    let (sh, sw) = (s.len(), s.first().map_or(0, |r| r.len()));
    let (w, h) = (sw + PAD * 2, sh + PAD * 2);
    let get = |x: isize, y: isize| -> Option<Rgb> {
        let (sx, sy) = (x - PAD as isize, y - PAD as isize);
        if sx < 0 || sy < 0 || sx >= sw as isize || sy >= sh as isize { None } else { s[sy as usize][sx as usize] }
    };
    let reach = OUTLINE.ceil() as isize + 1;
    let mut data = vec![0u8; w * h * 4];
    for y in 0..h as isize {
        for x in 0..w as isize {
            let i = (y as usize * w + x as usize) * 4;
            match get(x, y) {
                Some(c) => {
                    let mut c = c;
                    // Thin darker line where a lighter colour meets this one inside the picture.
                    let darker_edge = [(1, 0), (-1, 0), (0, 1), (0, -1)]
                        .iter()
                        .filter_map(|(dx, dy)| get(x + dx, y + dy))
                        .any(|n| n != c && luma(n) > luma(c) + 28.0);
                    if darker_edge {
                        c = mix(c, line_for(c), 0.45);
                    }
                    if get(x - 2, y - 2).is_none() {
                        c = lighten(c, 0.34); // lit rim, upper left
                    } else if [(3, 3), (2, 4), (4, 2), (1, 4), (4, 1)].iter().any(|(dx, dy)| get(x + dx, y + dy).is_none()) {
                        c = cel_shadow(c); // flat shadow band, lower right
                    }
                    data[i..i + 4].copy_from_slice(&[c[0], c[1], c[2], 255]);
                }
                None => {
                    // Ink outline: as opaque as it is close to the picture (smooth edge).
                    let mut nearest = f32::MAX;
                    let mut near = INK;
                    for dy in -reach..=reach {
                        for dx in -reach..=reach {
                            if let Some(c) = get(x + dx, y + dy) {
                                let d = ((dx * dx + dy * dy) as f32).sqrt();
                                if d < nearest {
                                    nearest = d;
                                    near = c;
                                }
                            }
                        }
                    }
                    let a = (OUTLINE + 0.5 - nearest).clamp(0.0, 1.0);
                    let ink = line_for(near);
                    if a > 0.0 {
                        data[i..i + 4].copy_from_slice(&[ink[0], ink[1], ink[2], (a * 255.0) as u8]);
                    }
                }
            }
        }
    }
    (w, h, data)
}

pub fn rgba_image(w: usize, h: usize, data: Vec<u8>, smooth: bool) -> Image {
    let mut image = Image::new(
        Extent3d { width: w as u32, height: h as u32, depth_or_array_layers: 1 },
        TextureDimension::D2,
        data,
        TextureFormat::Rgba8UnormSrgb,
        RenderAssetUsages::RENDER_WORLD,
    );
    image.sampler = if smooth { ImageSampler::linear() } else { ImageSampler::nearest() };
    image
}

/// The cartoon sticker for a grid of colours.
pub fn cartoon(grid: &Grid) -> Image {
    let (w, h, data) = cartoon_pixels(grid);
    rgba_image(w, h, data, true)
}

/// A soft round shadow to set under people's feet.
pub fn shadow_image() -> Image {
    let (w, h) = (32usize, 16usize);
    let mut data = vec![0u8; w * h * 4];
    for y in 0..h {
        for x in 0..w {
            let dx = (x as f32 + 0.5 - w as f32 / 2.0) / (w as f32 / 2.0);
            let dy = (y as f32 + 0.5 - h as f32 / 2.0) / (h as f32 / 2.0);
            let r = (dx * dx + dy * dy).sqrt();
            let a = ((1.0 - r) * 1.6).clamp(0.0, 1.0) * 0.45;
            let i = (y * w + x) * 4;
            data[i..i + 4].copy_from_slice(&[10, 8, 12, (a * 255.0) as u8]);
        }
    }
    rgba_image(w, h, data, true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_dot_becomes_a_round_sticker_with_a_dark_outline_of_its_own_colour() {
        let mut g: Grid = vec![vec![None; 4]; 4];
        for y in 1..3 {
            for x in 1..3 {
                g[y][x] = Some([200, 40, 40]);
            }
        }
        let (w, h, data) = cartoon_pixels(&g);
        assert_eq!((w, h), (16 + PAD * 2, 16 + PAD * 2));
        let px = |x: usize, y: usize| &data[(y * w + x) * 4..(y * w + x) * 4 + 4];
        let mid = px(w / 2, h / 2);
        assert_eq!(mid[3], 255);
        assert!(mid[0] > mid[1], "still red inside");
        // Just outside the red square (which spans 4..12 of the 16 smoothed pixels) is ink.
        let edge = px(w / 2, PAD + 3);
        assert_eq!(&edge[..3], &line_for([200, 40, 40]), "outline in a dark red");
        assert_eq!(px(0, 0)[3], 0, "corners stay clear");
    }
}
