//! People move like people: a walk cycle with arms and legs swinging and a little bounce,
//! facing the way they go (seen from behind when walking up the screen), breathing while
//! they stand, a bob while they talk, lying down asleep or fallen, and working at things:
//! reaching up and crouching in turn with the thing they are handling held up beside them.
//!
//! Everything here is presentation. Who walks where comes from `scene` (the player) and
//! `adapter` (NPCs); this only looks at how a figure moved since last frame and at what its
//! owner says it is doing ([`Figure::doing`]), then picks the frame, flip, bounce and squash.

use bevy::prelude::*;
use std::time::Instant;

use crate::adapter::NpcAvatar;
use crate::icons::{icon_for_text, Icon, IconAtlas, PersonLook, Pose};
use crate::iso;
use crate::net::{NetBridge, WorldSnapshot};
use crate::scene::{PlayerAvatar, PERSON_FEET, TILE};
use crate::speech::SpeechPlayer;

/// Screen size of a person's figure.
/// (The figure is drawn tall and slim, centred on a square picture this wide.)
pub const FIGURE_SIZE: f32 = TILE * 1.66;
/// Moving faster than this (screen pixels a second) is walking.
const WALKING: f32 = 12.0;
/// Walk-cycle frames a second at the player's speed.
const STEPS_PER_PX: f32 = 0.034;
/// How long the player's own action is acted out after it is sent (seconds).
const ACT_SECS: f32 = 0.9;

/// What a figure is doing besides walking (set every frame by its owner).
#[derive(Clone, Debug, PartialEq, Default)]
pub enum Doing {
    #[default]
    Nothing,
    Talking,
    /// Handling something: picking up, using, crafting, fighting. `icon` is what is in hand.
    Working { icon: Option<Icon>, lift: bool },
    Lying,
}

#[derive(Component)]
pub struct Figure {
    pub look: PersonLook,
    pub doing: Doing,
    last: Option<Vec2>,
    speed: f32,
    phase: f32,
    facing_left: bool,
    from_behind: bool,
    clock: f32,
}

impl Default for Figure {
    fn default() -> Self {
        Self { look: PersonLook::default(), doing: Doing::Nothing, last: None, speed: 0.0, phase: 0.0, facing_left: false, from_behind: false, clock: 0.0 }
    }
}

impl Figure {
    /// Stagger figures so a crowd does not breathe in step.
    pub fn new(seed: &str) -> Self {
        let clock = seed.bytes().fold(0u32, |h, b| h.wrapping_mul(31).wrapping_add(b as u32)) % 1000;
        Self { clock: clock as f32 / 137.0, ..default() }
    }
}

/// The soft shadow under a figure's feet.
#[derive(Component)]
pub struct FigureShadow;

/// The thing a working figure holds up.
#[derive(Component)]
pub struct FigureProp;

#[derive(Resource, Default)]
pub struct AnimAssets {
    shadow: Handle<Image>,
}

pub fn setup_anim(mut commands: Commands, mut images: ResMut<Assets<Image>>) {
    commands.insert_resource(AnimAssets { shadow: images.add(crate::cartoon::shadow_image()) });
}

/// Give each new figure its shadow and the slot for what it holds.
pub fn attach_figure_parts(mut commands: Commands, assets: Res<AnimAssets>, figures: Query<Entity, Added<Figure>>) {
    for entity in &figures {
        commands.entity(entity).with_children(|p| {
            p.spawn((
                Sprite {
                    image: assets.shadow.clone(),
                    custom_size: Some(Vec2::new(FIGURE_SIZE * 0.5, FIGURE_SIZE * 0.2)),
                    ..default()
                },
                Transform::from_xyz(0.0, 1.0, -0.05),
                FigureShadow,
            ));
            p.spawn((
                Sprite { custom_size: Some(Vec2::splat(FIGURE_SIZE * 0.36)), ..default() },
                Transform::from_xyz(0.0, 0.0, 0.03),
                Visibility::Hidden,
                FigureProp,
            ));
        });
    }
}

/// What an action does with the hands: lifting things up, or bending down to them.
fn lifts(action: &str) -> bool {
    matches!(action, "attack" | "use_on" | "work" | "tend" | "chop" | "build" | "craft" | "interact")
}

