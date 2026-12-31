:- encoding(utf8).
% =====================================================================
% base 包：合约只有一种——委托人把一个目标交给接活的人，付规则定的价钱（agent/contract_types.py、agent/deals.py）。
% 这里只说：谁肯接、多少钱、在哪成交；规划器能考虑哪几笔。东西是做的、买的还是本来就有，不管。
%
%   deal_ok(Client, Contractor, Goal, Price, Where)
%   cannot_contract(Client, Contractor, Goal, Why)
%   plan_contract(Me, Client, Contractor, Goal)      Me 是委托人或接活的人
%   deal_patience(Contractor, 秒) / const(deal_patience, 秒)   等多久没办成就撤（contracts.pl）
%
% Goal 是条件 dict 的列表（同规划器的目标）；has_item 的 count 是"再多几件"。
%   买：卖家（挂着卖货委托的，agent/sales.py）让"我手上再多 N 件某类"或"我手上有那一件"成立，价钱 = 货价 × N
%   卖：我让"商人手上有那一件"成立，商人付半价
%   买他自己带着、没挂出来卖的那一件：各人要价不一样，看他有多看重它（own_price）
%   请人帮忙：活着、肯帮她的人接任何目标；价钱谈好的照谈好的，没谈就按条件数算（help_rate）
% =====================================================================

reads(label('Item', [price, value, archetype, owner, item_kind, shop])).
reads(label('Person')).
reads(label('Contract')).
reads(rel('CONTAINS')).
reads(rel('OWNS')).
reads(rel('HAS_ITEM')).

:- discontiguous after/2.

% 主人有多看重手上这一件（agent/worth.py 按他自己的清单和他知道的事算好，买卖点名的东西时给）：
%   relies(S, I)    他自己的事要靠它：肯卖，可要贵得多
%   has_use(S, I)   他知道它有什么用（开得了哪扇还锁着的门、做得了什么）
% 不知道它有什么用的人只当普通东西卖。挂着卖货委托的照市价
:- dynamic relies/2, has_use/2.
const(relies_markup, 5).
const(use_markup, 2).
own_price(S, I, P) :-
    trade_price(I, P0), P0 >= 1,
    (   relies(S, I) -> const(relies_markup, K) ; has_use(S, I) -> const(use_markup, K) ; K = 1 ), P is P0 * K.

const(help_rate, 2).   % 请人帮忙没谈价钱：每个条件几张
% 托没在卖的人去弄一类东西：跟委托板一个价（contract_types.errand_price），这里不管

% own_duty(H, C)：替 C 办事本来就是 H 分内的，不收钱。内容包可以接着加（仆人对主人……）
:- multifile own_duty/2.
:- dynamic own_duty/2.
:- discontiguous own_duty/2.

% ---- 不要钱：free_help(H, C, Known, Why)。Known 是引擎收集的事实（agent/free_help.py）：
%   sale（本来就在卖的货）、gain（对 H 自己的事也有用）。只有分内的事，和对他自己也有好处的（有过节的不算）
free_help(H, C, F, duty) :- \+ memberchk(sale, F), own_duty(H, C).
free_help(H, C, F, gain) :- \+ memberchk(sale, F), memberchk(gain, F), \+ grudge(H, C).

% ---- 看关系减免：discount(H, C, D)，H 给 C 减百分之 D。只看真发生过的事（关系档案），没有好感分 ----
%   一家人                                     family_off
%   她帮过他的忙（helped，agent/helping.py 按帮了多大算，1 = 没她就办不成）  帮了 1 减 helped_off；
%     先扣掉他帮回去的、她拿走过他要的。做买卖、收了钱办的不算：两清了
%   他碍过她的事（拿过她要用的东西、锁了她要过的门）、还没补上                    amends_off
% 几样加起来，减满 100 就是白帮。在卖的货最多减 sale_max（再低，转手半价卖给商人就能白赚）；有过节的一分不减
const(family_off, 60).
const(helped_off, 50).
const(amends_off, 50).
const(sale_max, 50).
const(amends_min, 0.2).     % 拿了她要用的东西，还剩这么多没补上（took_needed）
const(grudge_min, 0.3).     % 打过、偷过他的，近来的分量还有这么多就算有过节

:- dynamic no_discount/0.   % 引擎问「不减免是多少」时给（agent/talk_tags.py 的 _off）
discount(_, _, 0) :- no_discount, !.
discount(H, C, 0) :- grudge(H, C), !.
discount(H, C, D) :-
    findall(X, off(H, C, X), Xs), sum_list(Xs, D0), D is min(100, integer(D0)).

off(H, C, X) :- once(( in_group(H, G), has(G, kin), in_group(C, G) )), const(family_off, X).
off(H, C, X) :-
    weight(H, C, helped, to_me, A), weight(H, C, helped, by_me, B), wronged(H, C, to_me, T),
    W is A - B - T, W > 0, const(helped_off, U), X is U * W.
off(H, C, X) :- wronged(H, C, by_me, W), const(amends_min, M), W >= M, const(amends_off, X).

