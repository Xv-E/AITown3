:- encoding(utf8).
% =====================================================================
% homestead 包：亲近、恋爱、成家。
%
% 亲近（FOND 关系的 value，A 对 B，不像好感那样很快回落）：
%   两个居民醒着待在同一处：一起歇着 / 做爱好的每小时 +1，一起干活的每小时 +0.5——只在合得来（compat ≥ compat_min）
%   而且彼此不讨厌（好感 ≥ 0）时；送东西 +2；每天早上 −2（fond_fade，不低于 0）
%   合得来是两人名字算出来的一个固定数（0..1），世界文件里可以用 props.compat 覆盖（{"Tobin": 0.9}）
% 恋人（PARTNER，双向）：都单身，彼此亲近 ≥ sweetheart_at，待在一起的晚上有机会表白成功
%   有人也对其中一个亲近 ≥ sweetheart_at：吃醋（对另一个好感 −3，心情 heartbroken）
% 成家：恋人彼此亲近 ≥ wed_at、在一起 ≥ wed_after 天 → 婚礼：一个新的家庭群体（kind family，PART_OF 据点），
%   全家对新人好感 +1；成家的人 family 写着家的名字
% 分手：任一方好感 < −2
% 恋人在单数日的晚上（爱好时间）想待在一起（优先级比爱好高一点）。
% =====================================================================

:- discontiguous tick/2, after/2, context/2, context/3, want/2, panel/3.

const(compat_min, 0.5).
const(sweetheart_at, 20).
const(wed_at, 40).
const(wed_after, 5).
const(confess_chance, 0.3).
const(fond_cap, 60).
const(fond_fade, -2).

tick_phase(85, hearts).

reads(rel('FOND')).
reads(rel('PARTNER')).

% ---------------------------------------------------------------------
% 词汇
% ---------------------------------------------------------------------

villager(P) :- has_needs(P), \+ player(P), household(P, _).
fond(A, B, V) :- ( rel_prop('FOND', A, B, value, V0), number(V0) -> V = V0 ; V = 0 ).
partner(A, B) :- rel('PARTNER', A, B).
single(P) :- \+ partner(P, _).

compat(A, B, C) :-
    (   prop(A, compat, Raw), atom(Raw), catch(atom_json_dict(Raw, D, []), _, fail), get_dict(B, D, C0), number(C0) -> C = C0
    ;   msort([A, B], [X, Y]), term_hash(pair(X, Y), H), C is (H mod 100) / 100.0
    ).

together(A, B) :- villager(A), villager(B), A @< B, location(A, L), location(B, L), \+ asleep(A), \+ asleep(B).
relaxed(P) :- \+ in_state(P, working).

fond_op(A, B, D, _{op: add_rel_prop, a: A, a_label: 'Person', b: B, b_label: 'Person', rel: 'FOND',
                   prop: value, delta: D, min: 0, max: Cap}) :- const(fond_cap, Cap).

% ---------------------------------------------------------------------
% 每小时：一起待着就亲近；表白；吃醋
% ---------------------------------------------------------------------

tick(hearts, E) :-
    every_hour, together(A, B), compat(A, B, C), const(compat_min, Min), C >= Min,
    feeling(A, B, FA), feeling(B, A, FB), FA >= 0, FB >= 0,
    ( relaxed(A), relaxed(B) -> D = 1 ; D = 0.5 ),
    ( fond_op(A, B, D, E) ; fond_op(B, A, D, E) ).

tick(hearts, E) :-
    every_hour, hobby_hours, together(A, B), single(A), single(B),
    const(sweetheart_at, S), fond(A, B, FA), fond(B, A, FB), FA >= S, FB >= S,
    const(confess_chance, Ch), chance(confess(A, B), Ch),
    today(D), now(T),
    format(atom(Txt), "~w and ~w are sweethearts now.", [A, B]),
    (   E = _{op: link, a: A, a_label: 'Person', b: B, b_label: 'Person', rel: 'PARTNER', props: _{since: D}}
    ;   E = _{op: link, a: B, a_label: 'Person', b: A, b_label: 'Person', rel: 'PARTNER', props: _{since: D}}
    ;   member(P, [A, B]), E = _{op: set_prop, entity: P, label: 'Person', prop: mood, value: cheerful}
    ;   member(P-Q, [A-B, B-A]), format(atom(M), "~w and I are together now.", [Q]),
        E = _{op: remember, who: P, text: M, type: romance}
    ;   E = _{op: announce, text: Txt, source: hearts}
    ;   jealous(X, A, B), X \== B,
        (   E = _{op: feel, a: X, b: B, delta: -3, reason: 'took my sweetheart', at: T}
        ;   E = _{op: set_prop, entity: X, label: 'Person', prop: mood, value: heartbroken}
        )
    ).

