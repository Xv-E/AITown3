# 内容包（Content Packs）

引擎（Python）只提供通用机制；**具体的行为和物品全部在这里用 JSON 定义**。
改内容不需要动引擎代码，重启服务 / 重建世界即可生效。

```
content/
  <pack>/
    pack.json            包说明
    actions/*.json       动作（移动、睡觉、吃东西……）
    states/*.json        持续状态（睡着、昏迷……）
    archetypes/*.json    物品原型（篝火、炉子、木柴……）
    planning.json        PDDL 自动编译的手动剪枝（见第 5 节）
    rules/*.pl           规则（Prolog）：推导、动作之后的后果、做之前的提示（见第 7 节）
```

默认加载 `base`，再按名字顺序加载 `content/` 下其它带 `pack.json` 的包（如 `rpg`、`village`）。

- `village`：边境村落的建设（工地、作坊、面包房……）
- `rpg`：商人买卖（`buy` / `sell`）、供需定价
- `diner`：一家餐厅（世界 `worlds/diner.json`）— 老板的柜台（`diner_counter`，店面容器）里摆着一碗碗 `bowl_of_stew`，顾客买一碗（`buy_from`）钱进老板口袋，白拿就是偷；
  也可以坐下来点菜（`diner/rules/diner.pl`：跟店主成交一笔点菜合约，店主自己做、自己端，送到再付钱）。
  厨师从储藏柜拿两筐 `produce`，在 `stove` 上做 `stew_pot`（配方 `stew_pot`），放上柜台就是柜台里多四碗（柜台里不到两碗时告警 `contains_lt`）；菜贩从菜园采 `produce`（`pick_produce`）卖给老板。
  没有雇佣：各人的职业（`work`）只是说法，日程是各自的习惯；钱只转手，全世界的钱数不变
- `manor`：山庄命案（世界 `worlds/manor.json`）— 线索是带 `teaches` 的东西（`read` 改成"细看"），证词靠对话传（回话里的 `told`）；
  指认是动作 `accuse`，对不对、证据够不够由 `manor/rules/case.pl` 判
- `estate`：黑荆庄园（世界 `worlds/estate.json`）— 人物属性 `serves` 写着主人是谁，听令、跟随、挨骂高兴、落灰都在
  `estate/rules/servant.pl`；动作有 `follow` / `stay` / `clean` / `scold` 等，配方有茶、苹果派、烤鱼

**按世界加载。** 每个世界文件写明自己用哪些包，建世界时只加载这些包和它们依赖的包：

```json
// worlds/diner.json
{ "id": "diner", "packs": ["rpg", "diner"], ... }

// content/diner/pack.json
{ "name": "diner", "requires": ["base", "village", "rpg"], ... }
```

- `base` 总是加载；`requires` 递归补齐，依赖排在依赖它的包之前。
- 用到的包记在图上（`WorldMeta.content_packs`），读档、重启服务器接着跑时照它加载。
- 世界文件没写 `packs`（比如大模型现编的世界）就加载 `content/` 下的全部包。
- 环境变量 `AITOWN_CONTENT_PACKS`（逗号分隔）设了就以它为准，忽略世界文件。

**后加载的包覆盖同名定义**，所以想改 `base` 里的某个动作，新建一个包写同名文件即可：

```
AITOWN_CONTENT_PACKS=base,my_mod
```

---

### 容器（箱子）

原型写 `"container": true` 就是容器（base 包的 `chest`）。装着的东西：`(容器:Item)-[:CONTAINS]->(:Item)`，
既不在地上也不在谁手里。世界文件里物品写 `"in": "<容器名>"` 就开局装在里面。
base 包的动作 `put_in`（放进去）/ `take_out`（拿出来）/ `loot`（从尸体上拿），参数来源
`containers_here` / `contained_here` / `dead_here` / `corpse_items`。东西放进箱子主人不变；
拿别人的东西算偷，和从地上捡一样（`social.pl` 的 `taking/3`）。

---

## 1. 引擎与内容的边界

| 引擎负责 | 内容负责 |
|---|---|
| 时间 / routine / trigger / LLM 决策 / 规划器 | 有哪些动作、前置条件、效果 |
| 动作执行管线（check → apply → 时长） | 有哪些状态、什么时候醒 |
| 通用物品交互 `use_on` / `interact` | 物品原型、合成、tick 脚本、警报 |
| 能力（capability）槽位 | 哪个动作填哪个能力槽 |

### 能力（capability）

规划器不认识 "move"、"pick_up" 这些名字，它只按**能力**找动作。
内容动作声明 `"capability": "travel"` 就会被规划器用于寻路。参数必须按下表顺序声明：

| capability | 参数类型 | base 包中的动作 |
|---|---|---|
| `travel`   | Person, Location(from), Location(to) | `move` |
| `take`     | Person, Item, Location | `pick_up` |
| `drop`     | Person, Item, Location | `drop` |
| `give`     | Person, Item, Person, Location | `give` |
| `converse` | Person, Person, Location | `talk` |
| `attack`   | Person, Person, Location | `attack` |
| `consume`  | Person, Item | `use_item` |
| `idle`     | Person | `wait` |

不声明 capability 的动作也完全可用：玩家菜单、LLM 和 routine（`"action": "<name>"`）都能直接调用它。

---

## 2. 动作 `actions/<name>.json`

```json
{
  "name": "sleep",
  "description": "Lie down and sleep until the routine says it is time to get up",
  "duration": 1.0,
  "capability": null,
  "params": [
    { "name": "c", "type": "Person", "source": "self" }
  ],
  "requires": [
    { "op": "prop_gte", "entity": "@c", "label": "Person", "prop": "hp", "value": 1, "message": "@c is dead" }
  ],
  "effects": [],
  "enter_state": "asleep",
  "pddl_preconditions": [],
  "pddl_effects": []
}
```

| 字段 | 说明 |
|---|---|
| `params` | 第一个必须是 `Person`（执行者，也可用 `@actor` 引用） |
| `params[].source` | 玩家菜单如何列出候选：`self` / `here`（当前位置）/ `adjacent`（相邻位置）/ `held`（手上物品）/ `ground`（地上物品）/ `people_here`（同处的人） |
| `requires` | 条件列表，全部成立才能执行；失败时返回第一个失败条件的 `message` |
| `plan_requires` | 可选：只在规划时加的条件（执行时不查），比如拿东西的动作不拿归别人的（`theirs`），规划器不替人计划去偷 |
| `effects` | 操作列表，按顺序执行 |
| `duration` | 游戏内耗时（分钟单位与引擎时钟一致） |
| `enter_state` | 执行后让执行者进入该状态（只能用于单参数动作） |
| `planning` | 写 `false` 时自动编译的 PDDL 规划不用这个动作（玩家、LLM、routine 照常能用；如 `loot`：免得 NPC 为了搜身去杀人；`put_in` 也不进规划；`take_out` 进：自己的或没主的箱子在她知道的地方，她就知道里面有什么（`knowledge.filter_snapshot`）） |
| `narrative` | 可选，执行成功时的叙述文本，支持 `@` 占位符 |
| `talk` | 可选，`true`：LLM NPC（工具默认开，`AITOWN3_NPC_TOOLS`，见 `agent/npc_tools.py`）在对话里回话时可以亲手做这个动作，工具名 `do_<name>`。`self` / `here` 参数自动填，唯一的 `Person` 参数不给就是正在说话的人，其余参数由模型给名字。照常过 `requires` 和规则检查，后果同计划里执行（`after/2`、委托）。只标做起来快、在聊天当中做也说得通的动作 |
| `pddl_*` | 可选，只给旧的寻路规划用；新的规划从 `requires` / `effects` 自动编译（见第 5 节） |

### 占位符

- `@c`：参数 `c` 的值
- `@actor`：第一个参数
- `@i.value`：实体 `@i` 的属性 `value`（在 `delta`、`value`、`message` 中均可用）

### 条件（`requires`、`when`）

所有条件都可以带 `"message"`（支持占位符）作为失败提示。`label` 默认 `Item`。

| op | 字段 | 含义 |
|---|---|---|
| `prop_eq` / `prop_neq` | entity, prop, value, [label], [strict] | 属性等于 / 不等于（`strict`：未设置不视为 false） |
| `prop_gte` / `prop_lte` | entity, prop, value, [label] | 数值 ≥ / ≤ |
| `prop_in` | entity, prop, values, [prefix] | 属性在列表中（`prop: "name"` 匹配名字；`prefix` 按前缀） |
| `has_item` | person, item | person 持有 item |
| `not_held` | item | 没被任何人拿着 |
| `person_at` / `item_at` | person/entity, location | 在某地 |
| `has_rel` / `not_has_rel` | a, b, rel, [a_label], [b_label], [directed] | 存在 / 不存在关系（默认 `ADJACENT_TO`） |
| `neq` | a, b | 两个值不同（如不能攻击自己） |
| `any` | of: [条件...] | 任一成立 |
| `holds` | goal | 内容包规则（`rules/*.pl`）里的 goal 成立，如 `"at_war(@c, @other)"`；规划时当作成立，执行时才检查 |

