"""生成 worlds/triad_streets.json：古惑仔争街的大地图 + 街头经济。用法：python scripts/make_triad_streets.py ."""

import json
import sys
from pathlib import Path

S = 3  # 地图格距

LOCATIONS = [
    ("TempleStreet", "The night market spine: hawker lamps, fortune tellers, crowds until 2 a.m. Every side wants it.", "hub,market,social", (0, 0), (24, 13)),
    ("FishMarket", "Wet market of tanks and ice. Big Ma's curry fish ball cart steams at the corner.", "market,food", (-1, 0), (20, 12)),
    ("Wharf", "Godowns and cranes. Ho's wholesale crates come off the boats here every day.", "work,trade", (-2, 0), (22, 12)),
    ("FerryPier", "The night ferry lands newcomers with cardboard suitcases and nowhere to sleep.", "arrival", (-2, 1), (16, 10)),
    ("Tenements", "Six storeys of subdivided flats, washing on bamboo poles. Dragon Leung owns the building.", "home", (-1, 1), (20, 12)),
    ("Rooftops", "A rooftop shrine and mahjong table above the tenements: the Silver Dragons' hall.", "hideout", (-1, 2), (16, 10)),
    ("NoodleAlley", "A narrow lane of plastic stools around Mrs Lau's noodle stall.", "food,social", (0, 1), (18, 10)),
    ("TeaHouseRow", "Uncle Wing's cha chaan teng and its neighbours: milk tea, newspapers, gossip.", "food,social", (1, 1), (20, 12)),
    ("NeonStrip", "Karaoke signs and the Lucky Bar. Money, beer and trouble after dark.", "nightlife,social", (1, 0), (22, 12)),
    ("MahjongHall", "Auntie Fong's mahjong parlour; the clack of tiles never stops.", "nightlife", (2, 0), (18, 10)),
    ("BackAlley", "Bins, steam vents and blind corners where arguments get settled.", "danger", (2, 1), (16, 10)),
    ("GarageYard", "A car-repair yard behind roll-down shutters: the Black Tigers' den.", "hideout", (2, 2), (20, 12)),
    ("TinHauTemple", "Incense coils and the sea goddess's altar. Nobody fights in front of her — usually.", "temple,neutral", (0, 2), (18, 10)),
    ("PoliceStation", "A tired district station with one sergeant who knows everyone.", "police", (1, 2), (18, 10)),
    ("HerbalLane", "Dried roots and bitter brews. Mr Chow patches up whoever limps in.", "medicine", (1, 3), (16, 10)),
    ("BuildingSite", "Scaffolding for a new tower nobody owns yet. Day labour, no questions.", "work", (0, 3), (20, 12)),
]
EDGES = [
    ("Wharf", "FishMarket"), ("Wharf", "FerryPier"), ("FerryPier", "Tenements"), ("FishMarket", "TempleStreet"),
    ("FishMarket", "Tenements"), ("TempleStreet", "NeonStrip"), ("TempleStreet", "NoodleAlley"),
    ("NeonStrip", "MahjongHall"), ("NeonStrip", "TeaHouseRow"), ("MahjongHall", "BackAlley"),
    ("Tenements", "NoodleAlley"), ("NoodleAlley", "TeaHouseRow"), ("TeaHouseRow", "BackAlley"),
    ("Tenements", "Rooftops"), ("NoodleAlley", "TinHauTemple"), ("TeaHouseRow", "PoliceStation"),
    ("BackAlley", "GarageYard"), ("TinHauTemple", "PoliceStation"), ("PoliceStation", "HerbalLane"),
    ("GarageYard", "HerbalLane"), ("TinHauTemple", "BuildingSite"), ("BuildingSite", "HerbalLane"),
]


# ---------------------------------------------------------------------------
# 手画街区地图（worlds/*.json 的 "terrain" 段；地点之间连不连通由地图决定）
#
#   x 向右、y 向下，88 × 47 格。西边是海港：码头（Wharf）和渡轮码头（FerryPier，有一条栈桥伸进海里）。
#   两条东西向大街把城区切成方正的街区：
#     北街  TempleStreet（西）+ NeonStrip（东）
#     南街  NoodleAlley（西，另有一条小巷向北通到大街）+ TeaHouseRow（东）
#   街区里是有墙有门的楼：天后庙、麻雀馆、夜总会、卡拉 OK、唐楼（楼顶是银龙的天台）、差馆、
#   当铺、士多、酒楼；BackAlley 是夹在差馆和车房之间的后巷，GarageYard 是黑虎围着铁闸的车房，
#   BuildingSite 是围起来的地盘，HerbalLane 是南边的凉茶药材巷。
# ---------------------------------------------------------------------------

MAP_W, MAP_H = 88, 47

LEGEND = {
    "W": "Wharf", "P": "FerryPier", "F": "FishMarket", "T": "TempleStreet", "N": "NeonStrip",
    "A": "NoodleAlley", "R": "TeaHouseRow", "B": "BackAlley", "G": "GarageYard", "H": "HerbalLane",
    "S": "BuildingSite",
    "t": "Tenements", "r": "Rooftops", "m": "MahjongHall", "h": "TinHauTemple", "p": "PoliceStation",
    "c": "GoldenPhoenixClub", "k": "KaraokeLounge", "w": "PawnShop", "s": "CornerStore", "j": "JadeBanquetHall",
    # 唐楼里一户一户的家
    "l": "LauFlat", "n": "WingFlat", "o": "ChoiFlat", "f": "FongFlat", "a": "MaFlat", "i": "FaiFlat", "y": "YanFlat",
    # 有门面的工作地方
    "e": "TeaHouse", "b": "LuckyBar", "g": "HerbalShop", "d": "DockOffice", "x": "TigerDen",
}
# 室内地点 → 楼所在的那块室外地
INDOOR = {
    "Tenements": "NoodleAlley", "Rooftops": "NoodleAlley", "MahjongHall": "NeonStrip", "TinHauTemple": "TempleStreet",
    "PoliceStation": "TempleStreet", "GoldenPhoenixClub": "NeonStrip", "KaraokeLounge": "NeonStrip",
    "PawnShop": "TeaHouseRow", "CornerStore": "TeaHouseRow", "JadeBanquetHall": "TeaHouseRow",
    "LauFlat": "NoodleAlley", "WingFlat": "NoodleAlley", "ChoiFlat": "NoodleAlley", "FongFlat": "NoodleAlley",
    "MaFlat": "NoodleAlley", "FaiFlat": "NoodleAlley", "YanFlat": "NoodleAlley",
    "TeaHouse": "TeaHouseRow", "LuckyBar": "NeonStrip", "HerbalShop": "HerbalLane", "DockOffice": "Wharf",
    "TigerDen": "GarageYard",
}

# 地图上新加的地方（地点表 LOCATIONS 之外的）：名字, 描述, 标签
VENUES = [
    ("GoldenPhoenixClub", "The Golden Phoenix nightclub: red lanterns, a live band and private booths upstairs. Tiger Sze drinks here for free.", "nightlife,social"),
    ("KaraokeLounge", "Lucky Star Karaoke: little rooms with sticky microphones; whoever pays for the room hears all the gossip.", "nightlife,social"),
    ("PawnShop", "Wo Hing pawn shop behind an iron grille: watches, jade and IOUs, no questions asked.", "trade,shop"),
    ("CornerStore", "A cramped corner store: cigarettes, soda, phone cards and credit for regulars.", "shop,social"),
    ("JadeBanquetHall", "The Jade Banquet Hall, where weddings, funerals and peace talks all get the same roast pig.", "food,social"),
    ("TeaHouse", "Uncle Wing's Golden Tea House: marble tables, milk tea in thick cups, the racing pages and every rumour on the street.", "food,social,work"),
    ("LuckyBar", "Miss Choi's Lucky Bar: a long counter, a jukebox, and a back booth where the Tigers drink on credit.", "nightlife,social,work"),
    ("HerbalShop", "Mr Chow's herbal shop: drawers of dried roots, a clay pot always simmering, and a cot in the back room where he sleeps.", "medicine,work,home"),
    ("DockOffice", "Ho's office at the head of the wharf: a desk of ledgers, a kettle, and a camp bed for nights the boats run late.", "work,home"),
    ("TigerDen", "The Black Tigers' workshop inside the garage yard: car lifts, a heavy bag, mattresses on the oil-stained floor.", "hideout,home"),
    ("LauFlat", "Mrs Lau's two rooms on the second floor: a shrine to her husband, Ah Kit's bunk, the smell of stock bones.", "home"),
    ("WingFlat", "Uncle Wing's tidy flat: framed photographs of the tea house in 1962 and a locked drawer.", "home"),
    ("ChoiFlat", "Miss Choi's flat: silk curtains, too many shoes, and a window she keeps shut.", "home"),
    ("FongFlat", "Auntie Fong's flat: lucky charms on every door frame and a radio always on.", "home"),
    ("MaFlat", "Big Ma's cubicle flat: a bed, a hotplate and the cart's spare wheel.", "home"),
    ("FaiFlat", "The cramped room Ah Fai shares with his little sister; her school books on the only table.", "home"),
    ("YanFlat", "A bed-space cubicle Ah Yan rents by the month; a photo of her mother taped to the wall.", "home"),
]


