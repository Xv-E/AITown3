:- encoding(utf8).
% rpg 包：提出结盟（actions/propose_alliance.json 的条件用 base 的 would_ally/2，
% 动作本身建好 ALLY 边）。之后：双方关系档案各记一笔 became_allies，两人按 base 的 join_effect/4 聚成一伙。
after(propose_alliance(C, O, _), E) :-
    now(T),
    (   member(X-Y, [O-C, C-O]), format(atom(Why), "~w and I became allies", [Y]),
        E = _{op: interact, a: X, b: Y, kind: became_allies, role: with, text: Why, at: T, key: true}
    ;   join_effect(C, O, T, E)
    ).
