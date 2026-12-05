:- encoding(utf8).
% =====================================================================
% homestead 包：种地。
%
% 地块 = item_kind 为 plot 的固定物（原型 plot），身上记着：
%   stage        fallow（荒着）→ tilled（翻过）→ sown（种下）→ ripe（熟了）；withered（枯了 / 烂了）
%   crop         种的什么（crop/2 的名字）
%   growth       长了几天
%   watered_day  哪天浇过水（播种当天算浇过）
%   dry_days     连着几天没水
%   weeds        杂草（≥ weeds_choke 就不长了）
%   ripe_day     哪天熟的（熟了 rot_days 天没收就烂在地里）
%   sown_skill   种的人当时的种地技能（收成 + 技能 / 4）
% 作物是数据（crop/2），加一种作物写一行，再给种子和产物各一个原型：
%   seed      种子原型（种子的 item_kind = seed，身上 crop = 作物名）
%   seasons   哪些季节能长（不在季节里就枯）
%   days      要长几天
%   yield     收几个
%   product   收成的原型
%   hardy     不怕霜冻（霜冻那天照长）
% 每天早上（新的一天）：浇过水或昨天下了雨的地长一天；连着 dry_limit 天没水就枯（昨天酷暑：1 天）；
%   杂草随机长；长够天数就熟。
% 照料（玩家的 tend 动作，或在地里干活的农夫每小时自动做）一次做一件事，按顺序：
%   清掉枯苗 / 收割 / 翻地 / 播种（手上的种子，农夫用储物处的）/ 浇水 / 除草
% 农夫：职业里写 tends: true，设施是 plot；在地里干活时每小时照料最要紧的地块
%   （效率 ≥ 1.5 照料两块）；收成和留下的种子放进储物处。
% =====================================================================

:- discontiguous tick/2, after/2, context/2, panel/3, forecast/2, keeps/2.
:- multifile crop/2.

crop(turnip,  _{seed: turnip_seed,  seasons: [spring, summer, autumn], days: 3, yield: 3, product: turnip}).
crop(cabbage, _{seed: cabbage_seed, seasons: [spring, autumn],         days: 4, yield: 3, product: cabbage}).
crop(wheat,   _{seed: wheat_seed,   seasons: [spring, summer],         days: 5, yield: 4, product: wheat}).
crop(pumpkin, _{seed: pumpkin_seed, seasons: [summer, autumn],         days: 6, yield: 2, product: pumpkin}).
crop(kale,    _{seed: kale_seed,    seasons: [autumn, winter],         days: 4, yield: 2, product: kale, hardy: true}).

const(dry_limit, 2).
const(weeds_choke, 3).
const(weed_chance, 0.3).
const(rot_days, 3).
const(seed_back, 0.7).          % 收割时留下一颗种子的概率（技能每点再 +0.03）

tick_phase(70, fields).

reads(label('Item', [stage, crop, growth, watered_day, dry_days, weeds, ripe_day, sown_skill])).

% ---------------------------------------------------------------------
% 词汇
% ---------------------------------------------------------------------

plot(P) :- node('Item', P), prop(P, item_kind, plot).
stage(P, S) :- ( prop(P, stage, S0), S0 \== '' -> S = S0 ; S = fallow ).
num(P, K, V) :- ( prop(P, K, V0), number(V0) -> V = V0 ; V = 0 ).
crop_of(P, C, D) :- prop(P, crop, C), C \== '', crop(C, D).
in_season(D) :- season(S), memberchk(S, D.seasons).

seed(I, C) :- node('Item', I), prop(I, item_kind, seed), prop(I, crop, C), crop(C, _).
held_seed(Who, I, C) :- rel('HAS_ITEM', Who, I), seed(I, C), crop(C, D), in_season(D).
stock_seed(SL, I, C) :- seed(I, C), rel('LOCATED_AT', I, SL), \+ rel('HAS_ITEM', _, I), crop(C, D), in_season(D).