def draw_map():
    grid = [[" "] * MAP_W for _ in range(MAP_H)]
    decor = [[" "] * MAP_W for _ in range(MAP_H)]

    def rect(x0, y0, x1, y1, ch, d=None):
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                grid[y][x] = ch
                if d is not None:
                    decor[y][x] = d

    def building(x0, y0, x1, y1, ch, doors):
        """墙围起来的楼 / 房间，里面是 ch；doors 是墙上的门洞。"""
        rect(x0, y0, x1, y1, "#")
        rect(x0 + 1, y0 + 1, x1 - 1, y1 - 1, ch)
        for x, y in doors:
            grid[y][x] = "+"

    def fenced(x0, y0, x1, y1, ch, gates, d=None):
        rect(x0, y0, x1, y1, "%")
        rect(x0 + 1, y0 + 1, x1 - 1, y1 - 1, ch, d)
        for x, y in gates:
            grid[y][x] = "+"

    rect(0, 0, 9, MAP_H - 1, "~")                      # 海港
    rect(10, 0, 21, 23, "W", "p")                      # 码头（木板）
    building(12, 2, 19, 8, "d", [(15, 8)])             # 何老板的码头办公室（也睡这儿）
    rect(10, 24, 21, MAP_H - 1, "P", "p")              # 渡轮码头
    rect(3, 29, 9, 32, "P", "p")                       # 伸进海里的栈桥
    rect(22, 0, 37, 12, "F", "c")                      # 街市（石板地）
    for x in range(24, 37, 3):
        for y in (2, 5, 8):
            decor[y][x] = "s"                          # 档口

    # 北街
    rect(22, 13, 53, 16, "T", "c")
    rect(54, 13, MAP_W - 1, 16, "N", "c")
    building(38, 0, 53, 12, "h", [(45, 12)])                                   # 天后庙
    building(54, 0, 66, 12, "m", [(60, 12)])                                   # 麻雀馆
    building(66, 0, 79, 12, "c", [(72, 12)])                                   # 夜总会
    building(79, 0, MAP_W - 1, 12, "k", [(83, 12)])                            # 卡拉 OK

    # 唐楼：中间一条楼梯走廊（Tenements），两边一户户的家；左上角是银龙的天台
    building(22, 17, 37, 32, "t", [(30, 17), (30, 32), (22, 28)])
    building(22, 17, 29, 23, "r", [(29, 20)])                                  # 天台（楼梯上去）
    building(32, 17, 37, 21, "n", [(32, 19)])                                  # 荣叔的家
    building(32, 21, 37, 25, "o", [(32, 23)])                                  # 蔡小姐的家
    building(32, 25, 37, 29, "f", [(32, 27)])                                  # 芳姐的家
    building(32, 29, 37, 32, "a", [(32, 30)])                                  # 大妈的板间房
    building(22, 23, 26, 27, "i", [(24, 27)])                                  # 阿辉和妹妹
    building(26, 23, 29, 27, "y", [(27, 27)])                                  # 阿欣的床位
    building(22, 29, 29, 32, "l", [(26, 29)])                                  # 刘太和阿杰
    for y in (18, 19, 20, 21, 22):
        grid[y][30] = grid[y][31] = "t"                                        # 走廊（天台墙边）

    rect(38, 17, 40, 32, "A", "c")                                             # 小巷：北街 ↔ 南街
    building(41, 17, 53, 32, "p", [(47, 17), (47, 32)])                        # 差馆
    rect(54, 17, 57, 32, "B", "g")                                             # 后巷
    building(58, 17, 65, 24, "b", [(61, 17)])                                  # 幸运酒吧（门开向霓虹街）
    building(58, 24, 65, 32, "e", [(61, 32)])                                  # 金记茶楼（门开向茶楼街）
    fenced(65, 17, MAP_W - 1, 32, "G", [(76, 32)], d="g")                      # 黑虎车房（铁闸开向茶楼街）
    building(75, 19, 85, 26, "x", [(80, 26)])                                  # 车房里的工场（黑虎住这儿）

    # 南街
    rect(22, 33, 53, 35, "A", "c")
    rect(54, 33, MAP_W - 1, 35, "R", "c")
    for x in range(68, MAP_W - 1, 6):
        decor[34][x] = "s"                                                     # 茶楼街的摊位

    # 南边的街区
    fenced(22, 36, 37, MAP_H - 1, "S", [(30, 36)], d="g")                      # 地盘
    rect(38, 36, 53, MAP_H - 1, "H", "=")                                      # 药材巷
    building(38, 39, 47, MAP_H - 1, "g", [(43, 39)])                           # 周记药材铺（后面住人）
    building(54, 36, 65, MAP_H - 1, "w", [(59, 36)])                           # 当铺
    building(65, 36, 76, MAP_H - 1, "s", [(70, 36)])                           # 士多
    building(76, 36, MAP_W - 1, MAP_H - 1, "j", [(81, 36)])                    # 酒楼

    return ["".join(r) for r in grid], ["".join(r) for r in decor]


def map_links(rows):
    """地图上实际连通的地点对（和 riverford 一样，用地形算）。"""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "actions"))
    from terrain_gen import from_ascii, links_present

    terrain = from_ascii(rows, LEGEND, INDOOR.keys(), INDOOR)
    return sorted(tuple(sorted(p)) for p in links_present(terrain))

# 生意：名字, 原型, 地点, 老板, 每日保护费, 描述
SHOPS = [
    ("LauNoodleStall", "noodle_stall", "NoodleAlley", "MrsLau", 2, "Mrs Lau's noodle stall. One dollar a bowl of wonton noodles."),
    ("MaFishballCart", "fishball_cart", "FishMarket", "BigMa", 2, "Big Ma's curry fish ball cart. One dollar a stick."),
    ("GoldenTeaHouse", "tea_house", "TeaHouse", "UncleWing", 3, "Uncle Wing's Golden Tea House. Milk tea and a bun for a dollar."),
    ("LuckyBarCounter", "bar_counter", "LuckyBar", "MissChoi", 4, "Miss Choi's Lucky Bar. A dollar a bottle."),
    ("FongMahjongParlour", "bar_counter", "MahjongHall", "AuntieFong", 4, "Auntie Fong's mahjong parlour; a dollar buys a drink and a seat at the tables."),
    ("ChowHerbalShop", "herbal_counter", "HerbalShop", "MrChow", 2, "Mr Chow's herbal shop. A dollar for a brew that mends bruises."),
    ("HoWholesale", "wholesale", "Wharf", "DockerHo", 4, "Ho's wholesale crates. A dollar buys a crate of supplies for any shop."),
]


def slot(start, end, loc, activity, **kw):
    """日程一段；action="work" 的是班次：到了岗位就一直做到这段结束（只有急事才打断）。"""
    s = {"start": start, "end": end, "location": loc, "activity": activity, "goal": "Go to location"}
    s.update(kw)
    return s


def eat(start, loc, shop, what="eat", kind="food"):
    """付钱给摊档 → 拿到吃的 / 喝的 → 吃掉。钱进摊主口袋。"""
    return [
        {"start": start, "end": start + 0.5, "location": loc, "activity": f"buy {what} at {shop}",
         "goal": "Use item on", "target_entity": shop, "item_kind": "cash", "once": True, "social": True},
        {"start": start + 0.5, "end": start + 1, "location": loc, "activity": what,
         "goal": "Use item", "item_kind": kind, "once": True, "social": True},
    ]


def collect(start, end, loc):
    return {"start": start, "end": end, "location": loc, "activity": "collect protection money",
            "action": "collect_dues", "once": True}


def sleep(start, end, loc):
    return {"start": start, "end": end, "location": loc, "activity": "sleep", "action": "sleep"}


P = []


def person(name, loc, role, personality, background, goal, values, mood, speech, *, routine, cash,
           works_at=None, power=10, trust=0, policy="share_gossip", desire="", fear="", secret="", bonds=None):
    P.append({
        "name": name, "located_at": loc, "role": role, "personality": personality, "background": background,
        "goal": goal, "values": values, "mood": mood, "hp": 100, "power_level": power, "speech_style": speech,
        "secret_policy": policy, "trust_toward_player": trust, "works_at": works_at,
        "desire": desire, "fear": fear, "secret": secret, "bonds": bonds or {},
        "routine": routine, "_cash": cash,
    })


person("AhLok", "FerryPier", "player", "hungry, quick, stubborn",
       "Came over on the night ferry with four dollars and a cousin's address that turned out to be a pawnshop.",
       "Find a place on these streets before the money runs out", "survival,loyalty", "wary", "quick and cheeky",
       routine=None, cash=4, policy="open")

person("DragonLeung", "Rooftops", "npc", "patient, charming, ruthless when crossed",
       "Built the Silver Dragons from three boys and a borrowed cleaver; now owns the Tenements and half the lane.",
       "Take back TeaHouseRow before the Tigers dig in", "brotherhood,face,order", "calm", "soft-spoken, never repeats himself",
       routine=[sleep(2, 10, "Rooftops"), slot(10, 11, "Rooftops", "morning tea at the shrine"),
                *eat(11, "NoodleAlley", "LauNoodleStall", "a bowl of noodles"),
                slot(12, 18, "Rooftops", "hold court with his brothers", social=True, action="work"),
                *eat(18, "FishMarket", "MaFishballCart", "fish balls"),
                slot(19, 2, "Rooftops", "count the night's money and plan", social=True)],
       cash=14, power=14, policy="guarded",
       desire="To leave the district to someone strong enough to keep it — and retire to a flat with a sea view.",
       fear="Dying the way his own big brother did: alone in an alley, forgotten by the next week.",
       secret="His doctor told him his heart will not last five more years; he has told no one, not even Bones.",
       bonds={"Bones": "his oldest brother-in-arms; they burned incense together at Tin Hau thirty years ago",
              "AhKit": "sees a successor in him, and a weakness: the boy loves his mother more than the gang",
              "TigerSze": "they were boxing-gym friends once, before the garage fire"})
person("Bones", "Rooftops", "npc", "silent, loyal, frightening",
       "Thirty years with the Dragons; his younger brother was cut in BackAlley two winters ago.",
       "Keep the Dragons' streets paying", "loyalty,revenge", "grim", "few words, all of them final",
       routine=[sleep(0, 9, "Rooftops"), slot(9, 11, "Tenements", "walk the building and be seen", social=True),
                *eat(11, "FishMarket", "MaFishballCart", "fish balls"), collect(12, 13, "FishMarket"),
                slot(13, 18, "Rooftops", "guard the hall", action="work"), collect(18, 19, "NoodleAlley"),
                *eat(19, "NoodleAlley", "LauNoodleStall", "noodles"),
                slot(20, 24, "TempleStreet", "watch the night market", social=True)],
       cash=4, power=16, policy="guarded",
       desire="To see the man who cut his brother on his knees.",
       fear="That Leung will choose peace with the Tigers and call it wisdom.",
       secret="He was in BackAlley the night the Tigers' garage burned, and he has never said why.",
       bonds={"DragonLeung": "would die for him, and has nearly done so twice",
              "MadDogWai": "the Tiger he believes held the knife that cut his brother"})
