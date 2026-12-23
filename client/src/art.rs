//! The artist's tiles: a world drawn in Tiled (server `director/tiled.py`, `GET /api/art`) is
//! shown with its own tile images instead of the ground, walls and water this client paints.
//!
//! The server sends every tile layer already laid out in world cells (`rows[y][x]` = Tiled gid,
//! 0 = empty) and each tileset's image (PNG, base64). On an isometric map a tile is drawn face-on
//! the way Tiled draws it: the bottom of the tile image sits on the bottom corner of the cell's
//! diamond, one diamond wide. Tiles of a tileset taller than the map's tiles (walls, fences,
//! trees) stand up and are depth-sorted with people; the rest lie on the ground in layer order.
//! On an orthogonal map every tile lies flat on its cell (the camera turns it into a diamond).

use base64::Engine;
use bevy::asset::RenderAssetUsages;
use bevy::image::{CompressedImageFormats, ImageSampler, ImageType};
use bevy::prelude::*;
use serde::Deserialize;

use crate::iso::{self, DepthSorted, Upright};
use crate::occlude::Occluder;
use crate::scene::{SceneEntity, TILE, cell_center};

#[derive(Deserialize, Clone, Default, Debug)]
pub struct ArtView {
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub orientation: String,
    /// The map's own tile height: tiles of taller tilesets stand up.
    #[serde(default)]
    pub tileheight: u32,
    #[serde(default)]
    pub tilesets: Vec<ArtTileset>,
    #[serde(default)]
    pub layers: Vec<ArtLayer>,
}

#[derive(Deserialize, Clone, Default, Debug)]
pub struct ArtTileset {
    #[serde(default)]
    pub name: String,
    pub firstgid: u32,
    #[serde(default)]
    pub tilewidth: u32,
    #[serde(default)]
    pub tileheight: u32,
    #[serde(default)]
    pub columns: u32,
    #[serde(default)]
    pub tilecount: u32,
    #[serde(default)]
    pub margin: u32,
    #[serde(default)]
    pub spacing: u32,
    #[serde(default)]
    pub offset_x: i32,
    #[serde(default)]
    pub offset_y: i32,
    /// The tileset image, PNG, base64.
    #[serde(default)]
    pub png: String,
}

#[derive(Deserialize, Clone, Default, Debug)]
pub struct ArtLayer {
    /// One row per world row, one gid per world cell (0 = no tile).
    #[serde(default)]
    pub rows: Vec<Vec<u32>>,
}

/// The art the server has for this world and the tileset images made from it.
#[derive(Resource, Default)]
pub struct TileArt {
    /// The version asked for last (so a state push does not ask again while it is on its way).
    pub requested: String,
    /// Arrived, images not made yet.
    pending: Option<ArtView>,
    view: Option<ArtView>,
    images: Vec<Handle<Image>>,
}

impl TileArt {
    /// Art arrived from the server.
    pub fn arrived(&mut self, view: ArtView) {
        self.pending = Some(view);
    }

    /// The art for this version is ready to draw.
    pub fn ready(&self, version: &str) -> bool {
        !version.is_empty() && self.view.as_ref().is_some_and(|v| v.version == version) && !self.images.is_empty()
    }

    /// The version that is ready to draw ("" = none).
    pub fn ready_version(&self) -> &str {
        self.view.as_ref().map(|v| v.version.as_str()).unwrap_or("")
    }

    fn tile(&self, gid: u32) -> Option<(usize, &ArtTileset, Rect)> {
        let view = self.view.as_ref()?;
        let (i, ts) = view
            .tilesets
            .iter()
            .enumerate()
            .filter(|(_, ts)| ts.firstgid <= gid && gid < ts.firstgid + ts.tilecount.max(1))
            .max_by_key(|(_, ts)| ts.firstgid)?;
        let id = gid - ts.firstgid;
        let cols = ts.columns.max(1);
        let (col, row) = (id % cols, id / cols);
        let x = (ts.margin + col * (ts.tilewidth + ts.spacing)) as f32;
        let y = (ts.margin + row * (ts.tileheight + ts.spacing)) as f32;
        Some((i, ts, Rect::new(x, y, x + ts.tilewidth as f32, y + ts.tileheight as f32)))
    }
}

