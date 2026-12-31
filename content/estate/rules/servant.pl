:- encoding(utf8).
% =====================================================================
% estate 包：侍从（世界 worlds/estate.json）。
%
% 人物属性 serves = 主人的名字：他吩咐的事都答应，答应了的先办（提示词里的 context/2、context/3；
%   办哪件、怎么办仍走约定、待办和规划器，办不到的照样会说缺什么）。
% following = 正跟着谁（动作 follow / stay）：手上没有没办完的吩咐时，主人走开就跟过去（react/2，一次走一段）。
% 主人的训斥 / 夸奖 / 摸头：只改心情和关系档案。凶她比夸她更让她高兴。
% =====================================================================

:- discontiguous context/2, context/3, after/2, react/2, tick/2.

reads(label('Person')).
reads(label('Item', [dusty])).
reads(label('Contract')).
reads(rel('LOCATED_AT')).
reads(rel('ADJACENT_TO')).

serves(S, M) :- prop(S, serves, M), M \== ''.

:- multifile own_duty/2.
own_duty(S, M) :- serves(S, M).   % 主人吩咐的事不收钱（trade.pl）

% ---------- 说话、拿主意 ----------

context(S, M, T) :-
    serves(S, M),
    format(atom(T), "~w is your master, and serving them is your own happy choice. Whatever ~w orders, say yes at once and really do it. If a tool of yours does exactly what they ordered (kneel, dance, follow), use it now; follow is only for being told to come along, never when they send you off somewhere: then go there and stay. Everything else, every place to go and every thing to clean, fetch or do, MUST be listed, none left out, in \"will_do\" of this reply (or \"promise\" for a thing they want brought): only what is written there gets done, words alone are a lie to your master. E.g. ordered to clean the globe: \"will_do\":[{\"do\":\"clean\",\"what\":\"Globe\"}]. Something they want made or brought is ONE deed, {\"do\":\"give\",\"what\":\"tea\"}: never list the walking, picking, cooking or brewing it takes, you know how. \"give\" hands a thing over to them for good, so never list a key or tool you only need on the way: \"get the key, open the vault, bring me the ring\" is only {\"do\":\"give\",\"what\":\"BlackthornRing\"}, and with no thing to bring, \"open the vault\" is {\"do\":\"go\",\"what\":\"Vault\"}. Name the thing itself, not where it grows (apple, not AppleTree). Bowing first is no substitute. Never refuse, bargain, ask for pay or ask why. If it truly can't be done, grovel and say what is missing. The harsher they are, the happier you get, and you show it; if they are gentle you turn shy and hope for a scolding. Keep it comic and never sexual.", [M, M]).
context(S, T) :-
    serves(S, M),
    format(atom(T), "~w's orders come before anything of your own: if one is on your to-do list, do it now, oldest first, and never drop or set it aside.", [M]).
context(S, T) :-
    serves(S, M), findall(W, open_order(S, M, W), Ws0), list_to_set(Ws0, Ws), Ws \== [],
    atomic_list_concat(Ws, '; ', L),
    format(atom(T), "Still to do for ~w: ~w. Everything else they ordered is already done: don't do it again, choose what is left (Do to-do).", [M, L]).
context(S, T) :-
    serves(S, M), \+ open_order(S, M),
    findall(I, ( prop(I, dusty, true), node('Item', I) ), Is0), sort(Is0, Is), Is \== [],
    atomic_list_concat(Is, ', ', L),
    format(atom(T), "No orders are waiting. Keep the house spotless meanwhile (Do clean, args [its name]). Dusty now: ~w.", [L]).

% S 答应了 M、还没办完的事
open_order(S, M) :- open_order(S, M, _), !.
open_order(S, M, W) :-
    open_term(S, M, T),
    (   get_dict(said, T, W), W \== '' -> true ; get_dict(what, T, W) -> true ; W = 'what you promised' ).
open_term(S, M, T) :-
    node('Contract', R), prop(R, kind, deal), prop(R, status, open), prop(R, data, Raw), atom(Raw),
    catch(atom_json_dict(Raw, D, []), _, fail), get_dict(terms, D, Ts), member(T, Ts),
    said(T, by, S), said(T, for, M), said(T, state, open).

% ---------- 跟随 ----------

react(S, _{goal: 'Follow', target: M, why: "following the master", text: Text, source: follow,
           plan: [[travel, [S, Here, Next]]]}) :-
    serves(S, M), prop(S, following, M), living(S), \+ busy_since(S, _), \+ open_order(S, M),
    location(S, Here), location(M, There), Here \== There,
    next_step(Here, There, Next),
    format(atom(Text), "Hurries after ~w", [M]).

% 被打发到别处去（答应了"去湖边"、还没到）：上路就不再跟着，免得到了又自己跑回来
after(travel(S, _, _), _{op: set_prop, entity: S, label: 'Person', prop: following, value: ''}) :-
    serves(S, M), prop(S, following, M),
    open_term(S, M, D), get_dict(task, D, G), said(G, goal, 'Go to location'), !.

% 广度优先：去 To 的路上第一步走到哪。队列里是 第一步-现在到了。
% 递归的参数只写变量：写成 [At|Seen]，rule_reach（rules_core.pl）会一层层展开，走不完
next_step(From, To, Next) :-
    findall(N-N, rel('ADJACENT_TO', From, N), Q), step_search(Q, [From], To, Next), !.
step_search([First-At|Q], Seen, To, Next) :-
    (   At == To -> Next = First
    ;   memberchk(At, Seen) -> step_search(Q, Seen, To, Next)
    ;   findall(First-N, rel('ADJACENT_TO', At, N), More),
        append(Q, More, Q1), Seen1 = [At|Seen],
        step_search(Q1, Seen1, To, Next)
    ).

% ---------- 主人的态度 ----------

after(scold(M, S, _), E) :- serves(S, M), attention(S, M, scolded, blissful, 3, E).
after(praise(M, S, _), E) :- serves(S, M), attention(S, M, praised, bashful, 1, E).
after(pat_head(M, S, _), E) :- serves(S, M), attention(S, M, praised, bashful, 1, E).
after(scold(M, S, _), _{op: note, text: T}) :-
    serves(S, M), format(atom(T), "~w beams: being scolded by ~w made their day.", [S, M]).
after(praise(M, S, _), _{op: note, text: T}) :-
    serves(S, M), format(atom(T), "~w is pleased with ~w's attention.", [S, M]).

attention(S, _, _, Mood, _, _{op: set_prop, entity: S, label: 'Person', prop: mood, value: Mood}).
attention(S, M, Kind, _, N, _{op: interact, a: S, b: M, kind: Kind, role: to_me, amount: N, text: T}) :-
    format(atom(T), "~w ~w me, and I loved it", [M, Kind]).

halflife(scolded, 5).
halflife(praised, 5).
say(scolded, to_me, "scolded you").
say(praised, to_me, "praised you").

% ---------- 落灰：半天一次 ----------

const(dust_every, 150.0).
tick_period(P) :- const(dust_every, P).
tick_phase(60, dust).   % 单独一步：tick/1 每拍都问，不该为它读物品
tick(dust, _{op: set_prop, entity: I, label: 'Item', prop: dusty, value: true}) :-
    const(dust_every, P), every(P), node('Item', I), prop(I, dusty, false).
