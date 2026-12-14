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

默认加载 `base`，再按名字顺序加载 `content/` 下其它带 `pack.json` 的包（如 `streets`、`village`）。

- `village`：边境村落的建设（工地、作坊、面包房……）
- `streets`：街头经济 — `cash` 付给摊档时进摊主口袋（不销毁），摊档卖完向码头 `wholesale` 进 `supplies`，
  `rent_book` 记房租，`collect_dues` 收保护费（全是规则：`streets/rules/street.pl`）
- `homestead`：据点里过日子的居民 — 饿了吃、困了睡、各有职业和爱好、产出进储物处（规则 `homestead/rules/`，见第 8 节）
- `diner`：一家餐厅的打工经济（世界 `worlds/diner.json`）— 顾客在 `diner_counter` 付一张 `cash` 换一碗 `bowl_of_stew`，钱进老板口袋；
  厨师从储藏柜拿两筐 `produce`，在 `stove` 上做 `stew_pot`（配方 `stew_pot`），放上柜台补四碗；菜贩从菜园采 `produce`（`pick_produce`）卖给老板。
  工钱走日程里的 `for` / `pay`（安排契约），钱只转手，全世界的钱数不变。全是数据，没有新规则
**按世界加载。** 每个世界文件写明自己用哪些包，建世界时只加载这些包和它们依赖的包：