/// Turns arrived art into images (once per version).
pub fn sync_art_images(mut art: ResMut<TileArt>, mut assets: ResMut<Assets<Image>>) {
    let Some(view) = art.pending.take() else { return };
    let mut images = Vec::new();
    for ts in &view.tilesets {
        let image = base64::engine::general_purpose::STANDARD
            .decode(ts.png.as_bytes())
            .map_err(|e| e.to_string())
            .and_then(|bytes| {
                Image::from_buffer(
                    &bytes,
                    ImageType::Extension("png"),
                    CompressedImageFormats::NONE,
                    true,
                    ImageSampler::nearest(),
                    RenderAssetUsages::default(),
                )
                .map_err(|e| e.to_string())
            });
        match image {
            Ok(image) => images.push(assets.add(image)),
            Err(err) => {
                warn!("tileset {} could not be read: {err}", ts.name);
                return; // draw the client's own ground rather than half the art
            }
        }
    }
    art.images = images;
    art.view = Some(view);
}

/// Draws every tile of every layer.
pub fn spawn_tiles(commands: &mut Commands, art: &TileArt) {
    let Some(view) = art.view.as_ref() else { return };
    let iso_map = view.orientation == "isometric";
    let map_th = view.tileheight.max(1) as f32;
    for (layer_index, layer) in view.layers.iter().enumerate() {
        // Ground layers stack in Tiled's order, all under the decorations and shadows.
        let ground_z = iso::GROUND_Z + 0.01 * layer_index as f32;
        for (y, row) in layer.rows.iter().enumerate() {
            for (x, &gid) in row.iter().enumerate() {
                if gid == 0 {
                    continue;
                }
                let Some((i, ts, rect)) = art.tile(gid) else { continue };
                let image = art.images[i].clone();
                let center = cell_center(IVec2::new(x as i32, y as i32));
                if !iso_map {
                    commands.spawn((
                        Sprite { image, rect: Some(rect), custom_size: Some(Vec2::splat(TILE)), ..default() },
                        Transform::from_xyz(center.x, center.y, ground_z),
                        SceneEntity,
                    ));
                    continue;
                }
                let (tw, th) = (ts.tilewidth.max(1) as f32, ts.tileheight.max(1) as f32);
                // One diamond wide; the image's bottom sits on the diamond's bottom corner, which is
                // a quarter of the diamond's width below the cell's middle on screen.
                let scale = iso::CELL_W / tw;
                let size = Vec2::new(tw, th) * scale;
                let anchor = iso::feet((iso::CELL_W * 0.25) / size.y);
                let offset = iso::from_screen(Vec2::new(ts.offset_x as f32, -(ts.offset_y as f32)) * scale);
                let at = center + offset;
                let standing = th > map_th;
                let mut entity = commands.spawn((
                    Sprite { image, rect: Some(rect), custom_size: Some(size), ..default() },
                    anchor,
                    Transform::from_xyz(at.x, at.y, if standing { iso::depth_z(at) } else { ground_z }),
                    Upright,
                    SceneEntity,
                ));
                if standing {
                    entity.insert((DepthSorted(0.0), Occluder::wall()));
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn art() -> TileArt {
        let ts = |name: &str, firstgid, columns, tilecount, th| ArtTileset {
            name: name.into(),
            firstgid,
            tilewidth: 32,
            tileheight: th,
            columns,
            tilecount,
            margin: 1,
            spacing: 2,
            ..default()
        };
        TileArt {
            view: Some(ArtView {
                version: "v1".into(),
                orientation: "isometric".into(),
                tileheight: 16,
                tilesets: vec![ts("ground", 1, 4, 8, 16), ts("tall", 9, 2, 2, 32)],
                layers: vec![],
            }),
            images: vec![Handle::default(), Handle::default()],
            ..default()
        }
    }

    #[test]
    fn a_gid_finds_its_tileset_and_its_place_in_the_image() {
        let art = art();
        let (i, ts, rect) = art.tile(6).unwrap(); // ground, id 5: column 1, row 1
        assert_eq!((i, ts.name.as_str()), (0, "ground"));
        assert_eq!(rect, Rect::new(1.0 + 34.0, 1.0 + 18.0, 1.0 + 34.0 + 32.0, 1.0 + 18.0 + 16.0));
        let (i, ts, rect) = art.tile(10).unwrap(); // tall, id 1
        assert_eq!((i, ts.name.as_str()), (1, "tall"));
        assert_eq!(rect.min, Vec2::new(1.0 + 34.0, 1.0));
        assert!(art.tile(11).is_none());
        assert!(art.ready("v1") && !art.ready("v2") && !art.ready(""));
    }
}