### 操作（`effects`、`effects_on[].ops`、`on_exit`）

任何操作都可以带 `"when": [条件...]`，条件不全成立就跳过该操作。

| op | 字段 | 含义 |
|---|---|---|
| `set_prop` | entity, prop, value, [label] | 设置属性 |
| `add_prop` | entity, prop, delta, [scale], [min], [max], [label] | 数值加减（`delta` 可为 `@x.prop`） |
| `spawn_item` | name 或 archetype, held_by / located_at, … | 生成物品（重名自动加后缀；原型的 `script`、`effects_on` 一并带上，`script.initial_state` 写成初始属性） |
| `spawn_location` | name, adjacent_to（一个或列表）, [description], [tags], [bidirectional=true] | 新建地点并连到已有地点（已存在则只补连接） |
| `delete_entity` | entity, [label] | 删除实体 |
| `link` / `unlink` | a, b, rel, [a_label], [b_label], [bidirectional], [props] | 建 / 删关系（带 `props` 时每次新建一条带属性的边，用来记一件事） |
| `set_rel_prop` / `add_rel_prop` | a, b, rel, prop, value / delta, [min], [max], [a_label], [b_label] | 关系上的属性设为 / 加减（设值时关系不存在就建） |
| `merge_node` | label, name, [props] | 有就沿用、没有就新建节点（props 只在新建时写） |
| `interact` | a, b, kind, [role, amount, text, key, log] | a 的关系档案里记一笔和 b 的来往（role 默认 to_me；key: true 是关键的事，马上重写总结；log: false 只算分量不进最近记录） |
| `relocate` | entity, to, [label] | 移到某地（解除持有） |
| `set_state` | entity, state | 设置人物状态（`null` 清除） |

---

## 3. 状态 `states/<name>.json`

```json
{
  "name": "asleep",
  "label": "Zzz",
  "description": "is asleep",
  "targetable": false,
  "wake_priority": 1.0,
  "ends_on_routine_change": true,
  "on_exit": []
}
```

引擎只知道"状态会挂起决策"，不知道"睡觉"是什么：

- 处于状态中的人**不做决策、不响应普通 trigger**；
- `ends_on_routine_change`：routine 时段切换时结束状态；
- `max_hours`：这个钟头没有日程段管着的人（没写日程、或在日程的空档里），进入状态满这么多游戏小时就结束（0 = 不限）；
- `wake_priority`：优先级 ≥ 该值的 trigger 会打断状态（1.0 = 只有最紧急的事件）；
- `targetable: false`：别人不能对他执行动作（交谈、给东西……），也不会出现在"在场的人"里；
- `on_exit`：结束时执行的操作列表（如恢复体力）；
- `label`：客户端头顶气泡 / 调试面板显示的文字。

Routine 里用 `"action": "sleep"` 让角色在该时段去执行这个动作：

```json
{ "start": "21:00", "end": "06:00", "location": "Cottages", "activity": "sleep", "action": "sleep" }
```

---

## 4. 物品原型 `archetypes/<name>.json`

世界文件里写 `{"name": "Stove", "archetype": "stove", ...}`，原型字段会被深合并到物品下面（物品自己的字段优先）。
原型之间可以用 `"extends": "<另一个原型>"` 继承。

```json
{
  "archetype": "vegetable",
  "item_kind": "ingredient",
  "portable": true,
  "value": 4,
  "effects_on": [
    {
      "target": "kind:stove",
      "consume": true,
      "ops": [ { "op": "spawn_item", "archetype": "meal", "held_by": "@actor" } ]
    }
  ]
}
```

| 字段 | 说明 |
|---|---|
| `item_kind` | 类别；`effects_on.target` 用 `kind:<kind>` 匹配该类全部物品 |
| `portable` | `false` = 固定物（炉子、篝火），不能捡，客户端按"设施"显示 |
| `effects_on` | 把此物品 `use_on` 到目标上时发生什么（合成、加燃料……）；`@actor` 为使用者 |
| `accepts_from` | 固定物可接受的物品类别，用于提示 NPC / 玩家 |
| `script.initial_state` | 生成时写入的初始属性（如 `{"need_log": 8}`） |
| `script.on_tick` | 随时间变化（`add_prop` + `delta_per_sec`，`derive_bool`，`ensure_kind`，`rule`） |
| `script.alerts` | 属性达到阈值时发出警报，作为突发 trigger 推给 NPC（`critical` / `urgent`）。只写 `when` 和说哪儿不对的 `message`；想要的变化从条件反推（`fuel ≤ 0` → 把 fuel 调高），用什么修由规划器从各物品的 `effects_on` 里找，不写 `prefer_kind` |
| `script.lore` | 给 LLM 看的说明 |

`spawn_item` 和 `ensure_kind` 的生成规则里也可以写 `"archetype"`。

### 规则 `rule`（让世界"发展"）

`on_tick` 里的 `rule`：条件全部成立时执行一串操作，可选广播一条新闻。

```json
{
  "op": "rule",
  "id": "built",
  "when": [ { "op": "prop_lte", "entity": "@self", "prop": "need_log", "value": 0 } ],
  "do": [
    { "op": "spawn_location", "name": "Workshop", "adjacent_to": "@here" },
    { "op": "spawn_item", "archetype": "workbench", "located_at": "Workshop" },
    { "op": "delete_entity", "entity": "@self" }
  ],
  "announce": "The Workshop is finished!"
}
```

- `@self` = 物品本身，`@here` = 物品所在地点；
- `once`（默认 `true`）：只触发一次；
- `announce`：写进世界大事记（客户端弹出 "News: …"，调试面板 `~` 里有 "Village news"），并作为 `news` trigger 推给所有 NPC。

建设玩法就是这么搭的（见 `content/village/`）：工地有 `need_*` 属性 + 警报（`need_log > 0`：想把它减下去），
材料原型的 `effects_on` 把 `need_*` 减 1，`rule` 在全部满足后生成新地点、新设施和下一个工地。

### 大地图 / 区域格子 / 蓝图（Elin 式建设）

**区域 = Location**。世界文件里给地点写大地图坐标和格子尺寸：

```json
{ "name": "Village", "tags": "hub,build", "map": [0, 0], "grid": [24, 13] }
```

- `map`：大地图坐标。旅行动作（capability `travel`）的耗时 = `duration` × 两地距离（至少 1）。
- `grid`：区域格子尺寸（默认 20×12，四周一圈留给出口）。
- 物品可写 `"pos": [x, y]`（左上角格子）；不写则自动找空位。固定物按 `footprint: [w, h]` 占格子，可携带物只占一格、互不重叠。

**蓝图**：原型里带 `blueprint` 就能被玩家（B 键）或规则放到格子上：

```json
"footprint": [3, 2],
"blueprint": {
  "label": "Bakery",
  "description": "Bakes wheat into bread.",
  "zone_tags": ["build"],
  "requires": [ { "op": "count", "archetype": "workbench", "gte": 1, "message": "Build a Workshop first" } ],
  "order": 20
}
```

- `zone_tags`：只有带这些 tag 的区域能放；`requires`：条件（`@actor` = 放置者，`@here` = 区域）。
- 引擎只负责放置；怎么建成由工地自己的 `alerts` + `rule` 决定（见 `content/village/`）。
- 建成时在原位生成建筑：`{"op": "spawn_item", "archetype": "oven", "located_at": "@here", "x": "@self.x", "y": "@self.y"}`，再删掉工地。
- `spawn_item` 不写坐标时用 `"near": "@self"` 放在某物附近。

**NPC 自己发起建设**：用一个固定物（如 `village_plan`）的 `rule` + `count` 条件，在条件满足时 `spawn_item` 下一个工地。

条件 `count`：`{"op": "count", "archetype": "oven" 或列表, "kind": "...", "location": "@here", "gte": 1, "lte": 0}` —— 统计物品数量（生成的物品会记下自己的 `archetype`）。

接口：`GET /api/build/blueprints`（当前区域可建列表及不可建原因），`POST /api/build {"archetype", "x", "y"}`。

### Routine 只写几点在哪儿

```json
{ "start": 8, "end": 17, "location": "Field", "activity": "work the plots", "social": false }
```

日程只说什么时候在哪儿（可选 `action`：到了进入的持续状态，如 `sleep`、`work`）。
不能写"用什么、做什么"（`goal`、`item_kind`、`craft`……）：那是替 NPC 写脚本。饿了吃什么、要不要自己做，
由需求（饥饿等）和规划器根据现有的动作决定。

没有雇佣：日程是她自己的安排，不写给谁干、不写工钱（旧世界文件里的 `for` / `pay` 读的时候丢掉）。