person("AhKit", "LauFlat", "npc", "proud, restless, softer than he lets on",
       "Grew up on Mrs Lau's noodles and joined the Dragons at sixteen to make sure nobody pushed her around.",
       "Prove to Leung he can run a street of his own", "family,face", "restless", "street slang, loud when nervous",
       routine=[slot(7, 8, "LauFlat", "wake up at his mother's flat"),
                slot(8, 9, "NoodleAlley", "help his mother set up the stall", social=True),
                *eat(9, "NoodleAlley", "LauNoodleStall", "breakfast noodles"), collect(10, 11, "NoodleAlley"),
                collect(11, 12, "FishMarket"), slot(12, 17, "Rooftops", "hang around the hall", social=True),
                collect(17, 18, "TeaHouse"), *eat(18, "TeaHouse", "GoldenTeaHouse", "milk tea and a bun"),
                *eat(19, "LuckyBar", "LuckyBarCounter", "a beer", kind="drink"), slot(20, 23, "LuckyBar", "drink and show his face", social=True),
                sleep(23, 7, "LauFlat")],
       cash=3, power=11, trust=2,
       desire="To be the big brother of NoodleAlley, so his mother never pays anyone but him.",
       fear="That his mother will see what he really does on his rounds.",
       secret="He collects protection from his own mother, and pays her back in secret from his wages.",
       bonds={"MrsLau": "his mother; everything he does is supposed to be for her",
              "AhFai": "best friend since primary school, now a Black Tiger; they still share cigarettes on the pier",
              "DragonLeung": "the father he chose; he would do anything for a nod from him"})

person("TigerSze", "TigerDen", "npc", "loud, generous, quick to violence",
       "A former boxer who turned a repair yard into the Black Tigers' den; still blames the Dragons for the fire.",
       "Push the Dragons out of TeaHouseRow and NoodleAlley", "strength,revenge,generosity", "restless", "booming, laughs before he hits",
       routine=[sleep(2, 10, "TigerDen"), slot(10, 11, "TigerDen", "train with the heavy bag"),
                *eat(11, "TeaHouse", "GoldenTeaHouse", "milk tea"),
                slot(12, 18, "GarageYard", "hold court", social=True, action="work"),
                *eat(18, "MahjongHall", "FongMahjongParlour", "a drink at the tables"),
                slot(19, 22, "MahjongHall", "play mahjong for high stakes", social=True),
                slot(22, 2, "GoldenPhoenixClub", "own the night at the Golden Phoenix", social=True)],
       cash=14, power=15, policy="guarded",
       desire="To rebuild the garage that burned, bigger, with his name over the gate.",
       fear="Looking weak in front of his boys.",
       secret="The fire started from his own wiring; he blamed the Dragons because his boys needed an enemy.",
       bonds={"DragonLeung": "the old friend he turned into an enemy with a lie",
              "MadDogWai": "his attack dog; he worries he cannot hold the leash much longer",
              "AhFai": "a cousin's son he promised to keep alive"})
person("MadDogWai", "TigerDen", "npc", "reckless, funny, cruel when drunk",
       "Earned his name biting a man's ear off in a dispute over a parking space.",
       "Make the Dragons pay for every dollar on TeaHouseRow", "fear,reputation", "wired", "fast, swearing, grinning",
       routine=[sleep(0, 10, "TigerDen"), slot(10, 12, "BackAlley", "hang around the alley", social=True),
                collect(12, 13, "LuckyBar"), *eat(13, "LuckyBar", "LuckyBarCounter", "a beer", kind="drink"),
                slot(14, 17, "BackAlley", "look for trouble", social=True), collect(17, 18, "TeaHouse"),
                collect(18, 19, "NoodleAlley"), *eat(19, "NoodleAlley", "LauNoodleStall", "noodles"),
                slot(20, 24, "KaraokeLounge", "sing badly with the boys", social=True)],
       cash=3, power=14, trust=-1, policy="lie",
       desire="To be feared on every street in the district, not just this one.",
       fear="Ending up like his father: a nobody who swept the ferry deck.",
       secret="He did not cut Bones' brother; he took the credit because it made people afraid of him.",
       bonds={"Bones": "enjoys being hated by him",
              "TigerSze": "the only man he listens to — mostly"})
person("AhFai", "FaiFlat", "npc", "anxious, kind, easily led",
       "Joined the Black Tigers because his cousin's family owed Sze; still lives in Leung's building.",
       "Earn enough to get his little sister into a proper school", "family,friendship", "uneasy", "polite, stammers when lying",
       routine=[slot(8, 9, "FaiFlat", "get his sister off to school"), *eat(9, "FishMarket", "MaFishballCart", "fish balls"),
                slot(10, 12, "BuildingSite", "carry bricks for day wages", action="work"), collect(12, 13, "MahjongHall"),
                slot(13, 18, "GarageYard", "run errands for the Tigers", social=True),
                *eat(18, "TeaHouse", "GoldenTeaHouse", "milk tea"),
                slot(19, 22, "FerryPier", "smoke on the pier", social=True), sleep(22, 8, "FaiFlat")],
       cash=2, power=8, trust=3,
       desire="To get out of the life before it gets him or his sister.",
       fear="Being told to hurt Ah Kit.",
       secret="He warns Ah Kit whenever the Tigers plan to move on NoodleAlley.",
       bonds={"AhKit": "best friend since primary school; the one person he trusts on the other side",
              "TigerSze": "owes him for his family's debt, and hates it"})

person("MrsLau", "LauFlat", "npc", "tough, warm, sharp-tongued",
       "Has sold noodles in the same lane for twenty-two years and buried a husband who owed the wrong people.",
       "Keep the stall open and her son alive", "family,hard work", "tired", "scolding and affectionate in the same breath",
       routine=[slot(6, 7, "LauFlat", "wake before dawn and boil the stock"), slot(7, 14, "NoodleAlley", "cook noodles", social=True, action="work"),
                *eat(14, "TeaHouse", "GoldenTeaHouse", "milk tea"), slot(15, 21, "NoodleAlley", "cook noodles", social=True, action="work"),
                slot(21, 22, "TinHauTemple", "light incense for her son", social=True), sleep(22, 6, "LauFlat")],
       cash=6, works_at="NoodleAlley", power=6, trust=3,
       desire="To see Ah Kit married, with a job she can tell the neighbours about.",
       fear="A phone call at night about her son.",
       secret="She knows exactly what Ah Kit does on his rounds, and pretends not to, because the truth would end them.",
       bonds={"AhKit": "her only son; she cooks his noodles first every morning",
              "UncleWing": "the old friend who lent her the money for the stall after her husband died"})
person("UncleWing", "WingFlat", "npc", "dignified, cautious, stubborn",
       "Runs the Golden Tea House his father opened; chairman of the street merchants for eleven years.",
       "Unite the merchants so no gang can squeeze them one by one", "dignity,community", "worried", "formal, old-fashioned",
       routine=[slot(6, 12, "TeaHouse", "open the tea house", social=True, action="work"), *eat(12, "NoodleAlley", "LauNoodleStall", "noodles"),
                slot(13, 20, "TeaHouse", "run the tea house", social=True, action="work"),
                slot(20, 21, "TinHauTemple", "pray for the street", social=True), sleep(21, 6, "WingFlat")],
       cash=8, works_at="TeaHouse", power=6, trust=2, policy="guarded",
       desire="To hand the tea house to his granddaughter without a single debt to any gang.",
       fear="That the merchants will break and each pay alone.",
       secret="He has written down every dollar paid to both gangs for three years, in a ledger under the till.",
       bonds={"MrsLau": "like a sister; he still worries about her boy",
              "SergeantTam": "an old classmate he no longer trusts"})
person("MissChoi", "ChoiFlat", "npc", "glamorous, calculating, lonely",
       "Bought the Lucky Bar with money nobody asks about; the Tigers drink free, so she pays more.",
       "Keep the bar full and both gangs drinking", "independence,money", "guarded", "flirtatious, never gives a straight answer",
       routine=[sleep(4, 12, "ChoiFlat"), *eat(12, "FishMarket", "MaFishballCart", "fish balls"),
                slot(13, 4, "LuckyBar", "run the Lucky Bar", social=True, action="work")],
       cash=10, works_at="LuckyBar", power=7, policy="lie",
       desire="To own the whole NeonStrip and answer to nobody.",
       fear="Going back to being nobody's girl from the ferry.",
       secret="She sells what she hears in the bar to Sergeant Tam.",
       bonds={"TigerSze": "his tab is three months unpaid, and she smiles about it",
              "SergeantTam": "her buyer for secrets; neither of them likes the arrangement"})
person("AuntieFong", "FongFlat", "npc", "nosy, superstitious, generous",
       "Has run the mahjong parlour since the old days; knows every gambler's debts.",
       "Keep the tables clacking", "luck,gossip", "cheerful", "chatty, full of proverbs",
       routine=[*eat(8, "TeaHouse", "GoldenTeaHouse", "breakfast tea"),
                slot(9, 23, "MahjongHall", "run the parlour", social=True, action="work"), sleep(23, 8, "FongFlat")],
       cash=8, works_at="MahjongHall", power=5, trust=3,
       desire="To win the district raffle once before she dies.",
       fear="Bad luck: a broken mirror, a crow, a Tiger with a cleaver.",
       secret="She lets Ah Fai lose on purpose and keeps his debts off the books.",
       bonds={"AhFai": "a good boy in a bad crowd; she slips him buns",
              "MrsLau": "rivals at gossip, friends at funerals"})
person("MrChow", "HerbalShop", "npc", "gentle, curious, morally flexible",
       "A failed medical student who treats knife wounds without asking questions.",
       "Keep the shop open and patients alive, whoever they are", "healing,neutrality", "calm", "slow, precise, a little dry",
       routine=[slot(6, 7, "TinHauTemple", "morning walk to the temple"), slot(7, 12, "HerbalShop", "brew remedies", social=True, action="work"),
                *eat(12, "TeaHouse", "GoldenTeaHouse", "milk tea"), slot(13, 20, "HerbalShop", "see patients", social=True, action="work"),
                sleep(20, 6, "HerbalShop")],
       cash=6, works_at="HerbalShop", power=5, trust=3, policy="open",
       desire="To be called 'doctor' again by someone who means it.",
       fear="Treating a wound he cannot close.",
       secret="He stitched up the man who cut Bones' brother — and it was not Mad Dog Wai.",
       bonds={"SergeantTam": "the sergeant brings him the ones the hospital would ask about"})
