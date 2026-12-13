//! Item, toolbar and people pictures: drawn in code (no asset files) as small grids of
//! palette letters and turned into cartoon stickers by `crate::cartoon`, so they all share
//! one look. Item icons are picked from an item's kind and name, so a tree looks like a
//! tree and a key like a key.

use bevy::prelude::*;
use std::collections::HashMap;

use crate::cartoon::{cartoon, Grid};
use crate::net::Thing;

const SIZE: usize = 12;

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Icon {
    Tree, Berry, Fire, Wood, Coin, Stone, Door, Key, Herb, Potion, Document, Tool, Lantern, Tent,
    Stall, Board, Stove, Field, Dial, Crate, Fish, Water, Site, Bowl, Veg, Bread,
    // Furniture and more things
    Bed, Chest, Barrel, Table, Chair, Bookshelf, FlowerPot, LampPost, Cauldron, Bench, Scarecrow,
    Cart, Bell, Mushroom, Meat, Cup, Bottle, Toy, Figure, Plot, Rubble, Can, Sword, Axe, Stump,
    Drop, Tap, House, Well, Signpost, Rug,
    // Toolbar and HUD
    Scroll, Bag, Map, People, Star, Flag, Play, Pause, Spark, Hourglass, Disk, Globe, Heart,
}

pub const ALL: [Icon; 70] = [
    Icon::Tree, Icon::Berry, Icon::Fire, Icon::Wood, Icon::Coin, Icon::Stone, Icon::Door,
    Icon::Key, Icon::Herb, Icon::Potion, Icon::Document, Icon::Tool, Icon::Lantern, Icon::Tent,
    Icon::Stall, Icon::Board, Icon::Stove, Icon::Field, Icon::Dial, Icon::Crate, Icon::Fish, Icon::Water,
    Icon::Site, Icon::Bowl, Icon::Veg, Icon::Bread,
    Icon::Bed, Icon::Chest, Icon::Barrel, Icon::Table, Icon::Chair, Icon::Bookshelf, Icon::FlowerPot,
    Icon::LampPost, Icon::Cauldron, Icon::Bench, Icon::Scarecrow, Icon::Cart, Icon::Bell, Icon::Mushroom,
    Icon::Meat, Icon::Cup, Icon::Bottle, Icon::Toy, Icon::Figure, Icon::Plot, Icon::Rubble, Icon::Can,
    Icon::Sword, Icon::Axe, Icon::Stump, Icon::Drop, Icon::Tap, Icon::House, Icon::Well, Icon::Signpost,
    Icon::Rug,
    Icon::Scroll, Icon::Bag, Icon::Map, Icon::People, Icon::Star, Icon::Flag, Icon::Play, Icon::Pause,
    Icon::Spark, Icon::Hourglass, Icon::Disk, Icon::Globe, Icon::Heart,
];

/// Keyword → icon, checked in order (so "DoorKey" is a key, "StoneDial" a dial and a herb
/// bed a herb, not a bed).
const RULES: &[(&[&str], Icon)] = &[
    (&["key"], Icon::Key),
    (&["edict", "decree", "warrant", "rent_book", "cookbook"], Icon::Document),
    (&["stall", "market", "shop"], Icon::Stall),
    (&["cart", "wagon"], Icon::Cart),
    (&["chopping", "stump"], Icon::Stump),
    (&["slat"], Icon::Wood),
    (&["herb_bed", "herb_patch", "herbbed", "herbpatch", "garden"], Icon::Herb),
    (&["flower_pot", "flowerpot", "planter"], Icon::FlowerPot),
    (&["bookshelf", "bookcase", "shelf"], Icon::Bookshelf),
    (&["bed", "cot"], Icon::Bed),
    (&["table", "desk", "counter"], Icon::Table),
    (&["chair", "stool"], Icon::Chair),
    (&["bench", "anvil"], Icon::Bench),
    (&["rug", "carpet", "mat_"], Icon::Rug),
    (&["soup", "stew", "porridge", "broth", "meal", "noodle", "fishball"], Icon::Bowl),
    (&["bread", "loaf", "pie", "cake", "bun"], Icon::Bread),
    (&["seed"], Icon::Herb),
    (&["cabbage", "turnip", "carrot", "pumpkin", "potato", "onion", "kale", "vegetable", "veg"], Icon::Veg),
    (&["roast", "meat", "jerky", "drumstick", "ham"], Icon::Meat),
    (&["mushroom", "fungus", "toadstool"], Icon::Mushroom),
    (&["canned", "tin_can", "tincan"], Icon::Can),
    (&["site"], Icon::Site),
    (&["water_tap", "watertap", "tap", "pump"], Icon::Tap),
    (&["well"], Icon::Well),
    (&["fishing_spot", "pool", "pond"], Icon::Water),
    (&["water"], Icon::Drop),
    (&["fish"], Icon::Fish),
    (&["house", "home", "cottage", "hall"], Icon::House),
    (&["beer", "tea_set", "teaset", "herbal_tea", "herbaltea", "teapot", "cup", "mug", "wine", "milk"], Icon::Cup),
    (&["smoke"], Icon::Stove),
    (&["rod", "spear"], Icon::Tool),
    (&["sword", "blade"], Icon::Sword),
    (&["axe", "hatchet"], Icon::Axe),
    (&["door", "gate"], Icon::Door),
    (&["dial", "puzzle", "mechanism", "lever"], Icon::Dial),
    (&["scarecrow"], Icon::Scarecrow),
    (&["tree", "woodlot", "forest", "oak", "pine"], Icon::Tree),
    (&["berry", "berries", "fruit", "apple"], Icon::Berry),
    (&["wood", "log", "plank", "stick"], Icon::Wood),
    (&["lamp_post", "lamppost", "street_lamp", "streetlamp"], Icon::LampPost),
    (&["signpost", "sign_post", "waymark"], Icon::Signpost),
    (&["fire", "torch"], Icon::Fire),
    (&["bell"], Icon::Bell),
    (&["coin", "token", "seal", "gold", "money", "cash"], Icon::Coin),
    (&["potion", "salve", "elixir", "consumable", "medicine", "antibiotic", "pill", "tonic", "bandage"], Icon::Potion),
    (&["bottle", "flask", "jar"], Icon::Bottle),
    (&["herb", "flower", "leaf", "plant"], Icon::Herb),
    (&["plan", "document", "letter", "book", "scroll", "note", "map"], Icon::Document),
    (&["lantern", "lamp", "candle"], Icon::Lantern),
    (&["tent", "shelter"], Icon::Tent),
    (&["board", "sign", "notice"], Icon::Board),
    (&["stove", "oven", "kitchen", "hearth"], Icon::Stove),
    (&["cauldron", "kettle"], Icon::Cauldron),
    (&["plot", "soil", "furrow"], Icon::Plot),
    (&["field", "wheat", "farm", "crop", "grain"], Icon::Field),
    (&["rubble", "debris"], Icon::Rubble),
    (&["stone", "rock", "ore", "quarry"], Icon::Stone),
    (&["toy", "doll", "ball"], Icon::Toy),
    (&["carving", "figure", "statue", "idol"], Icon::Figure),
    (&["chest", "trunk", "coffer"], Icon::Chest),
    (&["barrel", "keg", "cask"], Icon::Barrel),
    (&["crowbar", "tool", "hammer", "pick", "knife", "shovel"], Icon::Tool),
];

pub fn icon_for(thing: &Thing) -> Icon {
    icon_for_text(&format!("{} {}", thing.name, thing.item_kind))
}

/// Icon from any words about a thing (name, kind, archetype).
pub fn icon_for_text(text: &str) -> Icon {
    let text = text.to_lowercase();
    RULES
        .iter()
        .find(|(words, _)| words.iter().any(|w| text.contains(w)))
        .map(|(_, icon)| *icon)
        .unwrap_or(Icon::Crate)
}

