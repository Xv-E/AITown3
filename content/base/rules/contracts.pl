:- encoding(utf8).
% =====================================================================
% base 包：契约了结之后（agent/contracts.py）。引擎只报事实，后果全在这里：
%
%   after(contract(Outcome, Debtor, Owner, Kind, What), E)
%     Outcome  kept（办成）| broken（没办）| dropped（说了不办）
%     Debtor   欠的人；Owner 被欠的人（托她办事的人）
%     Kind     task | deliver（给他弄一样东西：对话里答应的，或委托板上接下的）
%     What     那件事的说法（"go Ford"；deliver 是那样东西："stew"）
%
% 被欠的人的关系档案里记一笔（interact，dossier.pl）、他记住这件事（remember）。
% =====================================================================

% 记进档案的是哪种来往
contract_kind(kept, deliver, delivered) :- !.
contract_kind(kept, _, kept_word).
contract_kind(broken, _, broke_word).
contract_kind(dropped, _, dropped_word).

contract_key(broke_word, true) :- !.
contract_key(_, false).

% 被欠的人怎么看这件事（一句话，记进他的记忆和关系档案）
contract_story(kept, D, deliver, What, T) :- !, format(atom(T), "~w brought me the ~w I asked for", [D, What]).
contract_story(kept, D, _, What, T) :- format(atom(T), "~w did what they promised (~w)", [D, What]).
contract_story(broken, D, _, What, T) :- format(atom(T), "~w never did what they promised (~w)", [D, What]).
contract_story(dropped, D, deliver, What, T) :- !,
    format(atom(T), "~w said they would not get me the ~w after all", [D, What]).
contract_story(dropped, D, _, What, T) :- format(atom(T), "~w said they would not do it after all (~w)", [D, What]).

after(contract(Out, D, O, Kind, What), E) :-
    O \== '', D \== O, \+ player(O),
    contract_story(Out, D, Kind, What, Story),
    now(Now),
    (   contract_kind(Out, Kind, K), contract_key(K, Key),
        E = _{op: interact, a: O, b: D, kind: K, role: to_me, text: Story, at: Now, key: Key}
    ;   E = _{op: remember, who: O, text: Story, type: contract, actor: D, target: D}
    ;   format(atom(N), "~w: ~w", [O, Story]), E = _{op: note, text: N}
    ).


% ---------------------------------------------------------------------
% 约定等太久（agent/deals.py：成交时记 deadline = 成交时刻 + deal_patience，见 trade.pl）还没办成：
% 委托人不等了，撤掉（call_off：办成的照比例付，没办的不算谁违约，押着的钱退回）。玩家自己决定撤不撤。
% 现在关着（const(deal_auto_call_off, false)）：约定一直开着，等接活的人办完。要打开，内容包里改成 true。
% ---------------------------------------------------------------------
reads(label('Contract')).
const(deal_auto_call_off, false).
const(deal_check_every, 6.25).     % 多久看一次（半个游戏小时）
tick_period(P) :- const(deal_check_every, P).
tick(_{op: call_off, deal: R, by: C, why: Why}) :-
    const(deal_auto_call_off, true), overdue(R, C, Why).
% 到点该撤的约定（开关关着也能问：界面、提醒用）
overdue(R, C, Why) :-
    const(deal_check_every, P), every(P), now(N),
    node('Contract', R), prop(R, kind, deal), prop(R, status, open),
    prop(R, deadline, D), number(D), D > 0, N > D,
    prop(R, from, C), \+ player(C),
    format(atom(Why), "~w got tired of waiting", [C]).