person("BigMa", "MaFlat", "npc", "loud, cheerful, fearless",
       "Pushes her fish ball cart through the wet market at dawn; the Tigers smashed it last winter.",
       "Earn enough to buy a real shopfront", "hard work,neighbourliness", "cheerful", "loud, teasing",
       routine=[slot(6, 19, "FishMarket", "sell fish balls", social=True, action="work"), *eat(19, "NoodleAlley", "LauNoodleStall", "noodles"),
                sleep(20, 6, "MaFlat")],
       cash=5, works_at="FishMarket", power=7, trust=4, policy="open",
       desire="A shopfront with her name painted in gold.",
       fear="The sound of a cart tipping over.",
       secret="She still has the cleaver one of the Tigers dropped that night, wrapped in newspaper.",
       bonds={"MadDogWai": "the one who tipped her cart; she spits when he passes",
              "MrsLau": "fellow hawker; they share ice and complaints"})
person("DockerHo", "DockOffice", "npc", "practical, greedy, fair in his own way",
       "Moves every crate that feeds the district's stalls; pays both gangs and complains to neither.",
       "Keep the boats unloading and the prices up", "money,reliability", "busy", "brusque, counts while talking",
       routine=[slot(6, 18, "Wharf", "run the wholesale crates", social=True, action="work"), *eat(18, "FishMarket", "MaFishballCart", "fish balls"),
                *eat(19, "LuckyBar", "LuckyBarCounter", "a beer", kind="drink"), slot(20, 21, "LuckyBar", "talk prices over a beer", social=True),
                sleep(21, 6, "DockOffice")],
       cash=12, works_at="Wharf", power=9, policy="guarded",
       desire="To own a boat of his own instead of renting space on other men's.",
       fear="A strike, a storm, or a gang war that stops the boats.",
       secret="He smuggles for whichever gang pays more, and right now that is neither.",
       bonds={"AhYan": "his porter; he pays her less than she is worth and knows it"})
person("AhYan", "YanFlat", "npc", "strong, quiet, observant",
       "Carries crates at the wharf for a dollar a day; sends half of it home on the ferry.",
       "Save enough to bring her mother over", "family,hard work", "tired", "short, plain words",
       routine=[*eat(6, "FishMarket", "MaFishballCart", "fish balls"), slot(7, 17, "Wharf", "carry crates", social=True, action="work"),
                slot(17, 18, "BuildingSite", "pick up extra day work", action="work"), *eat(18, "NoodleAlley", "LauNoodleStall", "noodles"),
                slot(19, 22, "TempleStreet", "walk the night market", social=True), sleep(22, 6, "YanFlat")],
       cash=2, works_at="Wharf", power=9, trust=3,
       desire="To bring her mother over on the ferry before winter.",
       fear="Being sent back.",
       secret="She has seen what Ho's crates carry at night.",
       bonds={"DockerHo": "her boss; fair enough, never generous",
              "AhFai": "they talk on the pier at night; she is the only one who knows he wants out"})
person("SergeantTam", "PoliceStation", "npc", "weary, shrewd, compromised",
       "Twenty years on the district; knows which fights to stop and which to look away from.",
       "Keep the bodies off the streets until his pension", "order,survival", "tired", "dry, cynical, kind by accident",
       routine=[*eat(7, "TeaHouse", "GoldenTeaHouse", "milk tea"), slot(8, 12, "PoliceStation", "paperwork", action="work"),
                slot(12, 13, "NoodleAlley", "patrol the lane", social=True), slot(13, 14, "TempleStreet", "patrol the market", social=True),
                slot(14, 15, "NeonStrip", "patrol the strip", social=True), slot(15, 18, "PoliceStation", "paperwork", action="work"),
                *eat(18, "FishMarket", "MaFishballCart", "fish balls"), slot(19, 21, "TempleStreet", "night patrol", social=True),
                sleep(21, 7, "PoliceStation")],
       cash=8, works_at="PoliceStation", power=12, policy="guarded",
       desire="Three more years, then a pension and a fishing rod.",
       fear="A war he cannot look away from.",
       secret="He takes a red packet from both gangs every month and keeps the peace by selling it.",
       bonds={"UncleWing": "an old classmate who no longer looks him in the eye",
              "MissChoi": "she sells him secrets; he protects her bar"})

ALL_NPCS = [p["name"] for p in P if p["role"] != "player"]


def M(n, role, l):
    return {"name": n, "role": role, "loyalty": l}


def R(w, stance, reason):
    return {"with": w, "stance": stance, "reason": reason}


def T(i, why):
    return {"id": i, "why": why}


FACTIONS = [
    dict(name="SamShui", kind="town", scale="large", description="The district: everyone who lives, sells or fights between the wharf and the temple.",
         goal="Keep the night market open and the trouble off the main street", join_policy="open", join_standing=0,
         members=[M(n, "resident", 6) for n in ALL_NPCS], territory={"TinHauTemple": 4, "TempleStreet": 3},
         traits=[T("welcoming", "the ferry lands someone new every night, and the district has always taken them in")]),
    dict(name="SilverDragons", kind="gang", scale="small",
         description="An old triad of sworn brothers on the rooftops above the tenements.",
         goal="Hold NoodleAlley and the Tenements; take back TeaHouseRow", wage=1,
         join_policy="trial", join_standing=2,
         trial={"item": "cash", "text": "Hand Dragon Leung a red packet with your own money in it, and bow."},
         members=[M("DragonLeung", "boss", 9), M("Bones", "enforcer", 9), M("AhKit", "runner", 6)],
         territory={"Rooftops": 7, "Tenements": 5, "NoodleAlley": 4, "FishMarket": 3, "TeaHouseRow": 2,
                    "PawnShop": 4, "CornerStore": 2, "KaraokeLounge": 2, "TeaHouse": 2},
         relations=[R("BlackTigers", "hostile", "the garage fire, and the night Bones' brother was cut in BackAlley")],
         traits=[T("zealous", "sworn brothers who burned incense together at Tin Hau"),
                 T("expansionist", "Leung wants the whole district secured before his heart gives out")]),
    dict(name="BlackTigers", kind="gang", scale="small",
         description="A younger, louder gang out of a car-repair yard, built on boxing gyms and grudges.",
         goal="Drive the Dragons out of TeaHouseRow and NoodleAlley", wage=1,
         join_policy="trial", join_standing=2,
         trial={"item": "beer", "text": "Bring Tiger Sze a cold beer and drink it with him in front of the boys."},
         members=[M("TigerSze", "boss", 9), M("MadDogWai", "enforcer", 8), M("AhFai", "runner", 4)],
         territory={"GarageYard": 7, "BackAlley": 5, "NeonStrip": 4, "MahjongHall": 4, "TeaHouseRow": 3, "NoodleAlley": 2,
                    "GoldenPhoenixClub": 6, "KaraokeLounge": 3, "TigerDen": 8, "LuckyBar": 4, "TeaHouse": 3},
         traits=[T("militant", "Sze came up through the boxing gyms and settles everything with fists"),
                 T("vengeful", "they still blame the Dragons for the garage fire")]),
    dict(name="DistrictPolice", kind="authority", scale="medium",
         description="One tired sergeant and a station that closes at nine.",
         goal="Keep the peace, or at least keep it quiet", join_policy="closed",
         members=[M("SergeantTam", "sergeant", 7)], territory={"PoliceStation": 8, "HerbalLane": 3, "HerbalShop": 3},
         relations=[R("SilverDragons", "rival", "Leung's lawyer had Tam's best case thrown out"),
                    R("BlackTigers", "rival", "Sze's boys broke a constable's arm last year")],
         traits=[T("secretive", "Tam takes red packets from both gangs and tells no one")]),
    dict(name="StreetMerchants", kind="guild", scale="medium", parent="SamShui",
         description="The hawkers and shopkeepers who pay everybody and are owed by nobody.",
         goal="Stop paying two gangs for the same street", join_policy="sponsor", join_standing=3,
         members=[M("UncleWing", "chairman", 8), M("MrsLau", "member", 7), M("BigMa", "member", 7),
                  M("AuntieFong", "member", 6), M("MrChow", "member", 5), M("MissChoi", "member", 4), M("DockerHo", "member", 5)],
         territory={"TempleStreet": 4, "CornerStore": 3, "JadeBanquetHall": 4},
         relations=[R("BlackTigers", "rival", "the Tigers smashed Big Ma's cart last winter"),
                    R("DistrictPolice", "friendly", "the sergeant at least eats at their stalls")],
         traits=[T("mercantile", "they hold together by trading favours and credit"),
                 T("pacifist", "Uncle Wing has buried enough young men from this street")]),
    dict(name="DockCrew", kind="crew", scale="small", parent="SamShui",
         description="Ho's porters at the wharf: a dollar a day, paid at sunset.",
         goal="Keep the crates moving", join_policy="sponsor", join_standing=2, wage=1,
         members=[M("DockerHo", "boss", 8), M("AhYan", "porter", 6)], territory={"Wharf": 5, "DockOffice": 6},
         relations=[R("StreetMerchants", "friendly", "every stall depends on Ho's crates")]),
    dict(name="LauFamily", kind="family", scale="small", join_policy="closed",
         description="Mrs Lau and her son, in a two-room flat in Leung's building.",
         goal="Stay together", members=[M("MrsLau", "mother", 10), M("AhKit", "son", 8)], territory={}),
]

SOCIAL = [
    ("AhKit", "FRIENDS_WITH", "AhFai"), ("MrsLau", "FAMILY_OF", "AhKit"), ("Bones", "RIVALS_WITH", "MadDogWai"),
    ("UncleWing", "FRIENDS_WITH", "MrsLau"), ("AhYan", "FRIENDS_WITH", "AhFai"), ("DragonLeung", "KNOWS", "TigerSze"),
    ("BigMa", "FRIENDS_WITH", "MrsLau"), ("AuntieFong", "LIKES", "AhFai"),
] + [(n, "KNOWS", m) for n in ("SergeantTam", "UncleWing") for m in ALL_NPCS if m not in (n,)]