fn pixels(icon: Icon) -> [&'static str; SIZE] {
    match icon {
        Icon::Bowl => [
            "............",
            "...w..w.....",
            "....w..w....",
            "...w..w.....",
            "............",
            "oyyyyyyyyyyo",
            "BbbbbbbbbbbB",
            ".BbbbbbbbbB.",
            "..BbbbbbbB..",
            "...BBBBBB...",
            "....BBBB....",
            "............",
        ],
        Icon::Veg => [
            "............",
            "....gGgg....",
            "..gggGgggg..",
            ".ggGggggGgg.",
            ".gGggwgggGg.",
            "gggggwGgggGg",
            "gGgggwgggggg",
            ".ggGgwggGgg.",
            ".gggggggggg.",
            "..GgggggGG..",
            "....GGGG....",
            "............",
        ],
        Icon::Bread => [
            "............",
            "............",
            "...tttttt...",
            "..ttTttTtt..",
            ".tttTttTttt.",
            ".tTttTttTtt.",
            "TttttttttttT",
            "TTtttttttTTT",
            "BTTTTTTTTTTB",
            ".BBBBBBBBBB.",
            "............",
            "............",
        ],
        Icon::Tree => [
            "....GGGG....",
            "..GGggggGG..",
            ".GggggggggG.",
            "GgggggGggggG",
            "GggGgggggGgG",
            ".GggggGgggG.",
            "..GGggggGG..",
            "....GBBG....",
            ".....BB.....",
            ".....BB.....",
            "....BBBB....",
            "............",
        ],
        Icon::Berry => [
            "......gG....",
            ".....gG.....",
            "....Gg......",
            "..rrr.rrr...",
            ".rrwrrrwrr..",
            ".rrrrRrrrR..",
            ".RrrR.RrrR..",
            "..RR.rrr....",
            ".....rwrr...",
            ".....rrrR...",
            "......RR....",
            "............",
        ],
        Icon::Fire => [
            ".....o......",
            "....oo......",
            "....oyo..o..",
            "...oyyo.oo..",
            "..oyyyyooo..",
            "..oyywyyyo..",
            ".ooyywwyyoo.",
            ".oyywwwwyyo.",
            "..oyywwyyo..",
            ".BbBbbbbBbB.",
            "BbbBBbbBBbbB",
            "............",
        ],
        Icon::Wood => [
            "............",
            "............",
            "..BBBBBBBBt.",
            ".BbbbbbbbtTt",
            ".BbbbbbbbtTt",
            "..BBBBBBBBt.",
            ".BBBBBBBBt..",
            "BbbbbbbbtTt.",
            "BbbbbbbbtTt.",
            ".BBBBBBBBt..",
            "............",
            "............",
        ],
        Icon::Coin => [
            "............",
            "....oooo....",
            "..ooyyyyoo..",
            ".oyywwyyyyo.",
            ".oywyyyyyyo.",
            ".oyyyooyyyo.",
            ".oyyoyyyyyo.",
            ".oyyyooyyyo.",
            ".oyyyyyyyyo.",
            "..ooyyyyoo..",
            "....oooo....",
            "............",
        ],
        Icon::Stone => [
            "............",
            "............",
            "....SSSS....",
            "...SssswS...",
            "..SsswwssS..",
            ".SsssssssSS.",
            ".SssSsssssS.",
            "SsssssSssssS",
            "SssssssssSsS",
            "SSSSSSSSSSSS",
            "............",
            "............",
        ],
        Icon::Door => [
            "..BBBBBBBB..",
            ".BbbbbbbbbB.",
            ".BbBbbbBbbB.",
            ".BbBbbbBbbB.",
            ".BbBbbbBbbB.",
            ".BbbbbbbbbB.",
            ".BbBbbbByyB.",
            ".BbBbbbBbbB.",
            ".BbBbbbBbbB.",
            ".BbBbbbBbbB.",
            ".BbbbbbbbbB.",
            ".BBBBBBBBBB.",
        ],
        Icon::Key => [
            "............",
            "..yyyy......",
            ".yo..oy.....",
            ".y....y.....",
            ".y....y.....",
            ".yo..oyyyyyy",
            "..yyyy...y.y",
            ".........y.y",
            "............",
            "............",
            "............",
            "............",
        ],
        Icon::Herb => [
            "............",
            ".....g......",
            "....ggg..g..",
            "...gGgGgggg.",
            "..gggGggGg..",
            "...ggGgGg...",
            ".gggggGg....",
            "..GggGG.....",
            ".....G......",
            "....G.......",
            "...G........",
            "............",
        ],
        Icon::Potion => [
            "....tttt....",
            ".....ww.....",
            ".....ww.....",
            "....wwww....",
            "...wppppw...",
            "..wpppwppw..",
            "..wppppwpw..",
            "..wppppppw..",
            "..wPppppPw..",
            "...wPPPPw...",
            "....wwww....",
            "............",
        ],
        Icon::Document => [
            "..tttttttt..",
            "..twwwwwwt..",
            "..twSSSSwt..",
            "..twwwwwwt..",
            "..twSSSwwt..",
            "..twwwwwwt..",
            "..twSSSSwt..",
            "..twwwwwwt..",
            "..twSSwwwt..",
            "..twwwwrrt..",
            "..twwwwrrt..",
            "..tttttttt..",
        ],
        Icon::Tool => [
            "............",
            "..SSSSSS....",
            ".SsswsssS...",
            ".SSSSsSSS...",
            "....Bb......",
            "....Bb......",
            "....Bb......",
            "....Bb......",
            "....Bb......",
            "....Bb......",
            "....BB......",
            "............",
        ],
        Icon::Lantern => [
            ".....SS.....",
            "....S..S....",
            "...SSSSSS...",
            "...SyyyyS...",
            "...SywwyS...",
            "...SywwyS...",
            "...SyyyyS...",
            "...SSSSSS...",
            "....SSSS....",
            "............",
            "............",
            "............",
        ],
        Icon::Tent => [
            ".....B......",
            ".....o......",
            "....ooo.....",
            "...oooRo....",
            "...ooRRoo...",
            "..oooRRooo..",
            "..ooRkkRoo..",
            ".oooRkkRooo.",
            ".ooRRkkRRoo.",
            "oooRRkkRRooo",
            "............",
            "............",
        ],
        Icon::Stall => [
            "rwrwrwrwrwrw",
            "rwrwrwrwrwrw",
            ".rwrwrwrwrw.",
            ".B........B.",
            ".B........B.",
            ".B..o.y.r.B.",
            "BBBBBBBBBBBB",
            ".BbbbbbbbbB.",
            ".BbbbbbbbbB.",
            ".BBBBBBBBBB.",
            "............",
            "............",
        ],
        Icon::Board => [
            "BBBBBBBBBBBB",
            "BttttttttttB",
            "BtSSStSStttB",
            "BttttttttttB",
            "BtSStSSSSttB",
            "BttttttttttB",
            "BBBBBBBBBBBB",
            "..B......B..",
            "..B......B..",
            "..B......B..",
            "..B......B..",
            "............",
        ],
        Icon::Stove => [
            "..SS........",
            "..SS........",
            "SSSSSSSSSSSS",
            "SssssssssssS",
            "SsSSSSSSSSsS",
            "SsSkkkkkkSsS",
            "SsSkoyyokSsS",
            "SsSkooookSsS",
            "SsSSSSSSSSsS",
            "SssssssssssS",
            "SSSSSSSSSSSS",
            ".S........S.",
        ],
        Icon::Field => [
            "..y...y...y.",
            ".yty.yty.yty",
            "..y...y...y.",
            "..g...g...g.",
            ".gg..gg..gg.",
            "..g...g...g.",
            "..g...g...g.",
            "bbbbbbbbbbbb",
            "BbBbBbBbBbBb",
            "bbbbbbbbbbbb",
            "............",
            "............",
        ],
        Icon::Dial => [
            "....SSSS....",
            "..SSssssSS..",
            ".SssuSSussS.",
            ".SssssSsssS.",
            "SsussSSssusS",
            "SssSSkkSSssS",
            "SssSSkkSSssS",
            "SsussssssusS",
            ".SsssSSsssS.",
            ".SssuSSussS.",
            "..SSssssSS..",
            "....SSSS....",
        ],
        Icon::Fish => [
            "............",
            "............",
            "............",
            "..uuuu....u.",
            ".uwwuuu..uu.",
            "uuwkuuuuuuu.",
            "uuuuuuuuuuu.",
            ".uucuuu..uu.",
            "..uuuu....u.",
            "............",
            "............",
            "............",
        ],
        Icon::Water => [
            "............",
            "............",
            "...uuuuuu...",
            ".uuuccuuuuu.",
            "uuuuuuuccuuu",
            "uuccuuuuuuuu",
            "uuuuuucuuuuu",
            ".uuuuuuuucu.",
            "...uuuuuu...",
            "............",
            "............",
            "............",
        ],
        Icon::Site => [
            "............",
            ".B........B.",
            ".BtttttttttB",
            ".B.t....t..B",
            ".B..t..t...B",
            ".B...tt....B",
            ".B..t..t...B",
            ".B.t....t..B",
            ".BtttttttttB",
            ".B........B.",
            "sSsSsSsSsSsS",
            "............",
        ],
        Icon::Bed => [
            "............",
            "............",
            "BB..........",
            "BBww........",
            "BBwwrrrrrrr.",
            "BBrrrrrrrrrr",
            "BBRRRRRRRRRR",
            "BbbbbbbbbbbB",
            "BB........BB",
            "BB........BB",
            "............",
            "............",
        ],
        Icon::Chest => [
            "............",
            "..BBBBBBBB..",
            ".BbbbbbbbbB.",
            ".BbbbbbbbbB.",
            ".yyyyyyyyyy.",
            ".BbbbyybbbB.",
            ".BbbbkybbbB.",
            ".BbbbbbbbbB.",
            ".BbbbbbbbbB.",
            ".yyyyyyyyyy.",
            "............",
            "............",
        ],
        Icon::Barrel => [
            "............",
            "...BBBBBB...",
            "..BbbbbbbB..",
            "..SSSSSSSS..",
            ".BbbbbbbbbB.",
            ".BbtbbbbbbB.",
            ".BbtbbbbbbB.",
            ".BbbbbbbbbB.",
            "..SSSSSSSS..",
            "..BbbbbbbB..",
            "...BBBBBB...",
            "............",
        ],
        Icon::Table => [
            "............",
            "............",
            "............",
            ".tttttttttt.",
            "TttttttttttT",
            "BBBBBBBBBBBB",
            ".Bb......bB.",
            ".Bb......bB.",
            ".Bb......bB.",
            ".Bb......bB.",
            ".BB......BB.",
            "............",
        ],
        Icon::Chair => [
            "............",
            "...B....B...",
            "...BbbbbB...",
            "...BbbbbB...",
            "...B....B...",
            "...BbbbbB...",
            "..tttttttt..",
            "..TTTTTTTT..",
            "..B......B..",
            "..B......B..",
            "..B......B..",
            "............",
        ],
        Icon::Bookshelf => [
            "BBBBBBBBBBBB",
            "BruypgrBuyrB",
            "BruypgrBuyrB",
            "BBBBBBBBBBBB",
            "BgruBypguruB",
            "BgruBypguruB",
            "BBBBBBBBBBBB",
            "BypgrruBgpyB",
            "BypgrruBgpyB",
            "BBBBBBBBBBBB",
            "B..........B",
            "............",
        ],
        Icon::FlowerPot => [
            "............",
            "..rr....yy..",
            ".rwrr..yoyy.",
            "..rr.g..yy..",
            "...g.g.g....",
            "....ggg.....",
            ".....g......",
            "..mmmmmmmm..",
            "..MmmmmmmM..",
            "...mmmmmm...",
            "...MmmmmM...",
            "....MMMM....",
        ],
        Icon::LampPost => [
            "....kkkk....",
            "...kyyyyk...",
            "...kywwyk...",
            "...kyyyyk...",
            "....kkkk....",
            ".....kk.....",
            ".....kk.....",
            ".....kk.....",
            ".....kk.....",
            ".....kk.....",
            "....kkkk....",
            "...kkkkkk...",
        ],
        Icon::Cauldron => [
            "............",
            "...w...w....",
            "....w...w...",
            "...w...w....",
            "SSSSSSSSSSSS",
            "SggggggggggS",
            ".SSSSSSSSSS.",
            ".SssssssssS.",
            ".SssssssssS.",
            "..SssssssS..",
            "..SS....SS..",
            "..oyo..oyo..",
        ],
        Icon::Bench => [
            "............",
            "............",
            "..SS........",
            "..SsS.......",
            "tttttttttttt",
            "TTTTTTTTTTTT",
            "BB........BB",
            "BBbbbbbbbbBB",
            "BB........BB",
            "BB........BB",
            "BB........BB",
            "............",
        ],
        Icon::Scarecrow => [
            "....oooo....",
            "...oooooo...",
            "....tttt....",
            "....tkkt....",
            "....tttt....",
            "BBBBrrrrBBBB",
            "....rrrr....",
            "....rRRr....",
            "....rrrr....",
            ".....BB.....",
            ".....BB.....",
            ".....BB.....",
        ],
        Icon::Cart => [
            "............",
            "rwrwrwrwrw..",
            "rwrwrwrwrw..",
            ".B.......B..",
            ".B.......B..",
            "BBBBBBBBBBBB",
            "BbbbbbbbbbbB",
            "BbbbbbbbbbbB",
            "BBBBBBBBBBBB",
            "..kk....kk..",
            ".kSSk..kSSk.",
            "..kk....kk..",
        ],
        Icon::Bell => [
            ".....BB.....",
            "....BBBB....",
            "....yyyy....",
            "...yywyyy...",
            "...ywyyyy...",
            "...yyyyyy...",
            "..yyyyyyyy..",
            "..yyyyyyyy..",
            ".oooooooooo.",
            ".....oo.....",
            "............",
            "............",
        ],
        Icon::Mushroom => [
            "............",
            "....rrrr....",
            "..rrwrrwrr..",
            ".rrrrrrrrrr.",
            ".rwrrrrrwrr.",
            "rrrrrrrrrrrr",
            "....eeee....",
            "....eeee....",
            "....eeee....",
            "...eeeeee...",
            "............",
            "............",
        ],
        Icon::Meat => [
            "............",
            "......mmmm..",
            ".....mmmmmm.",
            "....mmmmmmmm",
            "....mmmmmmMm",
            "....mmmmmMM.",
            "...wmmmmMM..",
            "..ww.mmMM...",
            ".ww.........",
            "www.........",
            ".w..........",
            "............",
        ],
        Icon::Cup => [
            "............",
            "....w.w.....",
            ".....w.w....",
            "............",
            "..eeeeeee...",
            "..bbbbbbbee.",
            "..eeeeeee.e.",
            "..eeeeeee.e.",
            "..eeeeeeeee.",
            "..eeeeeee...",
            "...eeeee....",
            "............",
        ],
        Icon::Bottle => [
            ".....BB.....",
            ".....tt.....",
            ".....gg.....",
            "....gggg....",
            "...gggggg...",
            "...gwgggg...",
            "...gwgggg...",
            "...gggggg...",
            "...gggggg...",
            "...GGGGGG...",
            "............",
            "............",
        ],
        Icon::Toy => [
            "............",
            "....rrrr....",
            "..rrrryyyy..",
            ".rrwrryyyyy.",
            ".rrrrryyyyy.",
            ".rrrrryyyyy.",
            ".uuuuuggggg.",
            ".uuuuuggggg.",
            ".uuuuuggggg.",
            "..uuuugggg..",
            "....uugg....",
            "............",
        ],
        Icon::Figure => [
            "............",
            ".....tt.....",
            "....tttt....",
            ".....tt.....",
            "....tttt....",
            "...tTttTt...",
            "...t.tt.t...",
            ".....tt.....",
            "....t..t....",
            "....t..t....",
            "...TTTTTT...",
            "............",
        ],
        Icon::Plot => [
            "............",
            "............",
            "..g...g...g.",
            ".ggg.ggg.ggg",
            "..g...g...g.",
            "BbBbBbBbBbBb",
            "bBbBbBbBbBbB",
            "BbBbBbBbBbBb",
            "bBbBbBbBbBbB",
            "............",
            "............",
            "............",
        ],
        Icon::Rubble => [
            "............",
            "............",
            "............",
            "....SS......",
            "...SssS.SS..",
            "..SsssSSssS.",
            ".SSsSSssssS.",
            "SssSssSsSSSS",
            "SsssssssSssS",
            "SSSSSSSSSSSS",
            "............",
            "............",
        ],
        Icon::Can => [
            "............",
            "...ssssss...",
            "..sllllllS..",
            "..SssssssS..",
            "..rrrrrrrr..",
            "..rwwyyrrr..",
            "..rwwyyrrr..",
            "..rrrrrrrr..",
            "..SssssssS..",
            "..sllllllS..",
            "...SSSSSS...",
            "............",
        ],
        Icon::Sword => [
            "..........ll",
            ".........lsl",
            "........lsl.",
            ".......lsl..",
            "......lsl...",
            ".....lsl....",
            "..y.lsl.....",
            "...ysl......",
            "...By.......",
            "..B..y......",
            ".B..........",
            "............",
        ],
        Icon::Axe => [
            "............",
            "...SSS......",
            "..SsslS.....",
            "..SsssBB....",
            "..SSSBb.....",
            ".....Bb.....",
            "....Bb......",
            "....Bb......",
            "...Bb.......",
            "...Bb.......",
            "..BB........",
            "............",
        ],
        Icon::Stump => [
            "............",
            "......SS....",
            ".....SsS....",
            "......BB....",
            "..tttttttt..",
            ".tTTttttTTt.",
            ".BttttttttB.",
            ".BbBbbbbBbB.",
            ".BbBbbbbBbB.",
            ".BbBbbbbBbB.",
            "..BBBBBBBB..",
            "............",
        ],
        Icon::Drop => [
            ".....u......",
            ".....u......",
            "....uuu.....",
            "....uuu.....",
            "...uuuuu....",
            "...ucuuu....",
            "..uucuuuu...",
            "..ucuuuuu...",
            "..uuuuuuu...",
            "...uuuuu....",
            "....uuu.....",
            "............",
        ],
        Icon::Tap => [
            "............",
            "....SSSS....",
            "......S.....",
            "..SSSSSSS...",
            ".SsssssssS..",
            ".SSSSSSSsS..",
            "........SS..",
            "........u...",
            "........u...",
            "........u...",
            "......SSSSS.",
            "......SsssS.",
        ],
        Icon::House => [
            ".....RR.....",
            "....RrrR....",
            "...RrrrrR...",
            "..RrrrrrrR..",
            ".RrrrrrrrrR.",
            "RRRRRRRRRRRR",
            ".tttttttttt.",
            ".tcctttBBtt.",
            ".tcctttBBtt.",
            ".ttttttBBtt.",
            ".ttttttBBtt.",
            "TTTTTTTTTTTT",
        ],
        Icon::Well => [
            "..BBBBBBBB..",
            ".BbbbbbbbbB.",
            "..B......B..",
            "..B..S...B..",
            "..B..S...B..",
            "..B.lll..B..",
            "SSSSSSSSSSSS",
            "SsSsSsSsSsSS",
            "SuuuuuuuuuuS",
            "SsSsSsSsSsSS",
            "SSSSSSSSSSSS",
            "............",
        ],
        Icon::Signpost => [
            "............",
            ".....BB.....",
            "tttttttttt..",
            "ttSSSSSSttt.",
            "tttttttttt..",
            ".....BB.....",
            "..tttttttttt",
            ".tttSSSSSStt",
            "..tttttttttt",
            ".....BB.....",
            ".....BB.....",
            "....BBBB....",
        ],
        Icon::Rug => [
            "............",
            "............",
            "............",
            "rrrrrrrrrrrr",
            "ryyyyyyyyyyr",
            "ryrrrnnrrryr",
            "rynnrrrrnnyr",
            "ryrrrnnrrryr",
            "ryyyyyyyyyyr",
            "rrrrrrrrrrrr",
            "............",
            "............",
        ],
        Icon::Scroll => [
            "............",
            ".tttttttttt.",
            "TtwwwwwwwwtT",
            ".twSSSSSSwt.",
            ".twwwwwwwwt.",
            ".twSSSSSwwt.",
            ".twwwwwwwwt.",
            ".twSSSSSSwt.",
            ".twwwwwwwwt.",
            "TtwwwwwwwwtT",
            ".tttttttttt.",
            "............",
        ],
        Icon::Bag => [
            "............",
            "....BBBB....",
            "...B....B...",
            "...B....B...",
            "..bbbbbbbb..",
            ".bbbbbbbbbb.",
            ".bBBBBBBBBb.",
            ".bbbbyybbbb.",
            ".bbbbbbbbbb.",
            ".bbbbbbbbbb.",
            "..bbbbbbbb..",
            "............",
        ],
        Icon::Map => [
            "............",
            ".ttTTtttTTt.",
            ".ttTTtttTTt.",
            ".tgTTtgtTTt.",
            ".ggTTgggTTg.",
            ".gGTTgggTTg.",
            ".ggTTgrgTTg.",
            ".guTTuuuTTu.",
            ".uuTTuuuTTu.",
            ".uuTTuuuTTu.",
            ".uuTTuuuTTu.",
            "............",
        ],
        Icon::People => [
            "............",
            "..BBB...yyy.",
            ".Btttt.ytttt",
            ".Bkttk.ykttk",
            "..ttt...ttt.",
            ".ccccc.rrrrr",
            "cccccc.rrrrr",
            "cccccc.rrrrr",
            "cccccc.rrrrr",
            ".pppp...pppp",
            ".pp.p...p.pp",
            "............",
        ],
        Icon::Star => [
            ".....yy.....",
            ".....yy.....",
            "....yyyy....",
            "yyyyyyyyyyyy",
            ".yyyyyyyyyy.",
            "..yyyyyyyy..",
            "...yyyyyy...",
            "...yyyyyy...",
            "..yyy..yyy..",
            "..yy....yy..",
            ".yy......yy.",
            "............",
        ],
        Icon::Flag => [
            ".B..........",
            ".Brrrrrr....",
            ".Brrrrrrrr..",
            ".Brrwrrrrrrr",
            ".Brrrrrrrr..",
            ".Brrrrrr....",
            ".B..........",
            ".B..........",
            ".B..........",
            ".B..........",
            "BBB.........",
            "............",
        ],
        Icon::Play => [
            "............",
            "..g.........",
            "..ggg.......",
            "..ggggg.....",
            "..ggggggg...",
            "..ggggggggg.",
            "..ggggggggg.",
            "..ggggggg...",
            "..ggggg.....",
            "..ggg.......",
            "..g.........",
            "............",
        ],
        Icon::Pause => [
            "............",
            "..rrr..rrr..",
            "..rrr..rrr..",
            "..rrr..rrr..",
            "..rrr..rrr..",
            "..rrr..rrr..",
            "..rrr..rrr..",
            "..rrr..rrr..",
            "..rrr..rrr..",
            "..rrr..rrr..",
            "..rrr..rrr..",
            "............",
        ],
        Icon::Spark => [
            ".......yy...",
            "......yy....",
            ".....yy.....",
            "....yy......",
            "...yyyyyyy..",
            "......yy....",
            ".....yy.....",
            "....yy......",
            "...yy.......",
            "..yy........",
            "............",
            "............",
        ],
        Icon::Hourglass => [
            ".BBBBBBBBBB.",
            "..tcccccct..",
            "..tyyyyyyt..",
            "...tyyyyt...",
            "....tyyt....",
            ".....ty.....",
            ".....tt.....",
            "....tcyt....",
            "...tccyyt...",
            "..tyyyyyyt..",
            ".BBBBBBBBBB.",
            "............",
        ],
        Icon::Disk => [
            "uuuuuuuuuu..",
            "uuwwwwwwuuu.",
            "uuwwwwwwuuuu",
            "uuwSSSSwuuuu",
            "uuwwwwwwuuuu",
            "uuuuuuuuuuuu",
            "uuSSSSSSSSuu",
            "uuSllllllSuu",
            "uuSlkkkllSuu",
            "uuSlkkkllSuu",
            "uuSSSSSSSSuu",
            "uuuuuuuuuuuu",
        ],
        Icon::Globe => [
            "....uuuu....",
            "..uuggguuu..",
            ".uugggguuuu.",
            ".uggggguuggu",
            "uugggguuuggu",
            "uuugguuugggu",
            "uuuuguuugggu",
            "uuuuuuuugguu",
            ".uuuggguuuu.",
            ".uuuggguuuu.",
            "..uuuuuuuu..",
            "....uuuu....",
        ],
        Icon::Heart => [
            "............",
            ".rrrr..rrrr.",
            "rrwrrrrrrrrr",
            "rwrrrrrrrrrr",
            "rrrrrrrrrrrr",
            "rrrrrrrrrrrr",
            ".rrrrrrrrrR.",
            "..rrrrrrRR..",
            "...rrrrRR...",
            "....rrRR....",
            ".....RR.....",
            "............",
        ],
        Icon::Crate => [
            "............",
            ".BBBBBBBBBB.",
            ".BbbbBBbbbB.",
            ".BbbbBBbbbB.",
            ".BBBBBBBBBB.",
            ".BbbbbbbbbB.",
            ".BbbbyybbbB.",
            ".BbbbbbbbbB.",
            ".BbbbbbbbbB.",
            ".BBBBBBBBBB.",
            "............",
            "............",
        ],
    }
}

