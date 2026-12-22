:- encoding(utf8).
% 规则按问题读（agent/rulebook.py _needed）：一条子句里直接读的标签 / 关系类型，
% 要由它所在的文件、或它会用到的规则文件用 reads/1 声明——不然只问到它的时候读不到这份数据。
:- use_module(library(occurs)).

lint_use(Body, label(L)) :- sub_term(T, Body), compound(T), T = node(L, _), atom(L).
lint_use(Body, rel(R)) :-
    sub_term(T, Body), compound(T),
    ( T = rel(R, _, _) ; T = rel(R, _, _, _) ; T = rel_prop(R, _, _, _, _) ), atom(R).

% 属性：同一条子句里 node(L, X) 定了 X 是什么标签，prop(X, K, _) 读的 K 要在用得到的文件里
% 声明过（整个读 L，或部分读 L 时列了 K）
lint_use(Body, prop(L, K)) :-
    sub_term(N, Body), compound(N), N = node(L, V), atom(L), var(V),
    sub_term(P, Body), compound(P), P = prop(V2, K, _), V2 == V, atom(K).

lint_declared(Files, prop(L, K)) :-
    member(F, Files), file_reads(F, X), ( X = label(L) ; X = label(L, Ks), memberchk(K, Ks) ), !.
lint_declared(Files, label(L)) :- member(F, Files), file_reads(F, X),
    ( X = label(L) ; X = label(L, _) ), !.
lint_declared(Files, rel(R)) :- member(F, Files), file_reads(F, X),
    ( X = rel(R) ; X = rel(R, _) ), !.

% 没声明的：[文件, 子句头, 用到的]
lint_missing([F, HS, U]) :-
    current_predicate(N/A), functor(H, N, A), \+ predicate_property(user:H, imported_from(_)),
    \+ predicate_property(user:H, built_in), \+ predicate_property(user:H, foreign),
    catch(clause(H, Body, Ref), _, fail), clause_property(Ref, file(F)),
    \+ sub_atom(F, _, _, 0, 'rules_core.pl'), \+ sub_atom(F, _, _, 0, 'rules_lint.pl'),
    setof(U0, lint_use(Body, U0), Us), member(U, Us),
    rule_reach_body(Body, Reach), is_list(Reach),
    \+ lint_declared([F|Reach], U),
    term_string(H, HS).
