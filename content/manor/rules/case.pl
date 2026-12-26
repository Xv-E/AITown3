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
% 侦探的提示词里多一份案情笔记（context/2）：已经知道的、谁还没问过、还差什么。只列她自己知道的事。
% =====================================================================

:- discontiguous context/2, after/2, lead/2.

reads(label('Person')).
reads(label('Fact')).
reads(rel('KNOWS', 'Fact')).
reads(rel('LOCATED_AT')).
reads(rel('ADJACENT_TO')).
reads(rel('READ')).
reads(rel('VISITED')).
reads(rel('HAS_ITEM')).
reads(label('Item', [teaches, locked, connects_to])).
reads(label('Location', [name])).
reads(rel('REGARD')).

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

% ---------- 案情笔记 ----------

investigating(P) :- prop(P, detective, true), \+ prop(P, case_solved, true).

context(Me, "The case is closed: the murderer has been named. There is nothing left to investigate.") :-
    prop(Me, detective, true), prop(Me, case_solved, true).
context(Me, T) :-
    investigating(Me),
    findall(X, ( rel('KNOWS', Me, F), \+ prop(F, rumor, true), prop(F, text, X) ), Xs0), sort(Xs0, Xs), Xs \== [],
    atomic_list_concat(Xs, '\n  - ', Body),
    format(atom(T), "CASE NOTES (everything you have established; what someone \"says\" may be a lie):\n  - ~w", [Body]).
context(Me, T) :-
    investigating(Me),
    findall(W, unasked(Me, W), Ws0), sort(Ws0, Ws), Ws \== [],
    atomic_list_concat(Ws, ', ', L),
    format(atom(T), "Not questioned yet: ~w. Ask each what they saw and where they were (Talk).", [L]).
context(Me, T) :-
    investigating(Me),
    findall(I, unread(Me, I), Is0), sort(Is0, Is), Is \== [],
    atomic_list_concat(Is, ', ', L),
    format(atom(T), "Seen but not looked at closely yet: ~w. (Do read, args [its name]: the thing, not the room.)", [L]).
context(Me, T) :-
    investigating(Me),
    findall(I, rel('READ', Me, I), Is0), sort(Is0, Is), Is \== [],
    atomic_list_concat(Is, ', ', L),
    format(atom(T), "Already looked at, nothing more to learn from them: ~w.", [L]).
context(Me, T) :-
    investigating(Me),
    findall(P, unsearched(Me, P), Ps0), sort(Ps0, Ps), Ps \== [],
    atomic_list_concat(Ps, ', ', L),
    format(atom(T), "Rooms you haven't searched yet: ~w. (Go there.)", [L]).
context(Me, T) :-
    investigating(Me),
    findall(X, ( shut_off(Me, P, D), format(atom(X), "~w (behind the ~w)", [P, D]) ), Xs0), sort(Xs0, Xs), Xs \== [],
    atomic_list_concat(Xs, ', ', L),
    format(atom(T), "Shut, and not yet searched: ~w. Once you know what opens one, choose Go with the place behind it: you will work the lock on the way.", [L]).
context(Me, "Still open: HOW the killer got out of a study bolted from the inside. Search the Study, look closely at everything in it, and follow whatever that points to.") :-
    investigating(Me), \+ knows_how(Me).
context(Me, "You know how the killer got out. Now WHO: match what lay on the way out, who had a reason, and who was seen where. When you are sure and have proof, go to them and accuse them (Do accuse, args [their name]).") :-
    investigating(Me), knows_how(Me).
context(Me, "You have been exposed as the murderer. There is no point in lying any more.") :- prop(Me, exposed, true).

context(Me, T) :-
    investigating(Me),
    findall(W, ( node('Person', W), suspect(Me, W), questioned(Me, W) ), Ws0), sort(Ws0, Ws), Ws \== [],
    atomic_list_concat(Ws, ', ', L),
    format(atom(T), "Already questioned: ~w. If one of them couldn't tell you something, asking again won't help: ask someone else, or go and look for yourself.", [L]).
