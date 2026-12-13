:- encoding(utf8).
% =====================================================================
% homestead 包：意外和来客。
%
%   害虫     夜里 2 点，没守夜的家里，长着或熟了的庄稼有机会被糟蹋（熟了的更招）；
%            地块所在的地方立着稻草人（item_kind = scarecrow）就不来
%   冬狼     冬天夜里 3 点，没守夜的家里，储物处可能少一份吃的
%   风暴     风暴那天早上，长着的庄稼可能被打坏（杂草 +2）
%   货郎     晴天早上可能来一辆货郎车（peddler_cart，停在据点的中心地点），待到第二天早上；
%            每天卖三样东西（peddler_offer/2 是数据：原型 - 价钱），按顺序一样一样卖；
%            barter 动作：手上钞票（item_kind = cash）够就买下当前这一样
% 概率都是常量，可复现（chance/2）。
% =====================================================================

:- discontiguous tick/2, after/2, context/2, panel/3, forecast/2.
:- multifile peddler_offer/2, pest/2.

const(pest_chance, 0.08).
const(pest_ripe_bonus, 0.1).
const(wolf_chance, 0.25).
const(storm_damage_chance, 0.3).
const(peddler_chance, 0.3).
const(peddler_goods, 3).

pest(crows, "Crows").
pest(boars, "Wild boars").
pest(rabbits, "Rabbits").

peddler_offer(turnip_seed, 2).
peddler_offer(wheat_seed, 3).
peddler_offer(cabbage_seed, 3).
peddler_offer(pumpkin_seed, 4).
peddler_offer(kale_seed, 3).
peddler_offer(bed_slats, 12).
peddler_offer(toy, 6).
peddler_offer(tonic, 8).
peddler_offer(torches, 2).

tick_phase(95, events).

reads(label('Item', [leaves, sold, offers])).

% ---------------------------------------------------------------------
% 夜里
% ---------------------------------------------------------------------

guarded(P) :- rel('LOCATED_AT', P, L), node('Item', S), prop(S, item_kind, scarecrow), rel('LOCATED_AT', S, L), !.
guarded(P) :- rel('LOCATED_AT', P, L), controller_of_place(L, G), watched_tonight(G), !.

controller_of_place(L, G) :- controller(L, G), !.
controller_of_place(L, G) :- prop(L, parent, Out), Out \== '', controller(Out, G).

tick(events, E) :-
    crossed_hour(2), plot(P), ( stage(P, sown) ; stage(P, ripe) ), \+ guarded(P),
    const(pest_chance, C0), ( stage(P, ripe) -> const(pest_ripe_bonus, B) ; B = 0 ), C is C0 + B,
    chance(pest(P), C),
    findall(K, pest(K, _), Ks), length(Ks, NK), term_hash(P, H0), now(T), I is (H0 + round(T)) mod NK,
    nth0(I, Ks, K), pest(K, Name), crop_of(P, Crop, _),
    format(atom(Txt), "~w got into ~w in the night and ruined the ~w.", [Name, P, Crop]),
    (   set(P, stage, withered, E)
    ;   E = _{op: announce, text: Txt, source: events}
    ).

tick(events, E) :-
    crossed_hour(3), season(winter), group(G), has(G, household), \+ watched_tonight(G),
    const(wolf_chance, C), chance(wolves(G), C),
    stockpile_of(G, _, L),
    once(( node('Item', I), rel('LOCATED_AT', I, L), \+ rel('HAS_ITEM', _, I), food(I) )),
    format(atom(Txt), "Wolves raided the stockpile at ~w in the night and carried off ~w.", [G, I]),
    (   E = _{op: delete_entity, entity: I, label: 'Item'}
    ;   E = _{op: announce, text: Txt, source: events}
    ).

% 风暴那天早上
tick(events, E) :-
    new_day, weather_is(storm), plot(P), stage(P, sown),
    const(storm_damage_chance, C), chance(storm(P), C),
    num(P, weeds, W), W1 is W + 2,
    format(atom(Txt), "The storm battered the crop in ~w.", [P]),
    ( set(P, weeds, W1, E) ; E = _{op: announce, text: Txt, source: events} ).

% ---------------------------------------------------------------------
% 货郎
% ---------------------------------------------------------------------

cart(C) :- node('Item', C), prop(C, item_kind, peddler_cart).

