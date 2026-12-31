:- encoding(utf8).
% =====================================================================
% base 包：契约了结之后（agent/contracts.py）。引擎只报事实，后果全在这里：
%
%   after(contract(Outcome, Debtor, Owner, Kind, What), E)
%     Outcome  kept（办成）| late（办成了，可过了说好的时间）| broken（没办）| dropped（说了不办）
%              | stood_up（Debtor 约好见面却没来；Owner 是等的人）
%     Debtor   欠的人；Owner 被欠的人（托她办事的人）
%     Kind     task | deliver（给他弄一样东西：对话里答应的，或委托板上接下的）
%     What     那件事的说法（"go Ford"；deliver 是那样东西："stew"）
%
% 被欠的人的关系档案里记一笔（interact，dossier.pl）、他记住这件事（remember）。
% =====================================================================

% 记进档案的是哪种来往
contract_kind(kept, deliver, delivered) :- !.
contract_kind(kept, _, kept_word).
contract_kind(late, _, late_word).
contract_kind(broken, _, broke_word).
contract_kind(stood_up, _, broke_word).
contract_kind(dropped, _, dropped_word).

contract_key(broke_word, true) :- !.
contract_key(_, false).

% 被欠的人怎么看这件事（一句话，记进他的记忆和关系档案）
contract_story(kept, D, deliver, What, T) :- !, format(atom(T), "~w brought me the ~w I asked for", [D, What]).
contract_story(kept, D, _, What, T) :- format(atom(T), "~w did what they promised (~w)", [D, What]).
contract_story(late, D, deliver, What, T) :- !, format(atom(T), "~w brought me the ~w I asked for, but late", [D, What]).
contract_story(late, D, _, What, T) :- format(atom(T), "~w did what they promised, but late (~w)", [D, What]).
contract_story(stood_up, D, _, What, T) :- format(atom(T), "~w never turned up (~w)", [D, What]).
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

% ---------------------------------------------------------------------
% 说好了时间的（agent/when.py；契约上 from_t / due_t 是最早、最晚，meet 是约好在那儿见的人，place 是在哪）
%   过了最晚的时间再宽限 late_grace 才算迟到；再过 lapse_after 还没办，就是失约（引擎了结：extend lapse）。
%   还在等别人先办的那一条（waiting）不怪他。
% ---------------------------------------------------------------------
reads(rel('LOCATED_AT')).
const(late_grace, 6.25).      % 半个游戏小时
const(lapse_after, 50.0).     % 四个游戏小时
const(wait_for, 12.5).        % 约好见面：过了时间再等对方一个游戏小时

is_late(Due, At) :- const(late_grace, G), At > Due + G.
% 迟了多少：0 = 不算迟，1 = 迟到算失约的地步（别人害他误了期限，按这个记账：agent/conflicts.py）
lateness(Due, At, H) :- ( is_late(Due, At) -> const(lapse_after, L), H is min(1.0, (At - Due) / L) ; H = 0.0 ).
is_lapsed(Due) :- now(N), const(lapse_after, L), N > Due + L.

timed(R, P, O, Due) :-
    node('Contract', R), prop(R, status, open), prop(R, due_t, Due), number(Due),
    prop(R, to, P), P \== '', prop(R, from, O), O \== P, \+ ( prop(R, waiting, W), W \== '' ).

check_times :- const(deal_check_every, P), every(P).
tick(_{op: extend, name: lapse, contract: R}) :- check_times, timed(R, _, _, Due), is_lapsed(Due).

tick_phase(20, meet).      % 单独一步：tick/1 每拍都问，不该为它读人在哪
% 约好见面：两个人都到了就算见着了；到了的人等到 wait_for 还不见人，就不等了
tick(meet, _{op: extend, name: meet, contract: R, outcome: Out}) :-
    check_times, timed(R, P, O, Due), prop(R, meet, O), prop(R, place, L), location(P, L), \+ is_lapsed(Due),
    now(N), prop(R, from_t, From), N >= From - 12.5,
    (   location(O, L) -> Out = kept
    ;   const(wait_for, W), N > Due + W, Out = stood_up ).

% ---------------------------------------------------------------------
% 答应帮忙时说好什么时候办完：腾得出手（Free）之后，照这件事最快要多久（Takes，action_timing.plan_seconds）放宽几倍，
%   再加上吃饭、歇脚、别的事的余地；估不出要多久（none）就是 favour_time 之内。对方有自己的期限（Need）就赶在那之前。
% 最快也过了他的期限：答不出，就帮不上。
% ---------------------------------------------------------------------
const(favour_time, 75.0).     % 六个游戏小时
const(favour_margin, 2.0).
const(favour_slack, 37.5).    % 三个游戏小时
favour_due(Free, Takes, Need, Due) :-
    (   number(Takes) -> const(favour_margin, M), const(favour_slack, S), D0 is Free + Takes * M + S, Soonest is Free + Takes
    ;   const(favour_time, F), D0 is Free + F, Soonest = Free ),
    ( number(Need) -> Soonest < Need, Due is min(D0, Need) ; Due = D0 ).

% 赶不上了，当面说要晚些：离最晚的时间不到一个钟头才说；一件事只准拖一回，是被人耽误的（Excused = yes）多准一回
const(max_delays, 1).
running_late(Due) :- now(N), N > Due - 12.5.
% 等的东西要晚：还有时间换个办法吗（agent/ripple.py；Takes 照答应时的放宽倍数留余地）
still_in_time(Now, Takes, Due) :- const(favour_margin, M), Now + Takes * M =< Due.
const(excused_delays, 1).
allows_delay(O, P, Times, Excused) :-
    const(max_delays, M0), ( Excused == yes -> const(excused_delays, X), M is M0 + X ; M = M0 ),
    Times < M, \+ unwilling(O, P, _).

% ---------------------------------------------------------------------
% 误了事，说是谁害的（agent/excuses.py）
%   信不信：他一向说话不算数（除了这回，Own），或者她亲眼见过东西还在原处（Seen = yes），就不信
%   怪谁：害他的人误的（Late）占实际迟的（Actual）多少，就从怪他的那笔里减多少（Off）；本来就要迟的（Was）还是怪他。
%     失约的最多减一半：至少该早点来说一声。害他的人不是冲着她来的，记到头上的（On）打对折。
%     还没到了结就说了的（none）：没有哪笔可减，只记害他的人。
% ---------------------------------------------------------------------
const(distrust, 0.7).
const(broken_excused, 0.5).
const(indirect, 0.5).

believes_excuse(O, P, Own, Seen) :-
    Seen \== yes, const(distrust, D),
    ( heat(O, P, broke_word, to_me, H) -> H - Own < D ; true ).

shift_blame(none, Late, _, _, 0, On) :- !, const(indirect, I), On is Late * I.
shift_blame(Kind, Late, Was, Actual, Off, On) :-
    Actual > 0, Share is max(0.0, min(Late, Actual - Was)) / Actual,
    ( Kind == broke_word -> const(broken_excused, B) ; B = 1.0 ), Off is Share * B,
    const(indirect, I), On is Share * Actual * I.
