:- encoding(utf8).
% =====================================================================
% homestead 包：日历、季节和天气。
%
% 一年四季，每季 season_days 天（第 0 天是春天的第一天，早上 6 点）。
% 每天的天气由季节的概率表决定，可复现（同一天每次都一样）：weather_odds/2 是数据，加一种天气写一行。
% 天气的效果都是特性（weather_trait/2），别的规则只问特性：
%   waters        地自己湿了（不用浇水）
%   harsh         在外面干活更累（户外每小时疲劳 +2），暴雨里户外的活停下
%   storm         户外的活停下
%   cold          夜里要烧柴取暖（没柴睡不好）；不耐寒的苗会冻坏
%   frost         地冻住了：庄稼不长
%   heat          户外每小时疲劳 +1，地干得快（不浇水一天就枯）
% 每天早上（6 点）把新的一天、季节变化写进新闻。
% 冬夜取暖：冷天的晚上 22 点，家里烧 1 份柴（储物处里 item_kind = firewood），记在据点的 warm_day 上；
%   没柴：那一夜睡在屋里的人每小时少恢复 3 点、心情变差。
% =====================================================================

:- discontiguous tick/2, context/2, panel/3.
:- multifile weather_odds/2, weather_trait/2, season_text/2.

const(season_days, 7).
const(cold_night_rest_loss, 3).

seasons([spring, summer, autumn, winter]).

weather_odds(spring, [fair-0.45, rain-0.35, storm-0.1, fog-0.1]).
weather_odds(summer, [fair-0.5, heat-0.3, rain-0.12, storm-0.08]).
weather_odds(autumn, [fair-0.4, rain-0.35, fog-0.15, storm-0.1]).
weather_odds(winter, [snow-0.35, frost-0.35, fair-0.2, storm-0.1]).

weather_trait(rain, waters).
weather_trait(storm, waters).
weather_trait(storm, storm).
weather_trait(storm, harsh).
weather_trait(snow, cold).
weather_trait(snow, frost).
weather_trait(snow, harsh).
weather_trait(frost, cold).
weather_trait(frost, frost).
weather_trait(heat, heat).

weather_text(fair, "clear skies").
weather_text(rain, "steady rain").
weather_text(storm, "a howling storm").
weather_text(fog, "thick fog").
weather_text(heat, "baking heat").
weather_text(snow, "falling snow").
weather_text(frost, "a hard frost").

season_text(spring, "Spring has come: time to sow.").
season_text(summer, "Summer: long days, thirsty fields.").
season_text(autumn, "Autumn: bring the harvest in before the cold.").
season_text(winter, "Winter: the ground is frozen; keep the fires going.").

tick_phase(40, calendar).

reads(label('Faction', [warm_day])).

% ---------------------------------------------------------------------
% 日历
% ---------------------------------------------------------------------

today(D) :- now(T), day(T, D).

