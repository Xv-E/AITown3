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
% 被欠的人的关系档案里记一笔（interact，emotions.pl 定分量）、他记住这件事（remember），
% 对方所在的群体也会知道（deed_effects，groups.pl；contract_weight 只给群体声望用）。
% =====================================================================

const(contract_kept, 1).          % 说到做到
const(contract_delivered, 2).     % 把他要的东西送到了
const(contract_broken, -4).       % 没办，也没说一声
const(contract_dropped, -1).      % 说了不办（打过招呼，比不声不响好）

contract_weight(kept, deliver, W) :- !, const(contract_delivered, W).
contract_weight(kept, _, W) :- const(contract_kept, W).
contract_weight(broken, _, W) :- const(contract_broken, W).
contract_weight(dropped, _, W) :- const(contract_dropped, W).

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
    contract_weight(Out, Kind, W),
    contract_story(Out, D, Kind, What, Story),
    now(Now),
    (   contract_kind(Out, Kind, K), contract_key(K, Key),
        E = _{op: interact, a: O, b: D, kind: K, role: to_me, text: Story, at: Now, key: Key}
    ;   E = _{op: remember, who: O, text: Story, type: contract, actor: D, target: D}
    ;   format(atom(N), "~w: ~w", [O, Story]), E = _{op: note, text: N}
    ;   W =\= 0, deed_effects(D, O, W, Story, '', Es), member(E, Es)
    ).