/// What is in hand: a weapon in a fight, otherwise the thing named.
fn held(action: &str, words: &str) -> Option<Icon> {
    if action == "attack" {
        return Some(Icon::Sword);
    }
    (!words.trim().is_empty()).then(|| icon_for_text(words))
}

/// NPCs: from what the server says they are doing and whether they are still on the way.
pub fn npc_doing(
    world: Res<WorldSnapshot>,
    speech: Res<SpeechPlayer>,
    mut npcs: Query<(&NpcAvatar, &mut Figure)>,
) {
    for (avatar, mut figure) in &mut npcs {
        let name = avatar.name();
        let alive = world.world.persons.iter().find(|p| p.name == name).is_none_or(|p| p.alive);
        let activity = world.activity(name);
        let asleep = activity.is_some_and(|a| {
            let s = format!("{} {} {}", a.state_label, a.pending_action, a.doing).to_lowercase();
            s.contains("asleep") || s.contains("sleep")
        });
        let next = if !alive || (asleep && !avatar.walking()) {
            Doing::Lying
        } else if speech.is_speaking(name) || speech.in_conversation(name) {
            Doing::Talking
        } else if avatar.walking() {
            Doing::Nothing
        } else {
            match activity {
                Some(a) if !matches!(a.pending_action.as_str(), "" | "wait" | "noop" | "move" | "talk" | "sleep") => {
                    let what = a.pending_args.get(1).cloned().unwrap_or_default();
                    let thing = world.world.items.iter().find(|t| t.name == what);
                    let words = match thing {
                        Some(t) => format!("{} {}", t.name, t.item_kind),
                        None => what,
                    };
                    Doing::Working { icon: held(&a.pending_action, &words), lift: lifts(&a.pending_action) }
                }
                Some(a) if a.state_label.to_lowercase().contains("work") => Doing::Working { icon: None, lift: true },
                _ => Doing::Nothing,
            }
        };
        if figure.doing != next {
            figure.doing = next;
        }
    }
}

/// The player: acts out each action they send for a moment.
pub fn player_doing(
    world: Res<WorldSnapshot>,
    net: Res<NetBridge>,
    speech: Res<SpeechPlayer>,
    mut player: Query<&mut Figure, With<PlayerAvatar>>,
) {
    let Ok(mut figure) = player.single_mut() else { return };
    let next = if world.found && !world.player.alive {
        Doing::Lying
    } else if let Some((at, action, words)) = net.last_act() {
        if at.elapsed().as_secs_f32() < ACT_SECS {
            Doing::Working { icon: held(&action, &words), lift: lifts(&action) }
        } else if speech.is_speaking(&world.player.name) {
            Doing::Talking
        } else {
            Doing::Nothing
        }
    } else if speech.is_speaking(&world.player.name) {
        Doing::Talking
    } else {
        Doing::Nothing
    };
    if figure.doing != next {
        figure.doing = next;
    }
}

/// How the figure should look this frame.
struct Frame {
    pose: Pose,
    /// Raise the sprite by this fraction of its height (bounce).
    lift: f32,
    /// Width / height stretch (squash and stretch).
    stretch: Vec2,
    /// Where the held thing is (screen pixels from the feet), if shown.
    prop: Option<Vec2>,
}