FACTS = [
    dict(name="TamsRedPackets", text="Sergeant Tam takes a red packet from both gangs every month to look the other way.",
         secret_level=3, known_by=["SergeantTam", "DragonLeung", "TigerSze"], faction="DistrictPolice"),
    dict(name="WingsLedger", text="Uncle Wing keeps a ledger of every dollar the merchants have paid both gangs for three years.",
         secret_level=2, known_by=["UncleWing", "MrsLau"], faction="StreetMerchants"),
    dict(name="GarageWiring", text="The Black Tigers' garage fire started from bad wiring, not from the Dragons.",
         secret_level=3, known_by=["TigerSze"], faction="BlackTigers"),
    dict(name="LeungsHeart", text="Dragon Leung's heart is failing; he is looking for a successor.",
         secret_level=3, known_by=["DragonLeung"], faction="SilverDragons"),
    dict(name="HowProtectionWorks", text="Whoever holds a street collects protection from its shops every day; three days behind and they smash the place.",
         secret_level=0, known_by=ALL_NPCS + ["AhLok"]),
    dict(name="WharfWork", text="Ho at the wharf pays porters a dollar a day; the DockCrew takes anyone Ah Yan vouches for.",
         secret_level=0, known_by=["DockerHo", "AhYan", "BigMa", "AhLok"]),
]
RUMORS = [
    dict(name="WaiCutBones", text="Everyone says Mad Dog Wai cut Bones' brother in BackAlley.", about="", believed_by=["Bones", "BigMa", "AhKit"]),
    dict(name="NewcomersOnFerry", text="People say a crew from upriver is coming in on the night ferry, looking for a street of their own.",
         about="", believed_by=["DockerHo", "AhYan", "AuntieFong"]),
]


# ---------------------------------------------------------------------------
# 一局：三夜（agent/street_arc.py 执行）。阿乐带着四块钱下渡轮：每天要吃、晚上要有地方睡；
# 几条活路各讨好一些人、得罪另一些人；两条故事线从第一天就在走（大妈的欠债、阿杰和阿辉）；
# 第三晚两帮在茶楼街对峙，玩家选边或者找出路；结局看三天里做过的事。
# 时间：{"day": 2, "hour": 22} = 第 2 天晚上十点（一天 = 300 模拟秒，第 1 天从早上 6 点开始）。
# ---------------------------------------------------------------------------

def at(day, hour):
    return {"day": day, "hour": hour}


def opt(oid, label, effects=(), *, log="", requires=None, hint="", **extra):
    o = {"id": oid, "label": label, "effects": list(effects), "log": log}
    if requires:
        o["requires"] = requires
    if hint:
        o["hint"] = hint
    o.update(extra)
    return o


def trust(npc, delta):
    return {"trust": npc, "delta": delta}


def stand(faction, delta):
    return {"standing": faction, "delta": delta}


def flag(name):
    return {"flag": name}


def tell(npc, text):
    return {"tell": npc, "text": text}


def feel(a, b, delta, why=""):
    return {"feel": [a, b], "delta": delta, "why": why}


MERCHANTS = ["MrsLau", "BigMa", "AuntieFong", "MissChoi", "MrChow", "DockerHo"]

