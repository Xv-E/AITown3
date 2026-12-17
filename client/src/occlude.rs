//! See-through walls: a wall, hedge, tree or big fixture standing in front of a person
//! (drawn over them on screen) fades out so the person stays visible behind it, and comes
//! back once they have walked out from behind it. Around the player the cut is wider, like
//! a window cut into the walls in front of them, so the room they are in and what lies
//! around them stay in view.

use std::collections::HashMap;

use bevy::prelude::*;
use bevy::sprite::Anchor;

use crate::anim::Figure;
use crate::iso;
use crate::scene::PlayerAvatar;

/// How see-through something is while it hides a person (the player sees most clearly).
const HIDING_PLAYER: f32 = 0.28;
const HIDING_NPC: f32 = 0.45;
/// Half size (screen pixels) of the window cut around the player.
const CUTAWAY: Vec2 = Vec2::new(crate::scene::TILE * 2.6, crate::scene::TILE * 2.2);
/// How fast the fade goes (per second).
const FADE_RATE: f32 = 9.0;

/// Something tall enough to hide people behind it.
#[derive(Component, Default)]
pub struct Occluder {
    alpha: f32,
    /// A wall, hedge or tree: also cut away in the wider window around the player.
    /// Furniture only fades when it actually covers someone.
    wall: bool,
}

impl Occluder {
    /// A big fixture: fades only while it covers a person.
    pub fn new() -> Self {
        Self { alpha: 1.0, wall: false }
    }

    /// A wall, hedge or tree.
    pub fn wall() -> Self {
        Self { alpha: 1.0, wall: true }
    }
}

/// Screen-space rectangle (min, max) of a sprite standing at `pos`.
fn screen_rect(pos: Vec2, size: Vec2, anchor: &Anchor) -> (Vec2, Vec2) {
    let at = iso::to_screen(pos);
    let min = at - (anchor.0 + Vec2::splat(0.5)) * size;
    (min, min + size)
}

/// Where an occluder stands, as a key that survives the scene being rebuilt.
fn spot(t: &Transform) -> (i32, i32) {
    ((t.translation.x * 4.0).round() as i32, (t.translation.y * 4.0).round() as i32)
}

fn overlap(a: (Vec2, Vec2), b: (Vec2, Vec2)) -> bool {
    a.0.x < b.1.x && b.0.x < a.1.x && a.0.y < b.1.y && b.0.y < a.1.y
}

/// The middle of a person's body: what must stay visible.
fn body_rect(rect: (Vec2, Vec2)) -> (Vec2, Vec2) {
    let size = rect.1 - rect.0;
    (rect.0 + size * Vec2::new(0.3, 0.12), rect.1 - size * Vec2::new(0.3, 0.2))
}

#[allow(clippy::type_complexity)]
pub fn see_through(
    time: Res<Time>,
    people: Query<(&Transform, &Sprite, &Anchor, Has<PlayerAvatar>), (With<Figure>, Without<Occluder>)>,
    mut walls: Query<(&Transform, &mut Sprite, &Anchor, &mut Occluder)>,
    mut last: Local<HashMap<(i32, i32), f32>>,
) {
    let bodies: Vec<((Vec2, Vec2), (Vec2, Vec2), f32, bool)> = people
        .iter()
        .filter_map(|(t, s, a, player)| {
            let size = s.custom_size?;
            let body = body_rect(screen_rect(t.translation.truncate(), size, a));
            let reach = if player {
                let mid = (body.0 + body.1) * 0.5;
                (mid - CUTAWAY, mid + CUTAWAY)
            } else {
                body
            };
            Some((body, reach, t.translation.z, player))
        })
        .collect();
    let step = (time.delta_secs() * FADE_RATE).min(1.0);
    // Every server update rebuilds the scene: a new wall picks up where the old one at the
    // same spot was, or each rebuild would snap it opaque and fade it again (a steady flicker).
    let mut seen: HashMap<(i32, i32), f32> = HashMap::with_capacity(last.len());
    for (t, mut sprite, anchor, mut occ) in &mut walls {
        let key = spot(t);
        if occ.is_added() {
            if let Some(&alpha) = last.get(&key) {
                occ.alpha = alpha;
                sprite.color = sprite.color.with_alpha(alpha);
            }
        }
        let Some(size) = sprite.custom_size else {
            seen.insert(key, occ.alpha);
            continue;
        };
        let rect = screen_rect(t.translation.truncate(), size, anchor);
        let z = t.translation.z;
        let mut want: f32 = 1.0;
        for (body, reach, body_z, player) in &bodies {
            // In front (drawn later) and over the body (walls: over the window around them).
            let area = if occ.wall { reach } else { body };
            if z > *body_z + 0.01 && overlap(rect, *area) {
                want = want.min(if *player { HIDING_PLAYER } else { HIDING_NPC });
            }
        }
        if (occ.alpha - want).abs() < 0.002 {
            occ.alpha = want;
        } else {
            occ.alpha += (want - occ.alpha) * step;
        }
        seen.insert(key, occ.alpha);
        let color = sprite.color.with_alpha(occ.alpha);
        if sprite.color != color {
            sprite.color = color;
        }
    }
    *last = seen;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_wall_in_front_overlaps_the_body_behind_it() {
        let feet = iso::feet(0.1);
        let person = body_rect(screen_rect(Vec2::ZERO, Vec2::splat(38.0), &feet));
        // One cell nearer the viewer (south-east on the grid is down the screen).
        let wall_at = Vec2::new(0.0, -crate::scene::TILE);
        let wall = screen_rect(wall_at, Vec2::new(iso::CELL_W, 45.0), &iso::feet(0.18));
        assert!(overlap(wall, person));
        assert!(iso::depth_z(wall_at) > iso::depth_z(Vec2::ZERO), "and drawn in front");
        let far = screen_rect(Vec2::new(10.0 * crate::scene::TILE, 0.0), Vec2::new(iso::CELL_W, 45.0), &iso::feet(0.18));
        assert!(!overlap(far, person), "a wall off to the side hides nothing");
    }
}
