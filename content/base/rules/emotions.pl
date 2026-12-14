:- encoding(utf8).
% =====================================================================
% base 包：情感规则。人对人的看法不存成一个数，每次从关系档案（agent/dossier.py）现算。
%
% 档案里规则读得到的是 (:Person)-[:REGARD]->(:Person) 边（A 对 B）的属性：
%   n__<kind>__<role>   这种来往一共几次（不忘）
%   h__<kind>__<role>   近来的分量：t__ 那一刻的值，这里按 halflife/2 折算到现在
%   t__<kind>__<role>   最后一次的模拟时间
%   attitude            总结时给的态度词：close | friendly | neutral | wary | hostile
% role：to_me（他对我做的）| by_me（我对他做的）| seen（我看见他对别人做的）
%       | ally（他对我的盟友做的）| with（一起的：聊天、买卖、相处）
%
% 规则用 interact 效果记一笔（agent/dossier.py 写进档案）：
%   _{op: interact, a: 记的人, b: 关于谁, kind: K, role: R, text: 一句话,
%     amount: 分量（默认 1，可以是负的）, key: true（关键的事，马上总结）, log: false（只计数，不进流水）}
%
% 提供（别的规则和引擎都只问这些）：
%   emotion(A, B, E, V)     A 对 B 的情绪 E：fondness 喜爱 | resentment 怨恨 | trust 信任 | distrust 不信任 | 包加的
%   regard(A, B, V)         好恶 = 喜爱 − 怨恨，夹在 -10..10
%   trust_in(A, B, V)       信不信得过 = 信任 − 不信任
%   warmth(A, B, V)         亲近 = 好恶 + 正的信任的一半，-10..10（吐露秘密、透露线索、肯不肯跟你走）
%   times(A, B, Kind, Role, N)   一共几次
% 内容包可以接着加：halflife/2（多少游戏日淡一半；0 = 不淡）、weight/4（一种来往算进哪种情绪、多少）、
% attitude_bias/3（总结的态度词给情绪添多少）。
% =====================================================================

:- multifile halflife/2, weight/4, attitude_bias/3.
:- discontiguous halflife/2, weight/4, attitude_bias/3.

reads(rel('REGARD')).

% ---------------------------------------------------------------------
% 每种来往：多久淡一半（游戏日），算进哪种情绪
% ---------------------------------------------------------------------

halflife(talk, 3).          weight(talk, with, fondness, 1).          % amount = 这段话的语气（-1..2）
halflife(gift, 8).          weight(gift, to_me, fondness, 3).
                            weight(gift, by_me, fondness, 0.5).
halflife(returned, 10).     weight(returned, to_me, fondness, 2).     % 把我的东西还回来了
                            weight(returned, to_me, trust, 1).
halflife(trade, 5).         weight(trade, with, fondness, 1).         % 做成一笔买卖
                            weight(trade, with, trust, 0.5).
halflife(theft, 20).        weight(theft, to_me, resentment, 5).
                            weight(theft, to_me, distrust, 3).
                            weight(theft, seen, resentment, 1).
                            weight(theft, seen, distrust, 2).
halflife(assault, 12).      weight(assault, to_me, resentment, 4).
                            weight(assault, ally, resentment, 3).
                            weight(assault, seen, resentment, 1).
                            weight(assault, seen, distrust, 1).
halflife(kept_word, 10).    weight(kept_word, to_me, trust, 1).       % 答应的事办了 / 按时上了班
                            weight(kept_word, to_me, fondness, 0.5).
halflife(delivered, 10).    weight(delivered, to_me, trust, 2).       % 答应给我弄的东西送到了
                            weight(delivered, to_me, fondness, 1).
halflife(late, 5).          weight(late, to_me, distrust, 1).
                            weight(late, to_me, resentment, 0.5).
halflife(slacked, 5).       weight(slacked, to_me, distrust, 1).      % 上班时溜号
                            weight(slacked, to_me, resentment, 0.5).
halflife(broke_word, 20).   weight(broke_word, to_me, distrust, 3).   % 没去、没办，也没说一声
                            weight(broke_word, to_me, resentment, 2).
halflife(dropped_word, 8).  weight(dropped_word, to_me, distrust, 1). % 说了不办
halflife(dismissed, 10).    weight(dismissed, to_me, resentment, 2).  % 把我辞了
halflife(quit, 8).          weight(quit, to_me, resentment, 1).       % 不给我干了
halflife(took_needed, 3).   weight(took_needed, to_me, resentment, 2).% 抢走了我正要用的东西
halflife(became_allies, 15). weight(became_allies, with, fondness, 1).
                            weight(became_allies, with, trust, 1).
halflife(history, 0).       weight(history, with, fondness, 1).       % 开局前的往事（世界文件写的）；amount 可正可负
                            weight(history, with, trust, 0.5).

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
say(assault, ally, "attacked your ally").
say(assault, seen, "you saw them attack someone").
say(kept_word, to_me, "kept their word to you").
say(delivered, to_me, "brought you what they promised").
say(late, to_me, "came late to work for you").
say(slacked, to_me, "slacked off working for you").
say(broke_word, to_me, "broke their word to you").
say(dropped_word, to_me, "backed out of a promise to you").
say(dismissed, to_me, "let you go from work").
say(quit, to_me, "quit working for you").
say(took_needed, to_me, "took something you needed").
say(became_allies, with, "became your ally").
say(history, with, "").                % 开局前的往事：不进统计（总结里已经写着）

% 态度词也算一点（总结时大模型对这个人的整体看法）
attitude_bias(close, fondness, 3).
attitude_bias(friendly, fondness, 1.5).
attitude_bias(wary, distrust, 1.5).
attitude_bias(hostile, resentment, 3).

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

noted_attitude(A, B, W) :- regard_props(A, B, Ps), memberchk(attitude-W, Ps), W \== ''.

% ---------------------------------------------------------------------
% 情绪
% ---------------------------------------------------------------------

emotion(A, B, E, V) :-
    aggregate_all(sum(X), ( heat(A, B, K, R, H), weight(K, R, E, W), X is H * W ), S),
    ( noted_attitude(A, B, Att), attitude_bias(Att, E, Bias) -> true ; Bias = 0 ),
    V is S + Bias.

clamp10(V0, V) :- V is max(-10, min(10, V0)).

regard(A, B, V) :-
    emotion(A, B, fondness, F), emotion(A, B, resentment, R), V0 is F - R, clamp10(V0, V).

trust_in(A, B, V) :-
    emotion(A, B, trust, T), emotion(A, B, distrust, D), V is T - D.

warmth(A, B, V) :-
    regard(A, B, G), trust_in(A, B, T), V0 is G + max(0, T) / 2, clamp10(V0, V).

% 认识的人（有档案的）
acquainted(A, B) :- regard_props(A, B, _).
