"""A model-free chat provider: deterministic parsing and template replies.

It has the same `reply()` as `ChatAgent` and uses the same tools, so every decision still goes
through `service` and `logic`. It reads the facts the conversation already writes for the model
(the options, who answered what, the current time), so it needs no extra wiring.

It understands days and dates ("30th", "Dec 31", "sat", "tomorrow"), yes/no/maybe, "only
after 7:30" conditions, "stop", and light Hinglish ("30 ko office hai", "1st pakka", "haan
chalega"). Anything else gets a friendly reply with examples of what it understands.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from scene_set.agent.chat import ChatReply
from scene_set.agent.prompts import FRIEND_PROMPT
from scene_set.agent.tools import SlotAnswer, Tool
from scene_set.models import IST, Answer
from scene_set.store import ChatTurn

ASK_MARKER = "To set it up I still need"

MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for name in names
}
WEEKDAYS = {
    name: number
    for number, names in enumerate(
        (
            ("mon", "monday"),
            ("tue", "tues", "tuesday"),
            ("wed", "wednesday"),
            ("thu", "thur", "thurs", "thursday"),
            ("fri", "friday"),
            ("sat", "saturday"),
            ("sun", "sunday"),
        )
    )
    for name in names
}
ORDINAL_WORDS = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "pehla": 0}
NUMBER_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}

MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))
WEEKDAY_RE = "|".join(sorted(WEEKDAYS, key=len, reverse=True))
DAY_RE = r"(\d{1,2})(?:st|nd|rd|th)?"

MAYBE_RE = re.compile(
    r"\b(maybe|may be|might|not sure|unsure|probably|possibly|shayad|try|tentative|"
    r"dekhta|dekhti|50-50)\b"
)
NO_RE = re.compile(
    r"(can'?t|cannot|can not|won'?t|don'?t|doesn'?t|\bnot\b|\bno\b|\bnope\b|\bnah\b|\bout\b|"
    r"\boff\b|\bbusy\b|unavailable|\bnahi\b|\bnhi\b|\bnahin\b|\bna\b|mushkil|\boffice\b|"
    r"\bkaam\b|\bfamily\b|travell?ing|\bbahar\b|\bskip\b|\bpass\b)"
)
YES_RE = re.compile(
    r"(\byes\b|\byeah\b|\byep\b|\byup\b|\bok\b|\bokay\b|\bworks?\b|\bfine\b|\bgood\b|\bfree\b|"
    r"\bcan\b|\bavailable\b|\bsure\b|\bhaan\b|\bhan\b|\bhaa\b|\bchalega\b|\bchalegi\b|"
    r"\btheek\b|\bthik\b|\bpakka\b|\bdone\b|count me in|\bi'?m in\b|\bgreat\b|\bperfect\b|👍)"
)
ALL_RE = re.compile(r"\b(both|all|any|every|everything|dono|sab|sabhi)\b")
REST_RE = re.compile(r"\b(rest|others|other ones|remaining|baaki|baki)\b")
STOP_RE = re.compile(r"\b(stop|unsubscribe|no more reminders|band karo|mat bhejo)\b")
DROP_RE = re.compile(
    r"(count me out|not coming|can'?t come at all|won'?t be able to (come|make it)|"
    r"can'?t make it at all|nahi aa (paunga|paungi|sakta|sakti|payenge))"
)
HINGLISH_RE = re.compile(
    r"\b(haan|nahi|nhi|yaar|chalega|theek|thik|pakka|baad|ko|hai|hoon|sab|dono|aur|bhai|"
    r"acha|accha|kya|scene|karo)\b"
)
AFTER_RE = re.compile(
    r"(?:after|from|post|not before)\s+(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?"
    r"|(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?\s*(?:baje\s*)?(?:ke\s*baad|ke\s*bad|onwards)"
)
CLOCK_RE = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|baje)\b|\b(\d{1,2}):(\d{2})\b")
SPLIT_RE = re.compile(r"[,;\n!?]|\.(?!\d)|\bbut\b|\band\b|\baur\b|\bpar\b|\blekin\b")
OPTION_LINE = re.compile(r"^- (\d{4}-\d\d-\d\dT\d\d:\d\d) = (.+?[AP]M): (.*)$")


@dataclass(frozen=True)
class Option:
    slot_id: str
    label: str
    start: datetime
    answered: bool


@dataclass(frozen=True)
class Facts:
    now: datetime
    has_plan: bool
    locked_label: str | None
    options: tuple[Option, ...]
    lines: tuple[str, ...]

    def value(self, prefix: str) -> str:
        for line in self.lines:
            if line.startswith(prefix):
                return line.removeprefix(prefix).strip()
        return ""


class RulesAgent:
    """Drop-in for `ChatAgent` that needs no model."""

    def reply(
        self,
        prompt: str,
        facts: str,
        history: Sequence[ChatTurn],
        text: str,
        tools: Sequence[Tool],
    ) -> ChatReply:
        known = parse_facts(facts)
        by_name = {str(getattr(item, "tool_name", "")): item for item in tools}
        try:
            if prompt == FRIEND_PROMPT:
                answer = _friend(known, text, by_name)
            elif not known.has_plan:
                answer = _new_plan(known, history, text, by_name)
            else:
                answer = _organiser(known, text, by_name)
        except (ValueError, KeyError) as error:
            answer = f"Hmm, that didn't work: {str(error).strip(chr(39))} 🙏"
        return ChatReply(answer, "end_turn", {})


# --- Reading the facts ---------------------------------------------------------------------


def parse_facts(facts: str) -> Facts:
    lines = tuple(line.strip() for line in facts.splitlines())
    now = datetime.now(IST)
    for line in lines:
        if line.startswith("Now: "):
            stamp = line.removeprefix("Now: ").removesuffix(" IST")
            now = datetime.strptime(stamp, "%A %d %B %Y, %H:%M").replace(tzinfo=IST)
    speaker = next(
        (line.removeprefix("You are talking to: ") for line in lines if "talking to:" in line), ""
    )
    speaker = speaker.removesuffix(", the organiser")
    options = []
    for line in lines:
        if match := OPTION_LINE.match(line):
            slot_id, label, rest = match.groups()
            start = datetime.fromisoformat(slot_id).replace(tzinfo=IST)
            options.append(Option(slot_id, label, start, _answered(rest, speaker)))
    locked = next((line for line in lines if "is LOCKED for" in line), None)
    locked_label = locked.split("LOCKED for ", 1)[1].rstrip(".") if locked else None
    return Facts(
        now=now,
        has_plan="There is no active plan" not in facts,
        locked_label=locked_label,
        options=tuple(options),
        lines=lines,
    )


def _answered(rest: str, speaker: str) -> bool:
    if rest.startswith("NOT ANSWERED"):
        return False
    if rest.split(",")[0].split(";")[0] in {"yes", "maybe", "no"}:
        return True  # a friend's own answer line
    # An organiser line lists names per answer: "yes Aarav, Priya; maybe nobody; no Kabir"
    names = re.split(r"[;,]\s*|\b(?:yes|maybe|no)\s+", rest)
    return speaker in {name.strip() for name in names}


# --- Understanding dates and answers -------------------------------------------------------


def _upcoming(month: int, day: int, today: date) -> date | None:
    for year in (today.year, today.year + 1):
        try:
            found = date(year, month, day)
        except ValueError:
            return None
        if found >= today:
            return found
    return None


def _next_day_of_month(day: int, today: date) -> date | None:
    for offset in range(0, 3):
        month = (today.month - 1 + offset) % 12 + 1
        year = today.year + (today.month - 1 + offset) // 12
        try:
            found = date(year, month, day)
        except ValueError:
            continue
        if found >= today:
            return found
    return None


def find_dates(text: str, today: date, bare_days: bool = False) -> list[date]:
    """Dates mentioned in text. Bare numbers ("30 ko") count only when `bare_days` is set."""
    text = CLOCK_RE.sub(" ", text.lower())
    found: list[date] = []
    taken: list[tuple[int, int]] = []

    def keep(span: tuple[int, int], value: date | None) -> None:
        if value and not any(a < span[1] and span[0] < b for a, b in taken):
            found.append(value)
        taken.append(span)

    for match in re.finditer(rf"\b({MONTH_RE})\.?\s+{DAY_RE}\b", text):
        keep(match.span(), _upcoming(MONTHS[match.group(1)], int(match.group(2)), today))
    days_then_month = (
        rf"\b{DAY_RE}((?:\s*(?:,|or|and|-|to|\u2013|/)\s*{DAY_RE})*)\s+(?:of\s+)?({MONTH_RE})\b"
    )
    for match in re.finditer(days_then_month, text):
        month = MONTHS[match.group(match.lastindex or 0)]
        days = [match.group(1), *re.findall(r"(\d{1,2})", match.group(2) or "")]
        for day in days:
            keep(match.span(), _upcoming(month, int(day), today))
            taken.pop()
        taken.append(match.span())
    for match in re.finditer(r"\b(\d{1,2})(st|nd|rd|th)\b", text):
        keep(match.span(), _next_day_of_month(int(match.group(1)), today))
    if bare_days:
        for match in re.finditer(
            r"(?<![\d:.₹])\b(\d{1,2})\b(?![:.]\d|\s*(?:am|pm|people|friends))", text
        ):
            keep(match.span(), _next_day_of_month(int(match.group(1)), today))
    for match in re.finditer(rf"\b({WEEKDAY_RE})\b", text):
        ahead = (WEEKDAYS[match.group(1)] - today.weekday()) % 7
        keep(match.span(), today + timedelta(days=ahead))
    for match in re.finditer(r"\b(today|aaj|tomorrow|tmrw|kal)\b", text):
        keep(match.span(), today + timedelta(days=0 if match.group(1) in {"today", "aaj"} else 1))
    return found


def polarity(clause: str) -> Answer | None:
    if MAYBE_RE.search(clause):
        return Answer.MAYBE
    if NO_RE.search(clause):
        return Answer.NO
    if YES_RE.search(clause):
        return Answer.YES
    return None


def _clock(hour: int, minute: int, meridiem: str | None, after: time | None = None) -> time:
    if meridiem == "pm" and hour < 12:
        hour += 12
    elif meridiem == "am" and hour == 12:
        hour = 0
    elif meridiem is None and hour < 12 and after is not None and after.hour >= 12:
        hour += 12  # "after 7" about an evening plan means 7 PM
    return time(hour % 24, minute)


def not_before(clause: str, start: datetime) -> time | None:
    match = AFTER_RE.search(clause)
    if not match:
        return None
    hour, minute, meridiem = (
        (match.group(1), match.group(2), match.group(3))
        if match.group(1)
        else (match.group(4), match.group(5), match.group(6))
    )
    wanted = _clock(int(hour), int(minute or 0), meridiem, start.time())
    return wanted if wanted > start.time() else None


def read_answers(text: str, options: Sequence[Option], today: date) -> dict[str, SlotAnswer]:
    """Which options a message settles, and how."""
    clauses = [part.strip() for part in SPLIT_RE.split(text.lower()) if part and part.strip()]
    parsed: list[tuple[list[Option], Answer | None, str, bool]] = []
    for clause in clauses:
        targets = _targets(clause, options, today)
        rest = bool(REST_RE.search(clause))
        answer = polarity(AFTER_RE.sub(" ", clause))
        if answer is None and AFTER_RE.search(clause):
            answer = Answer.YES
        parsed.append((targets, answer, clause, rest))

    # "30 and 31 work": a clause naming dates but no answer takes the next answer given.
    resolved: list[tuple[list[Option], Answer, str, bool]] = []
    for index, (targets, answer, clause, rest) in enumerate(parsed):
        if answer is None and (targets or rest):
            later = [given for _, given, _, _ in parsed[index + 1 :] if given]
            earlier = [given for _, given, _, _ in parsed[:index] if given]
            answer = next(iter(later or earlier), None)
        if answer is not None:
            resolved.append((targets, answer, clause, rest))

    found: dict[str, SlotAnswer] = {}
    for targets, answer, clause, rest in resolved:
        if rest:
            continue
        for option in targets:
            found[option.slot_id] = _slot_answer(option, answer, clause)
    for _, answer, clause, rest in resolved:
        if rest:
            for option in options:
                if option.slot_id not in found:
                    found[option.slot_id] = _slot_answer(option, answer, clause)

    answers_given = {given for _, given, _, _ in resolved}
    if not found and len(answers_given) == 1 and not any(t for t, _, _, _ in resolved):
        # "yes works", "haan chalega": about whatever they were last asked.
        answer, clause = resolved[0][1], resolved[0][2]
        pending = [option for option in options if not option.answered]
        for option in pending:
            found[option.slot_id] = _slot_answer(option, answer, clause)
    return found


def _slot_answer(option: Option, answer: Answer, clause: str) -> SlotAnswer:
    later = not_before(clause, option.start) if answer is not Answer.NO else None
    return SlotAnswer(
        slot_id=option.slot_id,
        answer=answer.value,
        not_before=f"{later:%H:%M}" if later else None,
    )


def _targets(clause: str, options: Sequence[Option], today: date) -> list[Option]:
    if ALL_RE.search(clause):
        return list(options)
    picked: list[Option] = []
    for word, index in ORDINAL_WORDS.items():
        if re.search(rf"\b{word}\b", clause) and index < len(options):
            picked.append(options[index])
    if re.search(r"\blast (one|option)\b", clause) and options:
        picked.append(options[-1])
    clause = AFTER_RE.sub(" ", clause)
    weekdays = {WEEKDAYS[name] for name in re.findall(rf"\b({WEEKDAY_RE})\b", clause)}
    days = set(find_dates(re.sub(rf"\b({WEEKDAY_RE})\b", " ", clause), today, bare_days=True))
    picked += [
        option
        for option in options
        if option.start.date() in days or option.start.weekday() in weekdays
    ]
    return list(dict.fromkeys(picked))


# --- Friends -------------------------------------------------------------------------------


def _friend(facts: Facts, text: str, tools: dict[str, Tool]) -> str:
    lowered = text.lower()
    hinglish = bool(HINGLISH_RE.search(lowered))
    if STOP_RE.search(lowered):
        tools["stop_reminders"]()
        return "Theek hai, no more reminders 🙂" if hinglish else messages_opted_out()
    if DROP_RE.search(lowered) and not find_dates(lowered, facts.now.date(), bare_days=True):
        tools["drop_out"]()
        if hinglish:
            return "Koi baat nahi, I've told the planner you can't make it. Next time pakka! 🙏"
        return "No worries, I've noted you can't make it this time. Next time! 🙏"
    found = read_answers(text, facts.options, facts.now.date())
    if not found:
        return _not_understood(facts, hinglish)
    result = str(tools["record_availability"](answers=list(found.values()), note=None))
    return _saved(facts, found, result, hinglish)


def messages_opted_out() -> str:
    return "Done, no more reminders from me. Your answers still count. 🙂"


def _saved(facts: Facts, found: dict[str, SlotAnswer], result: str, hinglish: bool) -> str:
    labels = {option.slot_id: option.label for option in facts.options}
    lines = []
    for slot_id, given in found.items():
        icon = {"yes": "✅", "maybe": "🤔", "no": "❌"}[given.answer]
        extra = f" (from {_twelve_hour(given.not_before)})" if given.not_before else ""
        lines.append(f"{icon} {labels[slot_id]}: {given.answer}{extra}")
    still = result.split("Still unanswered:", 1)[-1].strip().rstrip(".")
    opening = "Done, noted! 👍" if hinglish else "Got it, thanks! 👍"
    if still and still != "nothing":
        ask = "Aur yeh?" if hinglish else "And what about"
        closing = f"{ask} {still.replace('; ', ', ')}?"
    elif facts.locked_label:
        closing = "I'll keep everyone posted. 🎉"
    else:
        closing = (
            "Bas, itna hi chahiye tha. Final date soon! 🎉"
            if hinglish
            else "That's all I need. I'll share the final date soon! 🎉"
        )
    return "\n".join([opening, *lines, closing])


def _twelve_hour(value: str) -> str:
    moment = datetime.strptime(value, "%H:%M")  # noqa: DTZ007 - a time of day only
    return moment.strftime("%I:%M %p").lstrip("0")


def _not_understood(facts: Facts, hinglish: bool) -> str:
    options = "\n".join(f"• {option.label}" for option in facts.options)
    if hinglish:
        opening = "Sorry yaar, samjha nahi kaunsi date 😅 Options yeh hain:"
        example = 'Aise reply karo: "30 ko nahi, 31 chalega" ya "1st only after 8"'
    else:
        opening = "Sorry, I didn't catch which dates you mean 😅 The options are:"
        example = 'Reply like "30th no, 31st yes" or "first one works, second only after 8".'
    return f"{opening}\n{options}\n{example}"


# --- The organiser -------------------------------------------------------------------------


def _new_plan(facts: Facts, history: Sequence[ChatTurn], text: str, tools: dict[str, Tool]) -> str:
    texts = [*_draft(history), text]
    details, missing = read_plan(texts, facts.now)
    if missing:
        hello = "Sounds fun! 🎉" if details.get("first_date") else "Hi! I can organise this 🎉"
        needs = "\n".join(f"• {item}" for item in missing)
        return (
            f"{hello} {ASK_MARKER}:\n{needs}\n"
            "Send it in one message, like: _New Year dinner with 4 friends, 30 Dec - 1 Jan, "
            "evening, decide by 28 Dec 8pm, min 3 people incl me, Priya must come, at "
            "Banjara Hills_"
        )
    result = str(tools["create_plan"](**details))
    options = result.split("options:", 1)[-1].split(". The app", 1)[0]
    return (
        f"Done! *{details['title']}* is set up ✅\n"
        f"Options: {options.strip()}\n"
        f"Minimum {details['minimum_people']} people incl. you, deciding by "
        f"{_when(details['deadline'])}.\n"
        "Share the link below in your group chat and I'll do the chasing."
    )


def _draft(history: Sequence[ChatTurn]) -> list[str]:
    """The organiser's messages since the last time we asked for missing details."""
    texts: list[str] = []
    for turn in reversed(history):
        if turn.role == "assistant" and ASK_MARKER not in turn.text:
            break
        if turn.role == "user":
            texts.insert(0, turn.text)
    return texts


