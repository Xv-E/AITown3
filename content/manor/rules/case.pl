:- encoding(utf8).
% =====================================================================
% manor 包：山庄命案（世界 worlds/manor.json）。
%
% 谁是凶手只写在这里（culprit/1），不进图、不进任何人的提示词；凶手本人知道自己干的（他的 background）。
% 证据就是知道的事（Fact）：看东西（read）、听证人说（对话）都会记上 KNOWS。
% 指认（accuse）：先得说得出凶手怎么离开反锁的书房（knows_how，动作的条件），再看手上有几样指向他的证据：
%   指对了、证据够      结案
%   指对了、证据不够    他不认
%   指错了              记一次，被指的人记恨
% =====================================================================

:- discontiguous context/2, after/2.

reads(label('Person')).
reads(label('Fact')).
reads(rel('KNOWS', 'Fact')).

const(proofs_needed, 2).

culprit('Lorn').
how_fact('HowTheKillerLeft').
hour_fact('FoundingHour').

% 指向某人的证据：动机、物证、目击
points_to('Lorn', 'LornsMotive').
points_to('Lorn', 'CufflinkInThePassage').
points_to('Lorn', 'CoatMissingACufflink').
points_to('Lorn', 'PikeSawLorn').

knows(P, F) :- rel('KNOWS', P, F).
knows_how(P) :- how_fact(F), knows(P, F), !.
knows_hour(P) :- hour_fact(F), knows(P, F), !.

proofs(P, W, N) :- findall(F, ( points_to(W, F), knows(P, F) ), Fs), length(Fs, N).

% ---------- 指认 ----------

after(accuse(C, W, _), E) :- culprit(W), proofs(C, W, N), const(proofs_needed, Need), N >= Need, solved(C, W, E).
after(accuse(C, W, _), E) :- culprit(W), proofs(C, W, N), const(proofs_needed, Need), N < Need, too_thin(C, W, E).
after(accuse(C, W, _), E) :- \+ culprit(W), wrong(C, W, E).

% 指认没成：记下当时知道几件事。没有新发现，就不能拿同样的话再指认同一个人（动作的条件 may_accuse）
after(accuse(C, W, _), _{op: set_prop, entity: C, label: 'Person', prop: Key, value: N}) :-
    accused_key(W, Key), known_facts(C, N).
accused_key(W, Key) :- atom_concat('accused_', W, Key).
known_facts(P, N) :- findall(F, knows(P, F), Fs), length(Fs, N).
may_accuse(C, W) :- accused_key(W, Key), ( prop(C, Key, Was), number(Was) -> known_facts(C, N), N > Was ; true ).

% 查案的人都算结了：玩家和侦探谁指认都一样
solved(_, _, _{op: set_prop, entity: P, label: 'Person', prop: case_solved, value: true}) :-
    node('Person', P), prop(P, detective, true).
solved(_, W, _{op: set_prop, entity: W, label: 'Person', prop: exposed, value: true}).
solved(C, W, _{op: announce, source: case, text: T}) :-
    format(atom(T), "~w names ~w as the murderer, and ~w has no answer. The case is closed.", [C, W, W]).
solved(C, W, _{op: remember, who: W, text: T}) :-
    format(atom(T), "~w proved that I did it. It is over.", [C]).

too_thin(C, W, _{op: note, text: T}) :-
    format(atom(T), "~w denies it, and you don't have enough proof against them. Find more, then accuse again.", [W]),
    C \== W.
too_thin(C, W, E) :- accused(C, W, E).

wrong(C, _, _{op: add_prop, entity: C, label: 'Person', prop: wrong_accusations, delta: 1}).
wrong(C, W, _{op: announce, source: case, text: T}) :-
    format(atom(T), "~w accuses ~w of the murder, but it doesn't hold up.", [C, W]).
wrong(C, W, _{op: note, text: T}) :-
    C \== W, format(atom(T), "It doesn't hold up: what you know doesn't fit ~w. Think again.", [W]).
wrong(C, W, E) :- accused(C, W, E).

accused(C, W, _{op: interact, a: W, b: C, kind: accused, role: to_me, text: T, key: true}) :-
    format(atom(T), "~w accused me of the murder", [C]).
accused(C, W, _{op: interact, a: C, b: W, kind: accused, role: by_me, text: T}) :-
    format(atom(T), "I accused ~w of the murder and couldn't make it stick", [W]).

halflife(accused, 0).
say(accused, to_me, "accused you of murder").
say(accused, by_me, "you accused them of murder").

% ---------- 指认之后 ----------

context(Me, "The case is closed: the murderer has been named. There is nothing left to investigate.") :-
    prop(Me, detective, true), prop(Me, case_solved, true).
context(Me, "You have been exposed as the murderer. There is no point in lying any more.") :- prop(Me, exposed, true).
