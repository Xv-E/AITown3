:- encoding(utf8).
% =====================================================================
% 模型（还没进游戏）：公共知识和社交。跑法见 scripts/common_ground_lab.py。
%
% 图里在现有的 KNOWS、MEMBER_OF 之外只加两种边：
%   (:Fact)-[:COMMON_IN {inner}]->(:Faction)            圈里人默认彼此都知道；inner = true 是内情，不对外说
%   (:Person)-[:THINKS_KNOWS {fact}]->(:Person)         我有根据以为他知道：我告诉过他、他告诉过我、当时他也在场
% 圈子就是群体（镇子也是一个群体，见 groups.pl），in_group/2 直接用它的，上级群体也算。
%
% 不读心：Me 怎么对待 Other，只看 thinks_knows/3，从不查 Other 真的知不知道。
% =====================================================================

:- multifile reads/1.
reads(rel('COMMON_IN')).
reads(rel('THINKS_KNOWS')).

common_const(most, 0.5).      % 以为圈里其他人过半都知道，就当它是大家都知道的
common_const(settled, 0.6).   % 圈里这么多人都这样以为，它就真成了公共的

knows(P, F) :- once(rel('KNOWS', P, F)).
common(F, G) :- rel('COMMON_IN', F, G).
inner(F, G) :- rel_prop('COMMON_IN', F, G, inner, true).

% ---------- 我以为他知道吗 ----------

thinks_knows(Me, Other, F) :- once(thinks_knows_(Me, Other, F)).
thinks_knows_(_, Other, F) :- prop(F, about, Other).               % 说的就是他自己干的事
thinks_knows_(Me, Other, F) :- rel_prop('THINKS_KNOWS', Me, Other, fact, F).
thinks_knows_(Me, Other, F) :- common(F, G), in_group(Me, G), in_group(Other, G).

% Me 以为这件事在 G 里大家都知道。人人都知道、却没人这么以为，是两回事
believes_common(Me, F, G) :-
    in_group(Me, G), knows(Me, F),
    findall(O, (in_group(O, G), O \== Me), Os0), sort(Os0, Os), length(Os, N), N > 0,
    aggregate_all(count, (member(O, Os), thinks_knows(Me, O, F)), K),
    common_const(most, Most), K >= N * Most.

% 成了公共的：不管是当众发生的还是一个个传开的，都是这一条
settles(F, G) :-
    node('Fact', F), group(G), \+ common(F, G),
    findall(P, in_group(P, G), Ps0), sort(Ps0, Ps), length(Ps, N), N > 1,
    aggregate_all(count, (member(P, Ps), believes_common(P, F, G)), K),
    common_const(settled, S), K >= N * S.

% ---------- 见面挑什么说 ----------

keeps_quiet(Me, Other, F, G) :- inner(F, G), in_group(Me, G), \+ in_group(Other, G).

% 说我以为他还不知道的；说别人坏话不当着本人（thinks_knows 已经排除）；圈里知道的人越少越新鲜
worth_telling(Me, Other, F, Score) :-
    rel('KNOWS', Me, F), Me \== Other,
    \+ thinks_knows(Me, Other, F), \+ keeps_quiet(Me, Other, F, _), \+ prop(F, about, Me),
    ( prop(F, juicy, J) -> true ; J = 1 ),
    findall(O, (in_group(Me, G), in_group(O, G), O \== Me), Os0), sort(Os0, Os), length(Os, N),
    aggregate_all(count, (member(O, Os), \+ thinks_knows(Me, O, F)), New),
    Score is J * (New + 1) / (N + 1).

pick(Me, Other, F) :-
    findall(S-F0, worth_telling(Me, Other, F0, S), L), L \== [],
    sort(1, @>=, L, [_-F|_]).

% ---------- 被问到、听人说 ----------

reply(Me, _, F, no_idea, '') :- \+ knows(Me, F), !.
reply(Me, Asker, F, keep_quiet, G) :- keeps_quiet(Me, Asker, F, G), !.
reply(Me, Asker, F, you_should_know, G) :- common(F, G), in_group(Me, G), in_group(Asker, G), !.
reply(Me, _, F, let_in, G) :- common(F, G), in_group(Me, G), !.
reply(_, _, _, tell, '').

hears(Me, Teller, F, who_told_you, G) :- keeps_quiet(Me, Teller, F, G), !.
hears(Me, _, F, old_news, '') :- knows(Me, F), !.
hears(Me, Teller, F, last_to_know, G) :- common(F, G), in_group(Me, G), in_group(Teller, G), !.
hears(_, _, _, news, '').

% ---------- 名声：有人做了坏事 ----------

% 以为大家都知道，才敢当面说他；自己一个人知道时只在背后说
speaks_up(Me, X, F) :- prop(F, about, X), Me \== X, in_group(X, G), believes_common(Me, F, G).
% 他自己以为没传开，就还能装没事
can_pretend(X, F) :- prop(F, about, X), \+ believes_common(X, F, _).
