:- encoding(utf8).
% =====================================================================
% diner 包：餐馆。点一道菜就是一笔合约（agent/contract_types.py）：客人把"我手上再多一碗"交给店主，付菜钱
% （成交时押出来，菜到手时放给店主）。柜台里有现成的就当场端给她（一手交钱一手交货），没有的进店主的待办：
% 怎么做出来由她的规划器找（配方 recipes/、灶台、锅）。
%
% 菜单（dish/2）：店里做什么、多少钱。开着：店主在店里（放柜台的地方）。
%
% 怎么点：
%   客人自己     饿了想要手上有一碗（want：Achieve）；规划器里点菜是成交 + "等它办成"两步（plan_contract），
%                用到菜的步骤排在等的后面
%   大模型客人   处境里看得到菜单，自己选目标 Order（args=[菜名]）
%   店主问       店里有饿着、还没人答应给他菜的客人，店主手上没事就过去问（react：talk）；
%                问完客人照自己的口味选一样（pick_dish：买得起的里最便宜的），成交（after(converse(...))）
% 客人：饿了、店开着就想要一碗；点完不用守着，照常办自己的事；菜做好了回店里来取（双方各有一条待办，deals.both_sides）。拿到吃的饿了自然会吃。
%   等太久（deal_patience：店主接的单两个游戏小时）菜还没上，客人就不等了：撤单（contracts.pl 的 tick），钱退回。
% =====================================================================

:- discontiguous want/2, react/2, after/2, context/2.

const(diner_hungry_at, 60).        % 饱腹（satiety）不到这么多就想去餐馆吃

dish(bowl_of_stew, 4).
deal_patience(O, 25.0) :- owner(O).  % 模拟秒（两个游戏小时）

reads(label('Item', [item_kind, count])).
reads(label('Person')).
reads(label('Contract')).
reads(rel('HAS_ITEM')).
reads(rel('LOCATED_AT')).

peckish(P) :- prop(P, satiety, S), number(S), const(diner_hungry_at, A), S < A.
holds_food(P) :- rel('HAS_ITEM', P, I), prop(I, item_kind, food), !.
owner(O) :- node('Person', O), prop(O, work, 'diner owner'), living(O), !.
cash(P, N) :- aggregate_all(sum(K), ( rel('HAS_ITEM', P, I), prop(I, item_kind, cash),
                                     ( prop(I, count, K0) -> K = K0 ; K = 1 ) ), N).

diner_place(L) :- node('Item', I), prop(I, item_kind, diner_counter), once(rel('LOCATED_AT', I, L)).
open_diner(L) :- diner_place(L), owner(O), location(O, L), !.

% 有人答应给他一道菜了（点的、别人许的都一样，base 的 promises.pl）：不用再要一份
fed_soon(C) :- promised_thing(C, _, kind(K)), dish(K, _), !.

dish_goal(C, Dish, [_{op: has_item, person: C, item: KI}]) :- atom_concat('kind:', Dish, KI).

% 店开着，店主就接菜单上的菜：价钱 × 几份，在店里成交
deal_ok(C, O, G, P, L) :-
    owner(O), C \== O, open_diner(L), one_want(G, C, kind(Dish), N), dish(Dish, P1), P is P1 * N.
cannot_contract(C, O, _, "You run the diner yourself: there is nobody to order from") :- owner(O), owner(C).
cannot_contract(_, O, _, "The diner is closed") :- owner(O), \+ open_diner(_).
cannot_contract(C, O, G, Why) :-
    owner(O), one_want(G, C, kind(Dish), _), \+ dish(Dish, _),
    findall(D, dish(D, _), Ds), atomic_list_concat(Ds, ', ', M),
    format(atom(Why), "~w is not on the menu (menu: ~w)", [Dish, M]).
plan_contract(C, C, O, G) :- owner(O), C \== O, \+ fed_soon(C), dish(Dish, _), dish_goal(C, Dish, G).

% 客人自己的口味：买得起的里最便宜的
pick_dish(C, Dish) :-
    cash(C, N), findall(P-D, ( dish(D, P), P =< N ), Ps), msort(Ps, [_-Dish|_]).

% ---------------------------------------------------------------------
% 店主问：店里有饿着、还没点的客人，过去问；问完客人选一样、成交
% ---------------------------------------------------------------------

hungry_guest(C, L) :-
    node('Person', C), \+ player(C), living(C), \+ owner(C), location(C, L), peckish(C), \+ holds_food(C).

react(W, _{goal: 'Take order', target: C, why: "a customer is waiting to order", text: Text, source: work,
           plan: [[converse, [W, C, L]]]}) :-
    owner(W), \+ busy_since(W, _), \+ player(W), location(W, L), diner_place(L),
    findall(S-C0, ( hungry_guest(C0, L), \+ fed_soon(C0), prop(C0, satiety, S) ), Gs), msort(Gs, [_-C|_]), !,  % 最饿的先问
    format(atom(Text), "Goes over to take ~w's order", [C]).

after(converse(W, C, L), _{op: extend, name: make_deal, client: C, contractor: W, goal: G, at: T}) :-
    owner(W), hungry_guest(C, L), \+ fed_soon(C),
    pick_dish(C, Dish), dish_goal(C, Dish, G), now(T).

% ---------------------------------------------------------------------
% 客人
% ---------------------------------------------------------------------

% 饿了、店开着：想要手上有一碗（买得起的里挑一样）。怎么得到由规划器找：柜台有现成的当场买，
% 没有就走过去点（成交 → 等菜上来），自己做得了又不想花钱也可以自己做
want(C, _{goal: 'Achieve', conditions: G, target: '', reason: R, priority: 0.65, source: diner}) :-
    node('Person', C), \+ player(C), living(C), \+ owner(C), \+ fed_soon(C), peckish(C), \+ holds_food(C),
    open_diner(L), pick_dish(C, Dish), dish_goal(C, Dish, G),
    format(atom(R), "hungry: get a ~w at ~w", [Dish, L]).
% 饿了、手上就有自己吃的：先吃手上的（答应给别人的那份不动）
want(C, _{goal: 'Use item', target: I, reason: R, priority: 0.66, source: diner}) :-
    node('Person', C), \+ player(C), living(C), peckish(C),
    once(( rel('HAS_ITEM', C, I), prop(I, item_kind, food), his(C, I), \+ ( promised_thing(_, C, kind(K)), trade_kind(I, K) ) )),
    format(atom(R), "hungry: eat the ~w in hand", [I]).

context(C, T) :-
    \+ owner(C), open_diner(L), ( location(C, L) ; peckish(C) ), !,
    findall(X, ( dish(D, P), format(atom(X), "~w (~w cash)", [D, P]) ), Xs), atomic_list_concat(Xs, ', ', M),
    (   fed_soon(C) -> format(atom(T), "The menu at ~w: ~w. You already have a meal coming.", [L, M])
    ;   format(atom(T), "Menu at ~w: ~w. To order there, choose goal Order with args [dish]; you pay up front and get the money back if it never comes.",
               [L, M])
    ).
