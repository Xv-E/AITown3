:- encoding(utf8).
% =====================================================================
% diner 包：坐下来点菜的餐馆。点一道菜 = 客人跟店主成交一笔点菜合约（type order，agent/contract_types.py）：
%
%   1. 店主把菜给客人（店主待办上一条；怎么做出来由规划器找：配方 recipes/、灶台）
%   2. 客人收到菜时付店主菜钱（代码转手）
%
% 店主自己做、自己端（别人的职业写着 cook 也只是个说法，不碰店里的单子）。
%
% 菜单（menu/2）：店里卖什么、多少钱。由点菜动作生成（actions/order_<菜>.json 的 contract 效果，价钱只写在那里；
%   见 agent/rulebook.py 的 _data_facts_file），加一道菜就加一个动作文件。
% 开着：店主在店里（放柜台的地方）。
%
% 怎么点：
%   规划器       客人的计划里点菜是一步（plan_contract 列出菜单上的每一道，contract_would_be 说这一单什么样，
%                agent/contract_types.py 把条款翻译成规划效果：菜到手、付菜钱）；执行时只是下单，她的计划到这里就算办完
%   大模型客人   处境里看得到菜单，自己选目标 Order（args=[菜名]），见 agent/contract_types.py
%   店主问       店里有饿着、还没点的客人，店主手上没事就过去问（react：talk）；
%                问完客人照自己的口味选一样（pick_dish：买得起的里最便宜的），成交（after(converse(...))）
% 客人：饿了、店开着就去餐馆；单子没了结就待着等，拿到吃的饿了自然会吃。
% =====================================================================

:- discontiguous want/2, react/2, after/2, context/2.

const(diner_hungry_at, 60).        % 饱腹（satiety）不到这么多就想去餐馆吃

reads(label('Item', [item_kind, count])).
reads(label('Person')).
reads(label('Contract')).

peckish(P) :- prop(P, satiety, S), number(S), const(diner_hungry_at, A), S < A.
holds_food(P) :- rel('HAS_ITEM', P, I), prop(I, item_kind, food), !.
owner(O) :- node('Person', O), prop(O, work, 'diner owner'), living(O), !.
cash(P, N) :- aggregate_all(sum(K), ( rel('HAS_ITEM', P, I), prop(I, item_kind, cash),
                                     ( prop(I, count, K0) -> K = K0 ; K = 1 ) ), N).

diner_place(L) :- node('Item', I), prop(I, item_kind, diner_counter), once(rel('LOCATED_AT', I, L)).
open_diner(L) :- diner_place(L), owner(O), location(O, L), !.

% 他在店里还有一单没了结（他发起、跟店主的约定，还开着）
ordered(C) :-
    owner(O), node('Contract', R), prop(R, kind, deal), prop(R, status, open), prop(R, from, C), prop(R, to, O), !.

% ---------------------------------------------------------------------
% 成交：一单是怎样的一笔约定
% ---------------------------------------------------------------------

contract(order, C, A, D) :- get_dict(dish, A, Dish), order_deal(C, Dish, D).
cannot_contract(order, C, A, Why) :- ( get_dict(dish, A, Dish) -> true ; Dish = '' ), cannot_order(C, Dish, Why).
% 不管她在哪、钱够不够：这一单会是什么样（规划用，agent/contract_types.py 的 planning_deals；成不了的不考虑）
contract_would_be(order, C, A, D) :- get_dict(dish, A, Dish), open_diner(L), deal_at(C, Dish, L, D).
plan_contract(order, C, _{dish: Dish}) :- menu(Dish, _), \+ ordered(C).

order_deal(C, Dish, D) :-
    \+ cannot_order(C, Dish, _), location(C, L), deal_at(C, Dish, L, D).

deal_at(C, Dish, L, _{parties: [C, O], terms: Ts, location: L}) :-
    menu(Dish, Price), owner(O), C \== O,
    Ts = [_{kind: give, by: O, for: C, what: Dish, step: 1},
          _{kind: pay,  by: C, for: O, cash: Price, step: 2}].

cannot_order(C, _, "You run the diner yourself: there is nobody to order from") :- owner(C).
cannot_order(C, _, "You have to be in the diner to order") :- \+ ( location(C, L), open_diner(L) ).
cannot_order(_, '', "Order needs args naming a dish from the menu").
cannot_order(_, Dish, Why) :-
    Dish \== '', \+ menu(Dish, _),
    findall(D, menu(D, _), Ds), atomic_list_concat(Ds, ', ', M),
    format(atom(Why), "~w is not on the menu (menu: ~w)", [Dish, M]).
cannot_order(C, Dish, Why) :-
    menu(Dish, P), cash(C, N), N < P,
    format(atom(Why), "~w costs ~w cash and you have ~w", [Dish, P, N]).
cannot_order(C, _, "You already have an order on the way") :- ordered(C).
cannot_order(_, _, "The diner has no owner to sell it") :- \+ owner(_).

% 客人自己的口味：买得起的里最便宜的
pick_dish(C, Dish) :-
    cash(C, N), findall(P-D, ( menu(D, P), P =< N ), Ps), msort(Ps, [_-Dish|_]).

% ---------------------------------------------------------------------
% 店主问：店里有饿着、还没点的客人，过去问；问完客人选一样、成交
% ---------------------------------------------------------------------

hungry_guest(C, L) :-
    node('Person', C), \+ player(C), living(C), \+ owner(C), location(C, L), peckish(C), \+ holds_food(C).

react(W, _{goal: 'Take order', target: C, why: "a customer is waiting to order", text: Text, source: work,
           plan: [[converse, [W, C, L]]]}) :-
    owner(W), \+ busy_since(W, _), \+ player(W), location(W, L), diner_place(L),
    hungry_guest(C, L), \+ ordered(C), !,
    format(atom(Text), "Goes over to take ~w's order", [C]).

after(converse(W, C, L), _{op: extend, name: make_deal, deal: Deal, at: T}) :-
    owner(W), hungry_guest(C, L), \+ ordered(C),
    pick_dish(C, Dish), order_deal(C, Dish, Deal), now(T).

% ---------------------------------------------------------------------
% 客人
% ---------------------------------------------------------------------

want(C, _{goal: 'Perform action', target: wait, at_location: L, reason: R, priority: 0.65, source: diner}) :-
    node('Person', C), \+ player(C), living(C), \+ owner(C), \+ ordered(C), peckish(C), \+ holds_food(C),
    open_diner(L),
    format(atom(R), "hungry: go to ~w and order something to eat", [L]).
want(C, _{goal: 'Perform action', target: wait, at_location: L, reason: "waiting for my order", priority: 0.8,
          source: diner}) :-
    node('Person', C), \+ player(C), ordered(C), location(C, L), open_diner(L).

context(C, T) :-
    \+ owner(C), open_diner(L), ( location(C, L) ; peckish(C) ), !,
    findall(X, ( menu(D, P), format(atom(X), "~w (~w cash)", [D, P]) ), Xs), atomic_list_concat(Xs, ', ', M),
    (   ordered(C) -> format(atom(T), "You have an order on the way at ~w.", [L])
    ;   format(atom(T), "Menu at ~w: ~w. To order there, choose goal Order with args [dish]; you pay when it reaches you.",
               [L, M])
    ).
