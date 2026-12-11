:- encoding(utf8).
% =====================================================================
% homestead 包：居民的职业和爱好。
%
% 据点就是一个群体：kind = homestead（特性 household）。它控制的地点（及其中的室内房间）就是「家」。
% 居民 = 它的直接成员，身上写 work（职业）和 hobby（爱好），技能写在 skills（JSON：{"farming": 3}）。
%
% 职业（job/2）只写她在乎什么（cares），不写怎么做：
%   stock(Kind)  家里的储物处那块地上有一件这类东西（item_kind，如 meal、firewood）
%   plots        家里的地块都照料好了（没有要收、要翻、要种、要浇、要除草的）
% 上工时间里哪样没做到，她就把它当目标（Achieve），交给规划器用世界里现有的动作去办：
% 做饭靠 recipes/ 的配方，柴靠劈木头的配方，地靠 tend。这里不凭空产出任何东西，技能也是做事时长的。
% 要开始干活：住在据点上；自己有一张屋檐下的床；有储物处；不能饿坏、累垮。
%
% 爱好（hobby/2）还是老样子：晚上在设施旁消遣（pastime），每样写：
%   skill / facility / product（原型，放到储物处旁）/ rate（效率为 1 时每小时多少）/ cheer（在场的人心情好）
% 效率 = (1 + 技能/10) × 床（0.7 + 0.1 × 品质）× 对当家人的好感（0.9 + 0.04 × 好感，夹在 0.5..1.3）× 士气（morale/2，默认 1）
% 别的规则可以加：day_off(P)（今天放假：不上工，白天也做爱好）、morale(P, M)（士气系数）
% 作息（没有写日程的居民）：8–17 点干活，17–21 点做爱好，夜里睡觉（needs.pl）。
% =====================================================================

:- discontiguous tick/2, want/2, context/2, panel/3, job/2, hobby/2.
:- multifile job/2, hobby/2, day_off/1, morale/2.
:- dynamic day_off/1, morale/2.

kind_traits(homestead, [household, landed, homebound, enduring, close_knit, entry(sponsor, 2)]).

job(farmer,     _{skill: farming,     cares: [plots],           text: "keep the plots tended"}).   % 见 farming.pl
job(woodcutter, _{skill: woodcutting, cares: [stock(firewood)], text: "keep firewood in the stockpile"}).
job(cook,       _{skill: cooking,     cares: [stock(meal)],     text: "keep a meal ready in the stockpile"}).
hobby(gardening, _{skill: gardening, facility: herb_bed,        product: herb,    rate: 0.12, text: "potter about the herb bed"}).
hobby(whittling, _{skill: crafting,  facility: whittling_bench, product: carving, rate: 0.08, text: "whittle little wooden figures"}).
hobby(music,     _{skill: music, cheer: true, text: "play music for whoever is around"}).

const(work_from, 8).
const(work_until, 17).
const(hobby_until, 21).
const(skill_per_hour, 0.05).

tick_phase(60, jobs).

reads(label('Item', [archetype, portable])).

% ---------------------------------------------------------------------
% 词汇
% ---------------------------------------------------------------------

household(P, G) :- direct(P, G), has(G, household), !.

task(P, work, J, D) :- prop(P, work, J), J \== '', job(J, D).
task(P, hobby, H, D) :- prop(P, hobby, H), H \== '', hobby(H, D).
task_state(work, working).
task_state(hobby, at_leisure).
progress_key(work, work_progress).
progress_key(hobby, hobby_progress).

skill(P, S, V) :-
    (   prop(P, skills, Raw), atom(Raw), catch(atom_json_dict(Raw, D, []), _, fail), get_dict(S, D, V0), number(V0)
    ->  V = V0 ; V = 0 ).

stockpile(P, S, L) :-
    household(P, _), node('Item', S), prop(S, item_kind, stockpile), rel('LOCATED_AT', S, L), home_place(P, L), !.
facility_at(P, Kind, F, L) :-
    node('Item', F), prop(F, item_kind, Kind), rel('LOCATED_AT', F, L), home_place(P, L).

leader_feeling(P, F) :- household(P, G), leader_of(G, L), L \== P, !, feeling(P, L, F).
leader_feeling(_, 0).

% 为什么还干不了（没有就是能干）
blocker(P, _, _, B) :- \+ household(P, _), B = "does not live on a homestead".
blocker(P, _, _, "has no bed of their own under a roof") :- \+ proper_bed(P).
blocker(P, hobby, D, B) :- get_dict(facility, D, Fac), \+ facility_at(P, Fac, _, _), format(atom(B), "no ~w on the homestead", [Fac]).
blocker(P, Kind, D, "no stockpile to put things in") :-
    once(( Kind == work ; get_dict(product, D, _) )), \+ stockpile(P, _, _).
blocker(P, _, _, "too hungry or worn out") :-
    hunger(P, H), fatigue(P, F), const(starving_at, S), const(exhausted_at, X), ( H >= S ; F >= X ).