fn palette(c: char) -> Option<[u8; 4]> {
    Some(match c {
        '.' => return None,
        'g' => [86, 170, 74, 255],
        'G' => [38, 104, 48, 255],
        'b' => [150, 98, 52, 255],
        'B' => [92, 58, 30, 255],
        't' => [214, 184, 132, 255],
        'T' => [176, 140, 88, 255],
        'r' => [214, 52, 58, 255],
        'R' => [140, 26, 40, 255],
        'y' => [250, 214, 70, 255],
        'o' => [236, 132, 36, 255],
        's' => [168, 172, 176, 255],
        'S' => [96, 100, 108, 255],
        'w' => [244, 244, 236, 255],
        'k' => [28, 28, 32, 255],
        'u' => [72, 140, 220, 255],
        'p' => [170, 84, 214, 255],
        'P' => [110, 46, 150, 255],
        'c' => [150, 210, 240, 255],
        'e' => [250, 236, 204, 255],
        'l' => [214, 218, 222, 255],
        'm' => [196, 98, 62, 255],
        'M' => [140, 62, 40, 255],
        'n' => [240, 150, 170, 255],
        _ => [255, 0, 255, 255],
    })
}

fn rows_to_grid(rows: &[&str], colour: impl Fn(char) -> Option<[u8; 3]>) -> Grid {
    rows.iter().map(|row| row.chars().map(&colour).collect()).collect()
}

