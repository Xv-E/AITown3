:- encoding(utf8).
% =====================================================================
% homestead 包：点菜（让人给你做一样东西）。
%
% 点菜 = 点菜的人身上 order = 配方名（crafting.pl 的 recipe/2，比如 cabbage_soup）；
%   可选 order_from = 指定谁来做。没指定就由同一个家里这门手艺（配方的 skill）最好的居民来做。
%   世界文件里可以直接写在人物的 props 里（开局就有一张单），也可以在对话里点：
%   talk_offer/4 告诉对话里的 NPC 她现在能答应做哪些菜；她嘴上答应了（对话 JSON 的 agree），
%   引擎问 after(agreed(她, 你, 配方), E)，这里把单写上（order = 配方，order_from = 她）。
% 做的人每一步想做什么（want，优先级 order_priority：比干活高，比吃饭睡觉低）：
%   1. 手上已经有这道菜          → 走到点菜的人那里，give 给他
%   2. 灶台那里凑得齐料（手上的 + 灶台边地上没人要的）→ 走到灶台，craft
%   3. 还缺料、而且缺的都找得到  → 去拿第一样缺的（地上没人拿、不归别人的那件）
%   4. 有哪样哪儿都没有          → 不动身，只在提示词和面板里说缺什么（等人送料来）
% 拿在手上准备做菜的料和做好的菜是「留着的」（reserved/1）：饿了也不吃（见 needs.pl）。
% 交到点菜的人手上：单子划掉，点菜的人对做菜的人好感 +2（做菜的人对他也 +1），做菜的人练手艺、
%   两人都记下这件事，全家都听说。
% =====================================================================

:- discontiguous want/2, after/2, context/2, context/3, panel/3, talk_offer/4.
:- multifile reserved/1.

const(order_priority, 0.79).
const(order_thanks, 2).

% ---------------------------------------------------------------------
% 词汇
% ---------------------------------------------------------------------

order(C, R, D) :- prop(C, order, R), R \== '', once(node('Person', C)), recipe(R, D).

dish(D, A) :- get_dict(makes, D, A).

% 谁来做：指定的人，否则同一个家里这门手艺最好的（同分按名字）
cook_for(C, _, P) :- prop(C, order_from, P), P \== '', node('Person', P), !.
cook_for(C, D, P) :-
    household(C, G), get_dict(skill, D, Sk),
    findall(Neg-Q, ( villager(Q), Q \== C, household(Q, G2), G2 == G, skill(Q, Sk, V), Neg is -V ), Qs),
    msort(Qs, [_-P|_]).

% P 手上的单：(点菜的人, 配方, 配方数据)
my_order(P, C, R, D) :- order(C, R, D), cook_for(C, D, P).

% 做这道菜的灶台：同一个家的地盘上（或者任何地方）有这类设施
station(P, D, S, L) :-
    get_dict(at, D, K),
    findall(S0-L0, ( node('Item', S0), prop(S0, item_kind, K), rel('LOCATED_AT', S0, L0) ), Ss),
    (   member(S-L, Ss), home_place(P, L) -> true
    ;   Ss = [S-L|_]
    ).

holds_dish(P, D, I) :- dish(D, A), rel('HAS_ITEM', P, I), prop(I, archetype, A), !.

% 在灶台 S（地点 L）还缺什么：[原型-件数, ...]
missing(P, D, L, Miss) :- get_dict(needs, D, Needs), gather(P, L, Needs, _, Miss).

% 去哪拿 A：地上没人拿、不归别人、不在灶台边（那里的已经算进料了）的一件；同一处的优先
fetchable(P, A, L, I, Where) :-
    findall(K-(I0-W0), ( node('Item', I0), prop(I0, archetype, A), rel('LOCATED_AT', I0, W0), W0 \== L,
                         \+ rel('HAS_ITEM', _, I0), \+ ( owner(I0, O), O \== P ),
                         ( location(P, W0) -> K = 0 ; K = 1 ) ), Xs),
    msort(Xs, [_-(I-Where)|_]).

