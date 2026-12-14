:- encoding(utf8).
% =====================================================================
% base 包：一手交钱一手交货的买卖，都是合约（agent/contract_types.py），成交时当场办完（条款 now: true）。
%
%   buy       买卖家的一件货：卖家挂着这一类的卖货委托（agent/sales.py）才卖；付价钱，东西当场到手
%             Args 点名那一件（item），或者只说哪一类（kind，可带 seller）：卖家的货里挑一件
%             （rpg 的 buy：商人手上的；base 的 buy_from：店面容器——diner 柜台——里的；规划出来的 deal 按类买）
%   sell      把手上的东西卖给商人：他付半价，东西当场交过去（rpg 的 sell 动作）
%
% 动作那边只写 {"op": "contract", "type": ..., "args": {...}}；谁跟谁、付多少、谁给什么在这里定。
% 规划器也看这里（agent/contract_types.py 的 planning_deals）：plan_contract/3 列出她能考虑的几笔，
% contract_would_be/4 说每一笔会是什么样（当它一定办得成：钱够不够、人在不在场由规划器自己排），
% 条款翻译成规划效果——不另写一份。
% =====================================================================

reads(label('Item', [price, value, archetype, owner, item_kind, shop])).
reads(label('Person')).
reads(label('Contract')).
reads(rel('CONTAINS')).
reads(rel('OWNS')).

:- discontiguous after/2.

trade_here(C, L) :- ( location(C, L) -> true ; L = '' ).
trade_what(I, W) :- ( prop(I, archetype, W), W \== '' -> true ; W = I ).
% 价钱：市场定的 price；还没定价（刚做出来的一碗）就按 value
trade_price(I, P) :-
    (   prop(I, price, P0), number(P0) -> true ; prop(I, value, P0), number(P0) ),
    P is integer(floor(P0)).

% ---- 卖货委托（agent/sales.py）：挂着就是在卖，撤下就是不卖了。按类挂（item_kind 或 archetype）----
trade_kind(I, K) :-
    member(Key, [item_kind, archetype]), prop(I, Key, K0), atom(K0), K0 \== '', downcase_atom(K0, K).
offering(S, K) :-
    node('Contract', R), prop(R, kind, sale), prop(R, status, open), prop(R, to, S), prop(R, item, K).

% S 的货：手上的，或他拥有的店面容器（shop: true）里装着的
shop(B, S) :- prop(B, shop, true), rel('OWNS', S, B).
goods(S, I) :- rel('HAS_ITEM', S, I).
goods(S, I) :- shop(B, S), rel('CONTAINS', B, I).
on_sale(S, I) :- goods(S, I), trade_kind(I, K), offering(S, K), !.
has_goods(S, K) :- goods(S, I), trade_kind(I, K), !.

% 店面容器里摆着的就是在卖的：主人挂上那几类（按 archetype）
after(_, _{op: offer, seller: S, kind: K}) :-
    shop(B, S), living(S), findall(K0, ( rel('CONTAINS', B, I), prop(I, archetype, A), atom(A), A \== '',
                                         downcase_atom(A, K0) ), Ks0),
    sort(Ks0, Ks), member(K, Ks), \+ offering(S, K).
% 店面容器里没主的东西（刚放进去的一碗）归容器的主人；从柜台拿走不付钱就是偷（social.pl 的 theft/3）
after(_, _{op: link, a: S, a_label: 'Person', b: I, b_label: 'Item', rel: 'OWNS'}) :-
    shop(B, S), rel('CONTAINS', B, I), \+ owner(I, _).
% 卖光了（这一类一件都没了）就撤下
after(_, _{op: withdraw_offer, seller: S, kind: K, why: "sold out"}) :-
    offering(S, K), \+ has_goods(S, K).

% 交过去：手上的走 HAS_ITEM，店面容器里的从容器里拿出来
hand_ops(From, To, I, [Out, _{op: link, a: To, a_label: 'Person', b: I, b_label: 'Item', rel: 'HAS_ITEM'}]) :-
    (   rel('HAS_ITEM', From, I) -> Out = _{op: unlink, a: From, a_label: 'Person', b: I, b_label: 'Item', rel: 'HAS_ITEM'}
    ;   rel('CONTAINS', B, I) -> Out = _{op: unlink, a: B, a_label: 'Item', b: I, b_label: 'Item', rel: 'CONTAINS'}
    ).

