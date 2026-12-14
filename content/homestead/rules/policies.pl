:- encoding(utf8).
% =====================================================================
% homestead 包：政令（据点的规矩）和士气。
%
% 立一条政令 = 在家里放一块告示（item_kind 为 edict 的固定物，身上 policy = 政令名；见 archetypes/edict_*，
%   玩家用建造菜单放）。撤掉 = revoke 动作。
% 能同时生效几条：policy_slots（2 + 当家人的 renown / 5）；多出来的按名字排在后面的不生效。
% 政令是数据（policy/2），机制写在下面，只认政令名：
%   rest_day     每七天歇一天：不上工，白天做爱好，晚上大家对当家人好感 +1
%   rations      定量配给：醒着每小时少饿 1 点；每天大家对当家人好感 −1；士气 × 0.95
%   market_day   每三天把储物处里多出来的东西（同一种超过 market_keep 件的部分）卖掉，换成一半价钱的铜板
%   night_watch  夜里点火把守夜：害虫和小偷不来（每晚烧 1 捆火把，没有就烧 1 份柴；都没有就守不成）
%   feast_days   每季最后一天傍晚开宴（不立这条，也只有秋天最后一天有丰收宴）
%   work_songs   干活唱歌：士气 × 1.1，干活时每小时多累 1 点
% 士气（jobs.pl 的效率乘上它）= 各条政令的系数 × 心情（cheerful 1.1，miserable / cold 0.85，heartbroken 0.8）。
% =====================================================================

:- discontiguous tick/2, after/2, context/2, panel/3.
:- multifile policy/2, morale/2, day_off/1.

policy(rest_day,    _{text: "Every seventh day is a day of rest."}).
policy(rations,     _{text: "Food is rationed: everyone gets hungry more slowly, and grumbles about it.", morale: 0.95}).
policy(market_day,  _{text: "Every third day the surplus in the stockpile is sold for coin."}).
policy(night_watch, _{text: "Torches burn through the night; pests and prowlers keep away."}).
policy(feast_days,  _{text: "The last day of every season ends with a feast."}).
policy(work_songs,  _{text: "Work goes better with a song, if a little more tiring.", morale: 1.1}).

mood_morale(cheerful, 1.1).
mood_morale(proud, 1.1).
mood_morale(miserable, 0.85).
mood_morale(cold, 0.85).
mood_morale(heartbroken, 0.8).
mood_morale(restless, 0.9).

const(base_policy_slots, 2).
const(renown_per_slot, 5).
const(rest_every, 7).
const(market_every, 3).
const(market_keep, 5).
const(feast_hour, 18).

tick_phase(90, homestead).

reads(label('Item', [policy])).
reads(label('Faction', [watch_day, market_last])).

% ---------------------------------------------------------------------
% 哪些政令在生效
% ---------------------------------------------------------------------

edict(G, E, Pol) :-
    node('Item', E), prop(E, item_kind, edict), prop(E, policy, Pol), policy(Pol, _),
    rel('LOCATED_AT', E, L), ( controller(L, G) ; prop(L, parent, Out), Out \== '', controller(Out, G) ).

policy_slots(G, N) :-
    const(base_policy_slots, B), const(renown_per_slot, K),
    ( leader_of(G, L), prop(L, renown, R), number(R) -> true ; R = 0 ),
    N is B + floor(R / K).

active_edicts(G, Active, Idle) :-
    memo(edicts(G), Active-Idle,
         ( findall(Pol-E, edict(G, E, Pol), Ps0), sort(2, @=<, Ps0, Ps1), dedupe_policies(Ps1, Ps),
           policy_slots(G, N), length(Ps, Len), K is min(N, Len), length(Active, K), append(Active, Idle, Ps) )).

