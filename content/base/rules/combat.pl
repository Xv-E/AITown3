:- encoding(utf8).
% =====================================================================
% base 包：打人之后。伤害、死亡由动作里的 strike op 结算（引擎）；这里管之后谁怎么看、算不算犯罪。
%   strike 会在打人的人身上记下 strike_provoked = 动手前的敌对标签（'' = 没被惹）。
% =====================================================================

% 挨打的人、他的盟友、看见的人（挨打的本来就是他的敌人则不算）各在关系档案里记一笔（emotions.pl 的 assault）

unprovoked(A) :- \+ ( prop(A, strike_provoked, Why), Why \== '' ).

after(attack(A, T, _), E) :- now(Now), struck(A, T, Now, E).

struck(A, T, Now, _{op: interact, a: T, b: A, kind: assault, role: to_me, text: Why, at: Now, key: true}) :-
    format(atom(Why), "~w attacked me", [A]).
struck(A, T, Now, _{op: interact, a: X, b: A, kind: assault, role: friend, text: Why, at: Now, key: true}) :-
    cares(X, T), X \== A, format(atom(Why), "~w attacked ~w, whom I care about", [A, T]).
struck(A, T, Now, _{op: interact, a: W, b: A, kind: assault, role: seen, text: Why, at: Now}) :-
    onlooker(A, T, W), \+ cares(W, T), \+ hostility(W, T, _),
    format(atom(Why), "saw ~w attack ~w", [A, T]).
% 没被惹就动手：看见的人（包括挨打的）都记下来
struck(A, T, Now, _{op: link, a: W, a_label: 'Person', b: A, b_label: 'Person', rel: 'WITNESSED',
                    props: _{crime: assault, victim: T, item: '', at: Now}}) :-
    unprovoked(A), ( onlooker(A, T, W) ; W = T ).
struck(A, _, _, _{op: add_prop, entity: A, label: 'Person', prop: crimes, delta: 1}) :- unprovoked(A).
struck(A, T, _, _{op: report, crime: Crime, witnesses: Ws}) :-
    ( unprovoked(A) -> Crime = true ; Crime = false ),
    findall(W, onlooker(A, T, W), Ws).
struck(_, T, _, _{op: note, text: Text}) :-
    (   \+ alive(T) -> format(atom(Text), "~w is dead", [T])
    ;   prop(T, hp, HP), format(atom(Text), "~w has ~w HP left", [T, HP])
    ).
struck(A, _, _, _{op: note, text: "an unprovoked attack: witnesses will remember"}) :- unprovoked(A).

onlooker(A, T, W) :- sees(W, A), W \== T.