用大模型的人：每一段在开始前一个钟头作为一条「班」（shift）放进她的待办清单，写着几点到几点、还有多久开工。
去不去、什么时候动身由她看着清单定，也可以 `Drop to-do` 说不去（写明为什么）；代码不拽她过去，
大模型这拍选的事办不成时才照清单兜底。代码只记事实：几点到（进日志），收工时没去的记一笔「Missed」进日志和她的记忆。
班是她自己的事，不欠谁，没有契约后果。

对话里答应的事是契约（图里的 `:Contract`）：被答应的人决策时看得到一段「What Others Owe You」——
谁答应了什么、办没办、说了不办（和理由）。怎么反应由他自己定。
契约了结时引擎把事实报给规则 `after(contract(Outcome, Debtor, Owner, Kind, What), E)`
（Outcome：kept / broken / dropped），后果写在 `base/rules/contracts.pl`：被欠的人的档案里记一笔——
办成 `kept_word`、送到了 `delivered`、没办 `broke_word`（关键的事）、说了不办 `dropped_word`，被欠的人记住这件事。
数值都是 `const/2`，别的内容包可以另写 `after(contract(...))` 加后果。

给人弄东西也是契约（`kind: deliver`，节点上 `item` = 要的那类东西）：
- 对话里答应给对方弄一样东西（回话的 `promise`）：她欠对方一份，没有酬劳。
- 委托板（`agent/job_board.py`）上的委托：还没人接的 deliver 契约（`to` 为空），酬劳 ≈ 市价 × 1.2、不超过挂的人手上的钱。
  有人决定去办（`Fulfil request`）或对话里答应了这样东西，就接下那张（`to` 换成他，酬劳照旧）；
  没接过的人直接把东西交过去也算接下、送到了。没人接的一天后撤下（`withdrawn`），挂的人自己弄到了也撤下；
  接下了的不撤，放不放弃由办的人定（`Drop to-do`）。
- 东西交到对方手上（`give`）就送到了，收尾时付酬劳（她亲手交的才付），后果走同一条规则：送到 +2，没送 / 说了不送同上。
- 挂委托的人在「What Others Owe You」里看得到：还没人接、谁接了、送到了没有、付了多少、撤下了（为什么）。
- 旧存档里的 `:Request {poster, kind, ...}` 节点启动时换成契约。

### 合约（`agent/contract_types.py`、`agent/deals.py`）：只有一种——把一个目标交给别人

合约只有一种：**委托人**把一个**目标**（一串条件，写法和规划器的目标一样）交给**接活的人**，付规则定的价钱。
买、卖、点菜、定做、托人带东西、请人帮忙都是它，东西是做的、买的还是本来就有不管——接活的人的规划器自己找办法：

| 说法 | 目标 | 谁付谁 |
|---|---|---|
| 买一碗炖菜 / 点菜 / 定做一把菜刀 | 我手上再多一件那一类的（`has_item 我 kind:x`，`count` = 几件） | 我付卖家 / 店主 / 铁匠 |
| 买柜台上那一碗 | 我手上有 `Bowl1` | 我付店主 |
| 卖一条鱼给商人 | 商人手上有 `Fish1`（我来办） | 商人付我（半价） |
| 托人带信 | Bea 手上有 `Letter1`（信是我的：他得到使用权） | 我付他 |
| 挂在委托板上（还不知道谁来办） | 我手上再多一件那一类的 | 送来的人拿酬劳（`job_board`） |
| 对话谈成的 | 大模型列出的条款（`agent/agreements.py`）：给东西换成目标，答应做的事换成那个动作 | 照谈好的 |

规则（`content/<包>/rules/*.pl`）只说：
- `deal_ok(委托人, 接活的人, 目标, 价钱, 在哪成交)`：谁肯接、多少钱（进来时价钱已经定了就是谈好的价）、在哪成交；
  base 的 `trade.pl`：挂着卖货委托的人卖那一类（货价 × 几件）、商人收手上有价的东西（半价）、活着又肯帮的人接别的（`help_rate` × 条件数）；
  diner：店开着，店主接菜单（`dish/2`）上的菜。
- `cannot_contract(委托人, 接活的人, 目标, 为什么)`：成不了的原因；
- `plan_contract(我, 委托人, 接活的人, 目标)`：规划器能考虑的几笔（我是委托人或接活的人）；
- `deal_patience(接活的人, 秒)` / `const(deal_patience, 秒)`：等多久没办成就撤（不写是一天；diner 店主接的单两个游戏小时）。

成交（`contract_types.place`）：
- **钱成交时就押出来**（`money.hold`）：委托人拿不出这么多，这笔不成。办成了按办成的比例放给接活的人，没办成的退回。
- **一手交钱一手交货**：接活的人手上（或他的店面容器里）就有、跟对方在一处的，成交时当场交过去，当场了结。
- 其余进接活的人的待办：`{"goal": "Achieve", "conditions": 目标}`，他的规划器自己找办法；`has_item` 的"再多几件"成交时换成"至少几件"。
- **使用权**（`(:Item)-[:ENTRUSTED {deal}]->(:Person)`）：目标里点名的委托人的东西（她的信）、接活的人成交时替他规划一次用到的委托人的东西（钱除外）、
  卖家准买的人从柜台自取的那几件。拿着、用着不算偷；在别人手上的可以跟主人要（动作 `ask_for`）。约定了结时收回：
  卖家的东西到了买的人手上就归买的人，借来还在用的人手上的，他的待办上加一条"还给主人"。
- **做好的归委托人**（`deals._put_by`）：接活的人把委托的东西弄到手，那一件当场归委托人（`OWNS`），先放在他身上（条款的 `kept`），
  等她来取或者给她送去。他不会把它当自己的：规划时不吃、不当材料、只递给主人，不算他的货，别的单也不会拿它交差；备齐以后他的待办就是把这几件交到她手上。钱还是交到她手上才放。
  撤单、作废、或者交的是另一件时，剩在他手上的又归他。钱这种成叠的不划，玩家替人弄的也不划（给哪一件她自己定）。
- **谁办成的**（`deals.check`，每个动作之后）：目标在接活的人的动作之后成立了就是他办成的；转包的人替他办成的算他的；
  他准对方自取、对方自己拿了的也算他的。别人让它成立的：能累加的（手上再多几件）基准往上挪，他还欠着；状态类的不用办了，谁也没违约。
- 接活的人不办了：整笔作废，押着的钱退回，借出去的直接还回去。等太久：`contracts.pl` 的 `tick` 按 deadline 撤单（`call_off`），玩家自己决定。

动作只写 `{"op": "contract", "with": "@对方", "goal": [...], "cash": "1"}`（`cash` 正：做的人是委托人；负：她来办、对方付钱）。
rpg 的 `buy` / `sell`、base 的 `buy_from`（店面容器里的）和规划出来的 `deal` 都是这样；钱够不够、在不在卖、多少钱都由规则查。

规划（`contract_types.planning_actions`）：`plan_contract` 列出的每一笔翻译成一个规划动作，当它一定办得成：
- 委托人：要在成交地点、钱够；效果 = 付钱 + 目标成立（编译器的 `achieve` 效果：多几件那一类、某件到某人手上、在某处……）；
  代价 = 钱 × `coin_weight` + 一点等待；
- 接活的人（卖东西）：要在成交地点、手上有那件；效果 = 收钱 + 东西交过去（她当场交）。卖东西是挣钱的办法，钱不够时才挑（`agent/money.py`）。
计划里这一步还原成 `deal` 动作（`c`、对方、目标 JSON、`cash` = 她净付多少）：执行时按同样的目标跟规则成交；成不了这一步失败，带着原因重新规划。
还要等别人办的，她的计划先停在这一步：
- 后面还有步骤（拿到以后要送人、要用）：记成一件在等这笔约定的打算（待办清单上的一条，`blocked_by` 里写着这笔约定）。约定开着就等着，
  不过期、也不重新规划，提示词里写在等谁；办完了下次决策时重新规划接着做，作废了照常再想办法。
- 找吃的（生存目标）不记：东西到手，饿了自然会吃。

另外规划器还认得委托板上别人的有偿委托：把那类东西交给他（`give`）、拿到酬劳——挣钱和花钱可以排进同一个计划。

`brain: routine` 的背景 NPC 和规则模式照旧直接照日程走。

日程本身也是契约（`agent/arrangements.py`）：每一段是一份**长期约定**（`:Contract {kind: 'arrangement'}`，`to` = 照它过日子的人），
每天照它生成一班 shift。都是她自己的安排（只是习惯）。约定只有 `open` / `ended`（日程改了，`ended_by`、`ended_t` 记着）。
世界文件里照旧写 `routine`：建世界时照蓝图对齐（加事件重写了某人的日程：没了的结束、新的记上），读旧存档时、
第一次用到某人的约定时，没有约定的人照 `Person.routine` 记上。之后 **`Person.routine` 是只读镜像**：
约定一变就照还有效的几段重写，给旧的读取方用（`routine.load_person_routine`、规则里的 `prop(P, routine, _)`、网页、存档）。
改日程要改约定，直接写 `Person.routine` 会在下一次约定变动时被盖掉。长期约定不在待办清单上，也不在「What Others Owe You」里。

