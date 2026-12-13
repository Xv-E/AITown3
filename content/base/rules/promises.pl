:- encoding(utf8).
% =====================================================================
% base 包：说到做到。
%
% 在对话里答应给对方弄一样东西（回话 JSON 的 promise），或接下了委托板上的委托，引擎就记一份契约
%   (:Contract {kind: deliver, from: 对方, to: 答应的人, item: 那样东西, status: open})（agent/contracts.py）。
% 两个人谈成的一笔约定（deals.py）里「给对方一样东西」的那条也是这样一份契约；还没轮到时带着 waiting。
% 答应的人就想去办（Fulfil request）：怎么弄到——拿、采、做、买——交给规划器自己想，
%   这里不写步骤。东西交到对方手上就办成了（job_board.on_give）；放不放弃由她自己定（Drop to-do）。
% =====================================================================

reads(label('Contract')).

const(promise_priority, 0.79).   % 比干活、闲逛高，比吃饭睡觉、逃命低

promised(P, C, K) :-
    node('Contract', R), prop(R, kind, deliver), prop(R, status, open), prop(R, to, P), P \== '',
    prop(R, from, C), prop(R, item, K), \+ waiting(R).

% 约定（deal）里还没轮到的一条：对方那几条先办（比如先把材料交过来），这时还不去办
waiting(R) :- prop(R, waiting, W), W \== ''.

want(P, _{goal: 'Fulfil request', target: C, reason: Why, priority: Pri, source: promise}) :-
    once(promised(P, C, K)), const(promise_priority, Pri),
    format(atom(Why), "I promised ~w I would get them ~w", [C, K]).

context(P, T) :-
    findall(X, ( promised(P, C, K), format(atom(X), "~w (for ~w)", [K, C]) ), Xs), Xs \== [],
    atomic_list_concat(Xs, ', ', S),
    format(atom(T), "You promised to get: ~w. Work out how (fetch, gather, make or buy it) and hand it over.", [S]).

context(P, C, T) :-
    promised(P, C, K), format(atom(T), "You already promised ~w a ~w and haven't delivered yet.", [C, K]).
