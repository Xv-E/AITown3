:- encoding(utf8).
% =====================================================================
% homestead 包：这个包里的来往怎么算进情绪（接着 base 的 emotions.pl）。
%   多一种情绪 attraction（心动），恋爱看它（romance.pl）。
% =====================================================================

:- multifile halflife/2, weight/4, say/3.
:- discontiguous halflife/2, weight/4, say/3.

% 合得来的两个人醒着待在一起，每小时记一笔（只计数，不进流水）；amount = 1（一起歇着）/ 0.5（一起干活）
halflife(time_together, 10).    weight(time_together, with, attraction, 1).
                                say(time_together, with, "hours spent together").
weight(gift, to_me, attraction, 2).                                     % 居民之间送东西也心动一点
halflife(rival_in_love, 15).    weight(rival_in_love, to_me, resentment, 3).
                                say(rival_in_love, to_me, "won the one you had your eye on").
halflife(wedding, 10).          weight(wedding, with, fondness, 1).
                                say(wedding, with, "a wedding you celebrated").
halflife(ignored_request, 6).   weight(ignored_request, to_me, resentment, 1).
                                say(ignored_request, to_me, "let your request go unanswered").
halflife(answered_request, 10). weight(answered_request, to_me, fondness, 1).
                                weight(answered_request, to_me, trust, 0.5).
                                say(answered_request, to_me, "answered your request").
halflife(rationing, 2).         weight(rationing, to_me, resentment, 1).
                                say(rationing, to_me, "put you on rations").
halflife(rest_day, 3).          weight(rest_day, to_me, fondness, 1).
                                say(rest_day, to_me, "gave you a day of rest").
halflife(feast, 5).             weight(feast, with, fondness, 1).
                                say(feast, with, "feasted with you").
halflife(meagre_feast, 4).      weight(meagre_feast, to_me, resentment, 1).
                                say(meagre_feast, to_me, "hosted a meagre feast").
halflife(good_life, 15).        weight(good_life, to_me, fondness, 2).
                                say(good_life, to_me, "gave you a good life here").

attraction(A, B, V) :- emotion(A, B, attraction, V).