---

## 5. PDDL 自动编译 `planning.json`

动作的 `requires` / `effects` 和物品的 `effects_on` 会被 `planner/compiler.py` 自动翻译成 PDDL，
不需要手写 `pddl_*`（那两个字段只给旧的寻路规划用）。自动翻译之后，再用 `planning.json` 手动剪枝。

### 怎么翻译

| 数据 | PDDL |
|---|---|
| `person_at` / `item_at` / `has_item` / `has_rel` / `link` / `unlink` / `relocate` | 谓词 `located-at` / `has-item` / `adjacent-to` … |
| 会被效果改写的数值属性（`add_prop`，如 `hp`、`need_log`） | 数值函数，用 ENHSP 求解 |
| 会被改写的布尔 / 枚举属性（`set_prop`、`set_state`） | 谓词 `is-<prop>` / `<prop>-is-<value>` |
| 从不被改写的属性条件（`item_kind`、`portable` …） | 静态谓词，事实在 problem 里预先算好 |
| `spawn_item` | 预留的「未出生」对象池；计划里写成 `kind:<类别>`，执行时绑定 |
| `any`、`when` | 拆成多个动作变体（`use_item--v1` …） |
| 每条 `effects_on` | 一个 `use_on--<工具类别>--<目标>` 动作 |

另外两点：
- 每个动作的执行者都限定为正在规划的角色，计划里不会让别人替他做事。
- 编译时会按目标做相关性剪枝：只保留能把目标所需事实往需要方向推动的动作。

翻译不了的部分会被丢弃，并写进报告：
- `count` 条件；
- 读取同一动作前面效果的 `when`；
- `min` / `max` 截断（当作近似处理）；
- `interact`（它的效果是 LLM 写的 Cypher）。

### 剪枝配置

```json
{
  "exclude_actions": ["attack", "talk", "use_on--*--site"],
  "actions": {
    "use_item": { "drop_requires": [2], "drop_effects": ["set_prop:mood"] },
    "move": { "pddl": { "pre": ["(located-at ?c ?from)", "(adjacent-to ?from ?to)"],
                        "eff": ["(not (located-at ?c ?from))", "(located-at ?c ?to)"] } }
  },
  "drop_props": ["hp"],
  "drop_relations": ["VISITED"],
  "exclude_items": [], "exclude_kinds": ["note"],
  "people": "all",
  "spawn_pool": 2, "spawn_pool_by": { "plank": 4 },
  "max_variants": 8,
  "relevance": true,
  "fallback": ["Collect item"]
}
```

| 键 | 作用 |
|---|---|
| `exclude_actions` | 不参与规划的动作，支持通配符（`use_on` 排除全部交互，`use_on--*--site` 只排除交给工地的） |
| `actions.<名>.drop_requires` / `drop_effects` | 丢掉某些条件 / 效果：写下标，或 `"op"` / `"op:<prop、rel、archetype 或 state>"` |
| `actions.<名>.pddl` | 自动版本不满意时手写 `pre` / `eff`（用编译器的谓词名，参数名是 `?<参数名>`） |
| `drop_props` / `drop_relations` | 整个属性 / 关系不参与规划（例如去掉 `hp` 后问题变成纯 STRIPS，改用 Fast Downward，更快） |
| `exclude_items` / `exclude_kinds` / `people` | 从规划对象里去掉物品 / 人（`people` 可写 `"all"` 或名单，规划者本人总在） |
| `keep_items` | 对象剪枝时永远保留的物品（规划器自己用：挑中要卖掉换钱的东西，类别没被别的动作用到也不能剪） |
| `unroll_counters` / `max_levels` | 小整数计数器（工地还缺几根木头、树上还有几根）展开成档位谓词，问题变回经典规划，用 Fast Downward 而不是 ENHSP（交 6 根木头 1.4 秒 → 0.3 秒）。只展开整数、动作只加 / 减 / 设成整数常量、条件只和常量比的；档位要多少建多少（只减的到开局的数，会加的到它要比的数再加一步），`max_levels`（默认 50）只是安全上限，超过的照旧是数值 |
| `count_as` | 按数量算的东西怎么表示：`"numbers"`（默认）数量就是数值变量、计数器也留着数值，交给常驻的 ENHSP（要 Java 和 up-enhsp；交 20 根木头约 0.1–0.4 秒，计划最短）；`"levels"` 用档位对象、计数器展开，经典规划交 Fast Downward（不用 Java，大问题慢）。两层规划的上层总用 levels |
| `count_items` / `count_min` | 一模一样的东西按数量算，不一个个当对象（默认开）：同一类、不变的属性全一样、没被动作 / 目标点名、会变的只有"在哪"（地上某处 / 谁手上 / 还没生成），且至少 `count_min`（默认 3）件。只记"某处有几个"（`cnt-<类>-at`、`-held`，数量用 `n0`..`nK`，K 按问题算：目标还差几个、每类现有的加上来源能生成的、一个动作一次要几个，最多 `max_levels`），动作改成"从哪儿少一个、到哪儿多一个"；工具只要求在手上（"不是 n0"）；还没生成的当作取之不尽，能生成几个由来源决定（树上还有几根）。没有"先捡哪根"的组合、也不受预留个数限制：交 12 根木头从 20 秒解不出到一秒内。计划里写成 `kind:<类>`，执行时按动作参数从哪来（地上 / 手上）绑到真的那件 |
| `require_actions` | 计划里一定要用到的动作（规划器自己用：大模型点名了办法 `method`，比如 `buy`）。这些动作多一个 `(used-<名>)` 效果，目标里要求它成立 |
| `spawn_pool` / `spawn_pool_by` | 每种可生成物品预留几个对象（需要 4 块木板就至少给 4） |
| `max_variants` | `any` / `when` 拆分变体的上限，超出时丢掉该效果 |
| `relevance` | 是否按目标做相关性剪枝 |
| `fallback` | 规则规划失败后改用编译 PDDL 重试的目标。支持 `Collect item` / `Accumulate items`（`kind:` 或点名的物品）、`Use item` 和 `Use item on`（编译 PDDL 只负责把工具拿到手，最后走过去用还是规则排）；base 默认四个都开。规则只会捡地上的东西，箱子里的、要买、要先做或先采集的靠这一步。列表整个覆盖前面包的，不是追加 |
| `narrow_types` | 物品类别变成 PDDL 子类型（`k-log` 等），参数能收窄时自动收窄；只有一个可选对象（例如规划者本人）时直接代入常量 |
| `negative_needs` | `"initial"`：删除效果只有在初始状态里有对应事实时，才算对否定前提有帮助（能剪掉大量无关动作）；`"all"`：保守，全部保留 |
| `prune_objects` | 去掉与剩余动作无关类别的物品 |
| `max_hops` | 只保留离规划者 N 步以内的地点及其中的物品（`null` 表示不限） |
| `max_per_kind` | 每类物品最多保留几个，离得近的优先（`null` 表示不限；基础包默认 12）。计数类目标还差得更多时，至少留够那么多 |
| `horizon` | 视野（跳数，基础包默认 6）：这么近的按她知道的排到每一步；更远的东西只当"大概在那里"（信念可能过时），计划排到走过去为止，到了亲眼看过再接着规划。计数类目标只在第一步就在远处时这样；隔着锁着的门、开着的路走不到的，照原来一次排完。`null` 表示不分远近 |
| `knowledge` | `"belief"`（默认）：规划只用人物知道的地点和物品，位置取他以为的位置；`"omniscient"`：全知 |
| `hierarchy` | 两层规划（`planner/hierarchy.py`）。`"plan"`（默认）：先走两层规划，上层（不排走路：没有 move、不按相邻一步一步走；两地的代价查一张表——每两个地点之间的跳数，只在她停得着的地方之间用：一个"直接过去"的动作，代价查表，别处的东西 = 两地的代价 + 那里的动作；`AITOWN3_TRAVEL=from` 改成每个动作带上"上一步在哪"，较慢）挑办法、定顺序（上层先不考虑放下东西（`drop`）求一次，问题小一半、翻译快一倍；求不出来再带上它重求，`AITOWN3_UPPER_TRY_WITHOUT=` 留空关掉）；下层照上层计划在完整动作上模拟，每一步前补上走路，不再求解。某一步走路也做不了（门锁着、缺一样东西），就单独规划一段"让这一步做得了"接在前面再接着做（最多补 3 段）；她知道锁着的门后面上层当作走得到、多算开门的代价，拿钥匙开锁由这一段补上，开不了才说"你去不了 Vault"。补不出来就排除没选中的办法、按完整动作求一次。计数类目标（还缺 6 根）上层只往前迈一步（缺 ≤ 5），挑出的办法由下层求解一次做完全部（下层也不排走路：同样两地的代价查表，要的数量不多（≤ `AITOWN3_LOWER_FD_MAX`，默认 20）交 Fast Downward、多了交常驻 ENHSP，求完按地图补上走路；`AITOWN3_LOWER_NO_WALK=0` 改回带 move 求解）；挑的办法做不完（附近只有两根）就不再自己换办法，说出缺口（"the way you picked (pick up then use on) can't get it all done"），交给她自己想。不适合分层（目标是走到某处、上层带数值）时退回平面规划；`"diagnose"`：平面规划，失败时用上层找缺的那一环（"你不会做 stew""你去不了 Cottage"）；`"off"`：不用。环境变量 `AITOWN3_REFINE=0` 关掉"补走路"（下层总是求解） |