% 碍了事的：拿走要用的东西、把东西弄成碍事的样子，一样算
wronged(A, B, R, W) :- weight(A, B, took_needed, R, X), weight(A, B, set_back, R, Y), W is X + Y.
weight(A, B, K, R, W) :- findall(H, heat(A, B, K, R, H), Hs), sum_list(Hs, W).

% 减完四舍五入，减到 0 就不要钱了；在卖的货至少一张
off_price(H, C, P0, P) :- discount(H, C, D), P is round(P0 * (100 - D) / 100).
sale_price(S, C, P0, P) :-
    discount(S, C, D0), const(sale_max, M), D is min(M, D0), P is max(1, round(P0 * (100 - D) / 100)).

grudge(H, C) :- member(K, [assault, theft]), heat(H, C, K, to_me, X), const(grudge_min, M), X >= M, !.
grudge(H, C) :- hostile(H, C, _), !.

trade_kind(I, K) :-
    member(Key, [item_kind, archetype]), prop(I, Key, K0), atom(K0), K0 \== '', downcase_atom(K0, K).
% 价钱：市场定的 price；还没定价（刚做出来的一碗）就按 value
trade_price(I, P) :-
    (   prop(I, price, P0), number(P0) -> true ; prop(I, value, P0), number(P0) ),
    P is integer(floor(P0)).

% 目标里的一条"P 手上有"：What = kind(K) 或 item(I)，N = 再多几件
want_of(D, P, What, N) :-
    get_dict(op, D, has_item), get_dict(person, D, P), get_dict(item, D, I0),
    ( get_dict(count, D, N0), number(N0) -> N = N0 ; N = 1 ),
    (   atom_concat('kind:', K0, I0) -> downcase_atom(K0, K), What = kind(K) ; What = item(I0) ).
one_want(G, P, What, N) :- G = [D], want_of(D, P, What, N).

% ---- 卖货委托（agent/sales.py）：挂着就是在卖，撤下就是不卖了。按类挂（item_kind 或 archetype）----
offering(S, K) :-
    node('Contract', R), prop(R, kind, sale), prop(R, status, open), prop(R, to, S), prop(R, item, K).

% S 的货：手上的，或他拥有的店面容器（shop: true）里装着的；别人的东西（借来的、托他带的）不是他的货
shop(B, S) :- prop(B, shop, true), rel('OWNS', S, B).
his(S, I) :- \+ ( owner(I, O), O \== S ).
goods(S, I) :- rel('HAS_ITEM', S, I), his(S, I).
goods(S, I) :- shop(B, S), rel('CONTAINS', B, I).
on_sale(S, I) :- goods(S, I), trade_kind(I, K), offering(S, K), !.
has_goods(S, K) :- goods(S, I), trade_kind(I, K), !.
kind_goods(S, K, I) :- goods(S, I), trade_kind(I, K), trade_price(I, P), P >= 1, !.

% 货在哪：手上的在卖家那里，店面容器里的在容器那里
goods_at(S, I, L) :-
    (   rel('HAS_ITEM', S, I) -> location(S, L)
    ;   rel('CONTAINS', B, I), shop(B, S), location(B, L)
    ).

% 店面容器里摆着的就是在卖的：主人挂上那几类（按 archetype）
after(_, _{op: offer, seller: S, kind: K}) :-
    shop(B, S), living(S), findall(K0, ( rel('CONTAINS', B, I), prop(I, archetype, A), atom(A), A \== '',
                                         downcase_atom(A, K0) ), Ks0),
    sort(Ks0, Ks), member(K, Ks), \+ offering(S, K).
% 店面容器里没主的东西（刚放进去的一碗）归容器的主人；从柜台拿走不付钱就是偷（social.pl 的 theft/3），
% 除非约定准她自取（ENTRUSTED）
after(_, _{op: link, a: S, a_label: 'Person', b: I, b_label: 'Item', rel: 'OWNS'}) :-
    shop(B, S), rel('CONTAINS', B, I), \+ owner(I, _).
% 卖光了（这一类一件都没了）就撤下
after(_, _{op: withdraw_offer, seller: S, kind: K, why: "sold out"}) :-
    offering(S, K), \+ has_goods(S, K).

% ---- 买 ----
deal_ok(C, S, G, P, L) :-
    one_want(G, C, kind(K), N), S \== C, offering(S, K), living(S), kind_goods(S, K, I),
    trade_price(I, P1), P0 is P1 * N, sale_price(S, C, P0, P), goods_at(S, I, L).
deal_ok(C, S, G, P, L) :-
    one_want(G, C, item(I), 1), S \== C, \+ relies(S, I), goods(S, I), on_sale(S, I), living(S),
    trade_price(I, P0), P0 >= 1, sale_price(S, C, P0, P), goods_at(S, I, L).

% ---- 接单现做：不用有现货，谁下单给谁做（Person.to_order = ["meal:5", "vegetable:2"]，每类带价钱）----
% 下单就成交：钱押着，东西进他的待办，怎么弄来是他的事（自己采、自己做、再跟别人订）；太久没办成就撤单退钱。
% 手上接着的单子满了、已经有人答应给她这一样了，就先不接
const(order_max, 4).
const(order_patience, 150.0).   % 模拟秒（半天）
to_order(S, K, P) :-
    prop(S, to_order, Raw), ( is_list(Raw) -> L = Raw ; atom_json_term(Raw, L, []) ), member(X, L),
    split_string(X, ":", " ", [K0, P0]), string_lower(K0, K1), atom_string(K, K1), number_string(P, P0).