blockers(P, Kind, Bs) :- task(P, Kind, _, D), findall(B, blocker(P, Kind, D, B), Bs0), list_to_set(Bs0, Bs).
active(P, Kind) :- blockers(P, Kind, []).

efficiency(P, Kind, E) :-
    task(P, Kind, _, D), skill(P, D.skill, Sk),
    ( bed_of(P, B) -> bed_quality(B, Q) ; Q = 0 ),
    leader_feeling(P, F), A is max(0.5, min(1.3, 0.9 + 0.04 * F)),
    ( morale(P, M0) -> M = M0 ; M = 1.0 ),
    E0 is (1 + Sk / 10) * (0.7 + 0.1 * Q) * A * M, E is round(E0 * 100) / 100.

% 职业在乎的事里还没做到的，写成规划器的条件（Achieve）；做到了就是空表
tends(J) :- get_dict(cares, J, Cs), memberchk(plots, Cs).

unmet(P, D, Cs) :- findall(C, ( member(Care, D.cares), care_conds(P, Care, C0), member(C, C0) ), Cs).

care_conds(P, stock(K), [_{op: item_at, entity: Ref, location: SL}]) :-
    stockpile(P, _, SL), \+ stocked(SL, K), atom_concat('kind:', K, Ref).
care_conds(P, plots, Cs) :-
    findall(_{op: prop_eq, entity: Pl, prop: needs_care, value: false},
            ( plot(Pl), rel('LOCATED_AT', Pl, L), home_place(P, L), needs_care(Pl) ), Cs).

stocked(SL, K) :- node('Item', I), prop(I, item_kind, K), rel('LOCATED_AT', I, SL), \+ rel('HAS_ITEM', _, I), !.

care_word(stock(K), W) :- format(atom(W), "no ~w in the stockpile", [K]).
care_word(plots, "plots need tending").
unmet_words(P, D, Ws) :- findall(W, ( member(Care, D.cares), care_conds(P, Care, [_|_]), care_word(Care, W) ), Ws).

% 爱好在哪儿：有设施就去设施那儿；没有设施的（如奏乐）就在家里储物处那块地
workplace(P, Kind, L) :-
    task(P, Kind, _, D),
    (   get_dict(facility, D, Fac) -> once(facility_at(P, Fac, _, L))
    ;   stockpile(P, _, L) -> true
    ;   once(home_place(P, L))
    ).

work_hours :- hour(H), const(work_from, A), const(work_until, B), H >= A, H < B.
hobby_hours :- hour(H), const(work_until, A), const(hobby_until, B), H >= A, H < B.
hours(P, work) :- work_hours, \+ day_off(P).
hours(_, hobby) :- hobby_hours.
hours(P, hobby) :- work_hours, day_off(P).          % 放假：白天也做爱好

scheduled(P) :- \+ ( prop(P, routine, R), R \== '', R \== '[]' ).

% ---------------------------------------------------------------------
% 想做的事：到点去干活 / 做爱好
% ---------------------------------------------------------------------

% 上工：她在乎的事哪样没做到，就去把它办到（怎么办由规划器找）
want(P, _{goal: 'Achieve', conditions: Cs, reason: R, priority: 0.74, source: work}) :-
    has_needs(P), scheduled(P), hours(P, work), \+ asleep(P),
    task(P, work, Id, D), active(P, work), unmet(P, D, Cs), Cs \== [],
    unmet_words(P, D, Ws), atomic_list_concat(Ws, '; ', What),
    format(atom(R), "work: ~w (~w): ~w", [Id, D.text, What]).

% 晚上：做爱好
want(P, _{goal: 'Perform action', target: pastime, at_location: L, reason: R, priority: 0.6, source: hobby}) :-
    has_needs(P), scheduled(P), hours(P, hobby), \+ in_state(P, at_leisure), \+ asleep(P),
    task(P, hobby, Id, D), active(P, hobby), workplace(P, hobby, L),
    format(atom(R), "hobby: ~w (~w) at ~w", [Id, D.text, L]).

% 没别的事：在家里（储物处那块地）歇着，不到处乱逛、不把存货揣走
want(P, _{goal: 'Perform action', target: wait, at_location: L, reason: "Nothing to do right now: stay around home",
          priority: 0.2, source: home}) :-
    has_needs(P), scheduled(P), household(P, _), \+ asleep(P), \+ in_state(P, working), \+ in_state(P, at_leisure),
    ( stockpile(P, _, L) -> true ; once(home_place(P, L)) ).

% ---------------------------------------------------------------------
% 每小时：收工、爱好的产出、长技能（职业的活由规划出来的动作做，长的技能也在那些动作里）
% ---------------------------------------------------------------------

tick(jobs, _{op: set_state, entity: P, state: null}) :-        % 到点收工 / 爱好时间过了
    every_hour, has_needs(P), scheduled(P),
    member(Kind-St, [work-working, hobby-at_leisure]), in_state(P, St), \+ hours(P, Kind).