### 远近分级（`agent/lod.py`）

只模拟玩家附近的人：玩家所在的地方往外 6 步以内（沿地点的真实连通，环境变量 `AITOWN3_ACTIVE_HOPS` 改，
`off` 关掉）的人照常模拟；更远的人这一拍完全跳过——不同步、不决策、不饿、不嘀咕。对他们来说时间停住了：
玩家走近时从停下的地方接着过，**不补算**这段时间（没饿、没回血、没按日程挪地方）。不在任何地方的人照常模拟。
没有玩家的世界（测试、纯 NPC 模拟）所有人都模拟。回血、地盘、市场这些全局规则照旧对所有人。

### 钱（`agent/money.py`）

钱只有一种：一张张的钞票（`item_kind = cash`，原型 `cash`，base 包里有，diner 包换成它自己的）。
谁手上有几张就是有多少钱；付钱就是钞票转手，钱不会凭空多出来或消失（建世界时的起始钱除外）。
引擎里付钱、查钱、发钱只走 `agent/money.py`：`have(world, 谁)`、`pay(world, 谁, 给谁, 几张)`、`mint(world, 谁, 几张)`。
委托板的酬劳、约定里的付钱、内容动作的买卖都走它。

- **动作里**：条件 `{"op": "money_gte", "person": "@c", "value": "@i.price"}`（手上够不够），
  效果 `{"op": "pay", "from": "@c", "to": "@seller", "amount": "@i.price", "scale": 0.5}`（向下取整，手上不够就给有的那些）。
- **世界文件**：人物的 `coins: N` 是起始的钱，建世界时换成 N 张钞票。旧存档（人身上的 `coins` 数、`coin` 铜板）
  在读档和服务器启动时自动换成钞票（`money.migrate`）。
- **清单和提示词里**钞票不一张张列，合成 "N cash"（`money.fold`）。

钱在规划里单独算，不进主规划：卖东西能卖"任何有价的东西"，钱一进来相关性剪枝就失效，问题也变成数值的。
一样的钞票在规划器里本来就按张数算（`_collapse_counts`），不会因为钞票多而变慢。

- **哪些动作花钱 / 挣钱**从内容里认：效果里有 `pay`、本人（第一个参数）付出的是花钱（`buy`），收到的是挣钱：按某件东西的价格算的（`sell`，`"amount": "@i.price"`），或每次固定数目、可以做好几次的（打零工、卖艺……，`"amount": 3`）。
- **规划里的钱数**：每个人手上几张钞票写成快照里的 `coins`（`money.with_cash_counts`，只在规划里用）。
- **主规划**去掉 `coins`（`money_gte`、`pay` 都不管）、不带挣钱的动作；两层规划的上层里，花钱动作的代价加上 价格 × 人物的 `coin_weight`（一枚金币顶走几步，默认 1），这样"买"和"自己做"能比。
- **算账**：计划要花的超过手上的，就挑挣钱的办法凑够差额（计划要用的东西不卖；先挑每枚金币最省力的），再带上 `coins` 整个求一次，先挣后花的顺序交给规划器。
- 凑不够就如实说："you're short 6 cash (this costs 8, you have 2)"，再附上委托板上别人挂的有偿委托作为挣钱门路。
- 目标本身是钱（攒够多少）时不拆。价格用物品的 `price`（市场规则设的），还没有就按 `value`。

### 规划做不成时：缺口怎么回到大模型

- 规划失败时，结果里除了文字（`error`），还有结构化的缺口 `gaps`，一种形状：`{"kind", "what"}`，能直接去补的再带 `next`（要去做的目标）。`kind` 有 `learn`（`what` = 做不出的东西）、`reach`（去不了的地方）、`unread`（没读过的一件东西）、`money`（差几枚；`next` = 委托板上她可以接的有偿委托）。
- 大模型选的目标做不成，就记成打算（待办清单上她自己的一条，`own`，`blocked_by` 里一项 `clue` 带着 `gaps`）。新记下的会推一个触发器（`intent_stuck`，优先级 0.6，不打断手上的事），下次决策时她先想想怎么补上。
- 差钱、委托板上又有她做得了的有偿委托时，游戏循环直接先接下委托挣钱（`Earning first: ...`），原来的事留在打算里，钱够了自动接着做。
- 目标在规划视野（`planning.json` 的 `horizon`）外时，计划只排到走到第一个远处地点：目标记在清单上，这段路是它下面的一步（`deps.add_leg`），到了再展开下一段；半路被打断，从眼下的地方重新展开。
- 去过一处、她知道的和手上的都没变，又要去那里：不再自动接着做，推 `intent_stuck` 让她自己定（`intents.sign`）。
- 不想管的用 `Set aside to-do` 先放下：不会自动接着做、不占名额，托给别人的约定照常；人到了那里、又知道了哪里有它缺的东西时提醒一句，用 `Do to-do` 再拿起来。旧存档的 `Person.intents` 读档时由 `intents.migrate` 搬进清单。
- 决策可以带 `method`（一个动作名，比如 `buy`）：计划里一定用它（`require_actions`）；不带就由规划器按代价挑。
- 对话里也看得到卡着的事（最多两件），可以顺口提、请人帮忙；客户端"知道的事"页有一栏 "Meant to do, but can't yet"。
- **托人帮忙**：卡在一样东西上（目标就是要它：`Collect item` / `Accumulate items` / `Use item`，或缺口是 `find` / `learn` 一样东西），
  提示词里那一条后面写 "someone could get you X (Ask for help)"。决策目标 `Ask for help`（args = [那类东西]）：
  - `target_entity` 写一个人：去找他聊（换成 `Gain information`，reason 写明来托他什么）；他在回话里 `promise` 了，就是他欠她的一份 deliver 契约（她在委托板上正好挂着这个，就是接下那张，酬劳照旧）。
  - 不写人：挂上委托板（一笔 `request` 合约，见上面「合约类型」；酬劳照常从她手上的钱出）。
  - 已经有人答应了这样东西、或委托已经挂着：不再托，日志里说为什么。
  打算本身不记托了谁，每次从契约里查（`intents.waiting_on`）：有人答应 / 委托挂着，提示词和对话里写在等谁（"waiting: Bea promised to get you water"），打算不会过期；
  东西交到她手上，下次重新规划就做得成了；对方放弃、委托撤下，就又是单纯卡着，可以再托别人。

### 人物知识（`knowledge: "belief"`）

一个人知道的一切都是同一种关系 `(Person)-[:KNOWS]->(x)`，看指向什么（`agent/knowledge.py`）：

- `-> (Location)`：知道的地点（`seen = true`：到过、亲眼看过）；
- `-> (Item)` `{loc, holder, t, source, locked}`：最后一次看到或听说某个物品在哪（门还记着锁没锁）；
- `-> (Fact)`：知道的事。传言也是 Fact（`rumor: true`，未必是真的，可以 `ABOUT_FACT` 它说的那件真事）。
  世界文件里照旧写 `facts` / `rumors`，建世界时都变成 Fact。
  写了 `"depth"`（1 谁都能听 / 2 跟自己有关 / 3 不轻易说）的，人们闲聊时会主动说起，跟谁熟才说得深
  （`agent/small_talk.py`）；没写的从不主动说，线索、公告就别写。

地点、物品是信念，会过时，看一眼就更新；事实只会多。规则里用 `reads(rel('KNOWS', 'Fact'))` 只读指向 Fact 的那些。
旧世界 / 旧存档里的 `KNOWS_PLACE`、`SAW`、`KNOWS_FACT`、`BELIEVES` 和 `:Rumor` 在读档、服务器启动时换成这套（`knowledge.migrate`）。