def read_plan(texts: Sequence[str], now: datetime) -> tuple[dict[str, Any], list[str]]:
    """Plan details from the organiser's messages, and what is still missing."""
    joined = " . ".join(texts)
    lowered = joined.lower()
    details: dict[str, Any] = {}
    missing: list[str] = []

    deadline_match = re.search(
        r"\b(?:decide|decision|deadline|confirm|lock|finali[sz]e)\w*\s*(?:by|before|till|until|on|:)?"
        r"\s*([^.;\n]*)",
        lowered,
    )
    window_text = lowered
    if deadline_match:
        window_text = lowered.replace(deadline_match.group(0), " ")
        deadline = _deadline(deadline_match.group(1), now)
        if deadline:
            details["deadline"] = deadline.strftime("%Y-%m-%dT%H:%M")

    dates = find_dates(window_text, now.date())
    if dates:
        details["first_date"] = min(dates).isoformat()
        details["last_date"] = max(dates).isoformat()

    details["title"] = _title(texts[0] if texts else "")
    details["time_of_day"] = _time_of_day(window_text)
    friends = re.search(
        r"\b(\d+|" + "|".join(NUMBER_WORDS) + r")\s+(?:friends|dost|guests)", lowered
    )
    if friends:
        value = friends.group(1)
        details["friends_invited"] = NUMBER_WORDS.get(value) or int(value)
    minimum = re.search(r"\b(?:min(?:imum)?|at\s*least|atleast)\s*(?:of\s*)?(\d+)", lowered)
    if minimum:
        details["minimum_people"] = int(minimum.group(1))
    details["must_attend"] = _must_attend(joined)
    for place in re.finditer(r"\b(?i:near|at|in|@)\s+([A-Z][\w']*(?:\s+[A-Z][\w']*)*)", joined):
        if place.group(1).split()[0].lower() not in MONTHS | WEEKDAYS:
            details["location"] = place.group(1)
            break
    budget = re.search(
        r"((?:around|about|approx\.?|~|under|max)\s*)?(?:₹|rs\.?\s*|inr\s*)?\d[\d,]*\s*"
        r"(?:rs|rupees|/-)?\s*(?:each|per head|pp|per person|a head)",
        lowered,
    )
    if budget:
        details["budget"] = budget.group(0).strip()

    if "first_date" not in details:
        missing.append("the dates (like 30 Dec - 1 Jan)")
    if "friends_invited" not in details:
        missing.append("how many friends you're inviting")
    if "deadline" not in details:
        missing.append("when I should decide by (like 28 Dec 8pm)")
    if "minimum_people" not in details:
        missing.append("the minimum number of people, including you")
    return details, missing