ARC = {
    "id": "three_nights",
    "world": "triad_streets",
    "title": "Three Nights in Sam Shui",
    "player": "AhLok",
    "days": 3,
    "opening": "You stepped off the night ferry with $4 and a cousin's address that turned out to be a pawnshop. "
               "You need to eat every day and find somewhere to sleep every night. In three nights the gangs settle "
               "TeaHouseRow.",
    "food_hint": "A bowl at Mrs Lau's stall or a stick at Big Ma's cart is $1 (use cash on the stall, then eat it). "
                 "Or work a stall: they feed you.",
    "hunger": {"warn_hour": 13, "hp": 15, "mood": "starving",
               "text": "You went a whole day without eating. Your hands shake and the street looks further away."},
    "sleep": {
        "check_hour": 2, "rest_hp": 5,
        "hint": "Rent a bed-space at the Tenements ($1), or earn a bed: Ho's porters, the Dragons' roof, the "
                "Tigers' den, Uncle Wing's benches.",
        "beds": [
            {"location": "Tenements", "label": "a bed-space in Leung's tenement", "requires": {"paid": True},
             "unpaid": "rent it for $1 at the Tenements"},
            {"location": "DockOffice", "label": "a camp bed in Ho's office", "requires": {"member": "DockCrew"}},
            {"location": "Rooftops", "label": "a mat by the Dragons' shrine", "requires": {"member": "SilverDragons"}},
            {"location": "TigerDen", "label": "a mattress in the Tigers' workshop", "requires": {"member": "BlackTigers"}},
            {"location": "TeaHouse", "label": "the benches of Uncle Wing's tea house",
             "requires": {"any": [{"standing": {"StreetMerchants": 3}}, {"trust": {"UncleWing": 6}}],
                          "why": "Uncle Wing doesn't know you well enough"}},
            {"location": "HerbalShop", "label": "Mr Chow's spare cot", "requires": {"trust": {"MrChow": 6}}},
        ],
        "rough": {"locations": ["TinHauTemple"], "hp": 5,
                  "text": "you slept on the temple steps. The incense kept the mosquitoes off; the stone did not."},
        "moved_on": {"hp": 10,
                     "text": "you slept rough. Sergeant Tam moved you on twice; you dozed against a godown wall."},
    },
    "paths": [
        {"id": "wharf", "title": "Porter at the Wharf", "faction": "DockCrew",
         "how": "At the Wharf, 6am–6pm: haul Ho's crates for $1 a load, two loads a day. Do it twice and ask Ho to "
                "take you on: a camp bed and a dollar every sunset. Honest, slow, and the street owes you nothing.",
         "pleases": ["DockerHo", "AhYan"], "angers": []},
        {"id": "dragons", "title": "Join the Silver Dragons", "faction": "SilverDragons",
         "how": "Get Ah Kit to put in a word (standing +2), then hand Dragon Leung a red packet: a dollar, given in "
                "person. A mat on the roof, a dollar a day — and a round of your neighbours to collect from.",
         "pleases": ["DragonLeung", "Bones", "AhKit"], "angers": ["TigerSze", "MadDogWai", "StreetMerchants"]},
        {"id": "tigers", "title": "Join the Black Tigers", "faction": "BlackTigers",
         "how": "Get on Mad Dog Wai's good side (standing +2), then buy a beer at the Lucky Bar and hand it to Tiger "
                "Sze yourself. A mattress in the den, a dollar a day, and the Dragons as enemies.",
         "pleases": ["TigerSze", "MadDogWai"], "angers": ["DragonLeung", "Bones", "StreetMerchants"]},
        {"id": "merchants", "title": "Help the street merchants", "faction": "StreetMerchants",
         "how": "Wash bowls for Mrs Lau, push Big Ma's cart, clear Uncle Wing's tables: they feed you. Help with Big "
                "Ma's debt and Uncle Wing may ask you to rally the whole street against paying.",
         "pleases": ["MrsLau", "BigMa", "UncleWing"], "angers": ["SilverDragons", "BlackTigers"]},
        {"id": "both", "title": "Play both sides", "watch": ["SilverDragons", "BlackTigers"],
         "how": "Join neither, keep both sweet (+1 standing with each) and learn something neither boss knows. On "
                "night three you may be the one man both sides will listen to.",
         "pleases": ["both bosses, for now"], "angers": ["whoever finds out"]},
    ],
    "actions": [
        {"id": "haul", "label": "Haul a load of Ho's crates ($1)", "at": ["Wharf"], "hours": [6, 18], "per_day": 2,
         "requires": {"present": "DockerHo", "why": "Ho isn't on the wharf to pay you"},
         "done_text": "Ho only pays for two loads a day",
         "effects": [{"earn": 1, "from": "DockerHo"}, stand("DockCrew", 1), trust("DockerHo", 1)],
         "log": "You hauled a load of Ho's crates off the boat: a dollar and a sore back."},
        {"id": "sign_on", "label": "Ask Ho to take you on as a porter", "at": ["Wharf"],
         "requires": {"all": [{"not_member": "DockCrew"}, {"present": "DockerHo"},
                              {"standing": {"DockCrew": 2}, "why": "haul a couple of loads first"}]},
         "effects": [{"admit": "DockCrew", "via": "DockerHo"}, trust("AhYan", 1)],
         "log": "Ho looked at your hands, then at his ledger, and wrote your name under Ah Yan's."},
        {"id": "rent_bed", "label": "Rent a bed-space for tonight ($1 to Leung)", "at": ["Tenements"], "per_day": 1,
         "requires": {"cash": 1}, "done_text": "you already have a bed here tonight",
         "effects": [{"pay": "DragonLeung", "amount": 1}, {"bed": "Tenements"}],
         "log": "You slid a dollar into Leung's rent book: a bed-space for tonight."},
        {"id": "wash_bowls", "label": "Wash bowls for Mrs Lau (she feeds you)", "at": ["NoodleAlley"],
         "hours": [7, 21], "per_day": 1, "requires": {"present": "MrsLau", "why": "Mrs Lau isn't at her stall"},
         "effects": [{"food": "noodles", "stall": "LauNoodleStall"}, trust("MrsLau", 1), stand("StreetMerchants", 0.5),
                     stand("SilverDragons", -0.25)],
         "log": "You washed bowls at Mrs Lau's stall. She slid you a bowl of noodles and asked where you're from.",
         "thread": "KitAndFai"},
        {"id": "push_cart", "label": "Push Big Ma's cart and haul ice (she feeds you)", "at": ["FishMarket"],
         "hours": [6, 19], "per_day": 1, "requires": {"present": "BigMa", "why": "Big Ma isn't at her cart"},
         "effects": [{"food": "fishballs", "stall": "MaFishballCart"}, trust("BigMa", 1), stand("StreetMerchants", 0.5),
                     stand("SilverDragons", -0.25)],
         "log": "You pushed Big Ma's cart through the wet market. She paid you in curry fish balls and gossip.",
         "thread": "BigMasDebt"},
        {"id": "clear_tables", "label": "Clear tables for Uncle Wing (he feeds you)", "at": ["TeaHouse"],
         "hours": [6, 20], "per_day": 1, "requires": {"present": "UncleWing", "why": "Uncle Wing isn't in"},
         "effects": [{"food": "tea_set", "stall": "GoldenTeaHouse"}, trust("UncleWing", 1),
                     stand("StreetMerchants", 0.5), stand("BlackTigers", -0.25)],
         "log": "You cleared marble tables at the Golden Tea House. Uncle Wing gave you milk tea and a bun."},
        {"id": "pay_ma_debt", "label": "Pay $1 toward Big Ma's debt",
         "at": ["FishMarket", "Rooftops", "NoodleAlley", "Tenements", "TempleStreet"],
         "requires": {"all": [{"cash": 1}, {"debt_open": "BigMasDebt"},
                              {"present_any": ["BigMa", "Bones", "DragonLeung", "AhKit"]}]},
         "effects": [{"debt": "BigMasDebt", "pay": 1}, trust("BigMa", 2), stand("SilverDragons", 0.5)],
         "log": "You put a dollar toward Big Ma's debt. It went straight up to Leung.", "thread": "BigMasDebt"},
    ],
    "gifts": [
        {"to": "BigMa", "item_kind": "cash", "debt": "BigMasDebt", "thread": "BigMasDebt",
         "log": "You pressed a dollar into Big Ma's hand; she sent it straight up to Leung."},
        {"to": "AhFai", "item_kind": "cash", "counter": "fai_fare", "thread": "KitAndFai",
         "log": "You slipped Ah Fai a dollar toward the boat fare."},
    ],
    "collect_angers": {"effects": [stand("StreetMerchants", -1)]},
    "joined_text": {
        "DockCrew": "Ho took you on: a camp bed in his office and a dollar every sunset.",
        "SilverDragons": "You bowed to Dragon Leung with a red packet in both hands. You're a Silver Dragon now: a mat "
                         "on the roof, a dollar a day, and a round to collect.",
        "BlackTigers": "You drank Tiger Sze's beer with him in front of the boys. You're a Black Tiger now: a mattress "
                       "in the den, a dollar a day, and the Dragons for enemies.",
    },
    "debts": [{
        "id": "BigMasDebt", "label": "Big Ma owes the Silver Dragons", "debtor": "BigMa", "creditor": "SilverDragons",
        "collector": "Bones", "boss": "DragonLeung", "amount": 5, "due": at(2, 22), "business": "MaFishballCart",
        "thread": "BigMasDebt",
        "paid_text": "Bones came for Big Ma's money at ten and counted it twice. Paid in full: the cart lives.",
        "paid_early_text": "Big Ma's $5 is paid. When Bones comes at ten, the money will be waiting and the cart lives.",
        "smash_text": "Bones came for Big Ma's money at ten. It wasn't there. He tipped her cart into the gutter and "
                      "the curry ran down the drain.",
        "on_paid": [flag("ma_saved"), trust("BigMa", 1), stand("StreetMerchants", 1)],
        "on_default": [flag("ma_smashed"), feel("BigMa", "Bones", -4, "smashed my cart"),
                       tell("BigMa", "Bones smashed your cart over five dollars. The Dragons are no better than the Tigers."),
                       tell("UncleWing", "Bones smashed Big Ma's cart. If the street had stood together, it wouldn't have happened."),
                       trust("BigMa", -1)],
    }],
    "threads": [
        {"id": "BigMasDebt", "title": "Big Ma's debt",
         "stakes": "Bones smashes Big Ma's fish ball cart on Day 2 at 22:00 unless her $5 is paid",
         "people": ["BigMa", "Bones", "DragonLeung", "UncleWing", "AhLok"],
         "note": "Big Ma is $5 behind with the Silver Dragons since the winter the Tigers smashed her cart. "
                 "Bones has given her until the night after tomorrow at ten."},
        {"id": "KitAndFai", "title": "Ah Kit and Ah Fai",
         "stakes": "Two boys from the same school stand on opposite sides when the gangs meet on night three",
         "people": ["AhKit", "AhFai", "MrsLau", "TigerSze", "MadDogWai", "AhLok"],
         "note": "Tiger Sze means to take NoodleAlley on the third night, and Mad Dog Wai has told Ah Fai to walk "
                 "his best friend Ah Kit into BackAlley first."},
    ],
    "seed_whispers": [
        {"to": "BigMa", "text": "Bones says you're $5 behind with the Dragons and he's coming for it the night after "
                                "tomorrow at ten. You don't have it, and the newcomer off the ferry looks honest."},
        {"to": "AhFai", "text": "Wai says the Tigers take NoodleAlley on the third night, and you're to walk Ah Kit "
                                "into BackAlley first. You can't do it and you can't say no."},
        {"to": "AhKit", "text": "Ah Fai has been avoiding you for days and won't share a cigarette on the pier."},
        {"to": "UncleWing", "text": "Big Ma can't pay Bones. If the street lets one of its own go under, who's next?"},
    ],
    "scenes": [
        # ----- 第 1 天：活路找上门，两条线开始 -----
        {"id": "YanWharf", "at": at(1, 7), "who": "AhYan", "op": "talk",
         "topic": "Ho needs hands at the wharf: a dollar a load, two loads a day. The newcomer looks like he can carry.",
         "title": "Ah Yan: work at the wharf",
         "prompt": "Ah Yan wipes her hands on her trousers. \"Ho pays a dollar a load. It's not much, but it's "
                   "honest, and nobody comes round asking for a cut. I can tell him you're all right.\"",
         "options": [
             opt("show", "\"Show me the crates.\"", [flag("yan_vouched"), trust("AhYan", 1), stand("DockCrew", 1)],
                 log="Ah Yan said she'd tell Ho you're all right."),
             opt("later", "\"I'm after something better than a dollar.\"", [trust("AhYan", -1)],
                 log="You told Ah Yan the wharf wasn't for you."),
         ]},
        {"id": "MaAsks", "at": at(1, 9), "who": "BigMa", "op": "ask", "item": "cash", "thread": "BigMasDebt",
         "why": "Bones says I'm $5 behind from the winter the Tigers smashed my cart. He comes for it the night after "
                "tomorrow at ten, and if it isn't there the cart goes in the gutter",
         "reward": "fish balls whenever you're hungry, and I'll tell the whole market you're good people",
         "title": "Big Ma's debt",
         "prompt": "Big Ma grabs your sleeve with a hand that smells of curry. \"Five dollars. Bones wants five "
                   "dollars by ten o'clock the night after tomorrow, or he tips my cart. I've got stock and dues and "
                   "nothing left over. You've got honest eyes. Anything helps.\"",
         "late_prompt": "Word reaches you at the fish market: Big Ma owes Bones $5 by Day 2 at ten at night, or "
                        "the Dragons tip her cart. She was looking for you.",
         "options": [
             opt("give", "Give her a dollar now", [{"debt": "BigMasDebt", "pay": 1}, trust("BigMa", 2),
                                                   stand("StreetMerchants", 0.5), flag("promised_bigma")],
                 requires={"cash": 1}, log="You gave Big Ma a dollar toward Bones' money and said you'd find more."),
             opt("promise", "\"I'll find the money.\"", [flag("promised_bigma"), trust("BigMa", 1)],
                 log="You promised Big Ma you'd find the money before Bones comes."),
             opt("refuse", "\"I've got four dollars and no bed.\"", [trust("BigMa", -1)],
                 log="You told Big Ma you couldn't help."),
         ]},
        {"id": "KitRecruits", "at": at(1, 13), "who": "AhKit", "op": "talk",
         "topic": "Dragon Leung is looking for new blood. Kit can put in a word: a red packet and a bow.",
         "title": "Ah Kit: the Dragons are hiring",
         "prompt": "Ah Kit leans on the noodle stall like he owns it. \"Leung's looking for new blood. I can put in "
                   "a word. Then it's a red packet in his hand and a bow — and you eat on the roof with us.\"",
         "options": [
             opt("word", "\"Put in a word for me.\"", [stand("SilverDragons", 2), trust("AhKit", 1),
                                                       {"trial": "SilverDragons"}],
                 log="Ah Kit said he'd tell Leung about you. Now: a dollar, handed to Leung yourself."),
             opt("fai", "\"What about your friend in the Tigers?\"", [trust("AhKit", 1), flag("kit_talked_fai")],
                 log="Ah Kit told you Ah Fai is still his brother, whatever colour he wears.", ),
             opt("no", "\"Not yet.\"", [], log="You told Ah Kit you'd think about it."),
         ], "thread": "KitAndFai"},
        {"id": "WaiRecruits", "at": at(1, 16), "who": "MadDogWai", "op": "talk",
         "topic": "The Tigers pay better than the Dragons and don't make you bow. Buy Tiger Sze a cold beer and drink it with him.",
         "title": "Mad Dog Wai: the Tigers don't bow",
         "prompt": "Mad Dog Wai grins with too many teeth. \"The Dragons make you bow. We just make you rich. Buy "
                   "Sze a cold beer at the Lucky Bar, hand it to him, drink with the boys. That's it.\"",
         "options": [
             opt("in", "\"I'm in.\"", [stand("BlackTigers", 2), trust("MadDogWai", 1), {"trial": "BlackTigers"}],
                 log="Mad Dog Wai told Sze about you. Now: a beer from the Lucky Bar, handed to Sze yourself."),
             opt("bones", "\"Did you really cut Bones' brother?\"", [trust("MadDogWai", -1), flag("asked_wai")],
                 log="You asked Mad Dog Wai about Bones' brother. He laughed too long."),
             opt("no", "Walk away", [trust("MadDogWai", -1)], log="You walked away from Mad Dog Wai."),
         ]},
        {"id": "FaiConfides", "at": at(1, 19.5), "who": "AhFai", "op": "talk", "thread": "KitAndFai",
         "topic": "Sze has picked the third night to take NoodleAlley, and Wai wants Fai to walk Ah Kit into BackAlley first. He can't do it and can't say no.",
         "title": "Ah Fai's secret",
         "prompt": "Ah Fai smokes on the pier with his back to the town. \"Sze takes NoodleAlley on the third night. "
                   "Wai wants me to bring Kit to the back alley first. Kit. We shared a desk for six years. "
                   "Don't tell anyone. Please.\"",
         "late_prompt": "Ah Yan tells you quietly: Ah Fai has been told to walk Ah Kit into BackAlley on the third "
                        "night, the night the Tigers take NoodleAlley. He's sick about it.",
         "options": [
             opt("keep", "Keep his secret", [trust("AhFai", 2), flag("fai_confided")],
                 log="You promised Ah Fai you'd keep his secret."),
             opt("warn", "Warn Ah Kit anyway", [flag("kit_warned"), trust("AhFai", -2), stand("SilverDragons", 1),
                                                tell("AhKit", "The newcomer says Fai has been told to walk you into BackAlley on the third night."),
                                                feel("AhKit", "AhFai", -2, "setting me up")],
                 log="You told Ah Kit that Fai was meant to walk him into a trap."),
             opt("sell", "Tell Tiger Sze his runner has gone soft", [flag("fai_betrayed"), stand("BlackTigers", 2),
                                                                    trust("AhFai", -4),
                                                                    tell("TigerSze", "The newcomer says Ah Fai can't be trusted on the third night."),
                                                                    feel("TigerSze", "AhFai", -3, "soft")],
                 log="You told Tiger Sze that Ah Fai has gone soft."),
         ]},
        # ----- 第 2 天：后果追上来 -----
        {"id": "KitWorries", "at": at(2, 10), "who": "AhKit", "op": "talk", "thread": "KitAndFai",
         "topic": "Fai has been strange and won't look at him. The newcomer has been around Fai. Is Fai setting him up?",
         "title": "Ah Kit asks about Fai",
         "prompt": "Ah Kit catches you by the noodle stall. \"Fai won't look at me. Won't share a smoke. You've been "
                   "around him. Is he setting me up?\"",
         "options": [
             opt("friend", "\"He's still your friend. Trust him.\"",
                 [flag("kit_trusts_fai"), trust("AhKit", 1), feel("AhKit", "AhFai", 2, "still my brother")],
                 log="You told Ah Kit that Fai is still his friend."),
             opt("watch", "\"Watch your back on the third night.\"",
                 [flag("kit_warned"), trust("AhKit", 2), stand("SilverDragons", 1)],
                 log="You told Ah Kit to watch his back on the third night."),
             opt("quit", "\"Get out of the Dragons before it gets you.\"",
                 [flag("kit_wavering"), trust("AhKit", -1), trust("MrsLau", 2)],
                 requires={"trust": {"MrsLau": 4}, "why": "you'd need Mrs Lau on your side to say that to him"},
                 log="You told Ah Kit to get out while he can. He said nothing, which is new."),
         ]},
        {"id": "BonesRound", "at": at(2, 11), "who": "Bones", "op": "talk",
         "requires": {"member": "SilverDragons"},
         "topic": "the newcomer is a Dragon now; today he collects from Mrs Lau and Big Ma himself",
         "title": "Bones hands you the book",
         "prompt": "Bones puts the collection book in your hand. \"Mrs Lau. Big Ma. Today, you collect. A brother "
                   "who won't collect isn't a brother.\"",
         "options": [
             opt("do", "Do the round", [flag("collected_for_dragons"), stand("SilverDragons", 1), trust("MrsLau", -2),
                                        trust("BigMa", -2), stand("StreetMerchants", -1)],
                 log="You made the Dragons' round. Mrs Lau paid without looking at you."),
             opt("refuse", "\"Not from them.\"", [stand("SilverDragons", -2), trust("MrsLau", 1), trust("BigMa", 1)],
                 log="You refused to collect from Mrs Lau and Big Ma. Bones wrote something down."),
         ]},
        {"id": "WaiLeans", "at": at(2, 14), "who": "MadDogWai", "op": "talk",
         "requires": {"member": "BlackTigers"},
         "topic": "the newcomer is a Tiger now; Uncle Wing has been talking to the Dragons and needs leaning on",
         "title": "Mad Dog Wai: lean on Uncle Wing",
         "prompt": "Mad Dog Wai cracks his knuckles. \"Old Wing's been talking to the Dragons. Go and break a few "
                   "cups at the tea house. Let him see a Tiger face.\"",
         "options": [
             opt("do", "Break the cups", [flag("leaned_on_wing"), stand("BlackTigers", 1), trust("UncleWing", -3),
                                          stand("StreetMerchants", -1)],
                 log="You broke cups at the Golden Tea House while Uncle Wing watched."),
             opt("refuse", "\"Do your own dirty work.\"", [stand("BlackTigers", -2), trust("UncleWing", 1)],
                 log="You refused to lean on Uncle Wing. Wai won't forget it."),
         ]},
        {"id": "WingRally", "at": at(2, 12.5), "who": "UncleWing", "op": "talk", "thread": "BigMasDebt",
         "topic": "the merchants could cover Big Ma's debt together, if someone shows them they're not alone; will the newcomer walk the stalls with him",
         "title": "Uncle Wing: walk the stalls",
         "prompt": "Uncle Wing folds his newspaper. \"Every shop on this street pays twice and complains alone. If "
                   "the merchants put in together, Big Ma keeps her cart — and we remember we are many. Walk the "
                   "stalls with me?\"",
         "options": [
             opt("walk", "Walk the stalls with him",
                 [flag("merchants_rallying"), trust("UncleWing", 2), stand("StreetMerchants", 1),
                  {"debt": "BigMasDebt", "pay": 3, "from": "UncleWing"}, stand("SilverDragons", -1),
                  tell("DragonLeung", "Uncle Wing is going round the stalls with the newcomer, talking about standing together.")],
                 requires={"any": [{"standing": {"StreetMerchants": 1}}, {"trust": {"BigMa": 5}}],
                           "why": "the merchants don't know you yet: help at their stalls first"},
                 log="You walked the stalls with Uncle Wing. The merchants put $3 toward Big Ma's debt."),
             opt("pay", "\"Pay like everyone else, old man.\"", [trust("UncleWing", -2), stand("SilverDragons", 0.5)],
                 log="You told Uncle Wing to pay like everyone else."),
         ]},
        {"id": "ChowTruth", "at": at(2, 15), "who": "MrChow", "op": "talk",
         "topic": "he stitched up the man who really cut Bones' brother, and it was not Mad Dog Wai; the newcomer is the only one with no side",
         "title": "Mr Chow's patient",
         "prompt": "Mr Chow speaks without looking up from his pestle. \"Two winters ago I stitched the man who cut "
                   "Bones' brother. It was not Mad Dog Wai. Wai only took the credit. You are the only one on this "
                   "street with no side, so I am telling you.\"",
         "options": [
             opt("keep", "Keep it for the right moment", [flag("knows_truth"), trust("MrChow", 1)],
                 log="Mr Chow told you Mad Dog Wai never cut Bones' brother. You kept it to yourself."),
             opt("bones", "Tell Bones now", [flag("knows_truth"), stand("SilverDragons", 1), stand("BlackTigers", 1),
                                             tell("Bones", "The newcomer says Mad Dog Wai never cut your brother; he only took the credit."),
                                             feel("Bones", "MadDogWai", 2, "maybe not the one")],
                 log="You told Bones that Mad Dog Wai never cut his brother. He went very quiet."),
         ]},
        {"id": "FaiFare", "at": at(2, 19.5), "who": "AhFai", "op": "ask", "item": "cash", "thread": "KitAndFai",
         "requires": {"not_flag": "fai_betrayed"},
         "why": "Ho could put me and my sister on a boat upriver before the third night. The fare is three dollars "
                "and I have none",
         "reward": "I'll write to you from upriver, and I'll never forget it",
         "title": "Ah Fai wants out",
         "prompt": "Ah Fai turns his cigarette over and over. \"Ho's got a boat going upriver. Me and my sister, "
                   "before the third night. Three dollars fare. I've got nothing. I'm asking, which I hate.\"",
         "options": [
             opt("give", "Give him what you can (up to $3)", [{"pay": "AhFai", "amount": 3, "counter": "fai_fare"},
                                                             trust("AhFai", 3)],
                 requires={"cash": 1}, log="You gave Ah Fai what you could toward the boat fare."),
             opt("ho", "\"I'll talk to Ho for you.\"", [flag("ho_boat"), trust("AhFai", 2), trust("DockerHo", -1)],
                 requires={"any": [{"member": "DockCrew"}, {"trust": {"DockerHo": 4}}],
                           "why": "Ho doesn't know you well enough to do you that favour"},
                 log="You asked Ho to keep two places on the upriver boat. He grumbled and said yes."),
             opt("stay", "\"Stay. Stand up to them.\"", [trust("AhFai", -1), stand("BlackTigers", 0.5)],
                 log="You told Ah Fai to stay and stand up to the Tigers."),
         ]},
        # ----- 第 3 天：对决之前 -----
        {"id": "LauPleads", "at": at(3, 11), "who": "MrsLau", "op": "talk", "thread": "KitAndFai",
         "topic": "Kit is going to do something stupid tonight; she begs the newcomer to bring her son home",
         "title": "Mrs Lau's son",
         "prompt": "Mrs Lau ladles noodles without counting. \"Kit has his good shirt on. He only wears it for "
                   "funerals and fights. Bring my son home to me tonight.\"",
         "options": [
             opt("promise", "\"I'll bring him home.\"", [flag("promised_lau"), trust("MrsLau", 2)],
                 log="You promised Mrs Lau you'd bring Ah Kit home."),
             opt("grown", "\"He's a grown man.\"", [trust("MrsLau", -1)], log="You told Mrs Lau her son is a grown man."),
         ]},
        {"id": "WingStand", "at": at(3, 14), "who": "UncleWing", "op": "talk",
         "requires": {"flag": "merchants_rallying"},
         "topic": "tonight the gangs meet in front of his door; if the merchants stand in the street with lanterns, nobody can fight there",
         "title": "Uncle Wing: lanterns tonight",
         "prompt": "Uncle Wing has a box of red lanterns under the counter. \"Tonight they meet in front of my "
                   "door. If every merchant on this street stands outside with a lantern, nobody fights here. But "
                   "they will only come out if they trust the one who asks them.\"",
         "options": [
             opt("stand", "\"Light the lanterns. I'll ask them.\"", [flag("merchants_united"), trust("UncleWing", 2)],
                 requires={"trusting": {"people": MERCHANTS, "min": 5, "count": 3},
                           "why": "not enough merchants trust you yet (3 of them need trust 5+)"},
                 log="You went stall to stall with Uncle Wing's lanterns. Enough of them said yes."),
             opt("no", "\"I've got my own business tonight.\"", [trust("UncleWing", -1)],
                 log="You told Uncle Wing you had your own business tonight."),
         ]},
    ],
    "showdown": {
        "id": "Showdown", "title": "Night Three: TeaHouseRow", "at": at(3, 21), "location": "TeaHouseRow",
        "prize": ["TeaHouse", "NoodleAlley"],
        "gather": ["DragonLeung", "Bones", "AhKit", "TigerSze", "MadDogWai", "AhFai"],
        "announce": "Nine o'clock: the Silver Dragons and the Black Tigers face each other on TeaHouseRow.",
        "log": "Night three. The gangs met on TeaHouseRow, and everyone looked at you.",
        "prompt": "Nine o'clock on TeaHouseRow. Leung's Dragons on the tea house steps, Sze's Tigers by the garage "
                  "shutters. Ah Kit and Ah Fai stand at the front of their sides, three paces apart, and neither will "
                  "look at the other. Time stops for you: what do you do?",
        "player_weight": 2,
        "sides": {
            "SilverDragons": {"base": 4, "bonus": [
                {"if": {"flag": "kit_warned"}, "add": 2, "why": "Ah Kit knew the alley was a trap"},
                {"if": {"flag": "ma_saved"}, "add": 1, "why": "the market paid up and the Dragons look strong"},
                {"if": {"flag": "collected_for_dragons"}, "add": 1, "why": "you made their rounds"},
                {"if": {"flag": "merchants_rallying"}, "add": -1, "why": "the merchants are turning"},
            ]},
            "BlackTigers": {"base": 4, "bonus": [
                {"if": {"flag": "fai_betrayed"}, "add": 2, "why": "Sze knew who was soft and swapped him out"},
                {"if": {"flag": "ma_smashed"}, "add": 2, "why": "the market saw Bones tip Big Ma's cart"},
                {"if": {"flag": "leaned_on_wing"}, "add": 1, "why": "the tea house is scared of them"},
                {"if": {"flag": "kit_warned"}, "add": -1, "why": "their trap is blown"},
            ]},
        },
        "options": [
            opt("dragons", "Stand with the Silver Dragons", fight="SilverDragons", against="BlackTigers",
                win="dragon", lose="beaten",
                requires={"any": [{"member": "SilverDragons"}, {"standing": {"SilverDragons": 2}}],
                          "why": "the Dragons don't count you as one of theirs (member or standing +2)"},
                log="You walked over to the Dragons' side of the street."),
            opt("tigers", "Stand with the Black Tigers", fight="BlackTigers", against="SilverDragons",
                win="tiger", lose="beaten",
                requires={"any": [{"member": "BlackTigers"}, {"standing": {"BlackTigers": 2}}],
                          "why": "the Tigers don't count you as one of theirs (member or standing +2)"},
                log="You walked over to the Tigers' side of the street."),
            opt("friends", "Step between Ah Kit and Ah Fai and walk them to Ho's boat", ending="ferry",
                effects=[feel("AhKit", "AhFai", 3, "he came with me")],
                requires={"all": [
                    {"any": [{"flag": "fai_confided"}, {"flag": "kit_trusts_fai"}],
                     "why": "neither of them trusts you with the other"},
                    {"not_flag": "fai_betrayed", "why": "Fai knows you sold him out"},
                    {"any": [{"counter": {"fai_fare": 3}}, {"flag": "ho_boat"}],
                     "why": "there's no boat: Fai needs $3 fare or Ho's help"},
                ]},
                log="You took Fai by one arm and Kit by the other and walked them down to the wharf while the bosses shouted."),
            opt("lanterns", "Light the lanterns: bring the merchants into the street", ending="merchants",
                requires={"flag": "merchants_united",
                          "why": "the merchants aren't with you (Uncle Wing asks on day 3, if you rallied the stalls)"},
                effects=[{"turf": "StreetMerchants", "at": "TeaHouseRow", "strength": 6}],
                log="Red lanterns came out of every doorway on TeaHouseRow until there was no dark left to fight in."),
            opt("truce", "Tell both bosses what really happened", ending="double",
                requires={"all": [{"standing": {"SilverDragons": 1}}, {"standing": {"BlackTigers": 1}},
                                  {"not_member": "SilverDragons"}, {"not_member": "BlackTigers"},
                                  {"flag": "knows_truth", "why": "you need something neither boss knows"}]},
                effects=[feel("Bones", "MadDogWai", 3, "not the one"), feel("DragonLeung", "TigerSze", 2, "old friends")],
                log="You told Bones who really cut his brother, and Sze that everyone knows about his wiring. Nobody threw the first punch."),
            opt("walk", "Keep your head down and walk away", ending="broke",
                ending_if=[{"if": {"cash": 3}, "ending": "walkaway"}],
                log="You turned your back on TeaHouseRow and walked toward the ferry lights."),
        ],
    },
    "fail_ending": "broke",
    "endings": [
        {"id": "dragon", "title": "A Silver Dragon",
         "text": "The Tigers broke first. Leung burned incense for you on the rooftop and called you brother. You "
                 "will never be hungry on these streets again — and you will never again eat at a stall you don't collect from."},
        {"id": "tiger", "title": "A Black Tiger",
         "text": "The Dragons gave ground for the first time in thirty years. Sze bought the whole bar a round with "
                 "your name on it. TeaHouseRow pays the Tigers now, and some of it pays you."},
        {"id": "beaten", "title": "Backed the Losing Side",
         "text": "Your side broke. You woke up in Mr Chow's back room with stitches you can't pay for, and the "
                 "winners know your face. The ferry leaves at six."},
        {"id": "ferry", "title": "Out on Ho's Boat",
         "text": "While the bosses shouted, three people walked down to the wharf: Ah Fai, his little sister, and "
                 "you. Ah Kit stood on the pier until the boat was gone. Whatever happens on TeaHouseRow now, it "
                 "happens without them.",
         "epilogue": [{"if": {"flag": "promised_lau"}, "text": "Ah Kit walked home to his mother's flat that night, as you promised her."}]},
        {"id": "merchants", "title": "The Street Stands Together",
         "text": "Lantern by lantern, the merchants filled TeaHouseRow until neither gang could find room to fight. "
                 "In the morning Uncle Wing's ledger went to the newspapers, and nobody on the street paid twice again."},
        {"id": "double", "title": "Everybody's Friend",
         "text": "You told each boss the truth the other was hiding. Bones lowered his cleaver; Sze laughed and "
                 "didn't hit anyone. Both gangs owe you now, which is the most dangerous kind of rich."},
        {"id": "walkaway", "title": "Still Nobody",
         "text": "You kept your head down and your money in your shoe. The street settled its business without you. "
                 "You have a few dollars and no friends here — enough for a ticket somewhere else."},
        {"id": "broke", "title": "Back on the Ferry, Broke",
         "text": "Three nights in Sam Shui and nothing to show for it. You spent your last dollar on the ferry home, "
                 "and the street forgot your face before the boat cleared the harbour."},
    ],
    "epilogue": [
        {"if": {"flag": "ma_saved"}, "text": "Big Ma's cart still steams at the corner of the fish market."},
        {"if": {"flag": "ma_smashed"}, "text": "Big Ma sells fish balls from a tray now. She hasn't forgiven the Dragons."},
        {"if": {"all": [{"flag": "promised_lau"}, {"ending": ["dragon", "tiger", "beaten"]}]},
         "text": "You didn't bring Ah Kit home to Mrs Lau the way you promised."},
        {"if": {"flag": "fai_betrayed"}, "text": "Ah Fai never forgave you for going to Sze."},
        {"if": {"flag": "kit_warned"}, "text": "Ah Kit never walked into BackAlley. He says you saved his life; he may be right."},
    ],
}