- **要学的规则**（`agent/rules_known.py`）：什么开什么锁、哪个机关弄动什么，写在说明它的那件 `facts` 里：
  `"rules": [{"op": "works_on", "tool": "kind:bronze_sphere", "target": "StonePedestal"}]` 或 `[{"op": "causes", "do": "OldWinch.turn"}]`。
  只是指过去，效果仍以物品的 `effects_on` / `accepts_from` / `script.actions` 为准。知道这件事才会照着规划；不知道的只晓得门锁着、机关能动。
  `"plain": true`：亲眼看过对象也就明白了（铜锁配铜钥匙）。亲手做成一次也算学会。没有哪件事说到的规则，谁都当常识。
  载入世界时查每条规则真有、学得到、不是只能在它自己打开的门后面学到（`director/rule_sources.py`），有问题写进日志。
- **目标要有根据**（`agent/claims.py`）：大模型做决定时把想要的结果写成条件（`when_done`），点了名却不存在的东西不接，
  记进 `Person.doubts`，以后决策和对话的提示词里都标明"没有根据"。还没看过的地方照样可以去看一眼。
- **开局**：知道起始地点及相邻地点，以及那里的东西。世界文件里可以按人物补充：
  `"knows": { "places": ["Market", "Farm"], "items": ["SecretKey"] }`，或者 `"knows": { "all": true }` 表示全知。
  刚到这里的外来人写 `"knows": { "newcomer": true }`：只看得到脚下这一处，相邻的地方只知道有，不知道里面有什么、谁在那、门锁没锁。
- **观察**：游戏循环每次扫描、每个动作完成后，都会看一眼当前地点。新看到的东西写成信念；
  以为在这里、其实已经不在的东西删掉。有变化时写一条 `observation` 记忆，LLM 回忆和对话时能检索到。
- **过时**：信念可能是错的。比如东西被别人拿走了，到现场 `pick_up` 会失败，此时信念已被纠正，重新规划即可。
- **对话**：说话者的一句话里同时提到了物品（名字或类别）和它在哪（地点或持有人），听者就学到这条信念；
  说出的地点名也会成为听者知道的地点。
- **谁、哪里跟什么有关**（`agent/leads.py`）：找东西、找人、找地方卡住时，按这个决定去问谁、去哪看，最有关又近的在前。
  找的对象是一类东西（`fish`），或图里任意一个有名字的节点（`node:Finn`：人、地点、具体某件物品、知识、任务、势力……），
  都是同一种边、同一套找法。找人先去他常在的地方；跟他亲近的人、说到他的知识、同一个势力也都算联系；
  什么联系都没有时问附近的熟人。对方自己知道在哪，就照实记成她的信念（人在哪、东西在哪、去那地方的路）。
  不用另外标注，沿图里已有的关系推出来，几条路都通到同一个人就叠加：手上或那里有什么、卖什么（`sells`）、东西是谁的（`OWNS`）、
  会的手艺（`skills` × 配方的 `skill`）、在哪干活（`WORKS_AT`、日程）、地点的 `tags`、懂什么（`KNOWS` 的 Fact）。
  Fact 建的时候打上类别标签 `kinds`：话里提到的类别自动认出来（只认英文的类别名），认不出的在世界文件里写
  `"tags": ["fish"]`。所以退休的老渔夫手上没有鱼竿，只要他知道一件说鱼的事，就跟鱼有关。
  她自己知道的事里提到的人和地方也算线索。
  存成一种结构化的边，按"她 + 类别"建索引，找鱼就直接翻到她名下跟鱼有关的几条，不把认识的人和地方都算一遍：
  `-[:EXPECTS {who, kind, rel, strength, conf, t, source, n}]->(Person|Location)`。
  `rel`：`has` / `sells` / `owns` / `skill` / `knows` / `works` / `tag` / `fact`（上面那几样），`close` / `tie`（跟那个人亲近 / 图里别的关系连着），`does`（见过他弄这个），
  `told`（别人指点的），`asked`（问过他，一天内不再为同一类东西去问）。两百条鱼也只有一条边，`n` 是件数。
  边在有事发生时顺手改：看一眼一个地方、见到一个人、听说一件事，变了才写。所以这是她的印象：Bo 不卖菜了，
  要再见到他才知道。分数（路程、刚问过谁）用的时候现算，路程从她在的地方一圈圈往外找，找齐就停。
  一条线索都没有时，才去没看过的地方，近的在前。旧存档读回来时补一遍（`leads.backfill`）。
  `-[:LAST_SAW {loc, t}]->(Person)`：上次见到他在哪，找人按这个去，到了不在就记成不知道。
  类别之间的关系从采集和配方推出来（鱼 → 鱼竿、鱼塘），不用另写。
  别人指点的人和地方要世界里真有、说的人自己也认识，才记下来。
- **先粗排去哪，走到了再精排**（`agent/coarse.py`）：听说瞭望塔有鱼竿、却没见过是哪一根，规划时就在那里摆一件假想的，
  没把握的地方当作更远。计划一碰到假想的东西就停在走到那里；到了按亲眼看到的重新规划，没有就划掉、换下一处。
  连这样的印象都没有时，直接跟着线索去问人、去看，线索用完了才再问大模型。
  记得的东西超过 400 件时，规划只取跟目标有关、离得最近的几件；排不出来再放宽一次。
- **找人和去某地也按她知道的**：去她以为那人在的地方找，不在就去打听；没听说过的地方要先问到。日程、剧情交代的除外。
- **规划**：规则规划（`item_chain`）和编译 PDDL 都只看到知道的地点、当前地点的出口，以及有信念的物品；
  自己背包里的东西总是知道的。找不到时错误信息会提示"去探索或问人"。

数值问题由 ENHSP 求解，搜索参数默认是 `-h hadd -s WAStar`，可以用环境变量 `AITOWN3_ENHSP_PARAMS` 覆盖。
不加参数时，ENHSP 默认用贪心搜索，计划会长一倍左右。

各包的 `planning.json` 按加载顺序深合并：对象逐键合并，列表整体替换。

### 用法

- 看生成结果并试剪枝：`python scripts/pddl_compile.py <角色> <goal.json> [--set '<planning 片段>'] --solve`。
  会写出 `data/pddl/domain.pddl`、`problem.pddl`、`report.txt`。
- 规模测试：`python scripts/pddl_bench.py --scales 1 5 20 [--modes raw typed pruned capped] [--goals plank site] [--dump]`。
  它会合成不同规模的世界，比较各剪枝档位的求解时间和计划长度。
- 目标 `Achieve`：用条件描述想要的世界状态，写法同 `requires`。
  其中 `@self` 指规划者本人，`kind:<类别>` 表示任一该类物品。

---

## 6. 新增内容的步骤

1. 新动作：在 `actions/` 放一个 JSON；想让规划器使用就填 `capability`，并按能力签名排参数。
2. 新状态：在 `states/` 放一个 JSON，再写一个 `"enter_state"` 指向它的动作。
3. 新物品：在 `archetypes/` 放原型，在世界文件里用 `"archetype"` 引用。
4. 重启 web 服务并重建世界。加载错误（参数签名不符、引用了不存在的状态等）会在启动日志里列出。

---

## 6. RPG 系统（`content/rpg/`）

### 采集 `gathering/<id>.json`

```json
{ "id": "fell_log", "label": "Fell a log (axe)", "node": "tree", "tool": "axe", "stock": "logs",
  "yield": { "archetype": "log" }, "duration": 3 }
```

加载时展开成动作 `gather_<id>(c, node, [tool], l)`：在采集点（`item_kind` = `node`）旁边、手里拿着工具（`item_kind` = `tool`，可省）、采集点的 `stock` 属性 ≥ 1 → 存量 -1，产物到手上。
存量怎么恢复写在采集点原型的 `script.on_tick`（`add_prop` + `delta_per_sec` + `max`）。

### 配方 `recipes/<id>.json`

```json
{ "id": "spear", "label": "Spear", "inputs": [{ "kind": "log" }, { "kind": "stone", "count": 2 }],
  "station": "workbench", "output": { "archetype": "spear" }, "duration": 4 }
```

展开成 `craft_<id>(c, in1, in2, …, [station], l)`：手上有这些类别的材料（同类的是不同的物品），（站在 `station` 类别的设施旁）→ 材料用掉，产物到手上。最多 6 件材料。
「类别」对得上物品的 `item_kind`（大类，如 `food`）或 `archetype`（具体是什么，如 `kale`）；`kind:<x>` 目标、委托也一样。
可选 `skill`（练哪门手艺，内容规则可以读它）。规则那边能读到引擎从这些数据生成的 `recipe(Id, _{at, needs: [原型-件数], makes, skill})`，配方只写这一处。

两种都是普通数据动作：PDDL 自动编译，NPC 会自己「采石头 → 做斧头 → 砍原木」。玩家那边由服务端挑材料 / 工具：`GET /api/crafting`、`POST /api/do {"action", "target"}`。

### 钱和交易