% 规则里不用 yall 的 lambda（[X]>>Goal）：包换掉再装回来以后，编译出的辅助谓词不在了，lambda 会悄悄失效
dedupe_policies([], []).
dedupe_policies([Pol-E|Rest], [Pol-E|Out]) :- exclude(same_policy(Pol), Rest, Rest1), dedupe_policies(Rest1, Out).
same_policy(Pol, P-_) :- P == Pol.

policy_on(G, Pol) :- active_edicts(G, A, _), memberchk(Pol-_, A).
home_policy(P, Pol) :- household(P, G), policy_on(G, Pol).

% ---------------------------------------------------------------------
% 士气、放假
% ---------------------------------------------------------------------

morale(P, M) :-
    household(P, G),
    findall(F, ( policy_on(G, Pol), policy(Pol, D), get_dict(morale, D, F) ), Fs),
    ( prop(P, mood, Md), mood_morale(Md, MF) -> true ; MF = 1.0 ),
    foldl(times, [MF|Fs], 1.0, M0), M is round(M0 * 100) / 100.

times(X, A0, A) :- A is A0 * X.

day_off(P) :- home_policy(P, rest_day), today(D), const(rest_every, K), D mod K =:= K - 1.

% ---------------------------------------------------------------------
% 每小时 / 每天
% ---------------------------------------------------------------------

tick(needs, _{op: add_prop, entity: P, label: 'Person', prop: hunger, delta: -1, min: 0}) :-
    every_hour, has_needs(P), \+ asleep(P), home_policy(P, rations).
tick(needs, _{op: add_prop, entity: P, label: 'Person', prop: fatigue, delta: 1, max: 100}) :-
    every_hour, has_needs(P), in_state(P, working), home_policy(P, work_songs).

tick(homestead, _{op: interact, a: P, b: K, kind: Kind, role: to_me, text: Why, at: T, log: false}) :-  % 配给的怨气、休息日的感激
    crossed_hour(20), now(T), has_needs(P), keeper(P, K),
    (   home_policy(P, rations) -> Kind = rationing, Why = 'rationing'
    ;   day_off(P) -> Kind = rest_day, Why = 'a day of rest'
    ).

% 守夜：22 点烧火把（没有就烧柴）
tick(homestead, E) :-
    crossed_hour(22), group(G), policy_on(G, night_watch), today(D),
    (   ( stock_item(G, torches, F) ; stock_item(G, firewood, F) )
    ->  ( E = _{op: delete_entity, entity: F, label: 'Item'}
        ; E = _{op: set_prop, entity: G, label: 'Faction', prop: watch_day, value: D} )
    ;   format(atom(T), "No torches or firewood for the night watch at ~w.", [G]),
        E = _{op: announce, text: T, source: homestead}
    ).

stock_item(G, Kind, I) :-
    stockpile_of(G, _, L), once(( node('Item', I), prop(I, item_kind, Kind), rel('LOCATED_AT', I, L), \+ rel('HAS_ITEM', _, I) )).

watched_tonight(G) :- policy_on(G, night_watch), prop(G, watch_day, W), today(D), W =:= D.

