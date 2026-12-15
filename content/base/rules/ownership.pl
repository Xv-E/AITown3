:- encoding(utf8).
% =====================================================================
% base 包：东西归谁；送礼、还东西、买卖记进双方的关系档案（emotions.pl）。
%   (:Person)-[:OWNS]->(:Item)   这件东西是他的（拿在谁手上、放在哪都不变）
% 偷窃见 social.pl。词汇（owner / player ...）也在 social.pl。
% =====================================================================

reads(rel('HAS_ITEM')).

% 不管做了什么动作：手上没主的东西归做的人（捡到、采集、做出来、一开始就拿着）
after(Event, _{op: link, a: A, a_label: 'Person', b: I, b_label: 'Item', rel: 'OWNS'}) :-
    compound(Event), arg(1, Event, A), rel('HAS_ITEM', A, I), \+ owner(I, _).

% 送东西：是自己的才转给对方（借出的不转）；双方各记一笔（还给失主是 returned）
after(give(G, I, R, _), E) :- now(T), given(G, I, R, T, E).

% 借出去的（约定里 ENTRUSTED 给了对方）交过去还是主人的
given(G, I, R, _, _{op: unlink, a: G, a_label: 'Person', b: I, b_label: 'Item', rel: 'OWNS'}) :-
    owner(I, G), \+ entrusted(I, R).
given(G, I, R, _, _{op: link, a: R, a_label: 'Person', b: I, b_label: 'Item', rel: 'OWNS'}) :-
    owner(I, G), \+ entrusted(I, R).
given(G, I, R, T, _{op: interact, a: R, b: G, kind: gift, role: to_me, text: Why, at: T}) :-
    \+ entrusted(I, R), \+ owner(I, R), format(atom(Why), "~w gave me ~w", [G, I]).  % 借给他的不算礼物
given(G, I, R, T, _{op: interact, a: G, b: R, kind: gift, role: by_me, text: Why, at: T}) :-
    \+ entrusted(I, R), \+ owner(I, R), format(atom(Why), "I gave ~w ~w", [R, I]).
given(G, I, R, T, _{op: interact, a: R, b: G, kind: returned, role: to_me, text: Why, at: T}) :-
    owner(I, R), format(atom(Why), "~w gave my ~w back", [G, I]).

% 买卖：东西归买的人；双方各记一笔
after(buy(C, I, S, _), E) :- now(T), traded(C, S, I, C, T, E).
after(sell(C, I, B, _), E) :- now(T), traded(C, B, I, B, T, E).
% 在店面容器（diner 柜台）里买：卖家是容器的主人
after(buy_from(C, I, Box, _), E) :- rel('OWNS', S, Box), now(T), traded(C, S, I, C, T, E).

traded(_, _, I, Buyer, _, _{op: unlink, a: O, a_label: 'Person', b: I, b_label: 'Item', rel: 'OWNS'}) :-
    owner(I, O), O \== Buyer.
traded(_, _, I, Buyer, _, _{op: link, a: Buyer, a_label: 'Person', b: I, b_label: 'Item', rel: 'OWNS'}).
traded(X, Y, I, _, T, _{op: interact, a: Y, b: X, kind: trade, role: with, text: Why, at: T}) :-
    format(atom(Why), "a deal with ~w over ~w", [X, I]).
traded(X, Y, I, _, T, _{op: interact, a: X, b: Y, kind: trade, role: with, text: Why, at: T}) :-
    format(atom(Why), "a deal with ~w over ~w", [Y, I]).
