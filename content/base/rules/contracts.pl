:- encoding(utf8).
% =====================================================================
% base 包：契约了结之后（agent/contracts.py）。引擎只报事实，后果全在这里：
%
%   after(contract(Outcome, Debtor, Owner, Kind, LateH, AwayH, What), E)
%     Outcome  kept（办成 / 这一班到过岗）| broken（没去 / 没办）| dropped（说了不办）
%     Debtor   欠的人；Owner 被欠的人（雇主 / 托她办事的人）
%     Kind     task | shift
%     LateH    到岗晚了几个钟头（task 为 0）；AwayH 上班时离岗一共几个钟头
%     What     那件事的说法（"be at Orchard (pick apples)"）
%
% 被欠的人对欠的人的好感（feel）、他记住这件事（remember），对方所在的群体也会知道（deed_effects，groups.pl）。
% =====================================================================

const(contract_kept, 1).          % 说到做到
const(contract_late, -2).         % 迟到超过 late_grace 个钟头（抵掉「来了」还倒扣）
const(contract_late_grace, 0.25).
const(contract_away, -2).         % 上班时离岗一共超过 away_grace 个钟头
const(contract_away_grace, 1.0).
const(contract_broken, -4).       % 没去，也没说一声
const(contract_dropped, -1).      % 说了不办（打过招呼，比不声不响好）

contract_weight(kept, Late, Away, W) :-
    const(contract_kept, K),
    ( const(contract_late_grace, G), Late > G -> const(contract_late, L) ; L = 0 ),
    ( const(contract_away_grace, A), Away > A -> const(contract_away, Aw) ; Aw = 0 ),
    W is K + L + Aw.
contract_weight(broken, _, _, W) :- const(contract_broken, W).
contract_weight(dropped, _, _, W) :- const(contract_dropped, W).

% 被欠的人怎么看这件事（一句话，记进他的记忆，也是好感变化的理由）
contract_story(kept, D, shift, Late, Away, What, T) :- !,
    ( Late > 0.01 -> M is round(Late * 60), format(atom(LT), ", ~w min late", [M]) ; LT = ' on time' ),
    ( Away > 0.01 -> format(atom(AT), ", and was away from it ~1f h", [Away]) ; AT = '' ),
    format(atom(T), "~w came for the shift (~w)~w~w", [D, What, LT, AT]).
contract_story(kept, D, _, _, _, What, T) :- format(atom(T), "~w did what they promised (~w)", [D, What]).
contract_story(broken, D, shift, _, _, What, T) :- !, format(atom(T), "~w never came for the shift (~w)", [D, What]).
contract_story(broken, D, _, _, _, What, T) :- format(atom(T), "~w never did what they promised (~w)", [D, What]).
contract_story(dropped, D, _, _, _, What, T) :- format(atom(T), "~w said they would not do it after all (~w)", [D, What]).

after(contract(Out, D, O, Kind, Late, Away, What), E) :-
    O \== '', D \== O, \+ player(O),
    contract_weight(Out, Late, Away, W),
    contract_story(Out, D, Kind, Late, Away, What, Story),
    now(Now),
    (   W =\= 0, E = _{op: feel, a: O, b: D, delta: W, reason: Story, at: Now}
    ;   E = _{op: remember, who: O, text: Story, type: contract, actor: D, target: D}
    ;   format(atom(N), "~w: ~w", [O, Story]), E = _{op: note, text: N}
    ;   W =\= 0, deed_effects(D, O, W, Story, '', Es), member(E, Es)
    ).
