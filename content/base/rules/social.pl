:- encoding(utf8).
% =====================================================================
% base 包：敌对与偷窃。
%
% 群体（谁和谁一伙、群体之间的立场）见 groups.pl。
% 只通过引擎核心的读图谓词（node / prop / rel / rel_prop / now / assumed / sees）
% 读世界，见 agent/rules_core.pl。这里定义的东西引擎都不认识，只会照着问：
%   hostility(A, B, Why)    combat 问「A 为什么把 B 当敌人」
%   after(Event, Effect)    动作做完后要发生的效果（op 格式同动作 JSON）
%   forecast(Event, Text)   做之前给 NPC 的提示
%   label/2  explain/4      原因的标签和一句话解释
% =====================================================================

% 其他包可以接着加敌对原因、标签和解释（加在后面的原因优先级更低）
:- multifile reason/3.
:- discontiguous reason/3.

reads(label('Person')).
reads(rel('MEMBER_OF')).
reads(rel('WITNESSED')).
reads(rel('OWNS')).
reads(rel('HAS_ITEM')).
reads(rel('ENTRUSTED')).

% ---------------------------------------------------------------------
% 常量
% ---------------------------------------------------------------------

const(combat_memory, 25.0).     % 模拟秒（两个游戏小时）：这么久之内打过你的人还是敌人

% ---------------------------------------------------------------------
% 词汇
% ---------------------------------------------------------------------

person(P) :- node('Person', P).
alive(P) :- person(P), \+ prop(P, dead, true), prop(P, hp, HP), HP > 0.
player(P) :- once(( prop(P, is_player, true) ; prop(P, role, player) )).
guard(P) :- prop(P, guard, true).
owner(Item, O) :- rel('OWNS', O, Item).
% 主人在一笔约定里借给他 / 准他拿（deals.py 写的 (:Item)-[:ENTRUSTED]->(:Person)）：拿着不算偷
entrusted(Item, P) :- rel('ENTRUSTED', Item, P).
recent(T) :- now(Now), const(combat_memory, M), Now - T =< M.

% ---------------------------------------------------------------------
% 敌对：子句顺序就是优先级，hostility/3 取第一个
% ---------------------------------------------------------------------

hostility(A, B, Why) :- once(hostile(A, B, Why)).

% 隐身的人（调试开关，agent/stealth.py）谁也看不见：没人跟他敌对
hostile(A, B, Why) :- A \== B, alive(A), alive(B), \+ prop(B, invisible, true), reason(A, B, Why).

reason(A, B, attacked_me(T)) :- prop(A, attacked_by, B), prop(A, attacked_at, T), recent(T).
reason(A, B, fighting(T))    :- prop(A, fighting, B), prop(A, fighting_at, T), recent(T).
% 见人就打的群体（狼群、强盗……见 groups.pl 的 attacks_on_sight）：对群体外的人，双方都是敌人
reason(A, B, faction(G)) :- direct(A, G), has(G, attacks_on_sight), \+ in_group(B, G).
reason(A, B, faction(G)) :- direct(B, G), has(G, attacks_on_sight), \+ in_group(A, G).
reason(A, B, criminal(Crime, Victim, Item)) :-
    guard(A), rel('WITNESSED', A, B, Ps),
    pv(Ps, crime, Crime), pv(Ps, victim, Victim), pv(Ps, item, Item).
% A 的群体记仇（feud：一家人、朋友结的伙），又和 B 的群体敌对
reason(A, B, war(GA, GB)) :-
    direct(A, GA), has(GA, feud), direct(B, GB), GA \== GB, stance(GA, GB, hostile).

pv(Ps, K, V) :- ( memberchk(K-V0, Ps) -> V = V0 ; V = '' ).

label(attacked_me(_), 'attacked me').
label(fighting(_), fighting).
label(faction(_), faction).
label(criminal(_, _, _), criminal).
label(war(_, _), war).

explain(attacked_me(_), A, B, T) :- format(atom(T), "~w attacked ~w recently", [B, A]).
explain(fighting(_), A, B, T) :- format(atom(T), "~w is in a fight with ~w", [A, B]).
explain(faction(G), A, B, T) :-
    ( direct(A, G) -> Who = A ; Who = B ),
    format(atom(T), "~w runs with ~w, who fight anyone outside their own on sight (~w vs ~w)", [Who, G, A, B]).