fn pick_frame(f: &Figure, walking: bool) -> Frame {
    let t = f.clock;
    let calm = Frame { pose: Pose::Stand, lift: 0.0, stretch: Vec2::ONE, prop: None };
    if f.doing == Doing::Lying {
        return Frame { pose: Pose::Lying, lift: 0.0, stretch: Vec2::new(1.0, 1.0 + 0.015 * (t * 1.6).sin()), ..calm };
    }
    if walking {
        // Stride, pass, other stride, pass; up on the passing frames.
        let step = (f.phase.floor() as i64).rem_euclid(4);
        let pose = match (step, f.from_behind) {
            (0, false) => Pose::StepA,
            (2, false) => Pose::StepB,
            (0, true) => Pose::BackStepA,
            (2, true) => Pose::BackStepB,
            (_, false) => Pose::Stand,
            (_, true) => Pose::BackStand,
        };
        let bounce = (f.phase * std::f32::consts::PI * 0.5).sin().abs();
        let lift = if step % 2 == 1 { 0.045 } else { 0.0 } + 0.01 * bounce;
        let stretch = if step % 2 == 1 { Vec2::new(0.97, 1.04) } else { Vec2::new(1.03, 0.97) };
        return Frame { pose, lift, stretch, prop: None };
    }
    match &f.doing {
        Doing::Working { icon, lift } => {
            // Two beats a second: up, down.
            let beat = (t * 4.0).floor() as i64 % 2 == 0;
            let (up, down) = if *lift { (Pose::ReachUp, Pose::Stand) } else { (Pose::Stand, Pose::Crouch) };
            let pose = if beat { up } else { down };
            let raised = pose == Pose::ReachUp;
            let lift = if raised { 0.03 } else { 0.0 };
            let stretch = if pose == Pose::Crouch { Vec2::new(1.06, 0.94) } else if raised { Vec2::new(0.96, 1.05) } else { Vec2::ONE };
            let prop = icon.map(|_| {
                if raised {
                    Vec2::new(0.0, FIGURE_SIZE * 1.0)
                } else {
                    Vec2::new(FIGURE_SIZE * 0.2, FIGURE_SIZE * (0.4 + 0.03 * (t * 8.0).sin()))
                }
            });
            Frame { pose, lift, stretch, prop }
        }
        Doing::Talking => {
            let bob = (t * 9.0).sin().abs();
            Frame { pose: if f.from_behind { Pose::BackStand } else { Pose::Stand }, lift: 0.02 * bob, stretch: Vec2::new(1.0 - 0.02 * bob, 1.0 + 0.03 * bob), prop: None }
        }
        _ => {
            // Breathing.
            let b = (t * 2.2).sin();
            Frame { pose: if f.from_behind { Pose::BackStand } else { Pose::Stand }, lift: 0.0, stretch: Vec2::new(1.0 - 0.012 * b, 1.0 + 0.02 * b), prop: None }
        }
    }
}

#[allow(clippy::type_complexity)]
pub fn animate_figures(
    time: Res<Time>,
    icons: Res<IconAtlas>,
    mut figures: Query<(&mut Figure, &Transform, &mut Sprite, &mut bevy::sprite::Anchor, &Children)>,
    mut props: Query<(&mut Sprite, &mut Transform, &mut Visibility), (With<FigureProp>, Without<Figure>)>,
    mut shadows: Query<&mut Sprite, (With<FigureShadow>, Without<Figure>, Without<FigureProp>)>,
) {
    let dt = time.delta_secs().max(1e-4);
    for (mut figure, transform, mut sprite, mut anchor, children) in &mut figures {
        let here = transform.translation.truncate();
        let moved = figure.last.map_or(Vec2::ZERO, |last| iso::to_screen(here - last));
        figure.last = Some(here);
        // Smooth the speed so one still frame between moves doesn't stop the walk.
        let speed = moved.length() / dt;
        figure.speed += (speed - figure.speed) * (dt * 14.0).min(1.0);
        if moved.length() > 0.2 && moved.length() < TILE * 3.0 {
            if moved.x.abs() > 0.15 {
                figure.facing_left = moved.x < 0.0;
            }
            figure.from_behind = moved.y > moved.x.abs() * 0.6;
            if moved.y < -0.1 {
                figure.from_behind = false;
            }
        }
        let walking = figure.speed > WALKING && figure.doing != Doing::Lying;
        if walking {
            figure.phase += figure.speed * STEPS_PER_PX * dt;
        } else {
            figure.phase = 0.0;
        }
        figure.clock += dt;

        let frame = pick_frame(&figure, walking);
        let image = figure.look.get(frame.pose);
        if image != Handle::default() && sprite.image != image {
            sprite.image = image;
        }
        if sprite.flip_x != figure.facing_left {
            sprite.flip_x = figure.facing_left;
        }
        let size = Vec2::splat(FIGURE_SIZE) * frame.stretch;
        if sprite.custom_size != Some(size) {
            sprite.custom_size = Some(size);
        }
        let want = iso::feet(PERSON_FEET - frame.lift);
        if *anchor != want {
            *anchor = want;
        }

        for child in children.iter() {
            if let Ok((mut prop, mut at, mut vis)) = props.get_mut(child) {
                match (frame.prop, &figure.doing) {
                    (Some(pos), Doing::Working { icon: Some(icon), .. }) => {
                        let image = icons.item(*icon);
                        if prop.image != image {
                            prop.image = image;
                        }
                        let side = if figure.facing_left { -1.0 } else { 1.0 };
                        at.translation.x = pos.x * side;
                        at.translation.y = pos.y;
                        vis.set_if_neq(Visibility::Inherited);
                    }
                    _ => {
                        vis.set_if_neq(Visibility::Hidden);
                    }
                }
            }
            if let Ok(mut shadow) = shadows.get_mut(child) {
                // The shadow shrinks a little as the figure bounces up.
                let k = 1.0 - frame.lift * 3.0;
                let want = Some(Vec2::new(FIGURE_SIZE * 0.5 * k * frame.stretch.x, FIGURE_SIZE * 0.2 * k));
                if shadow.custom_size != want {
                    shadow.custom_size = want;
                }
            }
        }
    }
}