def _deadline(text: str, now: datetime) -> datetime | None:
    days = find_dates(text, now.date(), bare_days=True)
    if not days:
        return None
    at = time(20, 0)
    if match := CLOCK_RE.search(text):
        if match.group(4):
            at = time(int(match.group(4)) % 24, int(match.group(5)))
        else:
            meridiem = match.group(3) if match.group(3) in {"am", "pm"} else "pm"
            at = _clock(int(match.group(1)), int(match.group(2) or 0), meridiem)
    elif "noon" in text:
        at = time(12, 0)
    return datetime.combine(days[0], at, IST)


def _title(text: str) -> str:
    text = re.sub(r"^\s*(hi|hey|hello|yo|hii+)\b\W*", "", text, flags=re.IGNORECASE)
    text = re.sub(
        r"^\s*(?:let'?s\s+|can you\s+|please\s+|pls\s+)?(?:plan|organi[sz]e|set up)\s+"
        r"(?:a\s+|an\s+|our\s+|the\s+)?",
        "",
        text,
        flags=re.IGNORECASE,
    )
    title = re.split(
        r"\s+(?:with|for|on|between|sometime|this|next|at|in|near|from)\b|[,.!?\n]", text
    )[0].strip()
    if not title or len(title) > 40 or re.search(r"\d", title):
        return "Get-together"
    return title[0].upper() + title[1:]