explain(criminal(Crime, Victim, Item), A, B, T) :-
    (   Victim \== '', Item \== '' -> format(atom(W), "~w (~w's ~w)", [Crime, Victim, Item])
    ;   Victim \== '' -> format(atom(W), "~w against ~w", [Crime, Victim])
    ;   W = Crime
    ),
    format(atom(T), "~w is a guard and saw ~w commit ~w", [A, B, W]).
explain(war(GA, GB), A, B, T) :- format(atom(T), "~w's ~w is hostile to ~w's ~w", [A, GA, B, GB]).

% ---------------------------------------------------------------------
% 偷窃：拿走一件还活着的别人的东西，主人也没在约定里准你拿
% ---------------------------------------------------------------------

theft(Taker, Item, Owner) :-
    owner(Item, Owner), Owner \== Taker, alive(Owner), \+ entrusted(Item, Taker).

% 「拿走」的几种做法：从地上捡（take 能力）、从箱子里取（take_out）、从尸体上搜（loot）。
% 东西归谁不看它放在哪：箱子里别人的东西照样是别人的，拿了就是偷。
:- discontiguous taking/3.
taking(take(A, I, _), A, I).
taking(take_out(A, I, _, _), A, I).
taking(loot(A, I, _, _), A, I).

% 在别人的地里采（菜地、果树有主人）：采到手的那一件算偷，东西归地的主人（ownership.pl）。准他用这块地的不算
picking(Ev, A, N) :- compound(Ev), compound_name_arity(Ev, F, _), sub_atom(F, 0, _, _, 'gather_'), arg(1, Ev, A), arg(2, Ev, N).
poached(Ev, A, I, V) :- picking(Ev, A, N), theft(A, N, V), rel('HAS_ITEM', A, I), \+ owner(I, _).

% 拿走之后：看见的人记下来（罪行 + 关系档案）、告诉做的人
after(Ev, E) :- taking(Ev, A, I), theft(A, I, V), now(T), stolen(A, I, V, T, E).
after(Ev, E) :- poached(Ev, A, I, V), now(T), stolen(A, I, V, T, E).

stolen(A, I, V, T, _{op: link, a: W, a_label: 'Person', b: A, b_label: 'Person', rel: 'WITNESSED',
                     props: _{crime: theft, victim: V, item: I, at: T}}) :-
    sees(W, A).
stolen(A, _, _, _, _{op: add_prop, entity: A, label: 'Person', prop: crimes, delta: 1}) :-
    once(sees(_, A)).
stolen(A, I, V, T, _{op: interact, a: W, b: A, kind: theft, role: Role, text: R, at: T, key: true}) :-
    sees(W, A),
    (   W == V -> Role = to_me, format(atom(R), "~w stole my ~w", [A, I])
    ;   Role = seen, format(atom(R), "saw ~w steal ~w's ~w", [A, V, I])
    ).
stolen(A, _, V, _, _{op: report, theft: true, victim: V, witnesses: Ws}) :-
    findall(W, sees(W, A), Ws).
stolen(A, _, V, _, _{op: note, text: Text}) :-
    findall(W, sees(W, A), Ws),
    (   Ws == [] -> format(atom(Text), "you stole from ~w; nobody saw", [V])
    ;   atomic_list_concat(Ws, ', ', S), format(atom(Text), "you stole from ~w; seen by ~w", [V, S])
    ).

% 拿之前：算不算偷、谁会因此翻脸
forecast(Ev, "taking it is stealing") :- taking(Ev, A, I), theft(A, I, _).
forecast(Ev, "it is not yours: picking there is stealing") :- picking(Ev, A, N), theft(A, N, _).
forecast(Ev, "you may take it (not stealing)") :- taking(Ev, A, I), owner(I, O), O \== A, \+ theft(A, I, _).
forecast(Ev, Text) :-
    taking(Ev, A, I), theft(A, I, _), sees(W, A), \+ hostile(W, A, _),
    if_done(Ev, hostility(W, A, Why)),
    explain(Why, W, A, E),
    format(atom(Text), "then ~w would turn hostile (~w)", [W, E]).
