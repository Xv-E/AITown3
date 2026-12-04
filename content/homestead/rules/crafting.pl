:- encoding(utf8).
% =====================================================================
% homestead 包：做东西。
%
% 配方是数据：content/homestead/recipes/*.json（和别的包一样），每个展开成一个动作
%   craft_<id>(人, 料1, 料2, …, 设施, 地点)：手上有这些料、站在这类设施旁边，用掉料、做出产物。
%   规划器看得见这些动作（要一碗炖菜，它自己会想到去拿甘蓝、去灶台做）；客户端的制作面板也列它们。
% 规则这边读引擎从数据生成的 recipe(Id, _{at, needs: [原型-件数, ...], makes, skill})。
% 这里只管做完之后的事：练手艺。
% =====================================================================

:- discontiguous after/2, panel/3.
:- multifile recipe/2.

after(Ev, E) :-
    compound(Ev), Ev =.. [Name, Who|_], atom_concat(craft_, R, Name), recipe(R, D),
    get_dict(skill, D, Sk), has_needs(Who), const(skill_per_hour, G), G2 is G * 2, skill_json(Who, Sk, G2, J),
    E = _{op: set_prop, entity: Who, label: 'Person', prop: skills, value: J}.

panel(_, recipes, Rows) :-
    findall(_{recipe: R, at: At, needs: Ns, makes: M},
            ( recipe(R, D), get_dict(at, D, At), get_dict(makes, D, M), get_dict(needs, D, Needs),
              findall(_{item: A, count: N}, member(A-N, Needs), Ns) ), Rows).
