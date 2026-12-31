:- encoding(utf8).
% =====================================================================
% base 包：服务岗位（服务员、厨师、酒保、前台……）。职业写成数据，岗位上的人跟着每一位客人 / 每一单走。
%
% 内容包写：
%   service(Job, _{place: 地点 | kind(物品种类), hours: From-Until, text: 一句话, duties: [Duty, ...]})
%       place 写地点名，或 kind(K)：放着 K 类东西（柜台、吧台……）的那个地点
%       hours 不写就是全天
%   duty(Duty, Me, X, What)      现在轮到 Me 为 X（一位客人 / 一张单）做 Duty。What 是要达成的条件列表（Achieve），
%                                或一个现成的目标（dict，如 _{goal: 'Fulfil request', target_entity: X, args: [...]}）
%                                怎么做（走过去、拿、给、问……）规划器自己找，这里不写步骤
%   duty_text(Duty, X, Text)     待办清单和提示词里的说法
%
% 引擎这边：Person.work = Job 的人，每件轮到的 duty 是待办清单上的一条（chore/2，key = 岗位:duty:X）；
%   上工时间里 now = true。同岗的几个人在场时按 X 分开（各办各的，不抢同一单）。
%   办成了（条件成立）duty 不再成立，清单上那条自然拿掉。
% =====================================================================

:- multifile service/2, duty/4, duty_text/3.
:- dynamic service/2, duty/4, duty_text/3.
:- discontiguous chore/2, context/2.

reads(label('Person')).
reads(label('Item', [item_kind])).
reads(rel('LOCATED_AT')).

serves(P, Job, D) :- node('Person', P), prop(P, work, Job), service(Job, D), living(P).

service_place(P, L) :- serves(P, _, D), place_of(D, L).
place_of(D, L) :- get_dict(place, D, kind(K)), !, node('Item', I), prop(I, item_kind, K), once(rel('LOCATED_AT', I, L)).
place_of(D, L) :- get_dict(place, D, L), atom(L).

% 在同一处干活的人互相搭手（服务员托厨师出一份菜）：分内的事，不收钱（trade.pl）
:- multifile own_duty/2.
own_duty(H, C) :- serves(H, _, D1), serves(C, _, D2), place_of(D1, L), place_of(D2, L), !.

on_duty(D) :- ( get_dict(hours, D, From-Until) -> hour(H), H >= From, H < Until ; true ).

% 同岗、上着班、人在岗位上的几个人：X 归谁（按 X 的散列分，稳定，谁都不用知道别人在做什么）
assigned(P, Job, D, X) :-
    place_of(D, L),
    findall(O, ( serves(O, Job, D), location(O, L) ), Os0), sort(Os0, Os),
    (   Os == [] -> true
    ;   \+ memberchk(P, Os) -> fail                    % 有同事在岗，自己不在：让在岗的办
    ;   length(Os, N), term_hash(X, H), I is H mod N, nth0(I, Os, P)
    ).

chore(P, _{key: Key, text: Text, goal: Goal, now: Now}) :-
    serves(P, Job, D), member(Duty, D.duties), duty(Duty, P, X, What), What \== [],
    assigned(P, Job, D, X),
    format(atom(Key), "~w:~w:~w", [Job, Duty, X]),
    ( duty_text(Duty, X, T0) -> true ; format(atom(T0), "~w for ~w", [Duty, X]) ),
    format(atom(Text), "~w (~w)", [T0, Job]),
    duty_goal(What, Text, Goal),
    ( on_duty(D) -> Now = true ; Now = false ).

duty_goal(What, Text, Goal) :- is_dict(What), !, Goal = What.put(_{reason: Text, source: work}).
duty_goal(Cs, Text, _{goal: 'Achieve', conditions: Cs, reason: Text, source: work}).

context(P, T) :-
    serves(P, Job, D), place_of(D, L),
    findall(X, ( chore(P, C), get_dict(text, C, X) ), Xs),
    (   Xs == []
    ->  format(atom(T), "Your work: ~w at ~w — you ~w. Nobody is waiting on you right now.", [Job, L, D.text])
    ;   atomic_list_concat(Xs, '; ', W),
        format(atom(T), "Your work: ~w at ~w — you ~w. Waiting on you: ~w.", [Job, L, D.text, W])
    ).