fn image_for(icon: Icon) -> Image {
    image_from_rows(&pixels(icon))
}

/// A cartoon picture from rows of palette letters ('.' = transparent).
pub fn image_from_rows(rows: &[&str; SIZE]) -> Image {
    cartoon(&rows_to_grid(rows, |c| palette(c).map(|p| [p[0], p[1], p[2]])))
}

#[derive(Resource, Default)]
pub struct IconAtlas {
    images: HashMap<Icon, Handle<Image>>,
    solid: HashMap<Icon, Handle<Image>>,
}

/// Pictures that only stand for UI actions, not things in the world.
const UI_ONLY: [Icon; 12] = [
    Icon::Bag, Icon::Map, Icon::People, Icon::Star, Icon::Flag, Icon::Play, Icon::Pause,
    Icon::Spark, Icon::Hourglass, Icon::Disk, Icon::Globe, Icon::Heart,
];

impl IconAtlas {
    /// The flat cartoon icon (toolbar, HUD).
    pub fn get(&self, icon: Icon) -> Handle<Image> {
        self.images.get(&icon).cloned().unwrap_or_default()
    }

    /// A thing as a solid 3D model in a square picture (bag slots, held in hand).
    pub fn item(&self, icon: Icon) -> Handle<Image> {
        self.solid.get(&icon).cloned().unwrap_or_else(|| self.get(icon))
    }
}