- 人物的 `coins`（起始几张钞票）、`trader: true`（商人）写在世界文件里。
- **在卖就是挂着卖货委托**（`agent/sales.py`，`:Contract {kind: 'sale', to: 卖家, item: 那一类}`）：按类挂（"Mara 卖鱼"），
  没有 `for_sale` 这样的属性。挂和撤都由规则做（图操作 `offer` / `withdraw_offer`）：
  - 商人（`trader`）手上有他 `sells` 的那一类、又没挂着 → 挂上（`rpg/rules/market.pl`）；
  - 店面容器（`shop: true`，归谁看 OWNS 边，如 diner 柜台、base 的摊子 `shop_stall`——一箱货 `crate` 放上去是三个面包）里摆着的 → 主人按 archetype 挂上；放进去的没主的东西归容器的主人（`base/rules/trade.pl`）；
  - 卖光了（这一类一件都没了）→ 撤下。
- 卖家的货：手上拿着的，或他的店面容器里的。买：`buy`（跟在场的商人买他手上的）、`buy_from`（店面容器里的，主人不在也行，钱付给主人），
  或者只说哪一类（`args: {kind, seller}`，规划出来的 `deal` 就是这样）：卖家的货里挑一件。
  价钱是物品的 `price`（市场规则定），还没有就按 `value`。任何东西都能卖给商人（`sell`：拿价格的一半，向下取整）。
  都是当场办完的合约（`base/rules/trade.pl`）：没挂委托买不成，商人手上的钱不够半价就卖不成。
- 东西归谁看 OWNS 边：从别人的店面容器、箱子里拿走不付钱就是偷（`social.pl`）。规划器不替她计划去偷：快照里归别人（活着的人）的东西记 `theirs`，
  拿东西的动作（`take_out` / `pick_up` / `loot`）写着只在规划时生效的 `plan_requires`（不拿 `theirs` 的）；大模型自己点名要拿照样能拿，后果走偷窃规则。
- 客户端把容器里在卖的东西拖进包里是买（`buy_from`），按住 Shift 是直接拿（偷）。
- 条件里的 `value` 可以引用另一个实体的属性：`{"op": "money_gte", "person": "@c", "value": "@i.price"}`。
- `GET /api/trade/{npc}` 列出商人卖什么、你能卖什么。

### 关系档案（`agent/dossier.py` + `base/rules/dossier.pl`）

每个 NPC 对每个打过交道的人有一份档案，是给提示词看的。**没有好感分**：人对人的看法就是大模型给的一个称呼加一段总结，
规则不按它做任何判断。
- `(:Person)-[:REGARD]->(:Person)` 边上记**统计**：每种来往（kind）× 角色（role）的次数 `n__<kind>__<role>`、
  热度 `h__…`（这件事有多挂心，按半衰期淡掉）和上次时间 `t__…`，加上 `label`（称呼）、`first_at` / `last_at`。
- `(:Dossier {id: "A→B"})` 节点记**内容**：`summary`（第二人称的一小段总结）、`key_events`（最多 5 件，带时间）、
  `recent`（还没总结进去的最近几笔）。攒够 5 笔、或者来了一件关键的事（偷窃、挨打、毁约……），
  大模型在后台重写总结、挑关键事件、给**称呼**：一个不带人称的英文名词短语，可以带定语（"best friend"、"a trusted old customer"、
  "a stranger"、"a bitter enemy"、"the neighbour who owes money"）。没有大模型（规则模式、`AITOWN3_DOSSIER_LLM=0`）时，
  称呼按档案里有的来往挑（规则 `plain_label/3`，如偷过他的 → "a thief"；称呼不带人称，玩家在 Relations 里看「Lin: a thief」不会读反），总结用模板。
- 规则里发 `interact` 效果记一笔（见上面的效果表）；亲眼看到的事记成 `seen`。玩家自己不记档案，但 NPC 对玩家记。

**遗忘**（`dossier.pl`）：每种来往有半衰期（`halflife(Kind, Days)`），热度读的时候才按年龄折算（`on_mind(A, B, V)` 是各种来往
淡掉之后的分量之和），所以小事几天就淡了，偷窃要二十天，开局前的往事（`history`）不淡。提示词按 `on_mind` 挑「还挂在心上的人」，
淡了的就不提了；次数统计不忘。总结时没挑进关键事件的小事也忘了，只在统计里留个数。
别的内容包加 `halflife/2`、`say/3`（统计里怎么说）、`plain_label/3` 就能加新的来往种类。

- 人和人之间除了 `REGARD` 没有别的边，也没有「盟友」「一家人」「仇人」这种规则里的标签：
  - 档案里的怨恨不会自己变成敌对、挨打的人的朋友不会替他记仇、主人喜欢你也不等于能拿他的东西、
    互相喜欢不会自动结伙——这些都交给 NPC 自己看档案决定（对话、决策提示词里都有档案）；
  - 世界文件里的 `FAMILY_OF` 是开局前一笔不淡的往事（`history`），称呼 "family"；
  - 认识：有档案就算认识。`talk` 动作给双方各记一笔 `met`（分量 0），规划器的 `knows`、任务条件
    `{"op": "has_rel", "a": "<NPC>", "b": "@player", "rel": "REGARD"}`（NPC 对玩家有档案）都读这条边。
- 群体不给人打分：没有声望、没有忠诚（见第 7 节）。
- 界面：人物面板列出 NPC 对每个人的档案卡（称呼、总结、关键事件、统计），人物列表里有「你对他来说是谁」；
  玩家的 Relations 菜单列出每个人怎么称呼你（`GET /api/relations`）。
- 对话：NPC 的提示词里有她对对方的档案（称呼、总结、关键事件、最近、统计）；一段对话给双方各记一笔 `talk`，不打分。
- 世界文件里的 `FRIENDS_WITH` / `LIKES` / `RIVALS_WITH`、`trust_toward_player` 和群体的 `standing` 是开局前的往事：
  建世界时写成双方档案的总结、开局称呼（"an old friend"、"an old rival"、"a friendly face"……）和一笔 `history`；
  写的数字只用来挑开局称呼，不存。
- 旧存档：`FAMILY_OF` 读档时转成一笔 `history`（称呼 "family"），`KNOWS` 转成 `met`，档案里旧的 `family` 来往并进 `history`，
  旧的态度词 `attitude` 换成称呼；`FEELS` / `TENSION` / `FOND`、`ALLY`、朋友 / 对头边、群体的 `STANDING` 边、`join_standing`、
  `MEMBER_OF.loyalty`、`bonds` / `follows` / `trust_toward_player` 直接丢掉，新人（`recruit`）转成正式成员。

### 守恒（`planning.json` 里 `"conservation": true`）

东西只能采集、制造出来：
- `ensure_kind` 这类自动补货规则不再生效；资源都来自采集点（有存量、随时间恢复）。
- 任务线的奖励 / 物品动作不能 `spawn_item`：交出给任务的人手里真有的东西，或从他的钱里付。
- 剧情导演的 `adjust` 只能减（风雨、损耗），不能凭空加。
- 钱只在买卖时从一个人转给另一个人。

### 价格和商店（规则 `rpg/rules/market.pl`）

- 每个游戏小时按供需定价：`price = value × (基准数量+2)/(现有数量+2) × (1 + 0.15×需求)`，夹在 0.5–3 倍；买卖都按 `price`。
- 商人写 `"sells": ["axe", "rod"]`、`"shop_stock": 1`：某类缺货就成了他自己的目标（规则 `want/2`：`Collect item kind:<类别>`，规划器让他采集、制造或收购），拿到手就自动上架。
- 每类东西一个 `(:MarketGood {name: 类别, base, supply, demand, price, prev, factor})`；导演选项卡的市场面板是规则 `panel(_, market, Rows)`。

### 一伙人

- `kind: band` 的群体就是一伙人（群体见第 7 节）：没人会因为互相喜欢自动结伙，世界文件或导演写的才有。
  敌对又记仇的群体之间不做买卖：条件 `holds at_war(...)`。

---

## 7. 规则 `rules/*.pl`（Prolog）

动作 JSON 描述「一个动作本身做什么」；规则描述「世界里还有什么会因此成立 / 发生」：谁是谁的敌人、
什么算偷、偷了之后谁记下来、拿之前该提醒 NPC 什么。规则只写在内容包里，引擎不认识其中任何概念。
需要装 SWI-Prolog（见根目录 README）。各包的 `rules/*.pl` 按包的加载顺序全部加载。

**读世界**：每次提问前，引擎把图里你声明要读的部分变成事实，规则用这些谓词读（推演时会叠加假设）：

```prolog
reads(label('Person')).            % 要读的节点标签
reads(rel('OWNS')).                % 要读的关系类型
reads(label('Item', [damage, armor])).  % 只读这些属性（节点多、属性大时用）

node(Label, Id)                    % Id = 节点的 name
prop(Id, Key, Value)               % 节点属性（字符串是原子，布尔是 true/false）
rel(Type, A, B)  rel(Type, A, B, Props)  rel_prop(Type, A, B, Key, Value)
now(T)                             % 模拟时钟
sees(W, P)                         % W 看得见 P（引擎的感知；规则问到时才算，P 要已知）
```