orders_in_hand(S, N) :- aggregate_all(count, D, ( promised_thing(C, S, kind(D0)), D = C-D0 ), N).
takes_order(S, C, K, P) :-
    to_order(S, K, P), S \== C, living(S), \+ promised_thing(C, _, kind(K)),
    orders_in_hand(S, N), const(order_max, M), N < M.
deal_patience(S, T) :- once(to_order(S, _, _)), const(order_patience, T).

deal_ok(C, S, G, P, L) :-
    one_want(G, C, kind(K), N), takes_order(S, C, K, P1), P0 is P1 * N, off_price(S, C, P0, P), location(S, L).
plan_contract(C, C, S, [_{op: has_item, person: C, item: KI}]) :-
    takes_order(S, C, K, _), atom_concat('kind:', K, KI).
cannot_contract(C, S, G, Why) :-
    one_want(G, C, kind(K), _), to_order(S, K, _),
    (   promised_thing(C, _, kind(K)) -> format(atom(Why), "~w already has a ~w coming", [C, K])
    ;   format(atom(Why), "~w has too many orders to take another", [S])
    ).

% ---- 卖给商人：她让"商人手上有那一件"成立，商人付半价 ----
deal_ok(B, C, G, P, L) :-
    one_want(G, B, item(I), 1), B \== C, prop(B, trader, true), living(B), rel('HAS_ITEM', C, I), his(C, I),
    \+ relies(C, I), \+ trade_kind(I, cash), ( trade_price(I, P0) -> P is P0 // 2 ; P = 0 ), location(B, L).

% ---- 请人帮忙：活着、肯帮她的人接任何目标（玩家自己决定，不由规则替他答应）----
unwilling(H, _, Why) :- player(H), format(atom(Why), "~w decides for themselves", [H]).

% 目标里点名的东西有主人的，主人得是这笔约定的一方：不替人把第三个人的东西送出去
others_thing(C, H, G) :- member(D, G), want_of(D, _, item(I), _), owner(I, O), O \== C, O \== H, !.

deal_ok(C, H, G, P, L) :-
    H \== C, living(H), \+ unwilling(H, C, _), location(H, L), \+ others_thing(C, H, G),
    \+ one_want(G, C, kind(_), _),          % 要东西：找卖的人（上面），不白找人帮
    length(G, N), N >= 1,
    (   nonvar(P) -> true
    ;   own_duty(H, C) -> P = 0
    ;   one_want(G, C, item(I), _), owner(I, H), rel('HAS_ITEM', H, I), own_price(H, I, P0) -> off_price(H, C, P0, P)   % 买他自己的东西
    ;   const(help_rate, R), P0 is R * N, off_price(H, C, P0, P) ).

cannot_contract(C, C, _, "You can't make a deal with yourself").
cannot_contract(C, H, G, Why) :-
    others_thing(C, H, G), member(D, G), want_of(D, _, item(I), _), owner(I, O), O \== C, O \== H,
    format(atom(Why), "~w is ~w's: only ~w can say where it goes", [I, O, O]).
cannot_contract(_, X, _, Why) :- \+ living(X), format(atom(Why), "~w can't take anything on now", [X]).
cannot_contract(C, X, _, Why) :- unwilling(X, C, Why).
cannot_contract(C, S, G, Why) :-
    one_want(G, C, kind(K), _), ( offering(S, _) ; prop(S, trader, true) ),
    (   \+ offering(S, K) -> format(atom(Why), "~w isn't selling ~w", [S, K])
    ;   format(atom(Why), "~w has no ~w left to sell", [S, K])
    ).
cannot_contract(C, S, G, Why) :-
    one_want(G, C, item(I), _),
    (   rel('HAS_ITEM', S, I), \+ his(S, I) -> format(atom(Why), "~w isn't ~w's to sell", [I, S])
    ;   \+ goods(S, I) -> format(atom(Why), "~w doesn't have ~w", [S, I])
    ;   \+ on_sale(S, I) -> format(atom(Why), "~w isn't selling ~w", [S, I])
    ;   \+ trade_price(I, _) -> format(atom(Why), "~w has no price yet", [I])
    ).

% ---- 规划器考虑哪几笔（agent/contract_types.py 的 planning_deals）----
% 跟挂着卖货委托的人按类买；手上有价的东西卖给活着的商人（卖东西是挣钱的办法，agent/money.py）
plan_contract(C, C, S, [_{op: has_item, person: C, item: KI}]) :-
    offering(S, K), S \== C, living(S), atom_concat('kind:', K, KI).
plan_contract(C, B, C, [_{op: has_item, person: B, item: I}]) :-
    rel('HAS_ITEM', C, I), his(C, I), \+ trade_kind(I, cash), trade_price(I, P), P >= 2,
    node('Person', B), prop(B, trader, true), B \== C, living(B).