% 种地的人手上的种子是要种的，不当随手礼物送人（keeps/2，见 rules_core.pl）
keeps(Who, I) :- rel('HAS_ITEM', Who, I), seed(I, _), task(Who, work, _, J), get_dict(tends, J, true).

watered_today(P) :- today(D), num(P, watered_day, W), prop(P, watered_day, _), W =:= D.
wet_today(P) :- watered_today(P) ; weather_is(waters).

% 这块地现在要做的事（按顺序，第一件）
plot_task(P, _, clear) :- stage(P, withered), !.
plot_task(P, _, harvest) :- stage(P, ripe), !.
plot_task(P, _, till) :- stage(P, fallow), !.
plot_task(P, Seeds, sow(I, C)) :- stage(P, tilled), !, call(Seeds, I, C), !.
plot_task(P, _, water) :- stage(P, sown), \+ wet_today(P), !.
plot_task(P, _, weed) :- stage(P, sown), num(P, weeds, W), W > 0, !.

% 农夫先做哪块：收割 > 清理 > 浇水 > 播种 > 除草 > 翻地
task_rank(harvest, 0). task_rank(clear, 1). task_rank(water, 2).
task_rank(sow(_, _), 3). task_rank(weed, 4). task_rank(till, 5).

% ---------------------------------------------------------------------
% 照料一次：Mode = hand(Who)（东西进手里、用手上的种子）或 home(Who, S, SL)（进储物处、用储物处的种子）
% ---------------------------------------------------------------------

seeds_for(hand(Who), I, C) :- held_seed(Who, I, C).
seeds_for(home(_, _, SL), I, C) :- stock_seed(SL, I, C).
who(hand(W), W).
who(home(W, _, _), W).

tend_effect(Mode, P, Task, E) :-
    plot_task(P, seeds_for(Mode), Task), who(Mode, Who),
    task_effect(Task, Mode, Who, P, E).

set(P, K, V, _{op: set_prop, entity: P, label: 'Item', prop: K, value: V}).

task_effect(clear, _, Who, P, E) :-
    (   member(K-V, [stage-tilled, crop-'', growth-0, weeds-0, dry_days-0]), set(P, K, V, E)
    ;   format(atom(T), "~w clears the dead plants off ~w.", [Who, P]), E = _{op: note, text: T} ).
task_effect(till, _, Who, P, E) :-
    (   set(P, stage, tilled, E)
    ;   format(atom(T), "~w turns over the soil of ~w.", [Who, P]), E = _{op: note, text: T} ).
task_effect(sow(I, C), _, Who, P, E) :-
    today(D), skill(Who, farming, Sk),
    (   member(K-V, [stage-sown, crop-C, growth-0, weeds-0, dry_days-0, watered_day-D, sown_skill-Sk]), set(P, K, V, E)
    ;   E = _{op: delete_entity, entity: I, label: 'Item'}
    ;   format(atom(T), "~w sows ~w in ~w.", [Who, C, P]), E = _{op: note, text: T} ).
task_effect(water, _, Who, P, E) :-
    today(D),
    (   set(P, watered_day, D, E)
    ;   format(atom(T), "~w waters ~w.", [Who, P]), E = _{op: note, text: T} ).
task_effect(weed, _, Who, P, E) :-
    (   set(P, weeds, 0, E)
    ;   format(atom(T), "~w pulls the weeds in ~w.", [Who, P]), E = _{op: note, text: T} ).
task_effect(harvest, Mode, Who, P, E) :-
    crop_of(P, C, D), harvest_count(P, D, N),
    (   between(1, N, _), drop(Mode, P, D.product, E)
    ;   seed_back(P, Who), drop(Mode, P, D.seed, E)
    ;   member(K-V, [stage-tilled, crop-'', growth-0, weeds-0, dry_days-0]), set(P, K, V, E)
    ;   format(atom(T), "~w harvests ~w ~w from ~w.", [Who, N, D.product, P]), E = _{op: note, text: T}
    ;   E = _{op: report, harvest: _{plot: P, crop: C, count: N}} ).