tick(jobs, E) :-
    every_hour, has_needs(P), in_state(P, at_leisure), task(P, hobby, _, D), active(P, hobby),
    workplace(P, hobby, L), location(P, L),
    produce(P, hobby, D, L, E).

produce(P, _, D, _, E) :-                                        % 技能
    const(skill_per_hour, G), skill_json(P, D.skill, G, J),
    E = _{op: set_prop, entity: P, label: 'Person', prop: skills, value: J}.
produce(P, Kind, D, _, E) :-                                     % 攒进度，够一件出一件
    get_dict(product, D, Arch), get_dict(rate, D, Rate),
    efficiency(P, Kind, Eff), progress_key(Kind, K),
    ( prop(P, K, Old), number(Old) -> true ; Old = 0 ),
    New is Old + Rate * Eff, N0 is floor(New),
    stockpile(P, S, SL), N = N0,
    Rest is round((New - N) * 1000) / 1000,
    (   E = _{op: set_prop, entity: P, label: 'Person', prop: K, value: Rest}
    ;   N > 0, between(1, N, _), E = _{op: spawn_item, archetype: Arch, located_at: SL, near: S}
    ).
produce(P, _, D, L, _{op: set_prop, entity: O, label: 'Person', prop: mood, value: cheerful}) :-   % 奏乐：在场的人心情好
    get_dict(cheer, D, true), rel('LOCATED_AT', O, L), O \== P, node('Person', O), living(O).

skill_json(P, S, Gain, J) :-
    (   prop(P, skills, Raw), atom(Raw), catch(atom_json_dict(Raw, D0, []), _, fail), is_dict(D0) -> true ; D0 = _{} ),
    ( get_dict(S, D0, V0), number(V0) -> true ; V0 = 0 ),
    V is round((V0 + Gain) * 100) / 100, put_dict(S, D0, V, D1),
    with_output_to(string(J), json_write_dict(current_output, D1, [width(0)])).

% ---------------------------------------------------------------------
% 提示词、据点面板
% ---------------------------------------------------------------------

context(P, T) :-
    has_needs(P), task(P, work, Id, D),
    (   active(P, work)
    ->  unmet_words(P, D, Ws),
        (   Ws == [] -> format(atom(T), "Your work: ~w — you ~w. All in order right now.", [Id, D.text])
        ;   atomic_list_concat(Ws, '; ', What),
            format(atom(T), "Your work: ~w — you ~w. Still to see to: ~w.", [Id, D.text, What])
        )
    ;   blockers(P, work, [B|_]),
        format(atom(T), "You cannot get on with your work (~w) yet: ~w.", [Id, B])
    ).
context(P, T) :-
    has_needs(P), task(P, hobby, Id, D),
    (   active(P, hobby)
    ->  efficiency(P, hobby, E), workplace(P, hobby, L),
        format(atom(T), "Your hobby: ~w — you ~w at ~w (efficiency ~2f).", [Id, D.text, L, E])
    ;   blockers(P, hobby, [B|_]),
        format(atom(T), "You cannot get on with your hobby (~w) yet: ~w.", [Id, B])
    ).

panel(_, home, Card) :-
    group(G), has(G, household),
    findall(R, (direct(P, G), node('Person', P), \+ player(P), resident_card(P, R)), Rs),
    findall(K-Is, ( stockpile_of(G, S, L), setof(I, (rel('LOCATED_AT', I, L), node('Item', I), I \== S,
                                                     prop(I, portable, true)), Is0),
                    member(I0, Is0), prop(I0, item_kind, K), include(item_kind_is(K), Is0, Is) ), KIs0),
    sort(KIs0, KIs), findall(_{kind: K, count: N}, (member(K-Is, KIs), length(Is, N)), Stock),
    Card = _{homestead: G, residents: Rs, stockpile: Stock}.

stockpile_of(G, S, L) :- node('Item', S), prop(S, item_kind, stockpile), rel('LOCATED_AT', S, L), controller(L, G), !.

resident_card(P, _{name: P, work: W, hobby: H, working: Wa, work_blockers: WB, hobby_blockers: HB,
                   efficiency: E, hunger: Hu, fatigue: F, bed: Bed, state: St}) :-
    ( prop(P, work, W) -> true ; W = '' ), ( prop(P, hobby, H) -> true ; H = '' ),
    ( blockers(P, work, WB) -> true ; WB = [] ), ( blockers(P, hobby, HB) -> true ; HB = [] ),
    ( WB == [], task(P, work, _, _) -> Wa = true ; Wa = false ),
    ( efficiency(P, work, E) -> true ; E = 0 ),
    hunger(P, Hu), fatigue(P, F), ( bed_of(P, Bed) -> true ; Bed = '' ),
    ( prop(P, state, St) -> true ; St = '' ).

item_kind_is(K, X) :- prop(X, item_kind, K).