```json
// worlds/homestead.json
{ "id": "homestead", "packs": ["homestead"], ... }

// content/homestead/pack.json
{ "name": "homestead", "requires": ["base", "village"], ... }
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
| `effects` | 操作列表，按顺序执行 |
| `duration` | 游戏内耗时（分钟单位与引擎时钟一致） |
| `enter_state` | 执行后让执行者进入该状态（只能用于单参数动作） |
| `planning` | 写 `false` 时自动编译的 PDDL 规划不用这个动作（玩家、LLM、routine 照常能用；如 `loot`：免得 NPC 为了搜身去杀人；`put_in` 也不进规划；`take_out` 进：自己的或没主的箱子在她知道的地方，她就知道里面有什么（`knowledge.filter_snapshot`）） |
| `narrative` | 可选，执行成功时的叙述文本，支持 `@` 占位符 |
| `talk` | 可选，`true`：开了工具的 LLM NPC（`AITOWN3_NPC_TOOLS`，见 `agent/npc_tools.py`）在对话里回话时可以亲手做这个动作，工具名 `do_<name>`。`self` / `here` 参数自动填，唯一的 `Person` 参数不给就是正在说话的人，其余参数由模型给名字。照常过 `requires` 和规则检查，后果同计划里执行（`after/2`、委托）。只标做起来快、在聊天当中做也说得通的动作 |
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
| `holds` | goal | 内容包规则（`rules/*.pl`）里的 goal 成立，如 `"would_ally(@other, @c)"`；规划时当作成立，执行时才检查 |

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

可选 `for`：这一段是答应谁的（雇主等），如 `"for": "Mara"`。

用大模型的人：每一段在开始前一个钟头作为一条「班」（shift）放进她的待办清单，写着几点到几点、还有多久开工、
答应了谁。去不去、什么时候动身由她看着清单定，也可以 `Drop to-do` 说不去（写明为什么）；代码不拽她过去，
大模型这拍选的事办不成时才照清单兜底。代码只记事实：几点到岗（准时 / 晚了多久，进日志），
收工时没去的记一笔「Missed」进日志和她的记忆。迟到、缺勤有什么后果（关系档案、工钱）由内容规则定。
班和对话里答应的事都是契约（图里的 `:Contract`）：`for` 写的那个人决策时看得到一段「What Others Owe You」——
谁几点到的、晚了多久、几点离岗几点回来、没来、说了不来（和理由）。怎么反应由他自己定。
契约了结时引擎把事实报给规则 `after(contract(Outcome, Debtor, Owner, Kind, LateH, AwayH, What), E)`
（Outcome：kept / broken / dropped），后果写在 `base/rules/contracts.pl`：被欠的人的档案里记一笔——送到了 `delivered`、守约 `kept_word`、迟到超过 15 分钟 `late`、
离岗超过 1 小时 `slacked`、没来 `broke_word`（关键的事）、说了不来 `dropped_word`；被欠的人记住这件事，对方的群体声望跟着变（`deed_effects`）。
数值都是 `const/2`，别的内容包可以另写 `after(contract(...))` 加后果（如扣工钱）。

给人弄东西也是契约（`kind: deliver`，节点上 `item` = 要的那类东西）：
- 对话里答应给对方弄一样东西（回话的 `promise`）：她欠对方一份，没有酬劳。
- 委托板（`agent/job_board.py`）上的委托：还没人接的 deliver 契约（`to` 为空），酬劳 ≈ 市价 × 1.2、不超过挂的人手上的钱。
  有人决定去办（`Fulfil request`）或对话里答应了这样东西，就接下那张（`to` 换成他，酬劳照旧）；
  没接过的人直接把东西交过去也算接下、送到了。没人接的一天后撤下（`withdrawn`），挂的人自己弄到了也撤下；
  接下了的不撤，放不放弃由办的人定（`Drop to-do`）。
- 东西交到对方手上（`give`）就送到了，收尾时付酬劳（她亲手交的才付），后果走同一条规则：送到 +2，没送 / 说了不送同上。
- 挂委托的人在「What Others Owe You」里看得到：还没人接、谁接了、送到了没有、付了多少、撤下了（为什么）。
- 旧存档里的 `:Request {poster, kind, ...}` 节点启动时换成契约；homestead 包自己的委托板（`:Request {who, wants, state}`）不动。

工钱：日程那一段写 `"pay": N`（要有 `for`），这一班到过岗、收工时 `for` 的人付 N 张钞票（最多付他手上有的），
双方都看得到（她的清单上写 pays N，对方那边写 paid N）。没去的不付。

不干了 / 辞人：决策目标 `End arrangement`（args = [对方名字]，reason 写为什么）。雇主选就是辞掉她，她选就是不干了：
她日程里写给对方的那几段拿掉、没上完的班作废（契约 `ended`），对方马上收到消息。后果由规则
`after(arrangement_ended(By, Debtor, Owner, Work, Why), E)` 定（base：被辞的人对雇主 -2，雇主对不干了的人 -1，双方都记住）。
`brain: routine` 的背景 NPC 和规则模式照旧直接照日程走。

日程本身也是契约（`agent/arrangements.py`）：每一段是一份**长期约定**（`:Contract {kind: 'arrangement'}`，`to` = 照它过日子的人，
`from` = 这段是给谁的，空 = 她自己的安排），每天照它生成一班 shift。`from` 不为空的是硬约定（答应别人的，失约有后果），
自己的安排是软约定（只是习惯）。约定只有 `open` / `ended`：辞人 / 不干了就是把给对方的那几份结束（`ended_by`、`ended_t` 记着）。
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
| `knowledge` | `"belief"`（默认）：规划只用人物知道的地点和物品，位置取他以为的位置；`"omniscient"`：全知 |
| `hierarchy` | 两层规划（`planner/hierarchy.py`）。`"diagnose"`（默认）：照常规划，失败时用上层找缺的那一环（"你不会做 stew""你去不了 Cottage"）；`"plan"`：先走两层规划，上层（编译出的动作去掉"自己在哪"、按路程算代价）挑办法，下层排除没选中的办法后排具体步骤。计数类目标（还缺 6 根）上层只往前迈一步（缺 ≤ 5），挑出的办法由下层一次做完全部；挑的办法做不完（附近只有两根）就不再自己换办法，说出缺口（"the way you picked (pick up then use on) can't get it all done"），交给她自己想。不适合分层时退回原来的规划；`"off"`：不用。上层带数值（金币等）的问题这一版不分层 |

### 钱（`agent/money.py`）

钱只有一种：一张张的钞票（`item_kind = cash`，原型 `cash`，base 包里有，streets 包换成它自己的）。
谁手上有几张就是有多少钱；付钱就是钞票转手，钱不会凭空多出来或消失（建世界时的起始钱除外）。
引擎里付钱、查钱、发钱只走 `agent/money.py`：`have(world, 谁)`、`pay(world, 谁, 给谁, 几张)`、`mint(world, 谁, 几张)`。
工钱、委托板的酬劳、内容动作的买卖都走它。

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
- 大模型选的目标做不成，就记成打算（`Person.intents`，带 `gaps`）。新记下的会推一个触发器（`intent_stuck`，优先级 0.6，不打断手上的事），下次决策时她先想想怎么补上。
- 差钱、委托板上又有她做得了的有偿委托时，游戏循环直接先接下委托挣钱（`Earning first: ...`），原来的事留在打算里，钱够了自动接着做。
- 决策可以带 `method`（一个动作名，比如 `buy`）：计划里一定用它（`require_actions`）；不带就由规划器按代价挑。
- 对话里也看得到卡着的事（最多两件），可以顺口提、请人帮忙；客户端"知道的事"页有一栏 "Meant to do, but can't yet"。
- **托人帮忙**：卡在一样东西上（目标就是要它：`Collect item` / `Accumulate items` / `Use item`，或缺口是 `find` / `learn` 一样东西），
  提示词里那一条后面写 "someone could get you X (Ask for help)"。决策目标 `Ask for help`（args = [那类东西]）：
  - `target_entity` 写一个人：去找他聊（换成 `Gain information`，reason 写明来托他什么）；他在回话里 `promise` 了，就是他欠她的一份 deliver 契约（她在委托板上正好挂着这个，就是接下那张，酬劳照旧）。
  - 不写人：挂上委托板（`job_board.post`，酬劳照常从她手上的钱出）。
  - 已经有人答应了这样东西、或委托已经挂着：不再托，日志里说为什么。
  打算本身不记托了谁，每次从契约里查（`intents.waiting_on`）：有人答应 / 委托挂着，提示词和对话里写在等谁（"waiting: Bea promised to get you water"），等着的时候不过期；
  东西交到她手上，下次重新规划就做得成了；对方放弃、委托撤下，就又是单纯卡着，可以再托别人。

### 人物知识（`knowledge: "belief"`）

每个人在图里有两类信念：`(Person)-[:KNOWS_PLACE]->(Location)`（知道的地点），
以及 `(Person)-[:SAW {loc, holder, t, source}]->(Item)`（最后一次看到或听说某个物品在哪）。

- **开局**：知道起始地点及相邻地点，以及那里的东西。世界文件里可以按人物补充：
  `"knows": { "places": ["Market", "Farm"], "items": ["SecretKey"] }`，或者 `"knows": { "all": true }` 表示全知。
- **观察**：游戏循环每次扫描、每个动作完成后，都会看一眼当前地点。新看到的东西写成信念；
  以为在这里、其实已经不在的东西删掉。有变化时写一条 `observation` 记忆，LLM 回忆和对话时能检索到。
- **过时**：信念可能是错的。比如东西被别人拿走了，到现场 `pick_up` 会失败，此时信念已被纠正，重新规划即可。
- **对话**：说话者的一句话里同时提到了物品（名字或类别）和它在哪（地点或持有人），听者就学到这条信念；
  说出的地点名也会成为听者知道的地点。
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
可选 `skill`（练哪门手艺，homestead 的规则读它）。规则那边能读到引擎从这些数据生成的 `recipe(Id, _{at, needs: [原型-件数], makes, skill})`，配方只写这一处。

两种都是普通数据动作：PDDL 自动编译，NPC 会自己「采石头 → 做斧头 → 砍原木」。玩家那边由服务端挑材料 / 工具：`GET /api/crafting`、`POST /api/do {"action", "target"}`。

### 钱和交易

- 人物的 `coins`（起始几张钞票）、`trader: true`（商人）写在世界文件里。
- 商人手上 `for_sale: true` 的东西可以买（`buy`：按物品价格付钞票）；任何东西都能卖给商人（`sell`：拿价格的一半，向下取整）。
- 条件里的 `value` 可以引用另一个实体的属性：`{"op": "money_gte", "person": "@c", "value": "@i.price"}`。
- `GET /api/trade/{npc}` 列出商人卖什么、你能卖什么。

### 关系档案（`agent/dossier.py` + `base/rules/emotions.pl`）

每个 NPC 对每个打过交道的人有一份档案，主要是给提示词看的：
- `(:Person)-[:REGARD]->(:Person)` 边上记**统计**：每种来往（kind）× 角色（role）的次数 `n__<kind>__<role>`、
  热度 `h__…`（按半衰期淡掉的分量）和上次时间 `t__…`，加上 `attitude`（大模型给的一个词）、`first_at` / `last_at`。
- `(:Dossier {id: "A→B"})` 节点记**内容**：`summary`（第二人称的一小段总结）、`key_events`（最多 5 件，带时间）、
  `recent`（还没总结进去的最近几笔）。攒够 5 笔、或者来了一件关键的事（偷窃、挨打、毁约……），
  大模型在后台重写总结、挑关键事件、给态度词；没有大模型（规则模式、`AITOWN3_DOSSIER_LLM=0`）用模板。
- 规则里发 `interact` 效果记一笔（见上面的效果表）；亲眼看到的事记成 `seen`。玩家自己不记档案，但 NPC 对玩家记。

**好恶从档案现算**（`emotions.pl`）：每种来往有半衰期（`halflife(Kind, Days)`）和对几种情绪的权重
（`weight(Kind, Role, Emotion, W)`：fondness / resentment / distrust / trust / attraction…），`emotion(A, B, E, V)` 把热度加权求和，
`regard = fondness − resentment`（−10..10），`warmth = regard + max(0, trust)/2`。时间不写数值：读的时候才按年龄折算，
所以小事几天就淡了，偷窃要二十天，开局前的往事（`history`）不淡。大模型给的态度词再偏一点（close +2、hostile −2…）。
别的内容包加 `halflife/2`、`weight/4`、`say/3`（统计里怎么说）就能加新的来往种类（如 homestead 的 `feelings.pl`）。

- 仇恨：`regard ≤ −6`（对玩家也一样）。互相 `regard ≥ 6` 自动结盟（`ALLY`），跌破 0 盟约破裂；
  玩家可以提出结盟：`POST /api/ally/{npc}`。
- 组队：`Person.follows = <队长>`，队员跟着队长走、不自己做决定；对方 `warmth ≥ 2` 或是盟友才会答应：`POST /api/party/{npc}?join=true|false`。
- 对话：NPC 的提示词里有她对对方的档案（总结、关键事件、最近、统计），回话的 `trust_delta` 作为一次 `talk` 的分量记进她的档案。
- 世界文件里的 `bonds`、`FRIENDS_WITH` / `LIKES` / `RIVALS_WITH` 和 `trust_toward_player` 是开局前的往事：建世界时写成双方档案的总结和一笔 `history`。
- 旧存档里的 `FEELS` / `TENSION` / `FOND`、朋友 / 对头边和 `trust_toward_player` 读档时直接丢掉。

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

- 结盟的人聚成一伙：一个 `kind: band` 的群体（群体见第 7 节），两伙之间的立场 = 两边成员互相 regard 的平均，每两个游戏小时重算：≥4 friendly，≤-2 rival，≤-5 hostile（敌对又记仇的群体之间不做买卖：条件 `holds at_war(...)`）。
- NPC 可以自己去结盟：目标 `Form alliance`（target = 人），规划器让他走过去 `propose_alliance`；对方 regard 够高才答应（条件 `holds` 问规则 `would_ally/2`，当面才知道）。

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

**引擎会问的东西**（都可以在多个包里各加一些）：

| 谓词 | 引擎什么时候问 | 用法 |
|---|---|---|
| `after(Event, Effect)` | 任何动作做完之后；还有不是动作的事（谈完一场话 `deed(...)`、新世界建好 `world_built`、界面上的入会 `ask_to_join(...)`……，引擎经 `rulebook.happen` 问） | Effect 是和动作 `effects` 一样的 op（写成 SWI dict），引擎照常执行；另见下面「引擎认得的效果」 |
| `tick(Effect)` | 时间过去（声明了 `tick_period(P)` 就只在跨过某个周期时；可以声明好几个；跳时间时逐段补算，最多 8 段） | 同 `after` 的 op；用 `every(P)` 限定每 P 模拟秒一次 |
| `tick_phase(Order, Phase)` + `tick(Phase, Effect)` | 同上，在 `tick/1` 之后按 Order 逐步问，每步之前重读世界 | 后一步要看到前一步的结果时用（先算地盘、再算谁控制哪里） |
| `want(Me, Goal)` | 排 NPC 的目标时（和日程一起） | 想做的事：`goal`、`target`、`reason`、`priority`、`source`，如商店缺货去补货 |
| `context(Me, Text)` / `context(Me, Other, Text)` | 写 NPC 的决策提示词 / 和 Other 对话的提示词时 | 加几行处境、关系，如属于哪些群体、欠了多少保护费 |
| `panel(Viewer, Name, Card)` | 界面要一块面板时（如 `economy`、`market`） | 一个 dict，原样交给客户端 |
| `plea(Dict)` | Storyteller 找剧情素材时 | 谁有难处、要什么：`who`、`need`（物品类别）、`severity`、`title`、`why`、`arc`、`stakes`、`note`、`people`、`reward` |
| `forecast(Event, Text)` | NPC 决策前，对眼前的东西 | 给 NPC 的提示，原样放进提示词 |
| `react(Me, Choice)` | 每个 NPC 大约每秒一次（正在做事时给 `busy_since(Me, T)`） | 要不要丢下手上的事马上行动：`goal`、`target`、`why`、`text`、`plan`（`[[能力名, [参数...]], ...]`，引擎换成动作名） |
| `hostility(A, B, Why)` + `label/2` + `explain/4` | 战斗、界面、提示词判断敌对 | A 为什么敌视 B；标签给程序用，解释给提示词 / 界面 |
| `const(Name, Value)` | 引擎别处要用的常量 | 如 `combat_memory` |

事件 = 能力名（没有能力就用动作名）+ 动作参数（按声明顺序），如 `take('Ash', 'Berry1', 'Grove')`。

**引擎认得的效果**：动作 `effects` 的全部 op，加上
`transfer`（`from` 把至多 `count` 件 `kind` 类物品交给 `to`，如付钱）、`merge_node`、`set_rel_prop`、`add_rel_prop`（关系没有就先建）、
`note`（告诉做的人）、`report`（并进返回值）、`announce`（进新闻，NPC 会重新决策）、`remember`（写进 `who` 的记忆）、
`extend`（交给 Python 注册的同名扩展，见 `agent/rule_extensions.py`；目前只有 `new_group_story`：让 LLM 写新群体的名字和来历）。

**时间和随机**：`now(T)`、`day_length(L)`、`day(T, D)`（第几天）、`every(P)`、`chance(Key, P)`（可复现：同一时刻同一个 Key 结果一样）。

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
| `combat.pl` | 打人之后：挨打的人、盟友、旁观者记一笔 assault，没被惹就动手算犯罪，告诉玩家对方还剩多少 HP |
| `time.pl` | 时间过去：没在打架的人回血（好恶不用写回落：`emotions.pl` 读的时候按半衰期折算） |
| `react.pl` | NPC 看到敌人：打得过就打（不在一处就先走过去），快不行又打不过就逃，只是讨厌又不占上风就不招惹 |
| `groups.pl` | 群体：成员（沿 PART_OF 继承）、种类的默认特性、亲疏、提示词、对人做的事传到他的群体、入会 / 退出 / 转正、界面卡片 |
| `group_life.pl` | 群体随时间变化：结盟成伙、散伙；地盘、控制者、张力 → 立场、忠诚、分裂 / 另立门户 / 外来者、招募、升格、解散；编年史 |

别的包：`streets/rules/street.pl`（保护费、收数、过界、差人、砸场、工钱、房租、钱的面板）、
`rpg/rules/market.pl`（供需定价、商店缺货、上架）、`rpg/rules/alliance.pl`（提出结盟之后）。

### 群体

势力、一家人、城镇、帮派、行会、朋友结的伙、狼群……都是 `:Faction` 节点。**种类只是一组默认特性**，规则只问特性，不认种类名：

```prolog
kind_traits(family, [kin, closed, homebound, feud]).        % 加一种群体：写一行
kind_traits(beast,  [attacks_on_sight, roving, closed, informal]).
trait(kin, bond, 4).                                        % 特性的机制：键 + 值
trait(militant, contest, 1.5).
```

群体自己在世界文件里写的 `traits`（如 `militant`）和种类的默认特性合在一起。数值键按连乘（`mult/3`）或相加（`sum/3`）用；
没有键的特性是开关（`closed` 外人进不来、`homebound` 忠诚不看地盘、`feud` 对敌对群体的人见面就打、`extorts` 收保护费、`polices` 管治安……，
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


---

## 8. 据点和居民（`content/homestead/`）

据点就是一个群体（`kind: homestead`，特性 `household`、`landed`：名下的地没人看着也不流失）。它控制的地点，
以及这些地点里的室内房间，就是「家」。居民是它的直接成员，身上的属性写在世界文件的 `props` 里：

```json
{ "name": "Wren", "located_at": "Fields",
  "props": { "work": "farmer", "hobby": "gardening", "skills": { "farming": 3 }, "hunger": 20, "fatigue": 10 } }
```

人物的 `props` 会原样写到人物身上（字典 / 列表存成 JSON），任何内容包的规则都能读。

**需求**（`rules/needs.pl`，只管有 `hunger` 属性的人）：
- `hunger` 醒着每小时 +3、睡着 +1；吃东西减掉食物 `value × 3`（base 的 `use_item`）。≥ 50 想去吃：先吃手上的，再吃同一处或家里的（顶饱的先吃，别人的不碰）。≥ 85 手上有吃的就马上吃；到 100 掉血。
- `fatigue` 醒着每小时 +5；睡在自己的床上每小时恢复 `6 + 3 × 品质`（床在室内再 +2），别处只恢复 4。≥ 70（夜里 ≥ 30）想回自己的床睡；≥ 95 就地睡下。睡够了而且天亮了就醒，饿坏了也会醒。
- 床：`item_kind: bed` 的物品，`owner` 是谁的床、`quality` 1..5；没床的居民会自己认领家里没主的床。

**职业和爱好**（`rules/jobs.pl`）是数据。职业只写**她在乎什么**（`cares`），不写怎么做：

```prolog
job(farmer, _{skill: farming, cares: [plots],       text: "keep the plots tended"}).          % 地都照料好了
job(cook,   _{skill: cooking, cares: [stock(meal)], text: "keep a meal ready in the stockpile"}). % 储物处有饭
hobby(music, _{skill: music, cheer: true, text: "play music for whoever is around"}).
```

- `stock(Kind)`：家里储物处那块地上有一件这类东西；`plots`：家里的地块都没有活（地块的 `needs_care`）。
- 哪样没做到，就是她**待办清单**上的一条杂务（规则 `chore/2`，见 `agent/todos.py`），和答应别人的事排在一起
  （清单不排轻重）。上工时间（8–17 点，没写日程的居民）里能办，
  下了工还挂着、只是现在不办；做到了（规则不再列出）就从清单上拿掉。
  办的时候交给规划器（`Achieve`）：做饭用 `recipes/` 的配方，柴用劈木头的配方（`split_log`），地用 `tend`。
  规则不凭空产出东西，技能也是做事时涨的（配方、`tend`）。
- 先办哪件、要不要先顾自己（渴了、累了），由大模型决策时看着清单自己定：选 `Do to-do`（args = 清单上的序号）
  就办那件。这拍选了别的又办不成时，代码兜底接着办清单上的事。
- 答应别人的事不会自己过期：清单上写着每件答应了多久，不想办了由大模型选 `Drop to-do`（args = 序号，reason 写为什么），
  记进她的记忆。杂务不能放下，做到了自己会下来。
- 要能干活：自己有一张**屋檐下的床**、家里有**储物处**（`item_kind: stockpile`）、不能饿坏累垮。缺了什么料、什么设施，规划时自然会发现。
- 爱好是她喜欢怎么消磨晚上：17–21 点去设施那儿 `pastime`，一小时手艺涨 `0.05 × 效率`，奏乐让在场的人高兴。
  爱好不凭空出东西：木雕要用配方 `whittle_figure`（一块柴在木工凳上刻）。
  效率 = `(1 + 技能/10) × (0.7 + 0.1 × 床的品质) × (0.9 + 0.04 × 对当家人的 regard)` × 士气。
- 面板：`panel(_, home, Card)`，居民的职业、爱好、能不能干、为什么、效率、饥饿、疲劳、床，以及储物处的存货。

示例世界：`worlds/homestead.json`（Hollowbrook：农夫、樵夫、厨子和一个刚来、还没有床的学徒；六块地、种子、一点存粮和柴、玩家手上 5 个铜板）。

### 玩法规则（都只是规则和数据，一个文件一套）

| 文件 | 内容 | 数据（加一种写一行） |
|---|---|---|
| `seasons.pl` | 一年四季，每季 7 天；每天的天气按季节的概率表（可复现）；天气特性：`waters` 地自己湿、`storm` 户外的活停下、`harsh` / `heat` 户外更累、`cold` 夜里要烧柴（没柴睡不好）、`frost` 庄稼不长；每天早上进新闻；`panel(_, calendar, …)` 含后三天的天气 | `weather_odds/2`、`weather_trait/2` |
| `farming.pl` | 地块（`item_kind: plot`）：荒着 → 翻地 → 播种 → 浇水 / 除草 → 熟了 → 收割；每天早上浇过水或昨天下雨的长一天，连着两天没水（酷暑一天）就枯，不在季节里就枯，熟了三天没收就烂；`tend` 动作一次做最要紧的一件事（声明效果：`needs_care` 变 false，规划器靠它知道去照料）；每小时更新地块的 `needs_care`；以种地为业的人用储物处的种子、收成放回储物处；收成 = 产量 + 播种人技能 / 4，有机会留下种子 | `crop/2`（种子、季节、天数、产量、产物、耐寒） |
| `crafting.pl` | 配方是数据（`recipes/*.json`，见上文 RPG 一节），展开成 `craft_<id>` 动作，规划器看得见；这里只管做完练手艺，和配方面板 | 引擎从配方数据生成的 `recipe(Id, _{at, needs, makes, skill})` |
| `promises.pl`（base 包） | 说到做到：对话里答应给对方弄一样东西（回话 JSON 的 `promise`），或接下了委托板上的委托，引擎记一份契约（`:Contract {kind: deliver, to: 她}`）；她就想去办（`Fulfil request`），怎么弄到——拿、采、做、买——交给规划器；交到对方手上就送到了 | 读 `Contract` 节点 |
| `requests.pl` | 委托板：居民每天早上看家里缺什么、自己缺什么，贴 `:Request`（每人一条、每类一条，三天期限）；交给他（`give`）或放进储物处（`drop`）就算；完成：档案记 `answered_request`、忠诚 +1、领功的人 `renown` +1；过期：对当家人记 `ignored_request`、忠诚 −0.5；`panel(_, board, …)`、`plea/1` | `need/4`、`request_kind/3` |
| `policies.pl` | 政令：家里立着的告示（`item_kind: edict`，`policy` = 名字，建造菜单放、`revoke` 动作撤）；同时生效 2 + renown / 5 条；休息日、配给、集市日（多出来的卖成铜板）、守夜（烧火把）、节庆、劳动号子；士气（政令系数 × 心情）乘进效率；秋天最后一天总有丰收宴 | `policy/2`、`mood_morale/2` |
| `events.pl` | 夜里害虫糟蹋庄稼（稻草人、守夜挡得住）、冬夜狼叼走存粮、风暴打坏庄稼；晴天可能来货郎车，待一天、按顺序卖三样，`barter` 动作用手上的铜板买 | `pest/2`、`peddler_offer/2` |
| `romance.pl` | 心动（`attraction`，档案里 `time_together` / 礼物算出来的，`feelings.pl`）：合得来、不讨厌的居民待在一起就涨；够了就在晚上表白成恋人（`PARTNER`），有人吃醋；再够了、在一起够久就成家（新的 `family` 群体，`PART_OF` 据点）；regard 太差就分手；恋人隔天晚上想待在一起 | 常量；`props.compat` 覆盖合不合得来 |
| `ambitions.pl` | 志向：每个居民心里一件长远的事（成为行家、睡上好床、找到心上人、成家、人缘好、粮仓满、有个位置、攒点钱）；达成：新闻、自豪、忠诚、对当家人记 `good_life`；十天达不成就不安分、忠诚往下掉，掉光了就离开据点；想要好床的会在委托板上求 `bed_slats`，收到就装到床上 | `ambition/2` + `ambition_fits/2` + `ambition_done/2` |

`jobs.pl` 留了两个钩子给别的规则：`day_off(P)`（今天放假）和 `morale(P, M)`（士气系数）。
界面：玩家状态里的 `panels` 是规则给的全部面板（名字 → 内容），客户端原样列出。

例：加一种作物只要一行规则加两个原型（种子带 `script.initial_state.crop`）：

```prolog
crop(carrot, _{seed: carrot_seed, seasons: [spring, autumn], days: 3, yield: 4, product: carrot}).
```

### `want` 指定动作参数（`args`）

`want/2` 给的目标 `'Perform action'` 除了动作名（`target`）和先走去哪（`at_location`），还可以带 `args`：
执行者之外的参数，按动作声明的顺序。规则因此能一步一步点名要做什么，不需要规划器去猜：

```prolog
want(P, _{goal: 'Perform action', target: craft,   args: ['KitchenHearth'],            at_location: 'Cottage', ...}).
want(P, _{goal: 'Perform action', target: give,    args: ['CabbageSoup', 'Keeper', 'Yard'], at_location: 'Yard', ...}).
want(P, _{goal: 'Perform action', target: pick_up, args: ['Cabbage1', 'Yard'],          at_location: 'Yard', ...}).
```