% 下一步：give / craft / fetch / stuck
next_step(P, C, _, D, give(I, Where)) :- holds_dish(P, D, I), !, location(C, Where).
next_step(P, _, _, D, craft(S, L)) :- station(P, D, S, L), missing(P, D, L, []), !.
next_step(P, _, _, D, fetch(I, Where)) :-                    % 缺的料都找得到才动身（免得白跑一趟）
    station(P, D, _, L), missing(P, D, L, [A-N|Rest]),
    forall(member(A2-_, [A-N|Rest]), fetchable(P, A2, L, _, _)), fetchable(P, A, L, I, Where), !.
next_step(P, _, _, D, stuck(Miss)) :-
    (   station(P, D, _, L)
    ->  missing(P, D, L, All), exclude(can_fetch(P, L), All, Miss)
    ;   Miss = [no_station]
    ).

can_fetch(P, L, A-_) :- fetchable(P, A, L, _, _).

% 准备做菜时拿着的料、做好的菜：留着，不吃
reserved(I) :-
    rel('HAS_ITEM', P, I), prop(I, archetype, A),
    once(( my_order(P, _, _, D), ( dish(D, A) ; get_dict(needs, D, Needs), memberchk(A-_, Needs) ) )).

% ---------------------------------------------------------------------
% 想做的事
% ---------------------------------------------------------------------

want(P, G) :-                                    % 一次只做一张单（按点菜的人的名字排）
    villager(P), \+ asleep(P), once(my_order(P, C, R, D)), next_step(P, C, R, D, Step),
    const(order_priority, Pri), order_goal(Step, C, R, Pri, G).

order_goal(give(I, Where), C, R, Pri, _{goal: 'Perform action', target: give, args: [I, C, Where], at_location: Where,
                                        reason: Why, priority: Pri, source: order}) :-
    format(atom(Why), "~w asked for ~w: bring it to them", [C, R]).
order_goal(craft(S, L), C, R, Pri, _{goal: 'Perform action', target: craft, args: [S], at_location: L,
                                     reason: Why, priority: Pri, source: order}) :-
    format(atom(Why), "~w asked for ~w: cook it at ~w", [C, R, S]).
order_goal(fetch(I, Where), C, R, Pri, _{goal: 'Perform action', target: pick_up, args: [I, Where], at_location: Where,
                                         reason: Why, priority: Pri, source: order}) :-
    format(atom(Why), "~w asked for ~w: fetch ~w first", [C, R, I]).

% ---------------------------------------------------------------------
% 在对话里点菜
% ---------------------------------------------------------------------

% P 会做、现在也做得出来的菜（灶台在，这门手艺会一点，料在手边或拿得到）；对方手上还没有单
talk_offer(P, C, R, T) :-
    villager(P), C \== P, once(node('Person', C)), \+ open_order(C),
    can_cook(P, R, D, L), \+ cant_get(P, D, L),
    get_dict(makes, D, A), get_dict(needs, D, Needs), needs_text(Needs, NT),
    format(atom(T), "make ~w (~w) for ~w at ~w, from ~w", [R, A, C, L, NT]).

open_order(C) :- prop(C, order, O), O \== ''.
can_cook(P, R, D, L) :- recipe(R, D), get_dict(skill, D, Sk), skill(P, Sk, V), V > 0, station(P, D, _, L).
cant_get(P, D, L) :- missing(P, D, L, Miss), member(A-_, Miss), \+ fetchable(P, A, L, _, _).

needs_text(Needs, T) :- findall(X, ( member(A-N, Needs), format(atom(X), "~w ~w", [N, A]) ), Xs), atomic_list_concat(Xs, ', ', T).

