:- encoding(utf8).
% =====================================================================
% homestead 包：委托板（居民的请求）。
%
% 每天早上，居民看家里缺什么、自己缺什么，往委托板上贴请求（:Request 节点）：
%   who      谁求的      wants   要哪类东西（request_kind/3 的名字）  count / got   要几件 / 已经有了几件
%   posted   哪天贴的    due     哪天之前    state   open / done / failed    why   为什么
% 什么时候会求什么是数据（need/4，加一种写一条规则）；每人同时最多一条，同一类东西家里同时最多一条。
% 完成：把东西交给求的人（give），家里用的东西（store: true）也可以直接放在储物处那块地（drop）；
%   家里的东西之后自己补够了，也算解决（没人领功）。
% 领功的人：求的人好感 +3、在家里的忠诚 +1、领功的人 renown +1（名望多了能多立政令，见 policies.pl）。
% 过期没完成：求的人对当家人好感 −2、忠诚 −0.5。
% 委托板：panel(_, board, Rows)；剧情素材：plea/1。
% =====================================================================

:- discontiguous tick/2, after/2, context/2, context/3, panel/3, plea/1.
:- multifile need/4, request_kind/3.

% 请求的类别：名字、算数的 item_kind、选项（store: 放进储物处）
request_kind(food,     [food, meal, cooked], _{store: true}).
request_kind(firewood, [firewood],           _{store: true}).
request_kind(seed,     [seed],               _{store: true}).
request_kind(medicine, [potion],             _{}).
request_kind(trinket,  [trinket],            _{}).

const(request_days, 3).
const(request_gratitude, 3).     % 关系档案里 answered_request 的分量
const(request_snub, 2).          % 关系档案里 ignored_request 的分量

tick_phase(80, requests).

reads(label('Request')).

% ---------------------------------------------------------------------
% 什么时候求什么：need(Who, Kind, Count, Why)
% ---------------------------------------------------------------------

need(Who, food, 3, "The stockpile is running low on food") :-
    household(Who, G), residents(G, Rs), length(Rs, N), store_count(G, food, Have), Have < N.
need(Who, firewood, 3, "Winter is coming and the woodpile is thin") :-
    household(Who, G), season(S), memberchk(S, [autumn, winter]), store_count(G, firewood, Have), Have < 3.
need(Who, seed, 2, "There is tilled ground but nothing to sow") :-
    task(Who, work, _, J), tends(J), stockpile(Who, _, SL), \+ stock_seed(SL, _, _),
    once(( plot(P), stage(P, tilled) )).
need(Who, medicine, 1, "Hurt and not healing") :-
    household(Who, _), prop(Who, hp, HP), number(HP), max_hp(Who, M), HP < M * 0.6.
need(Who, trinket, 1, "Feeling low; a small kindness would help") :-
    household(Who, _), prop(Who, mood, Md), memberchk(Md, [miserable, cold, heartbroken, restless, lonely]).

residents(G, Rs) :- findall(P, (direct(P, G), has_needs(P)), Rs0), sort(Rs0, Rs).
store_count(G, Kind, N) :-
    request_kind(Kind, Ks, _),
    ( stockpile_of(G, _, L) -> true ; L = '' ),
    aggregate_all(count, ( node('Item', I), rel('LOCATED_AT', I, L), \+ rel('HAS_ITEM', _, I),
                           prop(I, item_kind, K), memberchk(K, Ks) ), N).

request(R) :- node('Request', R).
open_request(R, Who, Kind) :- request(R), prop(R, state, open), prop(R, who, Who), prop(R, wants, Kind).
rnum(R, K, V) :- ( prop(R, K, V0), number(V0) -> V = V0 ; V = 0 ).

kind_of_item(I, Kind) :- prop(I, item_kind, K), request_kind(Kind, Ks, _), memberchk(K, Ks), !.

keeper(Who, K) :- household(Who, G), leader_of(G, K), K \== Who.

% ---------------------------------------------------------------------
% 每天早上：贴新请求、过期、自己解决了
% ---------------------------------------------------------------------

tick(requests, E) :-
    new_day, today(D), new_requests(Pairs), member(Who-(Kind-Count-Why), Pairs),
    const(request_days, Days), Due is D + Days,
    format(atom(R), "Request-~w-~w-~w", [Who, Kind, D]),
    format(atom(T), "~w posts a request: ~w ~w (~w).", [Who, Count, Kind, Why]),
    (   E = _{op: merge_node, label: 'Request', name: R,
              props: _{who: Who, wants: Kind, count: Count, got: 0, posted: D, due: Due, state: open, why: Why}}
    ;   E = _{op: announce, text: T, source: requests}
    ).

% 依次给每类需要挑一个还没有请求在身的人（最饿 / 名字靠前的先）
new_requests(Pairs) :-
    findall(Kind, request_kind(Kind, _, _), Kinds),
    findall(W, open_request(_, W, _), Busy0),
    pick_askers(Kinds, Busy0, Pairs).

pick_askers([], _, []).
pick_askers([Kind|Ks], Busy, Pairs) :-
    (   \+ open_request(_, _, Kind),
        findall(H-W-C-Y, ( has_needs(W), \+ player(W), \+ memberchk(W, Busy), need(W, Kind, C, Y), hunger(W, H0), H is -H0 ), L),
        msort(L, [_-Who-Count-Why|_])
    ->  Pairs = [Who-(Kind-Count-Why)|More], pick_askers(Ks, [Who|Busy], More)
    ;   pick_askers(Ks, Busy, Pairs)
    ).