pub fn setup_icons(mut commands: Commands, mut images: ResMut<Assets<Image>>) {
    let flat = ALL.iter().map(|&icon| (icon, images.add(image_for(icon)))).collect();
    let solid = ALL
        .iter()
        .filter(|icon| !UI_ONLY.contains(icon))
        .map(|&icon| (icon, images.add(crate::props::item_picture(icon))))
        .collect();
    commands.insert_resource(IconAtlas { images: flat, solid });
}

/// Bevy's built-in font has no Chinese glyphs: swap a system CJK font in as the default
/// font (every text uses it), so typed Chinese and Chinese replies show up.
pub fn use_cjk_font(mut fonts: ResMut<Assets<Font>>) {
    const CANDIDATES: [&str; 3] = ["C:/Windows/Fonts/Deng.ttf", "C:/Windows/Fonts/simhei.ttf", "/System/Library/Fonts/PingFang.ttc"];
    for path in CANDIDATES {
        let Ok(bytes) = std::fs::read(path) else { continue };
        if let Ok(font) = Font::try_from_bytes(bytes) {
            let _ = fonts.insert(&Handle::<Font>::default(), font);
            return;
        }
    }
}

/// The handwritten-looking font request cards are written in (KaiTi / FangSong; the default font if none).
#[derive(Resource, Clone, Default)]
pub struct CardFont(pub Handle<Font>);

pub fn load_card_font(mut commands: Commands, mut fonts: ResMut<Assets<Font>>) {
    const CANDIDATES: [&str; 5] = [
        "C:/Windows/Fonts/simkai.ttf",
        "C:/Windows/Fonts/STKAITI.TTF",
        "C:/Windows/Fonts/simfang.ttf",
        "/System/Library/Fonts/Supplemental/Songti.ttc",
        "/usr/share/fonts/truetype/arphic/ukai.ttc",
    ];
    for path in CANDIDATES {
        let Ok(bytes) = std::fs::read(path) else { continue };
        if let Ok(font) = Font::try_from_bytes(bytes) {
            commands.insert_resource(CardFont(fonts.add(font)));
            return;
        }
    }
    commands.insert_resource(CardFont::default());
}

// ---------------------------------------------------------------------------
// People: a little cartoon figure with animation frames; skin, hair and clothes from the name
// ---------------------------------------------------------------------------

/// The poses a person is drawn in. Front poses look a little to the right (flip the sprite
/// to look left); back poses are seen from behind (walking up the screen).
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Pose {
    Stand,
    StepA,
    StepB,
    ReachUp,
    Crouch,
    BackStand,
    BackStepA,
    BackStepB,
    Lying,
}

pub const POSES: [Pose; 9] = [
    Pose::Stand, Pose::StepA, Pose::StepB, Pose::ReachUp, Pose::Crouch,
    Pose::BackStand, Pose::BackStepA, Pose::BackStepB, Pose::Lying,
];

/// A person's figure in a chibi anime style: the head is half the height, with big shiny
/// eyes and bangs. Girls wear a sailor-collar top with a ribbon and a skirt, with blush;
/// boys have spiky short hair, an open jacket over a shirt and tie, and trousers.
/// 24 wide and 32 tall, drawn centred on a 32 square.
const BODY_W: usize = 24;
const BODY_H: usize = 32;
const CANVAS: usize = 32;

// Letters: h hair · H hair shade · s skin · r blush · w eye white / shine · e iris · E iris
// light · k lashes, pupils, shoes · m mouth · c top or jacket · l collar or shirt · R ribbon
// or tie · p skirt or trousers · g socks · b satchel (traders)