% ---- 买 ----
% Args：item，seller（卖家；不写就是装着它的店面容器的主人：args 里给 box 也行）；
%       或者 kind（哪一类），seller（不写就是挂着这一类的随便哪一个）：卖家的货里挑一件有价的
buy_seller(A, I, S) :-
    (   get_dict(seller, A, S), S \== '' -> true
    ;   get_dict(box, A, B), B \== '' -> shop(B, S)
    ;   goods(S, I)
    ), !.

buy_kind(A, K) :- get_dict(kind, A, K0), atom(K0), K0 \== '', downcase_atom(K0, K).
kind_goods(S, K, I) :- goods(S, I), trade_kind(I, K), trade_price(I, P), P >= 1, !.
buy_item(A, S, I) :- get_dict(item, A, I), !, buy_seller(A, I, S).
buy_item(A, S, I) :-
    buy_kind(A, K), ( get_dict(seller, A, S), S \== '' -> true ; offering(S, K) ), kind_goods(S, K, I), !.

% 货在哪：手上的在卖家那里，店面容器里的在容器那里
goods_at(S, I, L) :-
    (   rel('HAS_ITEM', S, I) -> location(S, L)
    ;   rel('CONTAINS', B, I), shop(B, S), location(B, L)
    ).

buy_terms(C, S, I, W, P, [Pay, Give]) :-
    hand_ops(S, C, I, Ops),
    Pay = _{kind: pay, by: C, for: S, cash: P, now: true, step: 1},
    Give = _{kind: give, by: S, for: C, what: W, item: I, now: true, step: 1, ops: Ops}.

contract(buy, C, A, _{parties: [C, S], terms: Ts, location: L}) :-
    buy_item(A, S, I), C \== S, on_sale(S, I), trade_price(I, P), P >= 1,
    trade_here(C, L), trade_what(I, W), buy_terms(C, S, I, W, P, Ts).

% 规划：按类买，到货在的地方去（她现在在哪不管）
contract_would_be(buy, C, A, _{parties: [C, S], terms: Ts, location: L}) :-
    buy_item(A, S, I), C \== S, on_sale(S, I), trade_price(I, P), P >= 1, goods_at(S, I, L),
    ( buy_kind(A, W) -> true ; trade_what(I, W) ), buy_terms(C, S, I, W, P, Ts).

cannot_contract(buy, C, A, Why) :-
    \+ get_dict(item, A, _), buy_kind(A, K),
    (   get_dict(seller, A, S), S \== '' -> true ; S = '' ),
    (   S == '', \+ offering(_, K) -> format(atom(Why), "Nobody is selling ~w", [K])
    ;   S == C -> Why = "You can't buy from yourself"
    ;   S \== '', \+ offering(S, K) -> format(atom(Why), "~w isn't selling ~w", [S, K])
    ;   format(atom(Why), "There is no ~w left to buy", [K])
    ).
cannot_contract(buy, C, A, Why) :-
    get_dict(item, A, I),
    (   \+ buy_seller(A, I, _) -> format(atom(Why), "Nobody is selling ~w", [I])
    ;   buy_seller(A, I, S),
        (   C == S -> Why = "You can't buy from yourself"
        ;   \+ goods(S, I) -> format(atom(Why), "~w doesn't have ~w", [S, I])
        ;   \+ on_sale(S, I) -> format(atom(Why), "~w isn't selling ~w", [S, I])
        ;   \+ trade_price(I, _) -> format(atom(Why), "~w has no price yet", [I])
        )
    ).