tick(requests, E) :-                                   % 过期
    new_day, today(D), open_request(R, Who, Kind), rnum(R, due, Due), D > Due,
    format(atom(T), "~w's request for ~w went unanswered.", [Who, Kind]),
    (   E = _{op: set_prop, entity: R, label: 'Request', prop: state, value: failed}
    ;   keeper(Who, K), const(request_snub, X), now(Now), format(atom(Why), "nobody answered my request for ~w", [Kind]),
        E = _{op: interact, a: Who, b: K, kind: ignored_request, role: to_me, text: Why, amount: X, at: Now}
    ;   household(Who, G), E = _{op: add_rel_prop, a: Who, a_label: 'Person', b: G, b_label: 'Faction',
                                  rel: 'MEMBER_OF', prop: loyalty, delta: -0.5, min: 0, max: 10}
    ;   E = _{op: remember, who: Who, text: T, type: request}
    ).

tick(requests, E) :-                                   % 家里自己补够了
    new_day, open_request(R, Who, Kind), request_kind(Kind, _, O), get_dict(store, O, true),
    \+ need(Who, Kind, _, _),
    format(atom(T), "~w no longer needs ~w.", [Who, Kind]),
    ( E = _{op: set_prop, entity: R, label: 'Request', prop: state, value: done}
    ; E = _{op: remember, who: Who, text: T, type: request} ).

% ---------------------------------------------------------------------
% 交东西：给求的人，或者放到储物处
% ---------------------------------------------------------------------

after(give(G, I, Who, _), E) :-
    open_request(R, Who, Kind), kind_of_item(I, Kind),
    credit(R, Who, Kind, G, E0),
    (   E = E0
    ;   request_kind(Kind, _, O), get_dict(store, O, true), stockpile(Who, _, SL),
        (   E = _{op: relocate, entity: I, label: 'Item', to: SL}
        ;   E = _{op: unlink, a: Who, a_label: 'Person', b: I, b_label: 'Item', rel: 'OWNS'} )
    ).

after(drop(G, I, L), E) :-
    kind_of_item(I, Kind), request_kind(Kind, _, O), get_dict(store, O, true),
    open_request(R, Who, Kind), stockpile(Who, _, L),
    (   credit(R, Who, Kind, G, E)
    ;   E = _{op: unlink, a: G, a_label: 'Person', b: I, b_label: 'Item', rel: 'OWNS'} ).

credit(R, Who, Kind, G, E) :-
    rnum(R, got, Got0), rnum(R, count, N), Got is Got0 + 1,
    (   Got < N
    ->  format(atom(T), "~w's request: ~w/~w ~w.", [Who, Got, N, Kind]),
        ( E = _{op: set_prop, entity: R, label: 'Request', prop: got, value: Got} ; E = _{op: note, text: T} )
    ;   fulfilled(R, Who, Kind, G, E)
    ).

fulfilled(R, Who, Kind, G, E) :-
    now(Now), const(request_gratitude, X),
    format(atom(T), "~w brought ~w what they asked for (~w).", [G, Who, Kind]),
    format(atom(M), "~w came through with the ~w I asked for.", [G, Kind]),
    rnum(R, count, N),
    (   E = _{op: set_prop, entity: R, label: 'Request', prop: got, value: N}
    ;   E = _{op: set_prop, entity: R, label: 'Request', prop: state, value: done}
    ;   E = _{op: set_prop, entity: R, label: 'Request', prop: helper, value: G}
    ;   G \== Who, E = _{op: interact, a: Who, b: G, kind: answered_request, role: to_me, text: M, amount: X, at: Now}
    ;   household(Who, H), E = _{op: add_rel_prop, a: Who, a_label: 'Person', b: H, b_label: 'Faction',
                                  rel: 'MEMBER_OF', prop: loyalty, delta: 1, min: 0, max: 10}
    ;   E = _{op: add_prop, entity: G, label: 'Person', prop: renown, delta: 1}
    ;   E = _{op: remember, who: Who, text: M, type: request}
    ;   E = _{op: announce, text: T, source: requests}
    ;   E = _{op: note, text: T}
    ).

% ---------------------------------------------------------------------
% 提示词、委托板、剧情素材
% ---------------------------------------------------------------------

context(Who, T) :-
    open_request(R, Who, Kind), rnum(R, count, N), rnum(R, got, Got), rnum(R, due, Due), today(D), Left is Due - D,
    format(atom(T), "You have asked for ~w ~w (~w so far); you hope for it within ~w day(s).", [N, Kind, Got, Left]).
context(Who, Other, T) :-
    open_request(R, Who, Kind), ( player(Other) ; keeper(Who, Other) ), rnum(R, count, N), rnum(R, got, Got),
    prop(R, why, Why), Need is N - Got,
    format(atom(T), "You still need ~w ~w (~w) and hope ~w can help.", [Need, Kind, Why, Other]).

panel(_, board, Rows) :-
    findall(_{request: R, who: Who, wants: Kind, count: N, got: Got, due: Due, why: Why, state: open},
            ( open_request(R, Who, Kind), rnum(R, count, N), rnum(R, got, Got), rnum(R, due, Due), prop(R, why, Why) ),
            Rows0),
    sort(due, @=<, Rows0, Rows).

plea(_{who: Who, need: Kind, severity: Sev, title: Title, why: Why, arc: Arc, stakes: Stakes, note: Note,
       people: [Who], reward: "Gratitude, and a better standing in the household"}) :-
    open_request(R, Who, Kind), prop(R, why, Why), rnum(R, count, N), rnum(R, got, Got), rnum(R, due, Due),
    today(D), Sev is 1 + max(0, 2 - (Due - D)) * 0.5,
    format(atom(Title), "~w needs ~w", [Who, Kind]),
    format(atom(Arc), "~w has asked around for ~w; time is running out.", [Who, Kind]),
    format(atom(Stakes), "~w will feel let down by the household", [Who]),
    format(atom(Note), "~w/~w ~w brought so far.", [Got, N, Kind]).
