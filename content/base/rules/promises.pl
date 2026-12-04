:- encoding(utf8).
% =====================================================================
% base 包：说到做到。
%
% 在对话里答应给对方弄一样东西（回话 JSON 的 promise），引擎就挂一张委托（Request），
%   poster = 对方，kind = 那样东西（item_kind 或 archetype），taker = 答应的人，没有酬劳。
% 答应的人就想去办（Fulfil request）：怎么弄到——拿、采、做、买——交给规划器自己想，
%   这里不写步骤。东西交到对方手上委托就完成（job_board.on_give）；一天没办成就撤下。
% =====================================================================

reads(label('Request')).

const(promise_priority, 0.79).   % 比干活、闲逛高，比吃饭睡觉、逃命低

promised(P, C, K) :-
    node('Request', R), prop(R, taker, P), prop(R, status, open), prop(R, poster, C), prop(R, kind, K).

want(P, _{goal: 'Fulfil request', target: C, reason: Why, priority: Pri, source: promise}) :-
    once(promised(P, C, K)), const(promise_priority, Pri),
    format(atom(Why), "I promised ~w I would get them ~w", [C, K]).

context(P, T) :-
    findall(X, ( promised(P, C, K), format(atom(X), "~w (for ~w)", [K, C]) ), Xs), Xs \== [],
    atomic_list_concat(Xs, ', ', S),
    format(atom(T), "You promised to get: ~w. Work out how (fetch, gather, make or buy it) and hand it over.", [S]).

context(P, C, T) :-
    promised(P, C, K), format(atom(T), "You already promised ~w a ~w and haven't delivered yet.", [C, K]).
