:- encoding(utf8).
% =====================================================================
% homestead 包：做东西（配方）。
%
% 配方是数据（recipe/2），加一种写一行，再给产物一个原型：
%   at      在哪类设施上做（item_kind）
%   needs   要用掉的料：[原型-件数, ...]
%   makes   做出什么（原型），count 件（默认 1）
%   skill   练哪门技能
% 动作 craft(人, 设施)：用手上的、和设施在同一处地上没人要的料，做这台设施上第一个凑得齐的配方
%   （配方按写的顺序；想做哪样就带哪样的料去）。做不了时告诉你这里能做什么、还差什么。
% =====================================================================

:- discontiguous after/2, context/2, forecast/2, panel/3.
:- multifile recipe/2.

recipe(pumpkin_pie,  _{at: kitchen_hearth,  needs: [pumpkin-1, wheat-1], makes: pie,         skill: cooking}).
recipe(cabbage_soup, _{at: kitchen_hearth,  needs: [cabbage-1, turnip-1], makes: soup,       skill: cooking}).
recipe(bread,        _{at: kitchen_hearth,  needs: [wheat-2],             makes: bread,      skill: cooking}).
recipe(kale_stew,    _{at: kitchen_hearth,  needs: [kale-2],              makes: stew,       skill: cooking}).
recipe(herbal_tonic, _{at: kitchen_hearth,  needs: [herb-2],              makes: tonic,      skill: gardening}).
recipe(bed_slats,    _{at: whittling_bench, needs: [firewood-3, carving-1], makes: bed_slats, skill: crafting}).
recipe(scarecrow,    _{at: whittling_bench, needs: [firewood-2, wheat-1], makes: scarecrow,  skill: crafting}).
recipe(toy,          _{at: whittling_bench, needs: [carving-2],           makes: toy,        skill: crafting}).
recipe(torch_bundle, _{at: chopping_block,  needs: [firewood-2],          makes: torches, count: 1, skill: woodcutting}).

reads(rel('OWNS')).

% 手边能用的料：手上的，以及和设施同一处地上没人拿、不归别人的
material(Who, L, Arch, I) :-
    ( rel('HAS_ITEM', Who, I) ; rel('LOCATED_AT', I, L), \+ rel('HAS_ITEM', _, I), \+ ( owner(I, O), O \== Who ) ),
    node('Item', I), prop(I, archetype, Arch).

gather(_, _, [], [], []).
gather(Who, L, [A-N|Rest], Used, Missing) :-
    findall(I, material(Who, L, A, I), Is0), sort(Is0, Is), length(Is, Have),
    gather(Who, L, Rest, U1, M1),
    (   Have >= N -> length(Take, N), append(Take, _, Is), append(Take, U1, Used), Missing = M1
    ;   Short is N - Have, Used = U1, Missing = [A-Short|M1] ).

can_make(Who, S, R, D, Used) :-
    prop(S, item_kind, K), rel('LOCATED_AT', S, L),
    recipe(R, D), D.at == K, gather(Who, L, D.needs, Used, []).

first_make(Who, S, R, D, Used) :- once(can_make(Who, S, R, D, Used)).

after(craft(Who, S), E) :-
    (   first_make(Who, S, R, D, Used)
    ->  ( get_dict(count, D, N) -> true ; N = 1 ),
        (   member(I, Used), E = _{op: delete_entity, entity: I, label: 'Item'}
        ;   between(1, N, _), E = _{op: spawn_item, archetype: D.makes, held_by: Who}
        ;   format(atom(T), "~w makes ~w at ~w.", [Who, D.makes, S]), E = _{op: note, text: T}
        ;   has_needs(Who), const(skill_per_hour, G), G2 is G * 2, skill_json(Who, D.skill, G2, J),
            E = _{op: set_prop, entity: Who, label: 'Person', prop: skills, value: J}
        ;   E = _{op: report, crafted: R}
        )
    ;   cannot_make_text(Who, S, T), E = _{op: note, text: T}
    ).

cannot_make_text(Who, S, T) :-
    prop(S, item_kind, K), rel('LOCATED_AT', S, L),
    findall(Line, ( recipe(R, D), get_dict(at, D, K), get_dict(needs, D, Needs), gather(Who, L, Needs, _, Miss), Miss \== [],
                    format(atom(Line), "~w (missing ~w)", [R, Miss]) ), Lines),
    (   Lines == [] -> format(atom(T), "Nothing can be made at ~w.", [S])
    ;   atomic_list_concat(Lines, '; ', All), format(atom(T), "Nothing to make with what is at hand. ~w could make: ~w.", [S, All])
    ).

forecast(craft(Who, S), T) :- first_make(Who, S, _, D, _), format(atom(T), "Working at ~w now would make ~w.", [S, D.makes]).

context(Who, T) :-
    has_needs(Who), location(Who, L),
    once(( node('Item', S), rel('LOCATED_AT', S, L), first_make(Who, S, _, D2, _) )),
    format(atom(T), "At ~w you could make ~w with what is at hand.", [S, D2.makes]).

panel(_, recipes, Rows) :-
    findall(_{recipe: R, at: At, needs: Ns, makes: M},
            ( recipe(R, D), get_dict(at, D, At), get_dict(makes, D, M), get_dict(needs, D, Needs),
              findall(_{item: A, count: N}, member(A-N, Needs), Ns) ), Rows).