% 集市日：卖掉多出来的
tick(homestead, E) :-
    new_day, today(D), const(market_every, K), D mod K =:= 0,
    group(G), policy_on(G, market_day), stockpile_of(G, S, L), const(market_keep, Keep),
    findall(Kind-I-V, ( node('Item', I), rel('LOCATED_AT', I, L), \+ rel('HAS_ITEM', _, I), prop(I, portable, true),
                        prop(I, archetype, Kind), prop(I, value, V), number(V), V > 0,
                        \+ money(I), \+ prop(I, item_kind, seed) ), Xs0),
    msort(Xs0, Xs), surplus(Xs, Keep, Sold), Sold \== [],
    aggregate_all(sum(V), member(_-_-V, Sold), Sum), Coins is min(40, max(1, Sum // 2)),
    length(Sold, NS),
    (   member(_-I-_, Sold), E = _{op: delete_entity, entity: I, label: 'Item'}
    ;   E = _{op: spawn_item, archetype: cash, located_at: L, near: S, count: Coins}  % 一叠 Coins 张
    ;   format(atom(T), "Market day: ~w sold ~w surplus goods for ~w coins.", [G, NS, Coins]),
        E = _{op: announce, text: T, source: homestead}
    ).

of_kind(Kind, K-_-_) :- K == Kind.

surplus(Xs, Keep, Sold) :-
    findall(Kind, member(Kind-_-_, Xs), Ks0), sort(Ks0, Ks),
    findall(X, ( member(Kind, Ks), include(of_kind(Kind), Xs, Of), length(Of, N), N > Keep,
                 Extra is N - Keep, length(Ex, Extra), append(_, Ex, Of), member(X, Ex) ), Sold).

% 宴席：每季最后一天 18 点（立了 feast_days），或秋天最后一天的丰收宴
tick(homestead, E) :-
    const(feast_hour, FH), crossed_hour(FH), today(D), last_day_of_season(D),
    group(G), has(G, household), ( policy_on(G, feast_days) ; season(autumn) ),
    residents(G, Rs), Rs \== [], length(Rs, N),
    findall(I, ( stockpile_of(G, _, L), node('Item', I), rel('LOCATED_AT', I, L), \+ rel('HAS_ITEM', _, I),
                 prop(I, item_kind, K), memberchk(K, [meal, cooked, food]) ), Fs0),
    sort(Fs0, Fs), length(Fs, Have), now(T),
    (   Have >= N
    ->  length(Eaten, N), append(Eaten, _, Fs),
        format(atom(Txt), "A feast at ~w! Everyone eats their fill and the music goes on late.", [G]),
        (   member(I, Eaten), E = _{op: delete_entity, entity: I, label: 'Item'}
        ;   member(P, Rs), E = _{op: set_prop, entity: P, label: 'Person', prop: mood, value: cheerful}
        ;   member(P, Rs), E = _{op: set_prop, entity: P, label: 'Person', prop: hunger, value: 0}
        ;   member(A, Rs), member(B, Rs), A \== B, E = _{op: interact, a: A, b: B, kind: feast, role: with, text: 'the feast', at: T}
        ;   member(P, Rs), E = _{op: add_rel_prop, a: P, a_label: 'Person', b: G, b_label: 'Faction',
                                  rel: 'MEMBER_OF', prop: loyalty, delta: 0.5, min: 0, max: 10}
        ;   E = _{op: announce, text: Txt, source: homestead}
        )
    ;   format(atom(Txt), "The feast at ~w is a meagre one: not enough food to go round.", [G]),
        (   member(P, Rs), keeper(P, K), E = _{op: interact, a: P, b: K, kind: meagre_feast, role: to_me, text: 'a meagre feast', at: T}
        ;   E = _{op: announce, text: Txt, source: homestead}
        )
    ).

% ---------------------------------------------------------------------
% 提示词、政令面板
% ---------------------------------------------------------------------

context(P, T) :-
    household(P, G), active_edicts(G, A, _), A \== [],
    findall(X, ( member(Pol-_, A), policy(Pol, D), get_dict(text, D, X) ), Xs), atomic_list_concat(Xs, ' ', All),
    format(atom(T), "House rules at ~w: ~w", [G, All]).
context(P, "Today is a day of rest: no work, just your own pursuits.") :- has_needs(P), day_off(P).

panel(_, policies, _{homestead: G, slots: N, active: A, idle: I, available: Av}) :-
    group(G), has(G, household), policy_slots(G, N), active_edicts(G, A0, I0),
    findall(_{policy: Pol, edict: E, text: X}, ( member(Pol-E, A0), policy(Pol, D), get_dict(text, D, X) ), A),
    findall(_{policy: Pol, edict: E}, member(Pol-E, I0), I),
    findall(_{policy: Pol, text: X}, ( policy(Pol, D), get_dict(text, D, X), \+ memberchk(Pol-_, A0) ), Av).
