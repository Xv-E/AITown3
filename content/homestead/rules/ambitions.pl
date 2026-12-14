:- encoding(utf8).
% =====================================================================
% homestead 包：志向（每个居民心里的一件长远的事）。
%
% 居民身上 ambition = 志向名，ambition_since = 哪天起的。没有的，每天早上从合适的志向里挑一个
%   （世界文件 props 里也可以直接写）。志向是数据（ambition/2），加一种写一条：
%   ambition(Id, Text)       一句话（进提示词）
%   ambition_fits(Id, P)     什么样的人会有这个志向
%   ambition_done(Id, P)     怎样算达成
% 达成：新闻、记忆、心情 proud、忠诚 +1、对当家人好感 +2、ambitions_done +1，第二天再起一个新的。
% 迟迟达不成（≥ restless_after 天）：心情 restless，每天忠诚 −0.3；忠诚掉到 leave_at 以下就离开据点
%   （退出群体、让出床、放下营生，走到据点外面去）。
% 想要更好的床的人会在委托板上求 furnishing（如 bed_slats）；收到就装到自己床上（品质 +1）。
% =====================================================================

:- discontiguous tick/2, after/2, context/2, need/4, request_kind/3, plea/1, panel/3,
                 ambition_fits/2, ambition_done/2.
:- multifile ambition/2, ambition_fits/2, ambition_done/2, need/4, request_kind/3.

ambition(master_trade, "become a true master of their trade").
ambition(fine_bed,     "sleep in a really fine bed of their own").
ambition(sweetheart,   "find someone to love").
ambition(wedding,      "marry their sweetheart").
ambition(well_liked,   "be truly liked by everyone in the household").
ambition(full_larder,  "see a full larder: a dozen meals' worth of food in the stockpile").
ambition(belong,       "earn a real place in the household").
ambition(prosper,      "put a little money by (ten coins of their own)").

ambition_fits(master_trade, P) :- task(P, work, _, J), skill(P, J.skill, S), S < 6.
ambition_done(master_trade, P) :- task(P, work, _, J), skill(P, J.skill, S), S >= 6.
ambition_fits(fine_bed, P) :- bed_of(P, B), bed_quality(B, Q), Q < 4.
ambition_done(fine_bed, P) :- bed_of(P, B), bed_quality(B, Q), Q >= 4.
ambition_fits(sweetheart, P) :- single(P).
ambition_done(sweetheart, P) :- partner(P, _).
ambition_fits(wedding, P) :- partner(P, _), \+ married(P).
ambition_done(wedding, P) :- married(P).
ambition_fits(well_liked, _).
ambition_done(well_liked, P) :-
    household(P, G), forall(( direct(Q, G), villager(Q), Q \== P ), ( regard(Q, P, V), V >= 3 )).
ambition_fits(full_larder, P) :- task(P, work, Id, _), memberchk(Id, [cook, farmer]).
ambition_done(full_larder, P) :- household(P, G), store_count(G, food, N), N >= 12.
ambition_fits(belong, P) :- household(P, G), loyalty(P, G, L), L < 9.
ambition_done(belong, P) :- household(P, G), loyalty(P, G, L), L >= 9.
ambition_fits(prosper, _).
ambition_done(prosper, P) :- coin_count(P, N), N >= 10.

const(restless_after, 10).
const(restless_loyalty, -0.3).
const(leave_at, 1.5).

tick_phase(88, ambitions).

reads(label('Person', [ambition, ambition_since, ambitions_done])).

% ---------------------------------------------------------------------
% 词汇
% ---------------------------------------------------------------------

loyalty(P, G, L) :- ( rel_prop('MEMBER_OF', P, G, loyalty, L0), number(L0) -> L = L0 ; L = 5 ).
ambition_of(P, A, Text) :- prop(P, ambition, A), A \== '', ambition(A, Text).
achieved(P, A) :- once(ambition_done(A, P)).
since(P, S) :- ( prop(P, ambition_since, S0), number(S0) -> S = S0 ; today(S) ).

pick_ambition(P, A) :-
    findall(A0, ( ambition(A0, _), once(ambition_fits(A0, P)), \+ achieved(P, A0) ), As), As \== [],
    length(As, N), term_hash(P, H), today(Day), I is (H + Day) mod N, nth0(I, As, A).

% ---------------------------------------------------------------------
% 每天早上
% ---------------------------------------------------------------------

tick(ambitions, E) :-                                   % 起一个志向
    new_day, villager(P), \+ ambition_of(P, _, _), pick_ambition(P, A), today(D),
    ( E = _{op: set_prop, entity: P, label: 'Person', prop: ambition, value: A}
    ; E = _{op: set_prop, entity: P, label: 'Person', prop: ambition_since, value: D} ).