% X 也对 A（或 B）有意思
jealous(X, A, B) :- const(sweetheart_at, S), villager(X), X \== A, X \== B,
    ( fond(X, A, V), V >= S ; fond(X, B, V), V >= S ).

% 送东西也亲近
after(give(G, _, R, _), E) :- villager(G), villager(R), fond_op(R, G, 2, E).

% ---------------------------------------------------------------------
% 每天早上：回落、成家、分手
% ---------------------------------------------------------------------

tick(hearts, E) :-
    new_day, rel_prop('FOND', A, B, value, V), number(V), V > 0, const(fond_fade, F), fond_op(A, B, F, E).

tick(hearts, E) :-
    new_day, partner(A, B), A @< B, \+ married(A), \+ married(B),
    const(wed_at, W), fond(A, B, FA), fond(B, A, FB), FA >= W, FB >= W,
    rel_prop('PARTNER', A, B, since, S), today(D), const(wed_after, K), D - S >= K,
    household(A, H), now(T),
    format(atom(Fam), "~w-~w household", [A, B]),
    format(atom(Txt), "~w and ~w are married! ~w celebrates.", [A, B, H]),
    (   E = _{op: merge_node, label: 'Faction', name: Fam,
              props: _{kind: family, scale: tiny, status: active, founded_at: T, description: Txt}}
    ;   E = _{op: link, a: Fam, a_label: 'Faction', b: H, b_label: 'Faction', rel: 'PART_OF'}
    ;   member(P, [A, B]), E = _{op: link, a: P, a_label: 'Person', b: Fam, b_label: 'Faction', rel: 'MEMBER_OF',
                                  props: _{role: spouse, loyalty: 9}}
    ;   member(P, [A, B]), E = _{op: set_prop, entity: P, label: 'Person', prop: family, value: Fam}
    ;   villager(X), X \== A, X \== B, household(X, H), member(P, [A, B]),
        E = _{op: feel, a: X, b: P, delta: 1, reason: 'the wedding', at: T}
    ;   E = _{op: announce, text: Txt, source: hearts}
    ).

married(P) :- prop(P, family, F), F \== ''.

tick(hearts, E) :-
    new_day, partner(A, B), A @< B, ( feeling(A, B, V), V < -2 ; feeling(B, A, V), V < -2 ),
    format(atom(Txt), "~w and ~w have split up.", [A, B]),
    (   member(X-Y, [A-B, B-A]), E = _{op: unlink, a: X, a_label: 'Person', b: Y, b_label: 'Person', rel: 'PARTNER'}
    ;   member(P, [A, B]), E = _{op: set_prop, entity: P, label: 'Person', prop: mood, value: heartbroken}
    ;   E = _{op: announce, text: Txt, source: hearts}
    ).

% ---------------------------------------------------------------------
% 想做的事、提示词、面板
% ---------------------------------------------------------------------

want(P, _{goal: 'Perform action', target: wait, at_location: L, reason: R, priority: 0.62, source: hearts}) :-
    villager(P), scheduled(P), hobby_hours, today(D), D mod 2 =:= 1, partner(P, Q), \+ asleep(Q),
    location(Q, L), \+ location(P, L),
    format(atom(R), "An evening with ~w, your sweetheart", [Q]).

context(P, T) :- villager(P), partner(P, Q),
    ( married(P) -> format(atom(T), "You are married to ~w.", [Q]) ; format(atom(T), "~w is your sweetheart.", [Q]) ).
context(P, T) :- villager(P), single(P), const(sweetheart_at, S), Half is S / 2,
    findall(V-Q, ( fond(P, Q, V), V >= Half, single(Q) ), L), msort(L, Sorted), last(Sorted, _-Q),
    format(atom(T), "You find yourself thinking about ~w a lot.", [Q]).
context(P, Other, T) :- partner(P, Other), format(atom(T), "~w is the one you love.", [Other]).
context(P, Other, T) :- \+ partner(P, Other), fond(P, Other, V), const(sweetheart_at, S), V >= S / 2,
    format(atom(T), "You are rather fond of ~w (and a little shy about it).", [Other]).

panel(_, hearts, _{couples: Cs, fondness: Fs}) :-
    findall(_{a: A, b: B, since: S, married: M},
            ( partner(A, B), A @< B, rel_prop('PARTNER', A, B, since, S), ( married(A) -> M = true ; M = false ) ), Cs),
    findall(_{from: A, to: B, value: V}, ( rel_prop('FOND', A, B, value, V), number(V), V > 0 ), Fs0),
    sort(value, @>=, Fs0, Fs).