def _time_of_day(text: str) -> str:
    for pattern, value in (
        (r"\b(morning|breakfast|brunch|subah)\b", "morning"),
        (r"\blunch\b", "lunch"),
        (r"\bafternoon\b", "afternoon"),
        (r"\b(evening|dinner|shaam)\b", "evening"),
        (r"\b(night|raat|party)\b", "night"),
    ):
        if re.search(pattern, text):
            return value
    if match := re.search(r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text):
        return f"{_clock(int(match.group(1)), int(match.group(2) or 0), match.group(3)):%H:%M}"
    return "evening"


def _must_attend(text: str) -> list[str]:
    names: list[str] = []
    person = r"[A-Z][a-z]+"
    group = rf"({person}(?:\s*(?:,|and|&)\s*{person})*)"
    for match in re.finditer(
        rf"{group}\s+(?:must|has to|have to|needs to|need to|should)\s+"
        r"(?:come|be there|attend|join)",
        text,
    ):
        names += re.findall(person, match.group(1))
    for match in re.finditer(rf"(?:must[- ]attend|without)\s*:?\s*{group}", text):
        names += re.findall(person, match.group(1))
    return list(dict.fromkeys(names))


def _organiser(facts: Facts, text: str, tools: dict[str, Tool]) -> str:
    lowered = text.lower().strip()
    hinglish = bool(HINGLISH_RE.search(lowered))
    if re.search(r"\bcancel\b", lowered):
        return str(tools["cancel_plan"]())
    if broadcast := re.match(
        r"^(?:tell|message|msg|remind|inform|bata(?:o|do)?)\s+(everyone|all|sab(?:ko)?|pending|"
        r"them|people)\b\s*(?:that|:|-)?\s*(.+)$",
        text.strip(),
        re.IGNORECASE,
    ):
        audience = "pending" if broadcast.group(1).lower() == "pending" else "everyone"
        result = str(tools["broadcast"](text=broadcast.group(2), audience=audience))
        return f"Sent 📣 {result}"
    if minimum := re.search(r"\b(?:min(?:imum)?|at\s*least)\s*(?:to\s*)?(\d+)", lowered):
        return "Updated ✅ " + str(tools["change_rules"](minimum_people=int(minimum.group(1))))
    if re.search(r"\b(deadline|decide by|extend)\b", lowered):
        moment = _deadline(lowered, facts.now)
        if moment is None:
            return "Sure, till when? Send it like: _deadline 29 Dec 8pm_"
        result = tools["change_rules"](deadline=moment.strftime("%Y-%m-%dT%H:%M"))
        return "Updated ✅ " + str(result)
    if re.search(
        r"\b(status|update|how'?s it going|how is it going|kya scene|kaisa|progress)\b|\?$", lowered
    ):
        return _status(facts)
    found = read_answers(text, facts.options, facts.now.date())
    if found:
        result = str(tools["record_availability"](answers=list(found.values()), note=None))
        return _saved(facts, found, result, hinglish)
    return (
        "I can help with: *status*, *min 2* (change the minimum), *deadline 29 Dec 8pm*, "
        "*tell everyone ...* (pass a message on) or *cancel*. Your own dates work too, "
        'like "31st works".'
    )


def _status(facts: Facts) -> str:
    best = next((option for option in facts.options), None)
    best_line = next(
        (line for line in facts.lines if best and line.startswith(f"- {best.slot_id}")), ""
    )
    yes = best_line.split(": yes ", 1)[-1].split(";")[0] if best_line else ""
    state = (
        f"🔒 Locked for *{facts.locked_label}*" if facts.locked_label else "🗓️ Date not decided yet"
    )
    lines = [
        f"📊 *{facts.value('Plan:')}*",
        state,
        f"✅ Replied: {facts.value('Replied:')}",
        f"⏳ Waiting on: {facts.value('Still to answer:')}",
        f"👋 Not joined yet: {facts.value('Invited but haven' + chr(39) + 't tapped the link:')}",
    ]
    if best and not facts.locked_label:
        lines.append(f"🏆 Best so far: {best.label} (yes: {yes})")
    return "\n".join(lines)


def _when(stamp: str) -> str:
    moment = datetime.fromisoformat(stamp)
    return f"{moment:%d %b}, {moment:%I:%M %p}".replace(", 0", ", ")