/// A tuft of hair sticking up (the "ahoge"), on the row above the head.
const AHOGE: &str = ".............hh.........";
/// The head, front view (rows 1..=15 of the figure), then the neck (row 16).
const HEAD: [&str; 16] = [
    "........hhhhhhhh........",
    ".....hhhhhhhhhhhhhh.....",
    "....hhhhhhhhhhhhhhhh....",
    "...hhhhhhHhhhhhHhhhhh...",
    "..hhhhhhHhhhhhhHhhhhhh..",
    "..hhhhhhhhhhhhhhhhhhhh..",
    "..hhhhsHhhhssHhhhsHhhh..",
    "..hhhssshhsssshhssshhh..",
    "..hhskkkksssssskkkkshh..",
    "..hhsewkessssssewkeshh..",
    "..hhseeeesssssseeeeshh..",
    "..hhssEEssssssssEEsshh..",
    "..hhsrrssssmmssssrrshh..",
    "...hssssssssssssssssh...",
    ".....hhsssssssssshh.....",
    "...........ss...........",
];
/// Shoulders, sailor collar and ribbon (rows 17..=20).
const CHEST: [&str; 4] = [
    "......ccllllllllcc......",
    ".....ccccllllllcccc.....",
    ".....ccccclRRlccccc.....",
    "....cccccccRRccccccc....",
];
/// Arms beside the waist (rows 21..=23), one set per way of holding them.
const ARMS_DOWN: [&str; 3] = [
    "....cc.cccccccccc.cc....",
    "....cc.cccccccccc.cc....",
    "....ss.pppppppppp.ss....",
];
/// Mid-stride: the right hand swung forward.
const ARMS_RIGHT: [&str; 3] = [
    "....cc.cccccccccc..cc...",
    ".....c.cccccccccc...cc..",
    ".....s.pppppppppp...ss..",
];
/// The other stride: the left hand forward.
const ARMS_LEFT: [&str; 3] = [
    "...cc..cccccccccc.cc....",
    "..cc...cccccccccc.c.....",
    "..ss...pppppppppp.s.....",
];
/// The waist with the arms raised (they are drawn up beside the head).
const NO_ARMS: [&str; 3] = [
    ".......cccccccccc.......",
    ".......cccccccccc.......",
    ".......pppppppppp.......",
];
/// The skirt or shorts (rows 24..=25).
const SKIRT: [&str; 2] = [
    "......pppppppppppp......",
    ".....pppppppppppppp.....",
];
/// Legs (rows 26..=31): standing, and mid-stride.
const LEGS: [&str; 6] = [
    "........ss....ss........",
    "........gg....gg........",
    "........gg....gg........",
    "........gg....gg........",
    ".......kkk....kkk.......",
    ".......kkk....kkk.......",
];
const STRIDE: [&str; 6] = [
    "........ss....ss........",
    ".......gg......gg.......",
    "......gg........gg......",
    "......gg........gg......",
    ".....kkk........kkk.....",
    ".....kkk........kkk.....",
];
/// Knees bent, hands out in front: picking up, putting down, working at something.
const CROUCH_ARMS: &str = "....cccccccccccccccccss.";
const CROUCH_LEGS: [&str; 6] = [
    "......ss........ss......",
    ".....gg..........gg.....",
    ".....gg..........gg.....",
    "......gg........gg......",
    "......kkk......kkk......",
    "......kkk......kkk......",
];
/// A boy's spiky hair sticking up above the head.
const SPIKES: &str = "......h....hh....hh.....";
/// A boy's head: spiky short hair with pointed bangs, eyes a little narrower, no blush.
const BOY_HEAD: [&str; 16] = [
    "......hhhhhhhhhhhh......",
    ".....hhhhhhhhhhhhhh.....",
    "....hhhhhhhhhhhhhhhh....",
    "...hhhhhhHhhhhhHhhhhh...",
    "..hhhhhhHhhhhhhHhhhhhh..",
    "..hhhhhhhhhhhhhhhhhhhh..",
    "..hhhhhHhhhhHhhhhhHhhh..",
    "..hhhshhhhsshhhhshhhhh..",
    "..hhskkkksssssskkkkshh..",
    "..hhsewkessssssewkeshh..",
    "..hhseeeesssssseeeeshh..",
    "..hhsssssssssssssssshh..",
    "..hhsssssssmmssssssshh..",
    "...hssssssssssssssssh...",
    "......ssssssssssss......",
    "...........ss...........",
];
/// An open jacket over a shirt and tie (rows 17..=20).
const BOY_CHEST: [&str; 4] = [
    "......cccllllllccc......",
    ".....cccccllllccccc.....",
    ".....ccccclRRlccccc.....",
    "....cccccclRRlcccccc....",
];
/// Hips in trousers (rows 24..=25).
const HIPS: [&str; 2] = [
    ".......pppppppppp.......",
    ".......pppppppppp.......",
];
const BOY_LEGS: [&str; 6] = [
    ".......pppp..pppp.......",
    ".......ppp....ppp.......",
    ".......ppp....ppp.......",
    ".......ppp....ppp.......",
    ".......kkk....kkk.......",
    ".......kkkk...kkkk......",
];
const BOY_STRIDE: [&str; 6] = [
    ".......pppp..pppp.......",
    "......ppp......ppp......",
    "......ppp......ppp......",
    ".....ppp........ppp.....",
    ".....kkk........kkk.....",
    ".....kkkk.......kkkk....",
];
const BOY_CROUCH_LEGS: [&str; 6] = [
    "......pppp....pppp......",
    ".....ppp........ppp.....",
    ".....ppp........ppp.....",
    "......ppp......ppp......",
    "......kkk......kkk......",
    "......kkkk.....kkkk.....",
];
/// Traders carry a satchel on the hip (row, column of the figure).
const SATCHEL: [(usize, usize); 6] = [(22, 15), (22, 16), (23, 15), (23, 16), (24, 15), (24, 16)];

/// How the hair is worn, beyond the bob every head has.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Hairdo {
    Bob,
    Long,
    TwinTails,
}

/// What a person looks like apart from the pose.
#[derive(Clone, Copy, Debug)]
struct Style {
    boy: bool,
    hairdo: Hairdo,
    ahoge: bool,
}

fn style_for(name: &str) -> Style {
    let h = name_hash(name);
    let boy = (h >> 23) & 1 == 1;
    let hairdo = match (h >> 16) % 4 {
        _ if boy => Hairdo::Bob,
        0 | 1 => Hairdo::Bob,
        2 => Hairdo::Long,
        _ => Hairdo::TwinTails,
    };
    Style { boy, hairdo, ahoge: (h >> 21) % 3 == 0 }
}

const SKINS: [[u8; 3]; 4] = [[255, 228, 208], [250, 212, 184], [228, 180, 142], [172, 114, 82]];
const HAIRS: [[u8; 3]; 9] = [
    [245, 150, 185], [105, 165, 235], [215, 218, 232], [48, 46, 72], [140, 86, 52],
    [250, 214, 115], [205, 62, 76], [170, 130, 218], [115, 200, 172],
];
const EYES: [[u8; 3]; 6] = [[55, 115, 220], [60, 165, 105], [200, 55, 70], [145, 85, 200], [220, 145, 45], [40, 165, 190]];
const SHIRTS: [[u8; 3]; 8] = [
    [235, 105, 120], [110, 185, 125], [240, 190, 90], [165, 125, 215],
    [95, 175, 195], [240, 150, 190], [245, 245, 240], [80, 95, 150],
];
const BOTTOMS: [[u8; 3]; 4] = [[52, 62, 112], [150, 52, 64], [62, 62, 74], [112, 82, 56]];
const RIBBONS: [[u8; 3]; 3] = [[222, 48, 70], [242, 200, 60], [60, 92, 182]];
const SOCKS: [[u8; 3]; 2] = [[246, 246, 246], [42, 42, 58]];
const JACKETS: [[u8; 3]; 8] = [
    [44, 48, 78], [34, 32, 40], [156, 134, 92], [124, 42, 56],
    [62, 104, 74], [122, 126, 138], [236, 236, 230], [70, 122, 192],
];
const TROUSERS: [[u8; 3]; 4] = [[42, 44, 62], [62, 62, 72], [96, 84, 70], [48, 58, 90]];
const PLAYER_SHIRT: [u8; 3] = [64, 184, 255];

fn name_hash(name: &str) -> u32 {
    name.bytes().fold(2166136261u32, |h, b| (h ^ b as u32).wrapping_mul(16777619))
}