tick(events, _{op: delete_entity, entity: C, label: 'Item'}) :-          % 第二天早上走了
    new_day, cart(C), today(D), ( prop(C, leaves, Lv), number(Lv) -> true ; Lv = 0 ), D >= Lv.

tick(events, E) :-                                                       % 晴天可能来
    new_day, \+ cart(_), weather(fair), const(peddler_chance, Ch), chance(peddler, Ch),
    group(G), has(G, household), hub_of(G, L), today(D), Lv is D + 1,
    todays_offers(D, Offers), atomic_list_concat(Offers, ',', OA),
    format(atom(Name), "PeddlerCart~w", [D]),
    format(atom(Txt), "A peddler's cart has rolled into ~w, selling ~w.", [L, OA]),
    (   E = _{op: spawn_item, archetype: peddler_cart, name: Name, located_at: L}
    ;   E = _{op: set_prop, entity: Name, label: 'Item', prop: leaves, value: Lv}
    ;   E = _{op: set_prop, entity: Name, label: 'Item', prop: offers, value: OA}
    ;   E = _{op: set_prop, entity: Name, label: 'Item', prop: sold, value: 0}
    ;   E = _{op: announce, text: Txt, source: events}
    ).

hub_of(G, L) :- once(( stockpile_of(G, _, L) ; controller(L, G) )).

todays_offers(D, Offers) :-
    findall(A, peddler_offer(A, _), All), length(All, N), const(peddler_goods, K),
    findall(A, ( between(1, K, I), term_hash(offer(D, I), H), J is H mod N, nth0(J, All, A) ), Offers0),
    list_to_set(Offers0, Offers).

cart_offers(C, Offers) :- prop(C, offers, OA), atom(OA), OA \== '', atomic_list_concat(Offers, ',', OA).
current_offer(C, A, Price) :-
    cart_offers(C, Offers), ( prop(C, sold, S), number(S) -> true ; S = 0 ),
    nth0(S, Offers, A), peddler_offer(A, Price).

money(I) :- prop(I, item_kind, cash).
coins(Who, Cs) :- findall(I, ( rel('HAS_ITEM', Who, I), money(I) ), Cs0), sort(Cs0, Cs).
% 手上几张：钞票是一叠（count），旧存档一张一个节点也照数
coin_count(Who, N) :- coins(Who, Cs), aggregate_all(sum(K), ( member(I, Cs), item_units(I, K) ), N).
% 从这几叠里付 Need 张：[叠-张数]
take_units(_, Need, []) :- Need =< 0, !.
take_units([], _, []).
take_units([I|Is], Need, [I-T|Rest]) :- item_units(I, K), T is min(K, Need), N1 is Need - T, take_units(Is, N1, Rest).

after(barter(Who, C), E) :-
    cart(C),
    (   current_offer(C, A, Price)
    ->  coins(Who, Cs), coin_count(Who, Have),
        (   Have >= Price
        ->  take_units(Cs, Price, Pay), ( prop(C, sold, S0), number(S0) -> true ; S0 = 0 ), S1 is S0 + 1,
            format(atom(T), "~w buys ~w from the peddler for ~w coins.", [Who, A, Price]),
            (   member(I-K, Pay), E = _{op: delete_entity, entity: I, label: 'Item', count: K}
            ;   E = _{op: spawn_item, archetype: A, held_by: Who}
            ;   E = _{op: set_prop, entity: C, label: 'Item', prop: sold, value: S1}
            ;   E = _{op: note, text: T}
            )
        ;   format(atom(T), "The peddler wants ~w coins for ~w; you have ~w.", [Price, A, Have]),
            E = _{op: note, text: T}
        )
    ;   E = _{op: note, text: "The peddler has sold out for today."}
    ).

forecast(barter(_, C), T) :- current_offer(C, A, Price), format(atom(T), "The peddler offers ~w for ~w coins.", [A, Price]).

context(P, T) :-
    has_needs(P), cart(C), rel('LOCATED_AT', C, L), cart_offers(C, Offers), atomic_list_concat(Offers, ', ', OA),
    format(atom(T), "A peddler's cart is at ~w today, selling ~w.", [L, OA]).

panel(_, peddler, _{cart: C, at: L, offers: Rows, next: Next}) :-
    cart(C), rel('LOCATED_AT', C, L), cart_offers(C, Offers),
    findall(_{item: A, price: P}, ( member(A, Offers), peddler_offer(A, P) ), Rows),
    ( current_offer(C, Next, _) -> true ; Next = '' ).