harvest_count(P, D, N) :- num(P, sown_skill, Sk), N is D.yield + floor(Sk / 4).
seed_back(P, Who) :- skill(Who, farming, Sk), const(seed_back, B), Pr is min(0.95, B + 0.03 * Sk), chance(seed_back(P), Pr).

drop(hand(Who), _, Arch, _{op: spawn_item, archetype: Arch, held_by: Who}).
drop(home(_, S, SL), _, Arch, _{op: spawn_item, archetype: Arch, located_at: SL, near: S}).

% 照料的人练种地
tend_skill(Who, _{op: set_prop, entity: Who, label: 'Person', prop: skills, value: J}) :-
    has_needs(Who), const(skill_per_hour, G), skill_json(Who, farming, G, J).

% 玩家（或任何人）的 tend 动作
after(tend(Who, P), E) :-
    plot(P),
    (   tend_effect(hand(Who), P, _, E)
    ;   \+ plot_task(P, seeds_for(hand(Who)), _), plot_idle(P, Who, T), E = _{op: note, text: T}
    ;   plot_task(P, seeds_for(hand(Who)), _), tend_skill(Who, E)
    ).

plot_idle(P, Who, T) :-
    (   stage(P, tilled) -> format(atom(T), "~w is ready to sow, but ~w has no seed for this season.", [P, Who])
    ;   stage(P, sown), crop_of(P, C, D), num(P, growth, G)
    ->  format(atom(T), "The ~w in ~w is watered and growing (~w/~w days).", [C, P, G, D.days])
    ;   format(atom(T), "Nothing to do in ~w right now.", [P])
    ).

forecast(tend(Who, P), T) :- plot(P), plot_task(P, seeds_for(hand(Who)), Task), task_word(Task, W),
    format(atom(T), "Tending ~w now would ~w.", [P, W]).
task_word(clear, "clear the dead plants").
task_word(harvest, "bring in the harvest").
task_word(till, "turn the soil").
task_word(sow(_, C), W) :- format(atom(W), "sow ~w", [C]).
task_word(water, "water it").
task_word(weed, "pull the weeds").

% ---------------------------------------------------------------------
% 农夫每小时（在 jobs 之后）
% ---------------------------------------------------------------------

tick(fields, E) :-
    every_hour, has_needs(Who), in_state(Who, working), task(Who, work, _, J), get_dict(tends, J, true),
    active(Who, work), workplace(Who, work, L), location(Who, L), stockpile(Who, S, SL),
    efficiency(Who, work, Eff), ( Eff >= 1.5 -> N = 2 ; N = 1 ),
    findall(R-P-Task, ( plot(P), rel('LOCATED_AT', P, L), plot_task(P, seeds_for(home(Who, S, SL)), Task),
                        task_rank(Task, R) ), Ts0),
    msort(Ts0, Ts1), distinct_seeds(Ts1, Ts), length(Ts, Len), M is min(N, Len), length(Pick, M), append(Pick, _, Ts),
    member(_-P-Task, Pick), task_effect(Task, home(Who, S, SL), Who, P, E).

% 同一颗种子不能种两块地
distinct_seeds(Ts, Out) :- distinct_seeds(Ts, [], Out).
distinct_seeds([], _, []).
distinct_seeds([R-P-sow(I, C)|Ts], Used, Out) :- !,
    (   memberchk(I, Used) -> distinct_seeds(Ts, Used, Out)
    ;   Out = [R-P-sow(I, C)|More], distinct_seeds(Ts, [I|Used], More) ).
distinct_seeds([T|Ts], Used, [T|More]) :- distinct_seeds(Ts, Used, More).

