:- encoding(utf8).
% =====================================================================
% base 包：契约了结之后（agent/contracts.py）。引擎只报事实，后果全在这里：
%
%   after(contract(Outcome, Debtor, Owner, Kind, LateH, AwayH, What), E)
%     Outcome  kept（办成 / 这一班到过岗）| broken（没去 / 没办）| dropped（说了不办）
%     Debtor   欠的人；Owner 被欠的人（雇主 / 托她办事的人）
%     Kind     task | shift | deliver（给他弄一样东西：对话里答应的，或委托板上接下的）
%     LateH    到岗晚了几个钟头（task 为 0）；AwayH 上班时离岗一共几个钟头
%     What     那件事的说法（"be at Orchard (pick apples)"；deliver 是那样东西："stew"）
%
% 被欠的人在关系档案里记一笔（interact：kept_word / delivered / late / slacked / broke_word / dropped_word，
% 怎么算进情绪见 emotions.pl）、他记住这件事（remember），对方所在的群体也会知道（deed_effects，groups.pl）。
% =====================================================================

const(contract_kept, 1).          % 说到做到
const(contract_delivered, 2).     % 把他要的东西送到了
const(contract_late, -2).         % 迟到超过 late_grace 个钟头（抵掉「来了」还倒扣）
const(contract_late_grace, 0.25).
const(contract_away, -2).         % 上班时离岗一共超过 away_grace 个钟头
const(contract_away_grace, 1.0).
const(contract_broken, -4).       % 没去，也没说一声
const(contract_dropped, -1).      % 说了不办（打过招呼，比不声不响好）

contract_weight(kept, deliver, _, _, W) :- !, const(contract_delivered, W).
contract_weight(kept, _, Late, Away, W) :-
    const(contract_kept, K),
    ( const(contract_late_grace, G), Late > G -> const(contract_late, L) ; L = 0 ),
    ( const(contract_away_grace, A), Away > A -> const(contract_away, Aw) ; Aw = 0 ),
    W is K + L + Aw.
contract_weight(broken, _, _, _, W) :- const(contract_broken, W).

% 记进档案的是哪几种来往（一笔约定可能同时是「来了」和「迟到」）
contract_kind(kept, deliver, _, _, delivered) :- !.
contract_kind(kept, _, _, _, kept_word).
contract_kind(kept, _, Late, _, late) :- const(contract_late_grace, G), Late > G.
contract_kind(kept, _, _, Away, slacked) :- const(contract_away_grace, A), Away > A.
contract_kind(broken, _, _, _, broke_word).
contract_kind(dropped, _, _, _, dropped_word).

contract_key(broke_word, true) :- !.
contract_key(_, false).
contract_weight(dropped, _, _, _, W) :- const(contract_dropped, W).

% 被欠的人怎么看这件事（一句话，记进他的记忆和关系档案）
contract_story(kept, D, shift, Late, Away, What, T) :- !,
    ( Late > 0.01 -> M is round(Late * 60), format(atom(LT), ", ~w min late", [M]) ; LT = ' on time' ),
    ( Away > 0.01 -> format(atom(AT), ", and was away from it ~1f h", [Away]) ; AT = '' ),
    format(atom(T), "~w came for the shift (~w)~w~w", [D, What, LT, AT]).
contract_story(kept, D, deliver, _, _, What, T) :- !, format(atom(T), "~w brought me the ~w I asked for", [D, What]).
contract_story(kept, D, _, _, _, What, T) :- format(atom(T), "~w did what they promised (~w)", [D, What]).
contract_story(broken, D, shift, _, _, What, T) :- !, format(atom(T), "~w never came for the shift (~w)", [D, What]).
contract_story(broken, D, _, _, _, What, T) :- format(atom(T), "~w never did what they promised (~w)", [D, What]).
contract_story(dropped, D, deliver, _, _, What, T) :- !,
    format(atom(T), "~w said they would not get me the ~w after all", [D, What]).
contract_story(dropped, D, _, _, _, What, T) :- format(atom(T), "~w said they would not do it after all (~w)", [D, What]).

after(contract(Out, D, O, Kind, Late, Away, What), E) :-
    O \== '', D \== O, \+ player(O),
    contract_weight(Out, Kind, Late, Away, W),
    contract_story(Out, D, Kind, Late, Away, What, Story),
    now(Now),
    (   contract_kind(Out, Kind, Late, Away, K), contract_key(K, Key),
        E = _{op: interact, a: O, b: D, kind: K, role: to_me, text: Story, at: Now, key: Key}
    ;   E = _{op: remember, who: O, text: Story, type: contract, actor: D, target: D}
    ;   format(atom(N), "~w: ~w", [O, Story]), E = _{op: note, text: N}
    ;   W =\= 0, deed_effects(D, O, W, Story, '', Es), member(E, Es)
    ).

% ---------------------------------------------------------------------
% 雇佣结束（End arrangement）：after(arrangement_ended(By, Debtor, Owner, Work, Why), E)
%   By = Owner：辞掉了她；By = Debtor：她不干了。Work = 那份活（"pick apples at Orchard"）
% ---------------------------------------------------------------------

ended_why('', '') :- !.
ended_why(W, T) :- format(atom(T), " (~w)", [W]).

after(arrangement_ended(O, D, O, Work, Why), E) :-        % 辞掉
    D \== O, ended_why(Why, W), now(Now),
    format(atom(ToD), "~w let me go from the work (~w)~w", [O, Work, W]),
    format(atom(ToO), "I let ~w go from the work (~w)~w", [D, Work, W]),
    (   E = _{op: interact, a: D, b: O, kind: dismissed, role: to_me, text: ToD, at: Now, key: true}
    ;   E = _{op: remember, who: D, text: ToD, type: contract, actor: O, target: O}
    ;   E = _{op: remember, who: O, text: ToO, type: contract, actor: D, target: D}
    ;   format(atom(N), "~w let ~w go (~w)~w", [O, D, Work, W]), E = _{op: note, text: N}
    ).
after(arrangement_ended(D, D, O, Work, Why), E) :-        % 不干了
    D \== O, ended_why(Why, W), now(Now),
    format(atom(ToO), "~w quit working for me (~w)~w", [D, Work, W]),
    format(atom(ToD), "I quit working for ~w (~w)~w", [O, Work, W]),
    (   E = _{op: interact, a: O, b: D, kind: quit, role: to_me, text: ToO, at: Now, key: true}
    ;   E = _{op: remember, who: O, text: ToO, type: contract, actor: D, target: D}
    ;   E = _{op: remember, who: D, text: ToD, type: contract, actor: O, target: O}
    ;   format(atom(N), "~w quit working for ~w (~w)~w", [D, O, Work, W]), E = _{op: note, text: N}
    ).
