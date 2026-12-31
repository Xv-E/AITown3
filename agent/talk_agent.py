"""规则定内容、大模型来说：voice 那一档的对话（decision_mode.GUIDED）。

规则先推出这次见面说什么（talk_tags.compose / decide、player_talk.reply）：问什么、答什么、答不答应、要多少钱。
这里把它当提示词的主要内容，一人一句地请大模型说出来：说之前可以用工具查（npc_tools，只查不动手——东西和钱
怎么过手由规则成交），再带上口吻、心情、跟对方的过往和查到的细节。
世界里记下的只看标签（talk_tags.apply），所以说得再活，事实和约定也不会走样。

每句都核对（problems）：该说的名字、数目一个不能少；多出来的得是查到过、听到过的。不行就说明原因重说一次，
还不行就退回只换说法（talk_tags.translate）。只是打个招呼、没听懂的，没有非说不可的内容，由他自然地聊。
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

TURNS = 4                          # 一次见面头几句这样说；再往后的一起换说法，免得聊太久
IDLE = ("greet", "unclear")        # 没有要紧内容的标签
Line = Dict[str, str]


def _turns(msgs: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """同一个人接连几条是一句（和 talk_tags.render 一样分）。"""
    out: List[List[Dict[str, Any]]] = []
    for m in msgs:
        if out and out[-1][0]["by"] == m["by"]:
            out[-1].append(m)
        else:
            out.append([m])
    return out


def problems(content: str, said: str, names: List[str], gloss: Dict[str, str], ground: str, *, idle: bool = False,
             me: str = "", other: str = "", time: str = "", same_time: Any = None,
             other_time: Any = None) -> str:
    """说出来的这句哪里不对；没有就是 ""。说自己、说对方可以用「我」「你」，不用点名。
    time：content 里说时间的那截（"by Day 1 16:00"）；换个说法（「下午4点前」）由 same_time(said) 认：
    是同一个时间就返回说它用得上的那些数字，不是返回 None。other_time(said)：另外说出的一个对不上的钟点，没有是 ""。"""
    from talk_tags import mentions

    def numbers(text: str) -> set:
        return set(re.findall(r"\d+", text))

    if not said.strip():
        return "it was empty"
    if len(content) > 30 and content.strip().rstrip(".") in said:
        return "it only read the notes out loud: put it in your own words"
    if me and re.match(rf"{re.escape(me)}\b(?!\s*(here|,))", said.strip()):
        return f"you ARE {me}: say I, not {me}"
    clock: set = set()
    if time and time in content and not numbers(time) <= numbers(said):
        got = same_time(said) if same_time else None
        if got is None:
            return f"it left out or changed the time ({time})"
        clock, content = got, content.replace(time, " ")
    if other_time is not None and (odd := other_time(said)):
        return f"it named another time ({odd}); the time is {time}"
    lost = [] if idle else [n for n in names if n not in (me, other) and mentions(n, content, gloss) and not mentions(n, said, gloss)]
    lost += [] if idle else sorted(numbers(content) - numbers(said))
    if lost:
        return f"it left out {', '.join(lost)}"
    known = f"{content}\n{ground}"
    made_up = [n for n in names if mentions(n, said, gloss) and not mentions(n, known, gloss)]
    made_up += sorted(numbers(said) - numbers(known) - clock)
    return f"it brought up {', '.join(made_up)}, which nobody told you" if made_up else ""


def _same_time(world: Any, m: Dict[str, Any], me: str, other: str, now: float) -> Any:
    """said → 说的是不是 m 约的那个时间（problems 用）。"""
    import when
    from routine import day_index, hour_of_day

    win = when.window(m.get("booked") or when.by_time(float(m["need"]), now))

    def check(said: str) -> Optional[set]:
        pieces = [said, *re.split(r"[,，。;；!！?？]|\.\s", said)]  # 后面又提到别的钟点的，分开看
        for piece, by, to in ((p, *w) for p in pieces for w in ((me, other), (other, me))):  # 「我下班后」：说话的是 me
            got = when.window(when.book(world, piece, now, by=by, to=to))
            if got and abs(got[1] - win[1]) < 0.3 and (abs(got[0] - win[0]) < 0.3 or max(got[0], win[0]) <= now + 0.3):
                out = set()
                for t in win:
                    h, mins = divmod(round(hour_of_day(t + 1e-6) * 60), 60)
                    out |= {str(h), f"{h:02d}", str(h % 12 or 12), str(mins), f"{mins:02d}", str(day_index(t + 1e-6))}
                return out
        return None

    return check


def _other_time(m: Dict[str, Any], now: float) -> Any:
    """said → 句子里说了一个不在约定那段时间里的今明两天的钟点（「下班后，今天 16:00」，可她 11 点就下班了）。"""
    import when
    from routine import parse_when, read_when

    win = when.window(m["booked"]) if m.get("booked") else None

    def check(said: str) -> str:
        for piece in re.split(r"[,，。;；!！?？]|\.\s", said) if win else []:
            got = read_when(piece, now)
            if got is None or got.hour is None or got.day is None:
                continue
            t = parse_when(piece, now)
            if t is not None and not win[0] - 0.3 <= t <= win[1] + 0.3:
                return piece.strip()
        return ""

    return check


def _prompt(world: Any, me: str, other: str, location: str, content: str, idle: bool, talk: List[Line],
            past: str, now: Optional[float] = None) -> str:
    from dialogue_service import _speech_language, tic_note
    from dossier import _persona
    from talk_tags import tics

    row = (world.run_query("MATCH (p:Person {name: $n}) RETURN p.speech_style AS s, p.mood AS m", n=me) or [{}])[0]
    style = (f"How you talk: {row['s']}\n" if row.get("s") else "") + (f"Your mood: {row['m']}\n" if row.get("m") else "") + \
        tic_note(tics(world, [me]).get(me, ""))
    heard = "\n".join(f'{x["speaker"]}: {x["text"]}' for x in talk[-8:]) or "(nobody has spoken yet)"
    main = (
        "There is nothing in particular you have to say. Answer naturally and briefly, as yourself. Don't agree to do, give, "
        "sell or buy anything, and if they asked something you can't make out, ask what they mean.\n"
        if idle else
        f"WHAT YOU SAY NOW (notes; this is settled, and it is the main thing your line must get across):\n{content}\n"
        f"Put the notes into your own words. Where they speak of {me}, that is you: say I. Where they speak of {other}, say you. "
        f"If they are a question, ask {other} that question the way a person would, and don't answer it yourself.\n"
        "Leave out nothing the notes say and keep their meaning: a no stays a no, a guess stays a guess.\n"
        + ("The time is settled too: say that same day and hour, the way people do.\n" if now is not None else "") +
        "You may add how you feel, your manner, and a detail you looked up. Promise and offer nothing beyond the notes.\n")
    return (f"You are {me}, talking face to face with {other} at {location}.\n{_not_player(world, me, other)}"
            f"Who you are: {_persona(world, me) or '-'}\n{style}{past}"
            f"The conversation so far:\n{heard}\n\n{main}"
            f"One to three short spoken sentences, in {_speech_language()}. Write numbers as digits and names exactly as they are.\n"
            'Answer with JSON only: {"text": "what you say"}')


def _not_player(world: Any, me: str, other: str) -> str:
    """跟别的 NPC 说话时点明对方不是玩家：人设里写着怎么称呼玩家的（「叫玩家主人」），不然见谁都这么叫。"""
    rows = world.run_query("MATCH (p:Person) WHERE coalesce(p.is_player, false) RETURN p.name AS n LIMIT 1") or []
    player = str(rows[0].get("n") or "") if rows else ""
    if not player or player in (me, other):
        return ""
    return (f"{other} is not {player}, and {player} is not part of this talk. Whatever is said below about how you treat "
            f"or address {player} (the player) is not for {other}: speak to {other} by their own name.\n")


def _text(raw: Any) -> str:
    from rule_extensions import _parse_json

    data = _parse_json(str(raw or ""))
    return str(data.get("text") or "").strip() if isinstance(data, dict) else ""


def _one(world: Any, me: str, other: str, location: str, content: str, idle: bool, talk: List[Line],
         names: List[str], gloss: Dict[str, str], *, opening: bool, memory: Any, loop: Any,
         timed: Optional[Dict[str, Any]] = None) -> Tuple[str, List[Dict[str, Any]]]:
    """me 的一句：(说的话, 用过的工具)；说不好是 ("", …)。"""
    import dossier
    from dialogue_service import _shared_history
    from llm_router import invoke_primary
    from npc_tools import TALK_CALLS, NpcToolbox, run_tool_loop, tools_wanted

    feel = dossier.describe(world, me, other)
    shared = _shared_history(memory, me, other)
    past = (f"What {other} is to you: {feel}\n" if feel else "") + \
        ("What you remember of them:\n" + "\n".join(f"- {x}" for x in shared) + "\n" if shared else "")
    now = None
    if timed:
        from combat import now as world_now

        import when
        from talk_tags import my_time

        now = float(loop.sim_time) if loop is not None else world_now(world)
        booked = timed.get("booked") or when.by_time(float(timed["need"]), now)
        time = when.spoken(booked, now).replace(f"{me}'s shift", "my shift")
        content = content.replace(my_time(timed), time)
    prompt = _prompt(world, me, other, location, content, idle, talk, past, now)
    kw = dict(max_tokens=int(os.getenv("DIALOGUE_MAX_TOKENS", "400")), timeout=float(os.getenv("DIALOGUE_LLM_TIMEOUT", "30")))
    calls: List[Dict[str, Any]] = []
    said = ""
    if tools_wanted(world, me, "talk"):
        box = NpcToolbox(world, me, phase="open" if opening else "talk", memory=memory, loop=loop, partner=other, can_act=False)
        run = run_tool_loop(prompt, box, meta={"speaker_a": me, "speaker_b": other, "step": "guided"}, max_calls=TALK_CALLS,
                            final_note="Now say your line. What is settled above is the main thing; what you looked up only colours it.", **kw)
        calls, said = run.calls, _text(run.final)
    ground = "\n".join([prompt.split("WHAT YOU SAY NOW")[0], json.dumps([c.get("result") for c in calls], ensure_ascii=False, default=str)])
    who: Dict[str, Any] = dict(idle=idle, me=me, other=other)
    if timed:
        who.update(time=time, same_time=_same_time(world, timed, me, other, now),
                   other_time=_other_time(timed, now))
    wrong = problems(content, said, names, gloss, ground, **who)
    for _ in range(1 if said else 2):  # 一共说两次：没用成工具的，头一次也在这里
        if not wrong:
            break
        looked = f"What you looked up: {json.dumps([c.get('result') for c in calls], ensure_ascii=False, default=str)[:1500]}\n" if calls else ""
        again = f"\nYour last try was no good: {wrong}. Say it again.\n" if said else ""
        said = _text(invoke_primary(f"{looked}{prompt}{again}", system="You speak for one character. JSON only.", **kw))
        wrong = problems(content, said, names, gloss, ground, **who)
    return "" if wrong else said, calls


def speak(world: Any, plain: List[Line], msgs: List[Dict[str, Any]], a: str, b: str, location: str, *, memory: Any = None,
          loop: Any = None, history: Optional[List[Line]] = None, player_message: str = "") -> Tuple[List[Line], List[Dict[str, Any]]]:
    """plain（规则写成的句子，一人一句）→ (说出来的句子, 最后说话那个人用过的工具)。说不好的那句照旧换说法。"""
    import game_lang
    from talk_tags import translate, world_names

    turns = _turns(msgs)
    if not plain or len(turns) != len(plain):
        return translate(world, plain), []
    names, gloss = world_names(world), game_lang.glossary()
    talk = [{"speaker": str(x.get("speaker") or ""), "text": str(x.get("text") or "")} for x in history or [] if isinstance(x, dict)]
    if player_message:
        talk.append({"speaker": a, "text": player_message})
    out: List[Line] = []
    calls: List[Dict[str, Any]] = []
    for i, (line, tags) in enumerate(zip(plain[:TURNS], turns)):
        me = line["speaker"]
        said = ""
        try:
            said, calls = _one(world, me, b if me == a else a, location, line["text"], all(m["act"] in IDLE for m in tags),
                               talk, names, gloss, opening=i == 0 and not player_message, memory=memory, loop=loop,
                               timed=next((m for m in tags if m.get("booked") or m.get("need") is not None), None))
        except Exception:  # noqa: BLE001
            logger.warning("guided line failed for %s", me, exc_info=True)
        got = dict(line, text=said) if said else translate(world, [line])[0]
        out.append(got)
        talk.append(got)
    return out + translate(world, plain[TURNS:]), calls
