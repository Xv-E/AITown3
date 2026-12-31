:- encoding(utf8).
% =====================================================================
% base 包：关系档案的词汇（agent/dossier.py 写、读档案）。
%
% 人对人的看法不是一个数：大模型总结档案时给一个名词短语（REGARD.label，如 "oldest friend"、
% "a bitter rival"、"a stranger who owes money"；不带人称），提示词和界面就用这个词和总结。
% 规则不按「好感」做任何判断。
%
% 档案里规则读得到的是 (:Person)-[:REGARD]->(:Person) 边（A 对 B）的属性：
%   n__<kind>__<role>   这种来往一共几次（统计，不忘）
%   h__<kind>__<role>   近来的分量：t__ 那一刻的值，这里按 halflife/2 折算到现在（淡了就不再挂在心上）
%   t__<kind>__<role>   最后一次的模拟时间
%   label               总结时给的称呼
% role：to_me（他对我做的）| by_me（我对他做的）| seen（我看见他对别人做的）| with（一起的：聊天、买卖、相处）
%
% 规则用 interact 效果记一笔：
%   _{op: interact, a: 记的人, b: 关于谁, kind: K, role: R, text: 一句话,
%     amount: 分量（默认 1：这件事有多挂心）, key: true（关键的事，马上总结）, log: false（只计数，不进流水）}
%
% 内容包可以接着加：halflife/2（多少游戏日淡一半；0 = 不淡）、say/3（统计里怎么说）、
% plain_label/3（没有大模型时，档案里有这种来往就这么称呼他；先写的优先）。
% =====================================================================

:- multifile halflife/2, say/3, plain_label/3.
:- discontiguous halflife/2, say/3, plain_label/3.

reads(rel('REGARD')).

% 每种来往多久淡一半（游戏日）
halflife(talk, 3).
halflife(gift, 8).
halflife(returned, 10).
halflife(trade, 5).
halflife(theft, 20).
halflife(assault, 12).
halflife(kept_word, 10).
halflife(delivered, 10).
halflife(late_word, 5).
halflife(broke_word, 20).
halflife(dropped_word, 8).
halflife(took_needed, 3).
halflife(set_back, 3).      % 不是拿走东西，是把它弄成了碍他事的样子（锁上了门）
halflife(helped, 10).       % 帮了多大的忙（agent/helping.py）：1 = 本来办不成的办成了
halflife(held_up, 3).
halflife(left_us, 10).
halflife(met, 2).
halflife(history, 0).       % 开局前的往事（世界文件写的），不淡

halflife_or_default(K, H) :- ( halflife(K, H0) -> H = H0 ; H = 5 ).

% 统计在提示词里怎么说（第二人称；主语是对方，by_me 的主语是「你」）："gave you something 3×"
:- multifile say/3.
:- discontiguous say/3.
say(talk, with, "talked with you").
say(gift, to_me, "gave you something").
say(gift, by_me, "you gave them something").
say(returned, to_me, "gave back something of yours").
say(trade, with, "traded with you").
say(theft, to_me, "stole from you").
say(theft, seen, "you saw them steal").
say(assault, to_me, "attacked you").
say(assault, seen, "you saw them attack someone").
say(kept_word, to_me, "kept their word to you").
say(delivered, to_me, "brought you what they promised").
say(late_word, to_me, "kept their word to you, but late").
say(broke_word, to_me, "broke their word to you").
say(dropped_word, to_me, "backed out of a promise to you").
say(took_needed, to_me, "took something you needed").
say(took_needed, by_me, "you took something they needed").
say(set_back, to_me, "got in your way").
say(set_back, by_me, "you got in their way").
say(helped, to_me, "helped you out").
say(helped, by_me, "you helped them out").
say(held_up, to_me, "held up something promised to you").
say(met, with, "").                    % 见过面说过话（talk 动作）：只算认识
say(left_us, seen, "walked out on your group").
say(history, with, "").                % 开局前的往事：不进统计（总结里已经写着）

% ---------------------------------------------------------------------
% 读档案
% ---------------------------------------------------------------------

regard_props(A, B, Ps) :- rel('REGARD', A, B, Ps).

% 一种来往近来的分量（折算到现在）；推演里假设的 interact 也算上
heat(A, B, K, R, H) :-
    regard_props(A, B, Ps),
    member(Key-H0, Ps), atom(Key), atomic_list_concat([h, K, R], '__', Key), number(H0),
    atomic_list_concat([t, K, R], '__', TKey),
    ( memberchk(TKey-T0, Ps), number(T0) -> true ; T0 = 0 ),
    decayed(K, H0, T0, H).
heat(A, B, K, R, H) :-
    assumed_op(interact, E), get_dict(a, E, A), get_dict(b, E, B),
    get_dict(kind, E, K), get_dict(role, E, R),
    ( get_dict(amount, E, H) -> true ; H = 1 ).

decayed(K, H0, T0, H) :-
    halflife_or_default(K, Days),
    (   Days =< 0 -> H = H0
    ;   now(Now), day_length(L), Age is max(0, Now - T0),
        H is H0 * 0.5 ** (Age / (Days * L))
    ).

times(A, B, K, R, N) :-
    regard_props(A, B, Ps),
    member(Key-N, Ps), atom(Key), atomic_list_concat([n, K, R], '__', Key), number(N).

% 总结时大模型给的称呼（不带人称的名词短语，如 "oldest friend"）；没总结过就没有
noted_label(A, B, L) :- regard_props(A, B, Ps), memberchk(label-L, Ps), L \== ''.

% 没有大模型时的称呼：档案里有这种来往（次数 > 0）就用第一条对得上的。
% 称呼不带人称（不写 you / my），这样玩家在 Relations 里看「Lin: a thief」也不会读反。
plain_label(assault, to_me, "an attacker").
plain_label(theft, to_me, "a thief").
plain_label(broke_word, to_me, "a promise-breaker").
plain_label(assault, seen, "a violent sort").
plain_label(theft, seen, "a known thief").
plain_label(left_us, seen, "a deserter").
plain_label(delivered, to_me, "a reliable helper").
plain_label(kept_word, to_me, "a person of their word").
plain_label(gift, to_me, "a kind soul").
plain_label(returned, to_me, "an honest sort").
plain_label(trade, with, "a customer").
plain_label(talk, with, "an acquaintance").
plain_label(met, with, "a passing face").

% A 对 B 的称呼：总结时给的，没有就按档案里有的来往挑一个
called(A, B, L) :- noted_label(A, B, L), !.
called(A, B, L) :- plain_label(K, R, L), times(A, B, K, R, N), N > 0, !.
called(A, B, "an acquaintance") :- regard_props(A, B, _).

% 认识的人（有档案的）
acquainted(A, B) :- regard_props(A, B, _).

% 还挂在心上多少：各种来往近来的分量（绝对值）加起来
on_mind(A, B, V) :- aggregate_all(sum(X), ( heat(A, B, _, _, H), X is abs(H) ), V).