context(Me, T) :-
    investigating(Me),
    findall(W, ( node('Person', W), accused_key(W, Key), prop(Me, Key, _) ), Ws0), sort(Ws0, Ws), Ws \== [],
    atomic_list_concat(Ws, ', ', L),
    format(atom(T), "You already accused ~w, and it didn't stick with what you knew. Think again about who your case notes really point to.", [L]).

% 去过那个地方，就见过那里摆着的东西
noticed(Me, I) :- rel('VISITED', Me, L), rel('LOCATED_AT', I, L), node('Item', I).
noticed(Me, I) :- rel('HAS_ITEM', Me, I).
% 她见过的、关着的门后面的地方，还没进去过
shut_off(Me, P, D) :- noticed(Me, D), prop(D, locked, true), prop(D, connects_to, P), \+ rel('VISITED', Me, P).
shut_off(Me, P) :- shut_off(Me, P, _), !.

unsearched(Me, P) :- rel('VISITED', Me, L), rel('ADJACENT_TO', L, P), \+ rel('VISITED', Me, P), \+ shut_off(Me, P).
unread(Me, I) :- noticed(Me, I), prop(I, teaches, _), \+ rel('READ', Me, I).
unasked(Me, W) :- node('Person', W), suspect(Me, W), \+ questioned(Me, W).
beside(Me, X) :- rel('LOCATED_AT', Me, L), rel('LOCATED_AT', X, L).

% ---------- 下一步线索（lead/2） ----------
% 侦探自己挑的事做不了（比如又去看已经看过的东西）时，替她走的一步；先眼前的，再远处的。
% 指认谁不在里面：那只能由她自己想清楚。

lead(Me, _{goal: 'Perform action', target: read, args: [I], priority: P, reason: Why}) :-
    investigating(Me), unread(Me, I), ( beside(Me, I) -> P = 90 ; P = 70 ),
    format(atom(Why), "~w has not been looked at closely yet", [I]).
lead(Me, _{goal: 'Gain information', target: W, topic: "what they saw and heard on the night of the murder, and where they were", priority: P, reason: Why}) :-
    investigating(Me), unasked(Me, W), ( beside(Me, W) -> P = 80 ; P = 50 ),
    format(atom(Why), "~w has not been questioned yet", [W]).
lead(Me, _{goal: 'Go to location', target: L, priority: 60, reason: Why}) :-
    investigating(Me), unsearched(Me, L), format(atom(Why), "~w has not been searched yet", [L]).
lead(Me, _{goal: 'Go to location', target: L, priority: 65, reason: Why}) :-
    investigating(Me), shut_off(Me, L, D), format(atom(Why), "nobody has looked behind the ~w yet", [D]).
context(Me, "You have looked at everything and questioned everyone. Go over your case notes, decide who did it, and accuse them now (Do accuse, args [their name]).") :-
    investigating(Me), knows_how(Me), \+ unread(Me, _), \+ unasked(Me, _), \+ unsearched(Me, _), \+ shut_off(Me, _).

% 盘问：侦探问得直接，证人（包括说谎的那个）有问必答；说什么、瞒什么仍由各人自己定
context(Me, W, "You are here to question them about the night of the murder. Ask ONE short, direct question about what they saw or heard, where they were, or something in your case notes that concerns them.") :-
    investigating(Me), suspect(Me, W).
context(W, Me, T) :-
    investigating(Me), suspect(Me, W), \+ prop(W, exposed, true),
    format(atom(T), "~w is investigating Edmund's murder and is questioning you. Answer the question itself, with exact times, places and names from what you know; add one more thing you know if it bears on it.", [Me]).

suspect(Me, W) :- W \== Me, \+ prop(W, detective, true).
questioned(Me, W) :- rel_prop('REGARD', Me, W, 'n__talk__with', N), number(N), N > 0.