% 会做但现在缺料的菜：让她能说清为什么做不了
context(P, C, T) :-
    villager(P), C \== P, \+ open_order(C),
    findall(X, ( can_cook(P, R, D, L), cant_get(P, D, L), missing(P, D, L, Miss),
                 exclude(can_fetch(P, L), Miss, Gone), needs_text(Gone, G), format(atom(X), "~w (no ~w to be had)", [R, G]) ), Xs0),
    sort(Xs0, Xs), Xs \== [], atomic_list_concat(Xs, '; ', S),
    format(atom(T), "Dishes you know but can't make now: ~w.", [S]).

after(agreed(P, C, R), E) :-
    recipe(R, _),
    format(atom(M1), "I promised ~w I would make ~w.", [C, R]),
    format(atom(M2), "~w agreed to make me ~w.", [P, R]),
    (   E = _{op: set_prop, entity: C, label: 'Person', prop: order, value: R}
    ;   E = _{op: set_prop, entity: C, label: 'Person', prop: order_from, value: P}
    ;   E = _{op: remember, who: P, text: M1, type: order}
    ;   E = _{op: remember, who: C, text: M2, type: order}
    ).

% ---------------------------------------------------------------------
% 交到点菜的人手上
% ---------------------------------------------------------------------

after(give(P, I, C, _), E) :-
    order(C, R, D), prop(I, archetype, A), dish(D, A), now(T),
    const(order_thanks, Th), get_dict(skill, D, Sk),
    format(atom(News), "~w brings ~w the ~w they asked for.", [P, C, R]),
    format(atom(M1), "I cooked ~w for ~w.", [R, C]),
    format(atom(M2), "~w cooked me ~w, just as I asked.", [P, R]),
    (   E = _{op: set_prop, entity: C, label: 'Person', prop: order, value: ''}
    ;   E = _{op: set_prop, entity: C, label: 'Person', prop: order_from, value: ''}
    ;   E = _{op: feel, a: C, b: P, delta: Th, reason: 'cooked for me', at: T}       % 点菜的是玩家时不记（玩家的感受归玩家）
    ;   E = _{op: feel, a: P, b: C, delta: 1, reason: 'liked my cooking', at: T}     % 对玩家：记成对玩家的信任
    ;   has_needs(P), const(skill_per_hour, G), G2 is G * 2, skill_json(P, Sk, G2, J),
        E = _{op: set_prop, entity: P, label: 'Person', prop: skills, value: J}
    ;   E = _{op: remember, who: P, text: M1, type: order}
    ;   E = _{op: remember, who: C, text: M2, type: order}
    ;   E = _{op: announce, text: News, source: orders}
    ).

% ---------------------------------------------------------------------
% 提示词、面板
% ---------------------------------------------------------------------

context(P, T) :-
    villager(P), once(my_order(P, C, R, D)), next_step(P, C, R, D, Step), step_text(Step, S),
    format(atom(T), "~w asked you to make ~w. ~w", [C, R, S]).

step_text(give(I, W), T) :- format(atom(T), "It is ready (~w): take it to them at ~w.", [I, W]).
step_text(craft(S, L), T) :- format(atom(T), "Everything is at hand: cook it at ~w (~w).", [S, L]).
step_text(fetch(I, W), T) :- format(atom(T), "Fetch ~w from ~w first.", [I, W]).
step_text(stuck([no_station]), "There is nowhere to cook it.") :- !.
step_text(stuck(Miss), T) :- format(atom(T), "You can't: still missing ~w, and there is none to be had.", [Miss]).

context(P, C, T) :- my_order(P, C, R, _), format(atom(T), "~w is waiting for the ~w you are making.", [C, R]).

panel(_, orders, Rows) :-
    findall(_{customer: C, dish: R, cook: Cook, next: S},
            ( order(C, R, D), ( cook_for(C, D, Cook) -> ( next_step(Cook, C, R, D, St) -> step_text(St, S) ; S = '' )
                                                      ; Cook = '', S = "nobody here can make it" ) ),
            Rows).