% ---- 卖 ----
sell_terms(C, B, I, Ts) :-
    trade_what(I, W), hand_ops(C, B, I, Ops),
    ( trade_price(I, P0) -> P is P0 // 2 ; P = 0 ),
    Give = _{kind: give, by: C, for: B, what: W, item: I, now: true, step: 1, ops: Ops},
    (   P >= 1 -> Ts = [_{kind: pay, by: B, for: C, cash: P, now: true, step: 1}, Give] ; Ts = [Give] ).

contract(sell, C, A, _{parties: [C, B], terms: Ts, location: L}) :-
    get_dict(item, A, I), get_dict(buyer, A, B), C \== B, rel('HAS_ITEM', C, I),
    trade_here(C, L), sell_terms(C, B, I, Ts).

% 规划：到商人那里去卖
contract_would_be(sell, C, A, _{parties: [C, B], terms: Ts, location: L}) :-
    get_dict(item, A, I), get_dict(buyer, A, B), C \== B, rel('HAS_ITEM', C, I), location(B, L),
    sell_terms(C, B, I, Ts).

% ---- 规划器考虑哪几笔（agent/contract_types.py 的 planning_deals）----
% 跟挂着卖货委托的人按类买；手上有价的东西卖给活着的商人（卖东西是挣钱的办法，agent/money.py）
plan_contract(buy, C, _{seller: S, kind: K}) :- offering(S, K), S \== C, living(S).
plan_contract(sell, C, _{buyer: B, item: I}) :-
    rel('HAS_ITEM', C, I), \+ trade_kind(I, cash), trade_price(I, P), P >= 2,
    node('Person', B), prop(B, trader, true), B \== C, living(B).

cannot_contract(sell, C, A, Why) :-
    get_dict(item, A, I), get_dict(buyer, A, B),
    (   C == B -> Why = "You can't sell to yourself"
    ;   \+ rel('HAS_ITEM', C, I) -> format(atom(Why), "You don't have ~w", [I])
    ).

% ---- 挂委托（委托板）：还不知道跟谁——谁把那类东西交给她，她付酬劳 ----
% 对方是 ''（还没人接）；酬劳不写由引擎按市价算（agent/job_board.py 的 reward_for），也可以在 Args 里给 reward
contract(request, P, A, _{parties: [P, ''], terms: [Give|Pay], location: L, why: Why}) :-
    get_dict(kind, A, K), K \== '', trade_here(P, L),
    ( get_dict(why, A, Why) -> true ; Why = '' ),
    Give = _{kind: give, by: '', for: P, what: K, step: 1},
    ( get_dict(reward, A, R), number(R) -> Pay = [_{kind: pay, by: P, for: '', cash: R, step: 2}] ; Pay = [] ).

cannot_contract(request, _, A, "Say what kind of thing you are asking for") :- \+ ( get_dict(kind, A, K), K \== '' ).

% ---- 请人代做（help）：帮手替她做一件事（do 条款，进帮手的待办），做完她付价钱 ----
% Args：helper、do（动作名）、what（做在什么上，可以空）、price（数或数字原子）
help_price(A, P) :-
    (   get_dict(price, A, P0) -> ( number(P0) -> P1 = P0 ; atom_number(P0, P1) -> true ; P1 = 0 ) ; P1 = 0 ),
    P is max(0, integer(P1)).

unwilling(H, _, Why) :- player(H), format(atom(Why), "~w decides for themselves", [H]).
unwilling(H, C, Why) :- feeling(H, C, F), F < -3, format(atom(Why), "~w won't do anything for you", [H]).

contract(help, C, A, _{parties: [C, H], terms: Ts, location: L}) :-
    get_dict(helper, A, H), H \== C, living(H), location(C, L), location(H, L), \+ unwilling(H, C, _),
    get_dict(do, A, Act), Act \== '', ( get_dict(what, A, W) -> true ; W = '' ), help_price(A, P),
    Do = _{kind: do, by: H, for: C, do: _{do: Act, what: W}, step: 1},
    (   P > 0 -> Ts = [Do, _{kind: pay, by: C, for: H, cash: P, step: 2}] ; Ts = [Do] ).

cannot_contract(help, C, A, Why) :-
    get_dict(helper, A, H),
    (   H == C -> Why = "You can't hire yourself"
    ;   \+ living(H) -> format(atom(Why), "~w can't help anyone now", [H])
    ;   \+ ( location(C, L), location(H, L) ) -> format(atom(Why), "~w is not here", [H])
    ;   unwilling(H, C, Why)
    ).
