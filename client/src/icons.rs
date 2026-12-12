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

/// Rows of a person's figure (12 wide, 20 tall: slim and tall); drawn centred on a square.
const BODY_W: usize = 12;
const BODY_H: usize = 20;
const CANVAS: usize = 20;
type Rows = [&'static str; BODY_H];

const LEGS: [&str; 8] = [
    "...pppppp...",
    "...pp..pp...",
    "...pp..pp...",
    "...pp..pp...",
    "...pp..pp...",
    "...pp..pp...",
    "...kk..kk...",
    "..kkk..kkk..",
];
const STRIDE: [&str; 8] = [
    "...pppppp...",
    "...pp..pp...",
    "..pp....pp..",
    "..pp....pp..",
    ".pp......pp.",
    ".pp......pp.",
    ".kk......kk.",
    "kkk......kkk",
];

/// h hair · s skin · k eyes / shoes · c shirt · p trousers · b satchel (traders)
const STAND: Rows = [
    "....hhhh....",
    "...hhhhhh...",
    "...hssssh...",
    "...sskssk...",
    "....ssss....",
    ".....ss.....",
    "..cccccccc..",
    "..cccccccc..",
    "..sccccccs..",
    "..sccccccs..",
    "..sccccccs..",
    "..spppppps..",
    LEGS[0], LEGS[1], LEGS[2], LEGS[3], LEGS[4], LEGS[5], LEGS[6], LEGS[7],
];
/// Mid-stride: legs apart, the right hand swung forward.
const STEP_A: Rows = [
    "....hhhh....",
    "...hhhhhh...",
    "...hssssh...",
    "...sskssk...",
    "....ssss....",
    ".....ss.....",
    "..cccccccc..",
    "..cccccccc..",
    "..sccccccs..",
    "..sccccccs..",
    "..scccccc.s.",
    "..spppppp...",
    STRIDE[0], STRIDE[1], STRIDE[2], STRIDE[3], STRIDE[4], STRIDE[5], STRIDE[6], STRIDE[7],
];
/// The other stride: the left hand forward.
const STEP_B: Rows = [
    "....hhhh....",
    "...hhhhhh...",
    "...hssssh...",
    "...sskssk...",
    "....ssss....",
    ".....ss.....",
    "..cccccccc..",
    "..cccccccc..",
    "..sccccccs..",
    "..sccccccs..",
    ".s.ccccccs..",
    "...pppppps..",
    STRIDE[0], STRIDE[1], STRIDE[2], STRIDE[3], STRIDE[4], STRIDE[5], STRIDE[6], STRIDE[7],
];
/// Both arms up: lifting, reaching, swinging a tool.
const REACH_UP: Rows = [
    "....hhhh....",
    ".s.hhhhhh.s.",
    ".s.hssssh.s.",
    ".s.sskssk.s.",
    "..s.ssss.s..",
    "..s..ss..s..",
    "..cccccccc..",
    "..cccccccc..",
    "...cccccc...",
    "...cccccc...",
    "...cccccc...",
    "...pppppp...",
    LEGS[0], LEGS[1], LEGS[2], LEGS[3], LEGS[4], LEGS[5], LEGS[6], LEGS[7],
];
/// Knees bent, hands out in front: picking up, putting down, working at something.
const CROUCH: Rows = [
    "............",
    "............",
    "............",
    "....hhhh....",
    "...hhhhhh...",
    "...hssssh...",
    "...sskssk...",
    "....ssss....",
    "..cccccccc..",
    "..cccccccc..",
    "..cccccccc..",
    "..cccccccsss",
    "..pppppppp..",
    "..pppppppp..",
    ".pp......pp.",
    ".pp......pp.",
    "..pp....pp..",
    "..pp....pp..",
    "..kk....kk..",
    ".kkk....kkk.",
];
/// Traders carry a satchel on the hip (row, column of the figure).
const SATCHEL: [(usize, usize); 4] = [(10, 8), (10, 9), (11, 8), (11, 9)];

const SKINS: [[u8; 3]; 4] = [[241, 194, 155], [224, 172, 125], [198, 134, 92], [141, 85, 54]];
const HAIRS: [[u8; 3]; 6] = [[40, 30, 25], [110, 70, 35], [205, 165, 85], [150, 55, 30], [125, 125, 130], [30, 30, 45]];
const SHIRTS: [[u8; 3]; 8] = [
    [196, 62, 62], [70, 150, 80], [210, 150, 50], [140, 80, 170],
    [60, 140, 150], [190, 100, 140], [120, 110, 70], [200, 200, 190],
];
const TROUSERS: [[u8; 3]; 3] = [[60, 60, 90], [85, 62, 40], [55, 72, 52]];
const PLAYER_SHIRT: [u8; 3] = [64, 184, 255];

fn name_hash(name: &str) -> u32 {
    name.bytes().fold(2166136261u32, |h, b| (h ^ b as u32).wrapping_mul(16777619))
}

/// Seen from behind: the face is hair.
fn from_behind(rows: &Rows) -> Vec<String> {
    rows.iter()
        .enumerate()
        .map(|(y, row)| {
            row.chars()
                .enumerate()
                .map(|(x, c)| if (2..=3).contains(&y) && (3..=8).contains(&x) && (c == 's' || c == 'k') { 'h' } else { c })
                .collect()
        })
        .collect()
}

/// Lying down (asleep, fallen): the standing figure turned on its side, head to the left,
/// resting on the bottom of the canvas.
fn lying(rows: &Rows) -> Vec<String> {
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

fn pose_rows(pose: Pose) -> Vec<String> {
    let own = |rows: &Rows| rows.iter().map(|r| r.to_string()).collect::<Vec<_>>();
    match pose {
        Pose::Stand => centred(own(&STAND)),
        Pose::StepA => centred(own(&STEP_A)),
        Pose::StepB => centred(own(&STEP_B)),
        Pose::ReachUp => centred(own(&REACH_UP)),
        Pose::Crouch => centred(own(&CROUCH)),
        Pose::BackStand => centred(from_behind(&STAND)),
        Pose::BackStepA => centred(from_behind(&STEP_A)),
        Pose::BackStepB => centred(from_behind(&STEP_B)),
        Pose::Lying => lying(&STAND),
    }
}

fn person_grid(name: &str, trader: bool, player: bool, pose: Pose) -> Grid {
    let h = name_hash(name);
    let skin = SKINS[(h % 4) as usize];
    let hair = HAIRS[((h >> 3) % 6) as usize];
    let shirt = if player { PLAYER_SHIRT } else { SHIRTS[((h >> 7) % 8) as usize] };
    let trousers = TROUSERS[((h >> 11) % 3) as usize];
    let satchel = trader && !matches!(pose, Pose::Lying);
    let side = (CANVAS - BODY_W) / 2;
    pose_rows(pose)
        .iter()
        .enumerate()
        .map(|(y, row)| {
            row.chars()
                .enumerate()
                .map(|(x, c)| {
                    let c = if satchel && x >= side && SATCHEL.contains(&(y, x - side)) { 'b' } else { c };
                    match c {
                        'h' => Some(hair),
                        's' => Some(skin),
                        'k' => Some([25, 22, 28]),
                        'c' => Some(shirt),
                        'p' => Some(trousers),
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
            let rows = pose_rows(pose);
            assert_eq!(rows.len(), CANVAS, "{pose:?}");
            assert!(rows.iter().all(|r| r.chars().count() == CANVAS), "{pose:?}: {rows:?}");
        }
        assert_ne!(a.data, person_image("Ash", false, false, Pose::StepA).data, "walking moves the legs");
    }

    #[test]
    fn lying_down_rests_on_the_ground_head_to_the_left() {
        let rows = lying(&STAND);
        assert!(rows[CANVAS - 1].chars().any(|c| c != '.'), "on the bottom row: {rows:?}");
        let hair_col = rows.iter().filter_map(|r| r.find('h')).min().unwrap();
        assert!(hair_col <= 3, "head on the left: {rows:?}");
        let back = from_behind(&STAND);
        assert!(!back[3].contains('k'), "no eyes from behind");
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
