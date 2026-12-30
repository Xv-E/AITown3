:- encoding(utf8).
% =====================================================================
% 规则引擎核心（不含任何玩法）。玩法规则在 content/<pack>/rules/*.pl。
%
% 事实来自 Neo4j，每次查询前由引擎现读（agent/rulebook.py）：
%   g_node(Label, Id).              节点（Id = name 属性）
%   g_prop(Id, Key, Value).         节点属性（字符串 → 原子，布尔 → true/false）
%   g_rel(Type, A, B, Props).       有向边；Props = [Key-Value, ...]
%   g_now(T).                       模拟时钟
%   g_tick(Prev, Now).              时间钩子：上一次和这一次（只在问 tick/1 时给）
%   sees(W, P)                      W 看得见 P：规则问到时才回头问引擎的感知（P 要已知）；
%                                   给了 g_sees(W, P) 事实就只用这些（测试 / 调用方指定）
%   busy_since(P, T).               问 react/2 时：P 从 T 起正在做一件事
%   g_day_length(L). g_day_start(H). 一个游戏日有几模拟秒、sim_time = 0 是几点（day_length/1、day/2、hour/1 用）
%   g_day_part(Name, From, Until).  时段从几点到几点（agent/dayparts.py 的表；From > Until 是跨午夜；in_part/1 用）
% 读哪些标签 / 关系由规则声明：reads(label('Person')). reads(rel('REGARD')). reads(rel('KNOWS', 'Fact')).（只要指向 Fact 的）
%
% 规则应通过下面这些谓词读图——它们会叠加「假设」（推演时）：
%   node(L, Id)  prop(Id, K, V)  rel(T, A, B)  rel(T, A, B, Props)  rel_prop(T, A, B, K, V)
%   now(T)  assumed(Effect)  assumed_op(Op, Effect)
%   memo(Key, Value, Goal)   算过就记住（同一份事实上），如群体的特性列表
%
% 内容包提供（都可以分散在多个包里）：
%   reads/1                            要读的标签 / 关系
%   after(Event, Effect)               事件发生后的效果；Effect 是和动作 JSON 一样的 op（SWI dict）
%   tick(Effect)                       时间过去后的效果（回落、回血……）；用 every(Period) 限定多久一次
%   tick_period(Period)                tick/1 用到的周期：引擎只在跨过某个周期时才问（不声明就每拍都问）
%   tick_phase(Order, Phase) + tick(Phase, Effect)
%                                      分步的时间效果：先 tick/1，再按 Order 逐步问，每步之前重读世界
%                                      （后一步要看到前一步的结果时用，如先结盟、再算联盟成员）
%   forecast(Event, Text)              做之前提示会怎样
%   react(Me, Choice)                  NPC 要不要丢下手上的事马上行动（打、逃……）；Choice 是 dict：
%                                      goal / target / why / text / source / plan（[[能力名, [参数...]], ...]）
%   label/2  explain/4                 原因的标签 / 一句话解释（引擎原样转给提示词与界面）
%   want(Me, Goal)                     NPC 想做的事（比 react 缓，和日程一起排）；Goal 是 dict：
%                                      goal / target / reason / priority / source
%   context(Me, Text)                  给 Me 的提示词加一行（处境）
%   context(Me, Other, Text)           Me 面对 Other 时提示词加一行（关系、身份）
%   keeps(Me, Item)                    Me 手上这件东西还有用（种子、要用的料……）：不当随手礼物送人
%   panel(Viewer, Name, Card)          界面上的一块面板（dict，原样交给客户端），如 economy
%   const(Name, Value)                 引擎在别处也要用的常量
%
% 效果里引擎认得的 op 除了动作 JSON 那些，还有：
%   note（告诉做的人）  report（并进返回值）  announce（进新闻）  remember（写进某人记忆）
%   extend（交给 Python 注册的同名扩展，如让 LLM 写一段故事；扩展可以再返回效果）
% 事件 = 能力名（没有就用动作名）+ 动作参数（按声明顺序），如 take('Ash', 'Berry1', 'Grove')。
% =====================================================================

:- use_module(library(http/json)).
:- use_module(library(apply)).
:- use_module(library(lists)).
:- use_module(library(occurs)).

:- dynamic g_node/2, g_prop/3, g_rel/4, g_now/1, g_tick/2, g_sees/2, g_day_length/1, g_day_start/1, g_day_part/3, busy_since/2, hyp/1, memo_/2.
:- multifile deal_ok/5, cannot_contract/4, plan_contract/4, deal_patience/2, reads/1, after/2, tick/1, tick/2, tick_phase/2, tick_period/1, forecast/2, react/2, want/2, chore/2, context/2, context/3, keeps/2, panel/3, label/2, explain/4, const/2.
:- dynamic deal_ok/5, cannot_contract/4, plan_contract/4, deal_patience/2, reads/1, after/2, tick/1, tick/2, tick_phase/2, tick_period/1, forecast/2, react/2, want/2, chore/2, context/2, context/3, keeps/2, panel/3, label/2, explain/4, const/2.
:- discontiguous deal_ok/5, cannot_contract/4, plan_contract/4, deal_patience/2, reads/1, after/2, tick/1, tick/2, tick_phase/2, tick_period/1, forecast/2, react/2, want/2, chore/2, context/2, context/3, keeps/2, panel/3, label/2, explain/4, const/2.

load_facts(Facts) :-
    retractall(g_node(_, _)), retractall(g_prop(_, _, _)), retractall(g_rel(_, _, _, _)),
    retractall(g_now(_)), retractall(g_tick(_, _)), retractall(g_sees(_, _)), retractall(g_day_length(_)), retractall(g_day_start(_)), retractall(g_day_part(_, _, _)), retractall(busy_since(_, _)),
    retractall(hyp(_)), retractall(memo_(_, _)),
    forall(member(F, Facts), assertz(F)).

% 分份换事实（agent/prolog_engine.py solve_parts）：撤掉 / 加上几份；事实一变，推演的假设和记住的结果都清掉
retract_facts(Facts) :-
    forall(member(F, Facts), ignore(retract(F))),
    retractall(hyp(_)), retractall(memo_(_, _)).
assert_facts(Facts) :-
    forall(member(F, Facts), assertz(F)),
    retractall(hyp(_)), retractall(memo_(_, _)).

% ---------------------------------------------------------------------
% 读图（叠加假设）。假设 = 一组 op（SWI dict）：link / set_prop / add_prop 由这里叠加，
% 包自己约定的 op（如 feel）由包的规则通过 assumed_op/2 读。
% ---------------------------------------------------------------------

node(L, Id) :- g_node(L, Id).

prop(Id, K, V) :-
    base_prop(Id, K, V0),
    (   number(V0)
    ->  aggregate_all(sum(D), (assumed_op(add_prop, E), get_dict(entity, E, Id), get_dict(prop, E, K),
                               get_dict(delta, E, D)), Extra),
        V is V0 + Extra
    ;   V = V0
    ).

base_prop(Id, K, V) :-
    assumed_op(set_prop, E), get_dict(entity, E, Id), get_dict(prop, E, K), get_dict(value, E, V).
base_prop(Id, K, V) :-
    g_prop(Id, K, V), \+ assumed_set(Id, K).
base_prop(Id, K, 0) :-
    assumed_op(add_prop, E), get_dict(entity, E, Id), get_dict(prop, E, K),
    \+ g_prop(Id, K, _), \+ assumed_set(Id, K).

assumed_set(Id, K) :- assumed_op(set_prop, E), get_dict(entity, E, Id), get_dict(prop, E, K).

rel(T, A, B) :- rel(T, A, B, _).
rel(T, A, B, Props) :- g_rel(T, A, B, Props).
rel(T, A, B, Props) :-
    assumed_op(link, E), get_dict(rel, E, T), get_dict(a, E, A), get_dict(b, E, B),
    ( get_dict(props, E, D) -> dict_pairs(D, _, Props) ; Props = [] ).

rel_prop(T, A, B, K, V) :- rel(T, A, B, Props), memberchk(K-V, Props).

% 一个物品节点算几件：成叠的（钞票，count = 几张，agent/stacks.py）按 count，别的 1 件
item_units(I, N) :- ( prop(I, count, N0), number(N0) -> N is integer(N0) ; N = 1 ).

now(T) :- g_now(T), !.
now(0).

sees(W, P) :- g_sees(_, _), !, g_sees(W, P).
sees(W, P) :- nonvar(P), catch(py_call(sees, P, L), _, fail), member(W, L).

% 一个游戏日的长度（模拟秒）；T 时刻是第几天（从 0 起，午夜换天，同 routine.day_index 减 1）
day_length(L) :- g_day_length(L), !.
day_length(300.0).
day(T, D) :- day_length(L), day_start(S), D is floor((T / L * 24 + S) / 24).
day_start(S) :- ( g_day_start(S0) -> S = S0 ; S = 6.0 ).
% 现在几点（0 ≤ H < 24，可带小数）
hour(H) :- now(T), day_length(L), day_start(S), H0 is T / L * 24 + S, H is H0 - 24 * floor(H0 / 24).
% 现在是不是这个时段（night、morning…；时段会重叠，不给名字就逐个列出）
in_part(Name) :- hour(H), g_day_part(Name, A, B), ( A =< B -> H >= A, H < B ; ( H >= A -> true ; H < B ) ).

% 可复现的「概率 P 发生」：同一时刻、同一个 Key 每次结果一样（存档重跑也一样）
chance(Key, P) :- now(T), term_hash(k(Key, T), H), X is (H mod 100000) / 100000.0, X < P.

% 这一拍跨过了周期 P 的边界（每 P 模拟秒一次；跳时间也只算一次）
every(P) :- g_tick(Prev, Now), floor(Now / P) > floor(Prev / P).

% 同一份事实上算过一次就记住（事实一换就清掉；推演时不记）：memo(Key, Value, Goal)
memo(_, Value, Goal) :- hyp(_), !, once(Goal), ground(Value).
memo(Key, Value, _) :- memo_(Key, V), !, Value = V.
memo(Key, Value, Goal) :- once(Goal), assertz(memo_(Key, Value)).

assumed(E) :- hyp(E).
assumed_op(Op, E) :- hyp(E), is_dict(E), get_dict(op, E, Op).

% 临时加上一组效果，证明 Goal，再撤掉
assuming(Effects, Goal) :-
    setup_call_cleanup(
        forall(member(E, Effects), assertz(hyp(E))),
        once(Goal),
        forall(member(E, Effects), retract(hyp(E)))).

% 如果事件发生了，Goal 会成立吗
if_done(Event, Goal) :-
    findall(E, after(Event, E), Effects),
    assuming(Effects, Goal).

% ---------------------------------------------------------------------
% 给引擎的出口：结果一律转成 JSON
% ---------------------------------------------------------------------

answers_json(Template, Goal, Json) :-
    findall(Template, Goal, L),
    maplist(to_json, L, J),
    with_output_to(string(Json), json_write_dict(current_output, J, [width(0)])).

to_json(X, X) :- ( number(X) ; string(X) ), !.
to_json(X, X) :- atom(X), !.
to_json(X, J) :- is_dict(X), !, dict_pairs(X, T, Ps), maplist(pair_json, Ps, Js), dict_pairs(J, T, Js).
to_json(X, J) :- is_list(X), !, maplist(to_json, X, J).
to_json(K-V, [KJ, VJ]) :- !, to_json(K, KJ), to_json(V, VJ).
to_json(X, _{functor: F, args: J}) :- compound(X), !, X =.. [F|As], maplist(to_json, As, J).
to_json(X, S) :- term_string(X, S).

pair_json(K-V, K-J) :- to_json(V, J).

% ---------------------------------------------------------------------
% 一个问题会用到哪些规则文件（agent/rulebook.py：只读这些文件 reads/1 声明的那几种数据）。
% 从目标出发沿子句体走一遍：遇到内容包 / 核心里定义的谓词就记下子句所在的文件、接着走它的子句体
% （子句头和这次的调用合一：tick(market, E) 只走 market 那几条）；库里的元谓词按声明走它的目标参数。
% 走不清楚的（调用一个变量、太深）答 all(为什么)：照旧读全部声明。
% ---------------------------------------------------------------------
:- dynamic reach_seen/1, reach_file/1, reach_all/1, reach_n/1, reach_use/1.

% 问题自己直接读图（rel('KNOWS', 'Ada', F)）：没有哪个文件替它声明，读全部
rule_reach(Goal, all(direct)) :- reads_graph(Goal), !.
rule_reach(Goal, Out) :- rule_reach_body(Goal, Out).

% 只沿规则走（检查每个文件声明全不全时用：test/rules_lint.pl）
rule_reach_body(Goal, Out) :-
    retractall(reach_seen(_)), retractall(reach_file(_)), retractall(reach_all(_)), retractall(reach_use(_)),
    retractall(reach_n(_)), assertz(reach_n(0)),
    catch(reach_walk(Goal), E, (assertz(reach_all(E)))),
    (   reach_all(Why) -> Out = all(Why)
    ;   findall(F, reach_file(F), Fs), sort(Fs, Out)
    ).

% 一个规则文件里写的 reads/1（直接读文件：同样的事实写在好几个文件里时，重新加载后
% clause_property 只记得其中一个文件）
file_reads(F, X) :-
    setup_call_cleanup(open(F, read, S, [encoding(utf8)]), file_reads_(S, Xs), close(S)),
    member(X, Xs).
file_reads_(S, Xs) :-
    read_term(S, T, [syntax_errors(quiet)]),
    (   T == end_of_file -> Xs = []
    ;   T = reads(X) -> Xs = [X|Rest], file_reads_(S, Rest)
    ;   file_reads_(S, Xs)
    ).

reads_graph(Goal) :-
    sub_term(T, Goal), compound(T), functor(T, N, A),
    memberchk(N/A, [node/2, prop/3, base_prop/3, rel/3, rel/4, rel_prop/5, g_node/2, g_prop/3, g_rel/4]), !.

reach_walk(G) :- var(G), !, assertz(reach_all(var)).
reach_walk(_:G) :- !, reach_walk(G).
reach_walk((A, B)) :- !, reach_walk(A), reach_walk(B).
reach_walk((A ; B)) :- !, reach_walk(A), reach_walk(B).
reach_walk((A -> B)) :- !, reach_walk(A), reach_walk(B).
reach_walk((A *-> B)) :- !, reach_walk(A), reach_walk(B).
reach_walk(\+ A) :- !, reach_walk(A).
reach_walk(G) :- \+ callable(G), !.
reach_walk(G) :- user_rule(G), !, reach_rule(G).
reach_walk(G) :- predicate_property(G, meta_predicate(Spec)), !,
    G =.. [_|As], Spec =.. [_|Ss], maplist(reach_meta, Ss, As).
reach_walk(_).

reach_meta(S, A) :- integer(S), !, ( var(A) -> assertz(reach_all(var)) ; extend(A, S, G), reach_walk(G) ).
reach_meta(^, A) :- !, strip_carets(A, G), reach_walk(G).
reach_meta(_, _).
strip_carets(G, G) :- var(G), !.
strip_carets(_^G0, G) :- !, strip_carets(G0, G).
strip_carets(G, G).
extend(G, 0, G) :- !.
extend(M:G, N, M:G2) :- !, extend(G, N, G2).
extend(G, N, G2) :- length(Extra, N), G =.. L0, append(L0, Extra, L), G2 =.. L.

% 内容包 / 核心里定义的谓词（不是系统、库里的）
user_rule(G) :- predicate_property(user:G, defined), \+ predicate_property(user:G, imported_from(_)),
    \+ predicate_property(user:G, built_in), \+ predicate_property(user:G, foreign).

reach_rule(G) :-
    copy_term(G, Key0), numbervars(Key0, 0, _), Key = Key0,
    (   reach_seen(Key) -> true
    ;   assertz(reach_seen(Key)),
        retract(reach_n(N)), N1 is N + 1, assertz(reach_n(N1)),
        ( N1 > 20000 -> throw(too_deep) ; true ),
        forall(catch(clause(G, Body, Ref), E, (assertz(reach_all(E)), fail)),
               ( ( clause_property(Ref, file(F)) -> ( reach_file(F) -> true ; assertz(reach_file(F)) ),
                                                    reach_note(Body, F) ; true ),
                 reach_walk(Body) ))
    ).

% 子句体里直接读图用到的：标签、关系类型、属性名（写死的）；写成变量的记下文件：照那个文件的声明读
reach_note(Body, F) :-
    forall(( sub_term(T, Body), compound(T), reach_reads(T, U) ),
           ( U = any -> reach_add(file(F)) ; reach_add(U) )).
reach_reads(node(L, _), U) :- ( atom(L) -> U = label(L) ; U = any ).
reach_reads(rel(T, _, _), U) :- ( atom(T) -> U = rel(T) ; U = any ).
reach_reads(rel(T, _, _, _), U) :- ( atom(T) -> U = rel(T) ; U = any ).
reach_reads(rel_prop(T, _, _, K, _), U) :- ( atom(T) -> member(U, [rel(T), key(K)]) ; U = any ).
reach_reads(prop(_, K, _), U) :- ( atom(K) -> U = key(K) ; U = any ).
reach_add(U) :- ( reach_use(U) -> true ; assertz(reach_use(U)) ).

% 一个问题直接读到的：needs(标签, 关系类型, 属性名, 要照声明读的文件)；说不清答 all(为什么)
rule_needs(Goal, Out) :-
    rule_reach(Goal, R),
    (   R = all(Why) -> Out = all(Why)
    ;   findall(L, reach_use(label(L)), Ls0), sort(Ls0, Ls),
        findall(T, reach_use(rel(T)), Ts0), sort(Ts0, Ts),
        findall(K, ( reach_use(key(K)), atom(K) ), Ks0), sort(Ks0, Ks),
        findall(F, reach_use(file(F)), Fs0), sort(Fs0, Fs),
        Out = needs(Ls, Ts, Ks, Fs)
    ).