/// A thing in the world that wobbles when someone handles it.
#[derive(Component)]
pub struct ItemPop {
    pub name: String,
    pub base: Vec2,
}

/// Things being handled squash and spring back: a quick pop when the player acts on one,
/// a steady wobble while an NPC works at one.
pub fn pop_items(
    world: Res<WorldSnapshot>,
    net: Res<NetBridge>,
    npcs: Query<&NpcAvatar>,
    mut items: Query<(&ItemPop, &mut Sprite)>,
    mut clock: Local<f32>,
    time: Res<Time>,
) {
    *clock += time.delta_secs();
    let t = *clock;
    let mine = net.last_act().filter(|(at, _, _)| at.elapsed().as_secs_f32() < 0.6);
    let worked: Vec<String> = npcs
        .iter()
        .filter(|n| !n.walking())
        .filter_map(|n| world.activity(n.name()))
        .filter(|a| !matches!(a.pending_action.as_str(), "" | "wait" | "noop" | "move" | "talk" | "sleep"))
        .filter_map(|a| a.pending_args.get(1).cloned())
        .collect();
    for (pop, mut sprite) in &mut items {
        let stretch = match &mine {
            Some((at, _, words)) if words.split_whitespace().any(|w| w == pop.name) => {
                // Squash, overshoot, settle.
                let s = at.elapsed().as_secs_f32();
                let k = (s * 22.0).sin() * (1.0 - s / 0.6).max(0.0) * 0.22;
                Vec2::new(1.0 + k, 1.0 - k)
            }
            _ if worked.contains(&pop.name) => {
                let k = (t * 8.0).sin() * 0.06;
                Vec2::new(1.0 + k, 1.0 - k)
            }
            _ => Vec2::ONE,
        };
        let want = Some(pop.base * stretch);
        if sprite.custom_size != want {
            sprite.custom_size = want;
        }
    }
}

/// When the player last did something (for acting it out): when, the action, and words
/// naming what it was done with.
pub type LastAct = Option<(Instant, String, String)>;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn walking_cycles_through_strides_and_faces_away_going_up() {
        let mut f = Figure::default();
        let poses: Vec<Pose> = (0..4)
            .map(|i| {
                f.phase = i as f32 + 0.5;
                pick_frame(&f, true).pose
            })
            .collect();
        assert_eq!(poses, vec![Pose::StepA, Pose::Stand, Pose::StepB, Pose::Stand]);
        f.from_behind = true;
        f.phase = 0.5;
        assert_eq!(pick_frame(&f, true).pose, Pose::BackStepA);
    }

    #[test]
    fn working_alternates_and_shows_what_is_in_hand() {
        let mut f = Figure { doing: Doing::Working { icon: Some(Icon::Axe), lift: true }, ..default() };
        f.clock = 0.1;
        let up = pick_frame(&f, false);
        f.clock = 0.35;
        let down = pick_frame(&f, false);
        assert_eq!((up.pose, down.pose), (Pose::ReachUp, Pose::Stand));
        assert!(up.prop.is_some_and(|p| p.y > FIGURE_SIZE * 0.5), "held up over the head");
        f.doing = Doing::Working { icon: None, lift: false };
        f.clock = 0.35;
        assert_eq!(pick_frame(&f, false).pose, Pose::Crouch);
        assert!(pick_frame(&f, false).prop.is_none(), "nothing to hold");
        f.doing = Doing::Lying;
        assert_eq!(pick_frame(&f, true).pose, Pose::Lying, "lying people don't walk");
    }
}
