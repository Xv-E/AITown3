:- encoding(utf8).
% =====================================================================
% homestead 包：亲近、恋爱、成家。
%
% 心动（attraction，A 对 B；情绪，从关系档案现算，见 feelings.pl / base 的 emotions.pl）：
%   两个居民醒着待在同一处：一起歇着 / 做爱好的每小时记一笔 time_together（分量 1），一起干活的 0.5——
%   只在合得来（compat ≥ compat_min）而且彼此不讨厌（好恶 ≥ 0）时；送东西也算；十来天不见就淡一半
%   合得来是两人名字算出来的一个固定数（0..1），世界文件里可以用 props.compat 覆盖（{"Tobin": 0.9}）
% 恋人（PARTNER，双向）：都单身，彼此亲近 ≥ sweetheart_at，待在一起的晚上有机会表白成功
%   有人也对其中一个心动 ≥ sweetheart_at：吃醋（档案里记一笔 rival_in_love，心情 heartbroken）
% 成家：恋人彼此亲近 ≥ wed_at、在一起 ≥ wed_after 天 → 婚礼：一个新的家庭群体（kind family，PART_OF 据点），
%   全家各记一笔 wedding；成家的人 family 写着家的名字
% 分手：任一方的好恶 < −2
% 恋人在单数日的晚上（爱好时间）想待在一起（优先级比爱好高一点）。
% =====================================================================

:- discontiguous tick/2, after/2, context/2, context/3, want/2, panel/3.

const(compat_min, 0.5).
const(sweetheart_at, 20).
const(wed_at, 40).
const(wed_after, 5).
const(confess_chance, 0.3).

tick_phase(85, hearts).

reads(rel('PARTNER')).

% ---------------------------------------------------------------------
% 词汇
% ---------------------------------------------------------------------

villager(P) :- has_needs(P), \+ player(P), household(P, _).
fond(A, B, V) :- attraction(A, B, V).
partner(A, B) :- rel('PARTNER', A, B).
single(P) :- \+ partner(P, _).

compat(A, B, C) :-
    (   prop(A, compat, Raw), atom(Raw), catch(atom_json_dict(Raw, D, []), _, fail), get_dict(B, D, C0), number(C0) -> C = C0
    ;   msort([A, B], [X, Y]), term_hash(pair(X, Y), H), C is (H mod 100) / 100.0
    ).

together(A, B) :- villager(A), villager(B), A @< B, location(A, L), location(B, L), \+ asleep(A), \+ asleep(B).
relaxed(P) :- \+ in_state(P, working).

fond_op(A, B, D, _{op: interact, a: A, b: B, kind: time_together, role: with, amount: D, log: false}).

% ---------------------------------------------------------------------
% 每小时：一起待着就亲近；表白；吃醋
% ---------------------------------------------------------------------

tick(hearts, E) :-
    every_hour, together(A, B), compat(A, B, C), const(compat_min, Min), C >= Min,
    regard(A, B, FA), regard(B, A, FB), FA >= 0, FB >= 0,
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
        (   format(atom(Why), "~w took ~w from me", [B, A]),
            E = _{op: interact, a: X, b: B, kind: rival_in_love, role: to_me, text: Why, at: T, key: true}
        ;   E = _{op: set_prop, entity: X, label: 'Person', prop: mood, value: heartbroken}
        )
    ).

% X 也对 A（或 B）有意思
jealous(X, A, B) :- const(sweetheart_at, S), villager(X), X \== A, X \== B,
    ( fond(X, A, V), V >= S ; fond(X, B, V), V >= S ).

% ---------------------------------------------------------------------
% 每天早上：回落、成家、分手
% ---------------------------------------------------------------------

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
        format(atom(Why), "celebrated ~w and ~w's wedding", [A, B]),
        E = _{op: interact, a: X, b: P, kind: wedding, role: with, text: Why, at: T}
    ;   E = _{op: announce, text: Txt, source: hearts}
    ).

married(P) :- prop(P, family, F), F \== ''.

tick(hearts, E) :-
    new_day, partner(A, B), A @< B, ( regard(A, B, V), V < -2 ; regard(B, A, V), V < -2 ),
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
    findall(_{from: A, to: B, value: V}, ( rel('REGARD', A, B), attraction(A, B, V0), V0 >= 1, V is round(V0) ), Fs0),
    sort(value, @>=, Fs0, Fs).