% ---------------------------------------------------------------------
% 每天早上：长、枯、杂草、熟、烂
% ---------------------------------------------------------------------

tick(fields, E) :- new_day, plot(P), today(D), Y is D - 1, grow(P, D, Y, E).

grow(P, D, _, E) :-                                    % 熟了太久没收：烂在地里
    stage(P, ripe), num(P, ripe_day, R), const(rot_days, K), D - R >= K,
    wither(P, "rotted in the ground", E).
grow(P, _, _, E) :-                                    % 不在季节里
    stage(P, sown), crop_of(P, _, Cd), \+ in_season(Cd),
    wither(P, "was killed by the change of season", E).
grow(P, D, Y, E) :-
    stage(P, sown), crop_of(P, C, Cd), in_season(Cd),
    \+ ( weather_was(D, frost), \+ get_dict(hardy, Cd, true) ),
    num(P, weeds, Wd), num(P, growth, G), num(P, dry_days, Dry),
    (   ( num(P, watered_day, Wa), prop(P, watered_day, _), Wa =:= Y ; weather_was(Y, waters) )
    ->  (   Wd >= 3 -> fail
        ;   G1 is G + 1,
            (   set(P, growth, G1, E) ; set(P, dry_days, 0, E)
            ;   G1 >= Cd.days, ( set(P, stage, ripe, E) ; set(P, ripe_day, D, E) ; ripe_news(P, C, E) ) )
        )
    ;   Dry1 is Dry + 1, ( weather_was(Y, heat) -> Lim = 1 ; const(dry_limit, Lim) ),
        (   Dry1 >= Lim -> wither(P, "dried out", E) ; set(P, dry_days, Dry1, E) )
    ).
grow(P, _, _, E) :-                                    % 杂草
    stage(P, sown), const(weed_chance, Ch), chance(weeds(P), Ch), num(P, weeds, W), W1 is W + 1, set(P, weeds, W1, E).

wither(P, Why, E) :-
    (   set(P, stage, withered, E)
    ;   crop_of(P, C, _), format(atom(T), "The ~w in ~w ~w.", [C, P, Why]), E = _{op: announce, text: T, source: fields} ).

ripe_news(P, C, _{op: announce, text: T, source: fields}) :- format(atom(T), "The ~w in ~w is ready to harvest.", [C, P]).

% ---------------------------------------------------------------------
% 提示词、地块面板
% ---------------------------------------------------------------------

context(Who, T) :-
    has_needs(Who), task(Who, work, _, J), get_dict(tends, J, true), household(Who, _),
    findall(P, ( plot(P), stage(P, ripe), home_place(Who, L), rel('LOCATED_AT', P, L) ), Ripe), Ripe \== [],
    length(Ripe, N), format(atom(T), "~w plot(s) are ripe and waiting to be harvested.", [N]).
context(Who, T) :-
    has_needs(Who), task(Who, work, _, J), get_dict(tends, J, true), stockpile(Who, _, SL),
    \+ stock_seed(SL, _, _), findall(P, (plot(P), stage(P, tilled)), [_|_]),
    T = "There are tilled plots but no seed in the stockpile for this season.".

panel(_, fields, Rows) :-
    findall(_{plot: P, stage: S, crop: C, growth: G, days: Days, watered: Wt, weeds: Wd, next: Next},
            ( plot(P), stage(P, S), ( crop_of(P, C, D) -> Days = D.days ; C = '', Days = 0 ), num(P, growth, G),
              ( watered_today(P) -> Wt = true ; weather_is(waters) -> Wt = true ; Wt = false ), num(P, weeds, Wd),
              ( plot_task(P, no_seeds, Task) -> task_name(Task, Next) ; S == tilled -> Next = sow ; Next = '' ) ),
            Rows0),
    sort(plot, @=<, Rows0, Rows).

task_name(sow(_, _), sow) :- !.
task_name(T, T).

no_seeds(_, _) :- fail.