season_of_day(D, S) :- const(season_days, N), seasons(Ss), length(Ss, K), I is (D // N) mod K, nth0(I, Ss, S).
season(S) :- today(D), season_of_day(D, S).
day_of_season(D, K) :- const(season_days, N), K is D mod N + 1.
year_of_day(D, Y) :- const(season_days, N), seasons(Ss), length(Ss, K), Y is D // (N * K) + 1.
last_day_of_season(D) :- const(season_days, N), D mod N =:= N - 1.

weather_on(D, W) :-
    season_of_day(D, S), weather_odds(S, Odds),
    term_hash(weather(D), H), X is (H mod 10000) / 10000.0,
    pick_by_odds(Odds, X, W).
weather(W) :- today(D), weather_on(D, W).

pick_by_odds([W-_], _, W) :- !.
pick_by_odds([W-P|_], X, W) :- X < P, !.
pick_by_odds([_-P|Rest], X, W) :- X1 is X - P, pick_by_odds(Rest, X1, W).

weather_is(T) :- weather(W), weather_trait(W, T).
weather_was(D, T) :- weather_on(D, W), weather_trait(W, T).

% 某一点钟这一拍刚过：crossed_hour(22)
crossed_hour(H) :-
    g_tick(Prev, Now), day_length(L), ( g_day_start(S) -> true ; S = 6.0 ),
    Off is ((H - S) - 24 * floor((H - S) / 24)) / 24 * L,
    floor((Now - Off) / L) > floor((Prev - Off) / L).
new_day :- day_length(L), every(L).

outdoors(P) :- location(P, L), \+ indoor(L).

% ---------------------------------------------------------------------
% 每天早上：新闻
% ---------------------------------------------------------------------

tick(calendar, _{op: announce, text: Text, source: calendar}) :-
    new_day, today(D), season(S), weather(W), weather_text(W, WT), day_of_season(D, K), year_of_day(D, Y),
    (   K =:= 1, season_text(S, ST)
    ->  format(atom(Text), "Day ~w of ~w, year ~w. ~w Today: ~w.", [K, S, Y, ST, WT])
    ;   format(atom(Text), "Day ~w of ~w, year ~w. Today: ~w.", [K, S, Y, WT])
    ).

% ---------------------------------------------------------------------
% 天气对人的影响（和需求同一步：needs）
% ---------------------------------------------------------------------

tick(needs, _{op: add_prop, entity: P, label: 'Person', prop: fatigue, delta: D, max: 100}) :-
    every_hour, has_needs(P), \+ asleep(P), outdoors(P),
    ( weather_is(harsh) -> D = 2 ; weather_is(heat) -> D = 1 ).
tick(needs, _{op: set_state, entity: P, state: null}) :-              % 暴风雨：户外的活停下
    every_hour, weather_is(storm), has_needs(P), outdoors(P), ( in_state(P, working) ; in_state(P, at_leisure) ).
tick(needs, E) :-                                                     % 冷夜没柴：睡不暖
    every_hour, night, weather_is(cold), has_needs(P), asleep(P), household(P, G),
    location(P, L), indoor(L), \+ warm_tonight(G),
    const(cold_night_rest_loss, X),
    ( E = _{op: add_prop, entity: P, label: 'Person', prop: fatigue, delta: X, max: 100}
    ; E = _{op: set_prop, entity: P, label: 'Person', prop: mood, value: cold} ).

% 一个游戏日从早上 6 点算起，所以 22 点到第二天 6 点都算同一天
warm_tonight(G) :- prop(G, warm_day, W), today(D), W =:= D.

% 22 点：冷天烧柴
tick(calendar, E) :-
    crossed_hour(22), weather_is(cold), group(G), has(G, household),
    today(D),
    (   stockpile_of(G, _, L), node('Item', F), prop(F, item_kind, firewood), rel('LOCATED_AT', F, L)
    ->  ( E = _{op: delete_entity, entity: F, label: 'Item'}
        ; E = _{op: set_prop, entity: G, label: 'Faction', prop: warm_day, value: D} )
    ;   format(atom(T), "No firewood at ~w: a cold night ahead.", [G]),
        E = _{op: announce, text: T, source: calendar}
    ).

% ---------------------------------------------------------------------
% 提示词、日历面板
% ---------------------------------------------------------------------

context(P, T) :-
    has_needs(P), today(D), season(S), weather(W), weather_text(W, WT), day_of_season(D, K),
    format(atom(T), "It is day ~w of ~w; the weather today: ~w.", [K, S, WT]).
context(P, "It is bitterly cold and there is no firewood for tonight.") :-
    has_needs(P), weather_is(cold), household(P, G), \+ warm_tonight(G), hour(H), H >= 17.

panel(_, calendar, _{day: K, season: S, year: Y, weather: W, text: WT, upcoming: Up}) :-
    today(D), season(S), weather(W), weather_text(W, WT), day_of_season(D, K), year_of_day(D, Y),
    findall(_{day: K1, season: S1, weather: W1},
            ( between(1, 3, I), D1 is D + I, weather_on(D1, W1), season_of_day(D1, S1), day_of_season(D1, K1) ), Up).