tick(ambitions, E) :-                                   % 达成
    new_day, villager(P), ambition_of(P, A, D), achieved(P, A), household(P, G), now(T),
    format(atom(Txt), "~w has achieved a long-held wish: to ~w.", [P, D]),
    format(atom(M), "I finally did it: I wanted to ~w, and now I have.", [D]),
    (   E = _{op: set_prop, entity: P, label: 'Person', prop: ambition, value: ''}
    ;   E = _{op: add_prop, entity: P, label: 'Person', prop: ambitions_done, delta: 1}
    ;   E = _{op: set_prop, entity: P, label: 'Person', prop: mood, value: proud}
    ;   E = _{op: add_rel_prop, a: P, a_label: 'Person', b: G, b_label: 'Faction', rel: 'MEMBER_OF',
              prop: loyalty, delta: 1, min: 0, max: 10}
    ;   keeper(P, K), E = _{op: interact, a: P, b: K, kind: good_life, role: to_me, text: 'a good life here', at: T}
    ;   E = _{op: remember, who: P, text: M, type: ambition}
    ;   E = _{op: announce, text: Txt, source: ambitions}
    ).

tick(ambitions, E) :-                                   % 迟迟达不成：不安分
    new_day, villager(P), ambition_of(P, A, D), \+ achieved(P, A), since(P, S), today(Day),
    const(restless_after, K), Day - S >= K, household(P, G), loyalty(P, G, L),
    const(restless_loyalty, X), const(leave_at, Lv),
    (   L + X > Lv
    ->  (   E = _{op: set_prop, entity: P, label: 'Person', prop: mood, value: restless}
        ;   E = _{op: add_rel_prop, a: P, a_label: 'Person', b: G, b_label: 'Faction', rel: 'MEMBER_OF',
                  prop: loyalty, delta: X, min: 0, max: 10}
        )
    ;   leave_home(P, G, D, E)
    ).

leave_home(P, G, D, E) :-
    format(atom(Txt), "~w has left ~w, still hoping to ~w somewhere else.", [P, G, D]),
    format(atom(M), "I couldn't ~w at ~w, so I left.", [D, G]),
    (   E = _{op: unlink, a: P, a_label: 'Person', b: G, b_label: 'Faction', rel: 'MEMBER_OF'}
    ;   member(K, [work, hobby]), E = _{op: set_prop, entity: P, label: 'Person', prop: K, value: ''}
    ;   bed_of(P, B), E = _{op: set_prop, entity: B, label: 'Item', prop: owner, value: ''}
    ;   E = _{op: set_state, entity: P, state: null}
    ;   away_from(G, L), E = _{op: relocate, entity: P, label: 'Person', to: L}
    ;   E = _{op: remember, who: P, text: M, type: ambition}
    ;   E = _{op: announce, text: Txt, source: ambitions}
    ).

away_from(G, L) :- once(( node('Location', L), \+ controller_of_place(L, G) )).

% ---------------------------------------------------------------------
% 想要好床：委托板上求 furnishing；收到就装上
% ---------------------------------------------------------------------

request_kind(furnishing, [furnishing], _{}).
need(Who, furnishing, 1, "Dreams of a better bed") :- ambition_of(Who, fine_bed, _), bed_of(Who, _).

after(give(_, I, Who, _), E) :-
    prop(I, item_kind, furnishing), bed_of(Who, B), bed_quality(B, Q), Q < 5, Q1 is Q + 1,
    format(atom(T), "~w fits ~w to their bed (quality ~w).", [Who, I, Q1]),
    (   E = _{op: set_prop, entity: B, label: 'Item', prop: quality, value: Q1}
    ;   E = _{op: delete_entity, entity: I, label: 'Item'}
    ;   E = _{op: note, text: T}
    ).

% ---------------------------------------------------------------------
% 提示词、面板、剧情素材
% ---------------------------------------------------------------------

context(P, T) :-
    villager(P), ambition_of(P, _, D), since(P, S), today(Day), N is Day - S,
    format(atom(T), "Deep down you want to ~w (for ~w day(s) now).", [D, N]).
context(P, "You feel restless: life here is not going anywhere.") :-
    villager(P), ambition_of(P, A, _), \+ achieved(P, A), since(P, S), today(Day), const(restless_after, K), Day - S >= K.

panel(_, ambitions, Rows) :-
    findall(_{who: P, ambition: A, text: D, since: S, restless: R, loyalty: L},
            ( villager(P), ambition_of(P, A, D), since(P, S), household(P, G), loyalty(P, G, L),
              today(Day), const(restless_after, K), ( Day - S >= K -> R = true ; R = false ) ), Rows).

plea(_{who: P, need: ambition, severity: Sev, title: Title, why: Why, arc: Arc, stakes: Stakes, note: Note,
       people: [P], reward: "A friend for life"}) :-
    villager(P), ambition_of(P, A, D), \+ achieved(P, A), since(P, S), today(Day), const(restless_after, K),
    Day - S >= K - 3, Sev is 1 + (Day - S) / K,
    format(atom(Title), "~w's dream", [P]),
    format(atom(Why), "~w wants to ~w and is losing heart", [P, D]),
    format(atom(Arc), "~w has wanted to ~w for ~w days; without help they may leave.", [P, D, Day - S]),
    format(atom(Stakes), "~w may leave the household", [P]),
    format(atom(Note), "Ambition: ~w.", [D]).