fn mix(a: [u8; 3], b: [u8; 3], t: f32) -> [u8; 3] {
    [0, 1, 2].map(|i| (a[i] as f32 + (b[i] as f32 - a[i] as f32) * t).round() as u8)
}

/// Rows of the figure in one pose (BODY_W wide, BODY_H tall), before centring.
fn figure_rows(pose: Pose, style: Style) -> Vec<String> {
    let top = if style.boy { SPIKES } else if style.ahoge { AHOGE } else { "........................" };
    let (head, chest) = if style.boy { (&BOY_HEAD, &BOY_CHEST) } else { (&HEAD, &CHEST) };
    let (hips, legs, stride, crouch_legs) =
        if style.boy { (&HIPS, &BOY_LEGS, &BOY_STRIDE, &BOY_CROUCH_LEGS) } else { (&SKIRT, &LEGS, &STRIDE, &CROUCH_LEGS) };
    let mut rows: Vec<String> = Vec::with_capacity(BODY_H);
    let mut push = |rs: &[&str]| rows.extend(rs.iter().map(|r| r.to_string()));
    let crouch = pose == Pose::Crouch;
    if crouch {
        push(&["........................"; 3]);
    }
    push(&[top]);
    push(head);
    if crouch {
        push(&chest[..3]);
        push(&[CROUCH_ARMS]);
        push(hips);
        push(crouch_legs);
    } else {
        push(chest);
        push(match pose {
            Pose::StepA | Pose::BackStepA => &ARMS_RIGHT,
            Pose::StepB | Pose::BackStepB => &ARMS_LEFT,
            Pose::ReachUp => &NO_ARMS,
            _ => &ARMS_DOWN,
        });
        push(hips);
        push(if matches!(pose, Pose::StepA | Pose::StepB | Pose::BackStepA | Pose::BackStepB) { stride } else { legs });
    }
    let mut grid: Vec<Vec<char>> = rows.iter().map(|r| r.chars().collect()).collect();
    let head_top = if crouch { 4 } else { 1 };
    let paint = |grid: &mut Vec<Vec<char>>, y: usize, x: usize, c: char, over: bool| {
        if y < BODY_H && x < BODY_W && (over || grid[y][x] == '.') {
            grid[y][x] = c;
        }
    };
    // Hair beyond the bob: long locks down past the shoulders, or a bunch on each side.
    match style.hairdo {
        Hairdo::Bob => {}
        Hairdo::Long => {
            for y in head_top + 12..head_top + 22 {
                for x in [3, 4, 19, 20] {
                    paint(&mut grid, y, x, 'h', false);
                }
            }
        }
        Hairdo::TwinTails => {
            for y in head_top + 3..head_top + 14 {
                let spread = if y < head_top + 5 || y > head_top + 11 { 1 } else { 2 };
                for d in 0..spread {
                    paint(&mut grid, y, 1 - d, 'h', false);
                    paint(&mut grid, y, 22 + d, 'h', false);
                }
            }
        }
    }
    if pose == Pose::ReachUp {
        for y in 7..=18 {
            let c = if y <= 8 { 's' } else { 'c' };
            for x in [0, 1, 22, 23] {
                paint(&mut grid, y, x, c, true);
            }
        }
        for x in [2, 3, 4, 19, 20, 21] {
            paint(&mut grid, 18, x, 'c', true);
        }
        // With the arms up the chest narrows straight down to the waist: the wider rows that
        // join the hanging arms would stick out under the armpits.
        for (y, xs) in [(19, &[5, 18][..]), (20, &[4, 5, 6, 17, 18, 19][..])] {
            for &x in xs {
                grid[y][x] = '.';
            }
        }
    }
    grid.into_iter().map(|r| r.into_iter().collect()).collect()
}

/// Seen from behind: the face is hair, the collar is the top, and long hair falls down the back.
fn from_behind(rows: &[String], style: Style) -> Vec<String> {
    rows.iter()
        .enumerate()
        .map(|(y, row)| {
            row.chars()
                .enumerate()
                .map(|(x, c)| match c {
                    's' | 'w' | 'e' | 'E' | 'k' | 'r' | 'm' | 'H' if y <= 15 => 'h',
                    'c' | 'l' | 'R' if style.hairdo == Hairdo::Long && (16..=22).contains(&y) && (7..=16).contains(&x) => 'h',
                    'l' | 'R' => 'c',
                    _ => c,
                })
                .collect()
        })
        .collect()
}

/// Lying down (asleep, fallen): the standing figure turned on its side, head to the left,
/// resting on the bottom of the canvas.
fn lying(rows: &[String]) -> Vec<String> {
    let grid: Vec<Vec<char>> = rows.iter().map(|r| r.chars().collect()).collect();
    // A quarter turn: BODY_W rows of BODY_H columns.
    let turned: Vec<String> = (0..BODY_W).map(|r| (0..BODY_H).map(|c| grid[c][BODY_W - 1 - r]).collect()).collect();
    let last = turned.iter().rposition(|r| r.chars().any(|c| c != '.')).unwrap_or(BODY_W - 1);
    let mut out = vec![".".repeat(CANVAS); CANVAS - 1 - last];
    out.extend(turned.into_iter().take(last + 1));
    out
}

/// Centre a figure's rows on the square canvas.
fn centred(rows: Vec<String>) -> Vec<String> {
    let side = (CANVAS - BODY_W) / 2;
    rows.into_iter().map(|r| format!("{}{}{}", ".".repeat(side), r, ".".repeat(side))).collect()
}

fn pose_rows(pose: Pose, style: Style) -> Vec<String> {
    match pose {
        Pose::BackStand | Pose::BackStepA | Pose::BackStepB => centred(from_behind(&figure_rows(pose, style), style)),
        Pose::Lying => lying(&figure_rows(Pose::Stand, style)),
        _ => centred(figure_rows(pose, style)),
    }
}

fn person_grid(name: &str, trader: bool, player: bool, pose: Pose) -> Grid {
    let h = name_hash(name);
    let skin = SKINS[(h % 4) as usize];
    let hair = HAIRS[((h >> 3) % 9) as usize];
    let style = style_for(name);
    let shirt = match (player, style.boy) {
        (true, _) => PLAYER_SHIRT,
        (false, true) => JACKETS[((h >> 7) % 8) as usize],
        (false, false) => SHIRTS[((h >> 7) % 8) as usize],
    };
    let bottoms = if style.boy { TROUSERS[((h >> 11) % 4) as usize] } else { BOTTOMS[((h >> 11) % 4) as usize] };
    let eye = EYES[((h >> 13) % 6) as usize];
    let ribbon = RIBBONS[((h >> 18) % 3) as usize];
    let socks = SOCKS[((h >> 20) % 2) as usize];
    let satchel = trader && !matches!(pose, Pose::Lying);
    // A white top gets a navy collar so it still shows.
    let collar = if shirt[0] > 230 && shirt[1] > 230 { [60, 80, 140] } else { [248, 246, 240] };
    let side = (CANVAS - BODY_W) / 2;
    let top = if pose == Pose::Crouch { 3 } else { 0 };
    pose_rows(pose, style)
        .iter()
        .enumerate()
        .map(|(y, row)| {
            row.chars()
                .enumerate()
                .map(|(x, c)| {
                    let on_hip = satchel && x >= side && y >= top && SATCHEL.contains(&(y - top, x - side));
                    let c = if on_hip && c != '.' { 'b' } else { c };
                    match c {
                        'h' => Some(hair),
                        'H' => Some(mix(hair, [30, 20, 40], 0.3)),
                        's' => Some(skin),
                        'r' => Some(mix(skin, [255, 120, 140], 0.45)),
                        'w' => Some([255, 255, 255]),
                        'e' => Some(eye),
                        'E' => Some(mix(eye, [255, 255, 255], 0.45)),
                        'k' => Some([38, 26, 42]),
                        'm' => Some([190, 70, 82]),
                        'c' => Some(shirt),
                        'l' => Some(collar),
                        'R' => Some(ribbon),
                        'p' => Some(bottoms),
                        'g' => Some(socks),
                        'b' => Some([120, 78, 40]),
                        _ => None,
                    }
                })
                .collect()
        })
        .collect()
}