def build(repo: Path) -> None:
    items = []
    for name, arch, loc, owner, fee, desc in SHOPS:
        items.append({"name": name, "archetype": arch, "located_at": loc, "description": desc,
                      "script": {"initial_state": {"owner": owner, "protection_fee": fee}}})
    tenants = ["MrsLau", "UncleWing", "MissChoi", "AuntieFong", "BigMa", "AhYan", "AhFai"]
    items.append({"name": "TenementRentBook", "archetype": "rent_book", "located_at": "Tenements",
                  "description": "Dragon Leung's rent book. A dollar a day per flat.",
                  "script": {"initial_state": {"landlord": "DragonLeung", "rent": 1, "tenants": tenants}}})
    # 生存：街坊的公共水喉是干净水；码头的海水要在档口的炉上煮开才喝得（agent/survival.py）
    items.append({"name": "StandPipe", "archetype": "water_tap", "located_at": "Tenements",
                  "description": "The tenement standpipe. Everyone queues here with a flask."})
    items.append({"name": "HarbourWater", "archetype": "murky_water", "located_at": "Wharf",
                  "description": "Oily harbour water slapping against the piles. Boil it at a stall's stove first."})
    for k in (1, 2):
        items.append({"name": f"Water{k}", "archetype": "water", "located_at": "Tenements"})
    n = 0
    persons = []
    for p in P:
        for _ in range(p.pop("_cash")):
            n += 1
            items.append({"name": f"Cash{n}", "archetype": "cash", "held_by": p["name"]})
        if p["routine"] is None:
            p.pop("routine")
        if not p.get("works_at"):
            p.pop("works_at", None)
        persons.append(p)

    rows, decor = draw_map()
    links = map_links(rows)
    places = [(n, d, t) for n, d, t, _, _ in LOCATIONS] + VENUES
    assert sorted(n for n, _, _ in places) == sorted(set(LEGEND.values())), "legend / places mismatch"
    locations = []
    for name, desc, tags in places:
        loc = {"name": name, "description": desc, "tags": tags}
        if name in INDOOR:
            loc.update(indoor=True, parent=INDOOR[name])
        locations.append(loc)

    world = {
        "id": "triad_streets",
        "title": "Neon Streets of Sam Shui",
        "premise": (
            "A crowded harbour district at night. Two triads — the old Silver Dragons on the rooftops and the young "
            "Black Tigers in their garage — fight street by street for the right to collect protection money. "
            "Every dollar changes hands: hawkers sell noodles and fish balls, buy their stock at the wharf, pay "
            "whoever holds their street, and the gangsters spend it again at the same stalls and bars. A newcomer "
            "has just stepped off the night ferry with four dollars."
        ),
        "survival": True,
        "locations": locations,
        "adjacencies": [{"a": a, "b": b} for a, b in links],
        "persons": persons,
        "items": items,
        "quests": [{
            "name": "AStreetToCallHome",
            "description": "Four dollars won't last. The Dragons, the Tigers, the merchants and the wharf all want something from a newcomer.",
            "stage": "arrived", "state": "active",
            "objective": "Eat every day and find a bed every night for three nights: work the wharf, help the merchants, "
                         "join a side, or play them against each other. On night three the gangs meet on TeaHouseRow.",
            "involves": ["AhLok", "DragonLeung", "TigerSze", "UncleWing", "DockerHo"],
        }],
        "arc": ARC,
        "facts": FACTS,
        "rumors": RUMORS,
        "social": [{"a": a, "rel": r, "b": b} for a, r, b in SOCIAL],
        "factions": FACTIONS,
        "terrain": {"legend": LEGEND, "rows": rows, "decor": decor},
    }
    out = repo / "worlds" / "triad_streets.json"
    out.write_text(json.dumps(world, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}: {len(locations)} places, {len(persons)} people, {n} dollars, {len(items)} items")
    for a, b in links:
        print(f"  {a} <-> {b}")
    print("\n".join(rows))


if __name__ == "__main__":
    build(Path(sys.argv[1]))