每次提问只读这个问题用得到的数据：引擎从问题出发沿规则走一遍（`rules_core.pl` 的 `rule_needs/2`），
记下走到的子句里写死的标签（`node('Person', P)`）、关系类型（`rel('LOCATED_AT', …)`）和属性名（`prop(X, hp, …)`），
只读这些（每一份怎么读——部分属性、只读指向哪些标签——仍照 `reads/1` 声明）：时间流逝的回血不读物品和地点，
地盘不读物品，市场定价不读地点。写成变量的（`node(L, X)`）按那个文件的声明读；
问题里直接调用 `node` / `prop` / `rel`（如 `rel('KNOWS', 'Ada', F)`），或者走到 `call(变量)` 这种看不清的，照旧读全部声明。
所以**每个文件要声明它自己直接读的标签、关系和（部分读的标签上的）属性**，不能指望别的文件替它声明——
`test/test_rule_reads.py` 会查。

规划时问的那几条（`plan_contract`、`deal_ok`，和规划时托人、挂委托问到的）只看她这一片：
她知道的地方和隔壁、在那里的人、他们和她的东西、这些人拥有的东西（店面柜台）和里面装的
（`knowledge.rule_scope`、`rulebook.scoped`）。范围外的人、东西、地点不进事实；
`Person` / `Item` / `Location` 以外的标签（约定、阵营……）照旧整个读；有一头在范围里的边照读
（谁拥有她看得到的东西）。所以规则里按全世界数的东西（"全镇有几个卖家"）在规划时只数得到她这一片。

**引擎会问的东西**（都可以在多个包里各加一些）：

| 谓词 | 引擎什么时候问 | 用法 |
|---|---|---|
| `after(Event, Effect)` | 任何动作做完之后；还有不是动作的事（谈完一场话 `deed(...)`、新世界建好 `world_built`、界面上的入会 `ask_to_join(...)`……，引擎经 `rulebook.happen` 问） | Effect 是和动作 `effects` 一样的 op（写成 SWI dict），引擎照常执行；另见下面「引擎认得的效果」 |
| `tick(Effect)` | 时间过去（声明了 `tick_period(P)` 就只在跨过某个周期时；可以声明好几个；跳时间时逐段补算，最多 8 段） | 同 `after` 的 op；用 `every(P)` 限定每 P 模拟秒一次 |
| `tick_phase(Order, Phase)` + `tick(Phase, Effect)` | 同上，在 `tick/1` 之后按 Order 逐步问，每步之前重读世界 | 后一步要看到前一步的结果时用（先算地盘、再算谁控制哪里） |
| `want(Me, Goal)` | 排 NPC 的目标时（和日程一起） | 想做的事：`goal`、`target`、`reason`、`priority`、`source`，如商店缺货去补货 |
| `context(Me, Text)` / `context(Me, Other, Text)` | 写 NPC 的决策提示词 / 和 Other 对话的提示词时 | 加几行处境、关系，如属于哪些群体、欠了多少保护费 |
| `panel(Viewer, Name, Card)` | 界面要一块面板时（如 `economy`、`market`） | 一个 dict，原样交给客户端 |
| `forecast(Event, Text)` | NPC 决策前，对眼前的东西 | 给 NPC 的提示，原样放进提示词 |
| `react(Me, Choice)` | 每个 NPC 大约每秒一次（正在做事时给 `busy_since(Me, T)`） | 要不要丢下手上的事马上行动：`goal`、`target`、`why`、`text`、`plan`（`[[能力名, [参数...]], ...]`，引擎换成动作名） |
| `hostility(A, B, Why)` + `label/2` + `explain/4` | 战斗、界面、提示词判断敌对 | A 为什么敌视 B；标签给程序用，解释给提示词 / 界面 |
| `const(Name, Value)` | 引擎别处要用的常量 | 如 `combat_memory` |

事件 = 能力名（没有能力就用动作名）+ 动作参数（按声明顺序），如 `take('Ash', 'Berry1', 'Grove')`。

**引擎认得的效果**：动作 `effects` 的全部 op，加上
`transfer`（`from` 把至多 `count` 件 `kind` 类物品交给 `to`，如付钱）、`merge_node`、`set_rel_prop`、`add_rel_prop`（关系没有就先建）、
`note`（告诉做的人）、`report`（并进返回值）、`announce`（进新闻，NPC 会重新决策）、`remember`（写进 `who` 的记忆）、
`extend`（交给 Python 注册的同名扩展，见 `agent/rule_extensions.py`；目前只有 `new_group_story`：让 LLM 写新群体的名字和来历）。

**时间和随机**：`now(T)`、`day_length(L)`、`day(T, D)`（第几天，从 0 起，午夜换天）、`hour(H)`（现在几点）、`in_part(P)`（现在是不是这个时段：`night`、`morning`…，表在 `agent/dayparts.py`）、`every(P)`、`chance(Key, P)`（可复现：同一时刻同一个 Key 结果一样）。

**推演**：`if_done(Event, Goal)` 先收集 `after(Event, E)` 的全部效果当作假设，再证明 Goal，然后撤掉——
所以「做了会怎样」不需要另写规则，`forecast` 里直接用它。

例：一个新包规定「夜里拿走无主的东西，看见的人会记下来」，不改任何引擎代码：

```prolog
% content/night_law/rules/night.pl
night :- now(T), T > 50.
after(take(A, I, _), _{op: link, a: W, a_label: 'Person', b: A, b_label: 'Person', rel: 'WITNESSED',
                       props: _{crime: night_taking, victim: town, item: I}}) :-
    night, \+ owner(I, _), sees(W, A).
```

`base` 包的规则就是完整的例子：

| 文件 | 内容 |
|---|---|
| `social.pl` | 词汇（person / alive / owner…）、敌对的原因与优先级、偷窃、偷后的后果、拿之前的提示 |
| `ownership.pl` | 手上没主的东西归谁、送礼（转手、记 gift / returned）、买卖（转手、双方记 trade） |
| `combat.pl` | 打人之后：挨打的人、旁观者记一笔 assault，没被惹就动手算犯罪，告诉玩家对方还剩多少 HP |
| `time.pl` | 时间过去：没在打架的人回血（档案里的来往不用写回落：`dossier.pl` 读的时候按半衰期折算） |
| `dossier.pl` | 关系档案的词汇：每种来往的半衰期、统计里怎么说、没总结时的称呼、还挂在心上多少（`on_mind`） |
| `react.pl` | NPC 看到敌人：打得过就打（不在一处就先走过去），快不行又打不过就逃，只是群体有仇又不占上风就不招惹 |
| `groups.pl` | 群体：成员（沿 PART_OF 继承）、种类的默认特性、亲疏（只看结构：同伙、立场、地盘）、提示词、入会 / 退出、界面卡片 |
| `group_life.pl` | 群体随时间变化：地盘、控制者、张力 → 立场、外来者进驻、招募没归属的人、升格、解散；编年史 |

别的包：`rpg/rules/market.pl`（供需定价、商店缺货、上架）。

### 群体

势力、一家人、城镇、帮派、行会、朋友结的伙、狼群……都是 `:Faction` 节点。**种类只是一组默认特性**，规则只问特性，不认种类名：

```prolog
kind_traits(family, [kin, closed, homebound, feud]).        % 加一种群体：写一行
kind_traits(beast,  [attacks_on_sight, roving, closed, informal]).
trait(kin, bond, 4).                                        % 特性的机制：键 + 值
trait(militant, contest, 1.5).
```

群体自己在世界文件里写的 `traits`（如 `militant`）和种类的默认特性合在一起。数值键按连乘（`mult/3`）或相加（`sum/3`）用；
没有键的特性是开关（`closed` 外人进不来、`homebound` 成员不另立门户、`feud` 对敌对群体的人见面就打、`extorts` 收保护费、`polices` 管治安……，
全表见 `groups.pl` 开头）。人物身上的 `"faction": "beast"` 这种不是已有群体名字的，建世界时会变成一个以它为种类的群体。

动作之后的一切后果都从这里来：引擎的 `relations.consequences` 只是问 `after/2` 并照着写图；
游戏主循环每拍调用 `rulebook.tick`，同样只是问 `tick/1` 并照着写图。

例：火堆每个游戏小时自己少一点柴（只写规则，不改代码）：

```prolog
reads(label('Item')).
tick_period(12.5).
tick(_{op: add_prop, entity: F, label: 'Item', prop: fuel, delta: -5, min: 0}) :-
    every(12.5), prop(F, archetype, campfire), prop(F, fuel, N), N > 0.
```