/// The figure for one person in one pose (same name -> same look).
pub fn person_image(name: &str, trader: bool, player: bool, pose: Pose) -> Image {
    cartoon(&person_grid(name, trader, player, pose))
}

/// Every pose of one person.
#[derive(Clone, Default)]
pub struct PersonLook {
    frames: HashMap<Pose, Handle<Image>>,
}

impl PersonLook {
    pub fn get(&self, pose: Pose) -> Handle<Image> {
        self.frames.get(&pose).cloned().unwrap_or_default()
    }
}

/// One set of figures per person, made the first time they are drawn.
#[derive(Resource, Default)]
pub struct PersonIcons {
    looks: HashMap<(String, bool, bool), PersonLook>,
}

impl PersonIcons {
    pub fn look(&mut self, name: &str, trader: bool, player: bool, images: &mut Assets<Image>) -> PersonLook {
        self.looks
            .entry((name.to_string(), trader, player))
            .or_insert_with(|| PersonLook {
                frames: POSES.iter().map(|&p| (p, images.add(person_image(name, trader, player, p)))).collect(),
            })
            .clone()
    }
}

/// Fallen people are drawn grey.
pub fn person_tint(alive: bool) -> Color {
    if alive { Color::WHITE } else { Color::srgb(0.35, 0.35, 0.38) }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn thing(name: &str, kind: &str) -> Thing {
        Thing { name: name.into(), item_kind: kind.into(), ..Default::default() }
    }

    #[test]
    fn people_look_different_but_always_the_same() {
        let a = person_image("Ash", false, false, Pose::Stand);
        let b = person_image("Sage", false, false, Pose::Stand);
        assert_eq!(a.data, person_image("Ash", false, false, Pose::Stand).data, "same name, same look");
        assert_ne!(a.data, b.data, "different people look different");
        assert_ne!(a.data, person_image("Ash", true, false, Pose::Stand).data, "traders carry a satchel");
        for pose in POSES {
            let rows = pose_rows(pose, style_for("Ash"));
            assert_eq!(rows.len(), CANVAS, "{pose:?}");
            assert!(rows.iter().all(|r| r.chars().count() == CANVAS), "{pose:?}: {rows:?}");
        }
        assert_ne!(a.data, person_image("Ash", false, false, Pose::StepA).data, "walking moves the legs");
    }

    #[test]
    fn lying_down_rests_on_the_ground_head_to_the_left() {
        for (boy, hairdo) in [(false, Hairdo::Bob), (false, Hairdo::Long), (false, Hairdo::TwinTails), (true, Hairdo::Bob)] {
            let style = Style { boy, hairdo, ahoge: true };
            let rows = lying(&figure_rows(Pose::Stand, style));
            assert!(rows[CANVAS - 1].chars().any(|c| c != '.'), "on the bottom row: {rows:?}");
            let hair_col = rows.iter().filter_map(|r| r.find('h')).min().unwrap();
            assert!(hair_col <= 3, "head on the left: {rows:?}");
            let back = from_behind(&figure_rows(Pose::BackStand, style), style);
            assert!(back[..16].iter().all(|r| !r.contains(['k', 'e', 'w'])), "no face from behind: {back:?}");
            let up = figure_rows(Pose::ReachUp, style);
            let width = |y: usize| up[y].trim_matches('.').len();
            assert!(width(19) >= width(20) && width(20) >= width(21), "no bump under the arms: {up:?}");
            for pose in POSES {
                let rows = figure_rows(pose, style);
                assert_eq!(rows.len(), BODY_H, "{pose:?}");
                assert!(rows.iter().all(|r| r.chars().count() == BODY_W), "{pose:?}: {rows:?}");
            }
        }
    }

    #[test]
    fn bag_food_gets_food_icons() {
        assert_eq!(icon_for_text("CabbageSoup1 food cabbage_soup"), Icon::Bowl);
        assert_eq!(icon_for_text("Cabbage1 produce cabbage"), Icon::Veg);
        assert_eq!(icon_for_text("Pie2 food pumpkin_pie"), Icon::Bread);
        assert_eq!(icon_for_text("TurnipSeed1 seed turnip_seed"), Icon::Herb);
        assert_eq!(icon_for_text("DoorKey"), Icon::Key);
    }

    #[test]
    fn every_icon_is_a_full_grid_of_known_colours() {
        for icon in ALL {
            for row in pixels(icon) {
                assert_eq!(row.chars().count(), SIZE, "{icon:?}: {row}");
                assert!(row.chars().all(|c| c == '.' || palette(c) != Some([255, 0, 255, 255])), "{icon:?}: {row}");
            }
        }
    }

    #[test]
    fn things_get_the_icon_their_name_suggests() {
        assert_eq!(icon_for(&thing("DoorKey", "key")), Icon::Key);
        assert_eq!(icon_for(&thing("VaultDoor", "door")), Icon::Door);
        assert_eq!(icon_for(&thing("StoneDial", "puzzle")), Icon::Dial);
        assert_eq!(icon_for(&thing("OakTree", "tree")), Icon::Tree);
        assert_eq!(icon_for(&thing("Woodlot", "source")), Icon::Tree);
        assert_eq!(icon_for(&thing("Wood1", "")), Icon::Wood);
        assert_eq!(icon_for(&thing("Campfire", "")), Icon::Fire);
        assert_eq!(icon_for(&thing("HealingSalve", "consumable")), Icon::Potion);
        assert_eq!(icon_for(&thing("RedHerb", "herb")), Icon::Herb);
        assert_eq!(icon_for(&thing("Mystery", "")), Icon::Crate);
    }
}

#[cfg(test)]
mod people_sheet {
    use super::*;

    /// Lay RGBA tiles out in rows on a grey card and write it as a PPM file.
    fn write_sheet(path: &str, tiles: &[(usize, usize, Vec<u8>)], cols: usize) {
        let tw = tiles.iter().map(|t| t.0).max().unwrap();
        let th = tiles.iter().map(|t| t.1).max().unwrap();
        let rows = tiles.len().div_ceil(cols);
        let (w, h) = (tw * cols, th * rows);
        let mut out = vec![200u8; w * h * 3];
        for (k, (iw, ih, d)) in tiles.iter().enumerate() {
            let (ox, oy) = ((k % cols) * tw, (k / cols) * th);
            for y in 0..*ih {
                for x in 0..*iw {
                    let a = d[(y * iw + x) * 4 + 3] as u32;
                    for c in 0..3 {
                        let v = d[(y * iw + x) * 4 + c] as u32;
                        out[((oy + y) * w + ox + x) * 3 + c] = ((v * a + 200 * (255 - a)) / 255) as u8;
                    }
                }
            }
        }
        let mut file = format!("P6 {w} {h} 255\n").into_bytes();
        file.extend(out);
        std::fs::write(path, file).unwrap();
    }

    /// `AITOWN_PEOPLE_SHEET=<file.ppm> cargo test dump_people_sheet -- --ignored` draws people
    /// in every pose (one person a row), and next to it `<file>_items.ppm` every item icon:
    /// the flat icon, then the bag-slot picture.
    #[test]
    #[ignore]
    fn dump_people_sheet() {
        let path = std::env::var("AITOWN_PEOPLE_SHEET").unwrap();
        let names = ["Ash", "Sage", "Marta", "Bram", "Lio", "Wren", "Ivy", "Hero"];
        let mut tiles = Vec::new();
        for (i, n) in names.iter().enumerate() {
            for pose in POSES {
                tiles.push(crate::cartoon::cartoon_pixels(&person_grid(n, i == 3, i == 0, pose)));
            }
        }
        write_sheet(&path, &tiles, POSES.len());
        let mut items = Vec::new();
        for &icon in ALL.iter() {
            let flat = image_for(icon);
            items.push((flat.width() as usize, flat.height() as usize, flat.data.unwrap()));
            if !UI_ONLY.contains(&icon) {
                let solid = crate::props::item_picture(icon);
                items.push((solid.width() as usize, solid.height() as usize, solid.data.unwrap()));
            }
        }
        write_sheet(&path.replace(".ppm", "_items.ppm"), &items, 12);
    }
}
