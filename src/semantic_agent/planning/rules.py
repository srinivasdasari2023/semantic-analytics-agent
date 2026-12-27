"""A planner without a language model.

It matches the question against the words of the semantic model and a small grammar. When a word
of the question is left over that could change the answer, it asks instead of ignoring the word.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Literal

import duckdb

from ..compiler import GRAINS, AmbiguousPath, Compiler, QueryError
from ..model import Additivity, Role, SemanticModel, Table
from ..query import Filter, Grain, Having, MetricRef, Period, SemanticQuery
from ..text import canonical, join_words, label, plural, singular, stem, tokens
from . import Plan, Turn
from .dates import NUMBERS, TimeWords, back, floor, number, read_dates, span
from .lexicon import Lexicon, Meaning

STOP = set(
    """
    a an the of in on at to for from with by per and or is are was were be been am do does did
    have has had having it its this that these those there their our my your we i you me us
    they them he she his her what which who whom whose when where how much many show give tell
    get find see list display calculate compute report please can could would should will
    shall need want like know never let all any every each across among between within into as
    than then also only just now about total overall entire whole number count sum value
    figure result data record breakdown break down split group grouped wise level so far same
    not no yes more most less least made make came come go going went sold sell selling bought
    buy buying ordered generate generated generating earn earned bring brought spend spent
    place placed happen happened look view performance performing perform doing if but out up
    over under during through via using based respect terms type kind different unique
    distinct s t re ve compare compared comparison comparing versus vs against difference
    relative some ours name named called one ones period time current currently ago highest
    lowest top bottom best worst order rank ranked ranking sort sorted contribute contributed
    contribution account accounted percentage percent share proportion fraction belong
    belonging located live living both together combined comes average mean rented rent paid
    pay received receive occurred recorded appear appears appeared appearing included includes
    collected collect collects
    processed handled served completed
    """.split()
)
HIGH = r"highest|most|largest|biggest|best|top|leading|greatest|strongest"
LOW = r"lowest|least|fewest|smallest|worst|bottom|poorest|weakest"
NUMBER = rf"\d+|{'|'.join(NUMBERS)}"
MORE = {
    "more than": ">", "greater than": ">", "larger than": ">", "over": ">", "above": ">",
    "exceeding": ">", "at least": ">=", "minimum of": ">=", "less than": "<", "fewer than": "<",
    "lower than": "<", "smaller than": "<", "under": "<", "below": "<", "at most": "<=",
    "up to": "<=", "exactly": "=", ">=": ">=", "<=": "<=", ">": ">", "<": "<", "equal to": "=",
}  # fmt: skip
SCALE = {"k": 1e3, "thousand": 1e3, "lakh": 1e5, "lakhs": 1e5, "m": 1e6, "mn": 1e6}
SCALE |= {"million": 1e6, "crore": 1e7, "crores": 1e7, "cr": 1e7, "bn": 1e9, "billion": 1e9}
# "The longest track" is the track with the highest length.
SUPERLATIVES = {
    "longest": "highest length", "shortest": "lowest length", "heaviest": "highest weight",
    "lightest": "lowest weight", "cheapest": "lowest price", "priciest": "highest price",
    "most expensive": "highest price", "least expensive": "lowest price",
    "costliest": "highest price", "tallest": "highest height",
}  # fmt: skip
COMPARATIVES = {
    "longer": "with length more", "shorter": "with length less", "heavier": "with weight more",
    "lighter": "with weight less", "cheaper": "with price less", "more expensive": "with price more",
    "costlier": "with price more", "taller": "with height more",
}  # fmt: skip
UNITS = {
    "second", "seconds", "minute", "minutes", "mins", "hour", "hours", "kg", "km", "cm",
    "dollars", "rupees", "euros", "pounds",
}  # fmt: skip
PASSIVE = {"paid", "placed", "bought", "made", "ordered", "rented", "spent"}
GROUP_CUES = {"by", "per", "each", "every", "across", "which", "top", "bottom", "who", "among"}
EXCLUDE = {"excluding", "except", "exclude", "not", "non", "besides", "without"}
FOLLOW_UP = (
    r"^(and|also|what about|how about|only|just|now|but|same|then|exclud\w+|instead"
    r"|sort|make it|break (it|that|this)|split (it|that|this)|group (it|that|this))\b"
    r"|\b(it|that(?! (?:have|has|had|are|were|is|was|do|did|does)\b)|those|them|these|same)\b"
)
ABOUT = (
    r"\b(what (data|tables|columns|fields|metrics|dimensions|measures)|what can (i|you)"
    r"|describe (the|this|my) (data|model)|semantic model|data quality|help)\b|^(tables|metrics)$"
)
ORDER_LIKE = {"order", "invoice", "sales", "transaction", "booking", "ticket", "bill", "rental"}


@dataclass
class Mention:
    """Words of the question that match something in the model."""

    text: str
    meanings: list[Meaning]
    before: list[str]  # the words just before it
    start: int
    end: int
    counted: bool = False
    excluded: bool = False

    def of(self, kind: str) -> list[Meaning]:
        return sorted((m for m in self.meanings if m.kind == kind), key=lambda m: -m.weight)


@dataclass
class Limit:
    count: int | None = None
    descending: bool = True


@dataclass
class Condition:
    op: Literal["=", "!=", ">", ">=", "<", "<="]
    value: float
    before: str
    after: str


@dataclass
class Draft:
    """What the grammar found, before names are matched to the model."""

    time: TimeWords
    drivers: bool = False
    share: bool = False
    running: bool = False
    compare: Literal["none", "previous_period", "previous_year", "custom"] = "none"
    change_order: Literal["change_desc", "change_asc"] | None = None
    limit: Limit | None = None
    agg: Literal["default", "avg", "min", "max", "median"] = "default"
    order_value: str = ""
    total: bool = False  # the question says "total" or "sum"
    listing: bool = False
    singular: bool = False
    conditions: list[Condition] = field(default_factory=list)
    unnamed: bool = False  # no figure was named
    missing: list[str] = field(default_factory=list)  # columns that must be empty
    notes: list[str] = field(default_factory=list)


class RulePlanner:
    name = "rules"

    def __init__(self, con: duckdb.DuckDBPyConnection, model: SemanticModel) -> None:
        self.model = model
        self.lexicon = Lexicon(con, model)

    # --- Entry ----------------------------------------------------------------------------

    def plan(self, question: str, history: list[Turn]) -> Plan:
        text = self._clean(question)
        if re.fullmatch(
            r"(hi|hello|hey|good (morning|afternoon|evening)|thanks?( you)?|ok(ay)?)", text
        ):
            return Plan("chat", message="Hello! Ask me anything about your data.")
        if re.search(ABOUT, text):
            return Plan("about")
        if re.search(r"\b(fy ?\d*|fiscal|financial year)\b", text):
            return Plan(
                "clarify",
                message="I don't know when your financial year starts. Please name the months, such"
                " as “revenue from April 2024 to March 2025”.",
            )
        previous = history[-1].query if history else None
        try:
            return self._plan(question, text, previous)
        except AmbiguousPath as error:
            raise AssertionError("handled in _choose") from error
        except QueryError as error:
            return Plan("clarify", message=str(error))

    @staticmethod
    def _clean(question: str) -> str:
        text = question.lower().replace("\u2019", "'")
        text = re.sub(r"(?<=\d),(?=\d)", "", text)
        text = re.sub(r"[$€£₹¥]|\brs\.? ?(?=\d)|\b(usd|inr|eur) (?=\d)", "", text)
        text = re.sub(r"'s\b", "", text)
        text = re.sub(r"\bdidn't\b", "did not", text)
        text = re.sub(r"\b(have|has|was|were|is|are|do|does)n't\b", r"\1 not", text)
        text = re.sub(r"[?!\"“”();:]", " ", text)
        text = re.sub(r"\.(?!\d)", " ", text)
        return " ".join(text.split())

    def _last_date(self, previous: SemanticQuery | None) -> date | None:
        """The last date of the main table, so that "last month" fits the data."""
        name = previous.metrics[0].name if previous and previous.metrics else None
        metric = self.model.metric(name or self.model.primary_metric or "")
        table = self.model.table(metric.table) if metric else None
        found = self.model.column(table.default_time) if table and table.default_time else None
        if found:
            return found[1].last
        dates = [c.last for t in self.model.tables for c in t.columns if c.last]
        return max(dates, default=None)

    # --- Grammar --------------------------------------------------------------------------

    def _grammar(self, text: str, last: date | None) -> tuple[Draft, str]:
        rest = f" {text} "
        draft = Draft(TimeWords(""))

        def take(pattern: str, mark: str = " ") -> re.Match[str] | None:
            nonlocal rest
            match = re.search(rf"(?<![\w-])(?:{pattern})(?![\w-])", rest)
            if match:
                rest = f"{rest[: match.start()]}{mark}{rest[match.end() :]}"
            return match

        for word, meaning in SUPERLATIVES.items():
            rest = re.sub(rf"\b{word}\b", meaning, rest)
        for word, meaning in COMPARATIVES.items():
            rest = re.sub(rf"\b{word} than\b", f"{meaning} than", rest)

        if take(
            r"why|what (?:drove|caused|explains?|is behind|was behind|led to)|root cause|reasons? for"
        ):
            draft.drivers = True
            take(
                r"(?:the )?(?:drop|fall|decline|decrease|increase|rise|growth|change|jump|spike|dip)(?: in)?"
            )
            take(r"drop(?:ped)?|fall|fell|declined?|decreased?|increased?|rise|rose|grow|grew|changed?|jumped|go (?:up|down)|down|up|lower|higher")  # fmt: skip

        unit = r"(year|quarter|month|week|period|day)"
        this = None
        if m := take(rf"(?:compared? (?:to|with|against)|vs\.?|versus|against|over|than|relative to) (?:the )?(?:same (?:period|time|month|quarter) )?(?:of |in )?(?:the )?(?:last|previous|prior|preceding) {unit}"):  # fmt: skip
            draft.compare = "previous_year" if m[1] == "year" else "previous_period"
            this = m[1]
        elif m := take(rf"(?:compared? (?:to|with)|vs\.?|versus|against|and|over|than) (?:the )?{unit} (?:before|earlier)"):  # fmt: skip
            draft.compare = "previous_year" if m[1] == "year" else "previous_period"
        elif take(r"year[- ](?:over|on)[- ]year|yoy|y-o-y"):
            draft.compare = "previous_year"
        elif m := take(r"(month|quarter|week|day)[- ](?:over|on)[- ]\1|(mom|m-o-m|qoq|q-o-q|wow)"):
            draft.compare = "previous_period"
            step = m[1] or {"m": "month", "q": "quarter", "w": "week"}[m[2][0]]
            rest += f" by {step} "
        if take(r"(?:fastest|most|highest|biggest|largest|strongest)[- ](?:growing|growth|increase|improved|gain|rise)|grew (?:the )?(?:most|fastest)|increased (?:the )?most"):  # fmt: skip
            draft.change_order = "change_desc"
        elif take(r"(?:fastest|most|highest|biggest|largest|steepest)[- ](?:declin\w+|shrinking|decrease|drop|fall|loss)|(?:fell|dropped|declined|decreased|shrank) (?:the )?most"):  # fmt: skip
            draft.change_order = "change_asc"
        elif take(
            r"growth(?: rate)?|grow(?:n|ing)?|grew|changed?|increased?|decreased?|declin\w+|dropped"
        ):
            draft.change_order = None
            draft.compare = draft.compare if draft.compare != "none" else "previous_period"
        if draft.change_order and draft.compare == "none":
            draft.compare = "previous_period"

        if take(r"(?:as )?(?:a |the |what )?(?:is the )?(?:percent(?:age)?|share|proportion|fraction|%) (?:share )?(?:of|from)(?: the| our)?(?: total| overall)?|contribut\w+|(?:market|percentage) share|mix|as (?:a )?(?:percent(?:age)?|share)|share"):  # fmt: skip
            draft.share = True
            take(r"(?:to|of) (?:the )?total")
        if take(r"cumulative|running total(?: of)?|accumulated|cumulatively"):
            draft.running = True

        words = "|".join(sorted(map(re.escape, MORE), key=len, reverse=True))
        scale = "|".join(SCALE)
        pattern = rf"(?:is |are |of |was )?({words})\s*(\d+(?:\.\d+)?) ?({scale})?(?=[\s,|]|$)"
        # "over 5 years" and "up to 2024" are about time, so dates are read first.
        draft.time = read_dates(rest, last)
        rest = draft.time.rest
        if this and not draft.time.periods and last:
            draft.time.periods.append(
                span(floor(last, this if this != "period" else "month"), this)
            )
        while m := re.search(rf"(?<!\w){pattern}", rest):
            value = float(m[2]) * SCALE.get(m[3] or "", 1)
            op: Any = MORE[m[1]]
            draft.conditions.append(Condition(op, value, rest[: m.start()], rest[m.end() :]))
            rest = f"{rest[: m.start()]} ~{len(draft.conditions) - 1} {rest[m.end() :]}"

        if m := take(rf"(top|first|best|bottom|worst|last|{HIGH}|{LOW}) ({NUMBER})", " top "):
            draft.limit = Limit(number(m[2]), not re.fullmatch(f"last|{LOW}", m[1]))
        elif m := take(rf"({NUMBER}) ({HIGH}|{LOW})(?:[- ]\w+ing)?", " top "):
            draft.limit = Limit(number(m[1]), not re.fullmatch(LOW, m[2]))
        elif m := take(rf"({HIGH})(?:[- ](?:selling|performing|sold))?", " top "):
            draft.limit = Limit(None, True)
        elif m := take(rf"({LOW})(?:[- ](?:selling|performing|sold))?", " top "):
            draft.limit = Limit(None, False)
        if m := take(rf"(?:show|give|list|name)(?: me| us)?(?: the| just| only)* ({NUMBER})"):
            draft.limit = Limit(number(m[1]), draft.limit.descending if draft.limit else True)
        draft.singular = bool(re.match(r"\s*(which|what|who)\b", f" {text}"))

        if m := take(r"(?:average|avg|mean) (order|basket|cart|invoice|transaction|ticket|booking|sale|rental) (?:value|size|amount|total)|(aov)"):  # fmt: skip
            draft.order_value = m[1] or "order"
        elif take(r"average|avg|mean", " "):
            draft.agg = "avg"
        elif take(r"median"):
            draft.agg = "median"
        elif take(r"maximum|max"):
            draft.agg = "max"
        elif take(r"minimum|min"):
            draft.agg = "min"
        draft.total = bool(re.search(r"\b(sum|total|add up)\b", text))
        draft.listing = bool(
            re.search(r"\b(list|show|display|give|find|which|who|details?|see)\b", text)
        )
        take(r"details? (?:of|about|for|on)|details?")
        return draft, rest

    # --- Matching words to the model ------------------------------------------------------

    def _match(
        self, rest: str, original: str, notes: list[str], share: bool = False
    ) -> tuple[list[Mention], list[str]]:
        words = re.findall(r"~\d+|[^\W_]+|[|,]", rest)
        capitals = set(re.findall(r"\b[A-Z][\w]*", original))
        known = {w.lower() for w in capitals}
        for i, word in enumerate(words):
            fixed = self._repair(words, i)
            if fixed:
                notes.append(f"Read “{word}” as “{fixed}”.")
                words[i] = fixed
        mentions: list[Mention] = []
        unknown: list[str] = []
        i = 0
        while i < len(words):
            found = self._longest(words, i, known, capitals, share)
            if found:
                size, meanings = found
                before = [w for w in words[max(0, i - 4) : i]]
                near = " ".join(before)
                mentions.append(
                    Mention(
                        " ".join(words[i : i + size]),
                        meanings,
                        before,
                        i,
                        i + size,
                        counted=bool(
                            re.search(
                                r"(how many|number of|count of|count|no of)"
                                r"( the| all| total| different| unique| distinct| our)*$",
                                near,
                            )
                        )
                        or words[i + size : i + size + 1] == ["count"]
                        or part_of_count(words[i : i + size])
                        # "Which country has the most customers?"
                        or bool(
                            re.search(r"\b(has|have|had|having|with|got|\w+ed)( the)? top$", near)
                        ),
                        excluded=bool({*before[-2:]} & EXCLUDE) or near.endswith("other than"),
                    )
                )
                i += size
                continue
            if words[i] in {"member", "members"} and mentions and mentions[-1].end == i:
                i += 1  # "staff member"
                continue
            if words[i] in UNITS and i and words[i - 1][0] == "~":
                notes.append(
                    f"I can't check that the data is in {words[i]}: only the number counts."
                )
                i += 1
                continue
            if words[i] not in STOP | EXCLUDE | {"other", "|", ","} and words[i][0] != "~":
                unknown.append(words[i])
            i += 1
        return mentions, unknown

    def _repair(self, words: list[str], i: int) -> str | None:
        word = words[i]
        if not word.isalpha() or word in STOP | EXCLUDE | NUMBERS.keys():
            return None
        if any(w in self.lexicon.vocabulary for w in self.lexicon.normal(word)):
            return None
        if any(word in key for key in self.lexicon.values) or (word,) in self.lexicon.terms:
            return None
        if self.lexicon.normal(word) in self.lexicon.terms or self.lexicon.partial([word]):
            return None
        return self.lexicon.correct(word)

    def _longest(
        self, words: list[str], i: int, known: set[str], capitals: set[str], share: bool
    ) -> tuple[int, list[Meaning]] | None:
        for size in range(min(8, len(words) - i), 0, -1):
            part = words[i : i + size]
            if any(w in {"|", ","} or w[0] == "~" for w in part):
                continue
            values = self.lexicon.values.get(tuple(part), [])
            if size == 1 and values and (part[0] in STOP or len(part[0]) <= 2):
                # "IN" can be a state and "in" is not, so short codes need capitals.
                values = values if part[0].upper() in capitals and part[0] != "in" else []
            if (
                part[-1] in STOP
                and size > 1
                and not values
                and self.lexicon.normal(" ".join(part)) not in self.lexicon.terms
            ):
                continue
            terms = list(self.lexicon.terms.get(self.lexicon.normal(" ".join(part)), []))
            if size == 1 and part[0] in STOP - {"order", "ordered", "value", "sum", "total"}:
                terms = []
            if part == ["order"] and i + 1 < len(words) and words[i + 1] == "by":
                terms = []
            if part[-1] in self.lexicon.flags:
                rate = self.lexicon.terms.get(self.lexicon.normal(f"{part[-1]} rate"), [])
                if share and rate:
                    return size, rate
                if {*words} & {"rate", "share", "percent"} or words[i - 1 : i] in (["by"], ["per"]):
                    values = []
                else:
                    terms = []
            if values and (not terms or part[0] in known):
                return size, values
            if terms:
                return size, terms
        return None

    # --- From words to a query ------------------------------------------------------------

    def _plan(self, question: str, text: str, previous: SemanticQuery | None) -> Plan:
        draft, rest = self._grammar(text, self._last_date(previous))
        notes = draft.notes
        rest = self._not_yet(rest, draft)
        mentions, unknown = self._match(rest, question, notes, draft.share)
        self._events(rest, mentions)
        names = {stem(t) for m in mentions for x in m.meanings for t in tokens(x.ref)}
        unknown = [w for w in unknown if stem(w) not in names]  # "rated PG-13", with a rating
        if draft.limit and draft.limit.count is None:
            # "The best customer" is one customer; "the best customers" are several.
            draft.singular |= any(
                "top" in m.before and (m.of("table") or m.of("column"))
                and m.text.split()[-1] == singular(m.text.split()[-1]) and not self._is_measure(m)
                for m in mentions
            )  # fmt: skip
        for word in list(unknown):
            partial = self.lexicon.partial([word]) if len(word) > 2 else []
            if partial and len(partial) <= 20:
                mentions.append(Mention(word, partial, [], 99, 99))
                unknown.remove(word)
        if unknown:
            words = join_words([f"“{w}”" for w in unknown])
            return Plan(
                "clarify",
                message=f"I don't know what {words} {'refers' if len(unknown) == 1 else 'refer'} to in this data, so I'd rather not"
                " guess. Try a column, a value or a period that is in the data.",
            )
        figure = any(m.of("metric") for m in mentions) or bool(draft.order_value)
        detail = any(self._is_detail(c.ref) for m in mentions for c in m.of("column"))
        starts_new = figure or detail or any(m.of("table") or m.counted for m in mentions)
        cue = bool(re.search(FOLLOW_UP, text)) and not (figure and draft.time.periods)
        cue = cue or (not figure and bool(re.match(r"(by|for|in|per|split by) ", text)))
        follow_up = previous is not None and (cue or not starts_new)
        base = previous if follow_up and not draft.missing else None
        self._who(text, mentions)
        without = self._without(rest, mentions, draft, base)
        if without:
            return Plan("query", query=without, notes=[*notes, *draft.time.notes])
        if re.search(r"\b(not|never|without)\b", rest) and not any(m.excluded for m in mentions):
            return Plan(
                "clarify",
                message="I'm not sure what “not” applies to. Try “excluding” with a value, or"
                " “customers without orders”.",
            )
        named = mentions or draft.order_value or draft.time.periods or draft.time.grain
        if not named and not base:
            if draft.limit or draft.drivers or draft.compare != "none":
                return self._choose(mentions, draft, base, notes)
            return Plan(
                "clarify",
                message="I couldn't find a figure or a group in that question. For example: "
                + "; ".join(suggestions(self.model)[:2]),
            )
        return self._choose(mentions, draft, base, notes)

    def _not_yet(self, rest: str, draft: Draft) -> str:
        """ "Rentals that have not been returned" are those without a return date."""
        match = re.search(r"\b(?:not|never)(?: been| yet)* (\w+ed|paid|sent)(?: yet)?\b", rest)
        if not match:
            return rest
        named = self._match(rest[: match.start()], "", [])[0]
        for name in (t.ref for m in named for t in m.of("table")):
            table = self.model.table(name)
            for column in table.columns if table else []:
                same = stem(tokens(column.name)[0]) == stem(match[1])
                if same and column.role is Role.TIME and column.nulls:
                    draft.missing.append(f"{name}.{column.name}")
                    return f"{rest[: match.start()]} {rest[match.end() :]}"
        return rest

    def _who(self, text: str, mentions: list[Mention]) -> None:
        """ "Who rented the most films" asks for a list of customers."""
        people = [
            t for word in ("customer", "employee") for t in self.model.tables
            if word in canonical(t.entity) and t.label_column
        ]  # fmt: skip
        if not re.match(r"who\b", text) or not people:
            return
        if any(
            {m.ref.partition(".")[0] for m in x.meanings} & {t.name for t in people}
            for x in mentions
        ):
            return
        name = f"{people[0].name}.{people[0].label_column}"
        mentions.insert(0, Mention("who", [Meaning("column", name, 2.6)], ["which"], 0, 0))

    def _events(self, rest: str, mentions: list[Mention]) -> None:
        """ "Who rented the most films" counts rentals: the verb names the table."""
        match = re.search(r"\b(\w+ed)\s+(?:the\s+)?top ", rest)
        if not match or any(m.of("metric") and not m.of("table") for m in mentions):
            return
        for table in self.model.tables:
            if stem(tokens(table.entity)[-1]) != stem(match[1]):
                continue
            place = len(re.findall(r"~\d+|[^\W_]+|[|,]", rest[: match.end()]))
            for index, mention in enumerate(mentions):
                if mention.start == place and mention.of("table"):
                    meaning = Meaning("table", table.name, 2)
                    mentions[index] = replace(mention, meanings=[meaning], counted=True)
                    return

    def _choose(
        self, mentions: list[Mention], draft: Draft, base: SemanticQuery | None, notes: list[str]
    ) -> Plan:
        """Try the readings of the question, best first, and keep the first that is possible."""
        first_error: QueryError | None = None
        candidates = self._metric_candidates(mentions, draft, base)
        for metric in candidates:
            extra: list[str] = []
            try:
                query = self._build(metric, mentions, draft, base, extra)
                if query.kind == "drivers":
                    Compiler(self.model).compile(
                        query.model_copy(update={"kind": "summary", "group_by": []})
                    )
                else:
                    Compiler(self.model).compile(query)
            except AmbiguousPath as error:
                choices = {}
                spoken = {w for m in mentions for w in self.lexicon.normal(m.text)}
                for ref, words in error.options:
                    swapped = query.model_dump_json().replace(f'"{error.field}"', f'"{ref}"')
                    choices[words] = SemanticQuery.model_validate_json(swapped)
                # "Paid by customers in India" has already said which one.
                said = [w for w in choices if {*self.lexicon.normal(w)} & spoken]
                if len(said) == 1:
                    extra.append(f"Read as {said[0]}.")
                    return Plan(
                        "query", query=choices[said[0]], notes=[*notes, *draft.time.notes, *extra]
                    )
                return Plan("clarify", message=f"{error} Which one do you mean?", choices=choices)
            except QueryError as error:
                first_error = first_error or error
                continue
            if draft.unnamed and query.metrics:
                info = self.model.metric(query.metrics[0].name)
                if info:
                    extra.insert(0, f"No figure was named, so {info.label} was used.")
            return Plan("query", query=query, notes=[*notes, *draft.time.notes, *extra])
        raise first_error or QueryError("I couldn't match that question to the data.")

    def _metric_candidates(
        self, mentions: list[Mention], draft: Draft, base: SemanticQuery | None
    ) -> list[MetricRef | None]:
        """Readings of the main figure. None means that records are listed, not calculated."""
        for mention in mentions:
            if mention.counted:
                tables = [m.ref for m in mention.of("table")]
                tables = tables or [
                    m.ref.removesuffix(".count")
                    for m in mention.of("metric")
                    if m.ref.endswith(".count")
                ]
                metrics = [m for m in mention.of("metric") if not m.ref.endswith(".count")]
                if tables:
                    return [MetricRef(name=f"{t}.count") for t in tables]
                if metrics:
                    return [MetricRef(name=m.ref) for m in metrics]
                columns = mention.of("column")
                if columns:
                    return [
                        MetricRef(name=m.ref.partition("@")[0], agg="count_distinct")
                        for m in columns
                    ]
        grouped = {id(m) for m in mentions if self._is_group(m)}
        for mention in mentions:
            found = [m for m in mention.of("metric") if not m.ref.endswith(".count")]
            if found and id(mention) not in grouped and not self._in_condition(mention, draft):
                values = {v.ref.partition(".")[0] for m in mentions for v in m.of("value")[:1]}
                groups = {c.ref.partition(".")[0] for m in mentions for c in m.of("column")[:1]}
                nearby = values | groups

                def order(meaning: Meaning, nearby: set[str] = nearby) -> float:
                    metric = self.model.metric(meaning.ref)
                    assert metric is not None
                    fixed = metric.additivity is Additivity.NONE and metric.table in nearby
                    return -meaning.weight - (2 if fixed else 0)

                found.sort(key=order)
                return [MetricRef(name=m.ref, agg=self._agg(m.ref, draft)) for m in found]
        listed = [m for m in mentions if m.of("table") and not self._is_group(m)]
        plain = not (
            draft.limit or draft.change_order or draft.share or draft.time.grain or draft.drivers
        )
        plain = plain and draft.agg == "default" and draft.compare == "none"
        only_groups = [m for m in mentions if m.of("column") and not m.of("table")]
        if listed and not base and not draft.order_value:
            refs = [m.ref for m in listed[0].of("table")]
            if draft.missing:
                return [None]
            listing = draft.listing or bool(draft.conditions)
            if (
                plain
                and listing
                and not only_groups
                and not any(self._is_group(m) for m in mentions)
            ):
                return [None]
            per = any({"per", "each"} & {*m.before[-1:]} for m in mentions)
            averaged = draft.agg == "avg" and (per or draft.time.average_over)
            if not (draft.limit or draft.change_order) and (draft.agg == "default" or averaged):
                return [MetricRef(name=f"{t}.count") for t in refs]
        if not listed and plain and not base:
            details = [c for m in mentions for c in m.of("column") if self._is_detail(c.ref)]
            if details and any(m.of("value") for m in mentions):
                return [None]
        if base and base.metrics:
            return [base.metrics[0]]
        if base and base.kind in {"rows", "without"}:
            return [None]
        if not self.model.primary_metric:
            raise QueryError("Which figure do you mean?")
        draft.unnamed = not draft.order_value
        names = [self.model.primary_metric]
        if draft.unnamed and draft.agg == "default":
            # The main figure may not fit the groups, as order totals don't fit products. Then
            # the quantity or the number of records of a more detailed table may.
            names += [m.name for m in self.model.metrics if m.label == "quantity"]
            detailed = sorted(self.model.tables, key=lambda t: -t.rows)
            names += [f"{t.name}.count" for t in detailed if self.model.outgoing()[t.name]]
        return [MetricRef(name=n, agg=self._agg("", draft)) for n in dict.fromkeys(names)]

    @staticmethod
    def _is_measure(mention: Mention) -> bool:
        return any(not m.ref.endswith(".count") for m in mention.of("metric"))

    def _is_detail(self, ref: str) -> bool:
        found = self.model.column(ref)
        return bool(found and found[1].role is Role.DETAIL)

    def _agg(self, name: str, draft: Draft) -> Any:
        if draft.time.average_over or draft.order_value:
            return "default"
        metric = self.model.metric(name)
        if draft.total and metric and metric.additivity is Additivity.NONE:
            return "default" if metric.unit == "share" else "sum"  # refused, with the reason
        return draft.agg

    @staticmethod
    def _is_group(mention: Mention) -> bool:
        if mention.counted or not (mention.of("column") or mention.of("table")):
            return False
        words = [w for w in mention.before if w not in {"the", "our", "all", "different"}]
        return bool(words) and words[-1] in GROUP_CUES

    def _in_condition(self, mention: Mention, draft: Draft) -> bool:
        """The metric only sets a limit: "customers with more than 5 orders"."""
        for condition in draft.conditions:
            after = " ".join(condition.after.split()[:3])
            before = re.split(r"\b(?:with|whose|having|where)\b", condition.before)
            if after.startswith(mention.text) or (len(before) > 1 and mention.text in before[-1]):
                return True
        return False

    def _build(
        self,
        metric: MetricRef | None,
        mentions: list[Mention],
        draft: Draft,
        base: SemanticQuery | None,
        notes: list[str],
    ) -> SemanticQuery:
        query = base.model_copy(deep=True) if base else SemanticQuery()
        model = self.model
        entity = ""
        if metric is None:
            if not base:
                tables = [t.ref for m in mentions for t in m.of("table")[:1]]
                details = [
                    c.ref for m in mentions for c in m.of("column") if self._is_detail(c.ref)
                ]
                values = [v.ref for m in mentions for v in m.of("value")[:1]]
                entity = tables[0] if tables else (values or details)[0].partition(".")[0]
                query.kind, query.entity = "rows", entity
                table = model.table(entity)
                shown = [d for d in details if d.startswith(f"{entity}.")]
                if shown and table:
                    name = table.label_column or (table.key or [table.columns[0].name])[0]
                    query.group_by = [f"{entity}.{name}", *shown]
            entity = query.entity or entity
        else:
            if base and base.metrics and metric.name != base.metrics[0].name:
                query.metrics = []
            query.metrics = [metric] if not (base and base.metrics) else query.metrics or [metric]
            if base and query.kind in {"rows", "without"}:
                query = SemanticQuery(metrics=[metric], filters=query.filters, period=query.period)
            found = model.metric(metric.name)
            entity = found.table if found else metric.name.partition(".")[0]
        if base and base.kind == "drivers" and not draft.drivers:
            query.kind = "summary"

        used: set[int] = set()
        self._add_filters(query, mentions, entity, used, notes)
        if metric is not None:
            self._add_more_metrics(query, metric, mentions, draft, used)
        self._add_groups(query, metric, mentions, draft, entity, used, notes, base)
        query.filters += [Filter(field=f, op="is_missing", values=[]) for f in draft.missing]
        self._add_conditions(query, metric, mentions, draft, entity)
        self._add_time(query, draft, base, notes)
        self._add_shape(query, draft, base)
        return query

    def _rank(self, meaning: Meaning, table: str) -> float:
        """Prefer names close to the figure, and customers over staff and suppliers."""
        target, _, via = meaning.ref.partition("@")
        name = target.partition(".")[0]
        paths = self.model.paths(table, name, via or None)
        found = self.model.table(name)
        score = meaning.weight - 0.15 * len(paths[0] if paths else [])
        score -= 0 if paths else 3
        entity = canonical(found.entity) if found else []
        score += (
            0.4 if "customer" in entity else -0.2 if {"employee", "supplier"} & {*entity} else 0
        )
        return score

    def _add_filters(
        self,
        query: SemanticQuery,
        mentions: list[Mention],
        table: str,
        used: set[int],
        notes: list[str],
    ) -> None:
        chosen: dict[tuple[str, str], list[str]] = {}
        for index, mention in enumerate(mentions):
            meanings = mention.of("value")
            if not meanings:
                continue
            used.add(index)
            beside = [
                (i, m)
                for i, m in enumerate(mentions)
                if (m.end == mention.start or m.start == mention.end)
                and not m.of("value")
                and (m.of("column") or m.of("table"))
            ]
            named = {c.ref for _, m in beside for c in m.of("column")}
            named_tables = {c.ref for _, m in beside for c in m.of("table")}
            fitting = [
                v for v in meanings
                if v.ref in named or v.ref.partition(".")[0] in named_tables
            ]  # fmt: skip
            if fitting:
                meanings = fitting
                for i, other in beside:
                    # "Beverages category" names the column; it isn't a request to group by it.
                    if not (other.of("metric") and not other.of("column")) and not (
                        self._is_group(other) or other.counted
                    ):
                        used.add(i)
            grouped = {g.partition("@")[0] for g in query.group_by}
            grouped |= {c.ref for m in mentions if self._is_group(m) for c in m.of("column")}
            best = max(meanings, key=lambda m: self._rank(m, table) + (m.ref in grouped))
            values = [m.value for m in meanings if m.ref == best.ref]
            others = sorted({m.ref for m in meanings if m.ref != best.ref})
            others = [o for o in others if self.model.paths(table, o.partition(".")[0])]
            if others and not fitting:
                listed = join_words([self._say(o) for o in others[:3]])
                notes.append(
                    f"“{best.value}” was read as {self._say(best.ref)}; it is also in {listed}."
                )
            chosen.setdefault((best.ref, "!=" if mention.excluded else "="), []).extend(values)
        for index, mention in enumerate(mentions):
            following = mention.text.split()
            if mention.of("table") and following[-1].isdigit():
                used.add(index)
        for (ref, op), values in chosen.items():
            query.filters = [f for f in query.filters if f.field != ref]
            query.filters.append(
                Filter(field=ref, op="=" if op == "=" else "!=", values=list(dict.fromkeys(values)))
            )
            if op == "=" and len(values) > 1 and len({v.lower() for v in values}) > 1:
                mentioned = [m for m in mentions if any(v.ref == ref for v in m.of("value"))]
                if len(mentioned) > 1 and ref not in query.group_by:
                    query.group_by.append(ref)  # "West and East" asks for both, side by side

    def _say(self, ref: str) -> str:
        found = self.model.column(ref)
        if not found:
            return ref
        table, column = found
        if column.name == table.label_column:
            return table.entity
        name = label(column.name)
        return name if table.entity in name else f"{table.entity} {name}"

    def _add_more_metrics(
        self,
        query: SemanticQuery,
        main: MetricRef,
        mentions: list[Mention],
        draft: Draft,
        used: set[int],
    ) -> None:
        """ "Revenue and quantity by region" asks for two figures."""
        for index, mention in enumerate(mentions):
            if index in used or self._in_condition(mention, draft):
                continue
            names = [m.ref for m in mention.of("metric")]
            if main.name in names:
                used.add(index)
                continue
            columns = [c.ref.partition("@")[0] for c in mention.of("column")]
            if mention.counted and main.name in columns:
                used.add(index)
                continue
            real = [n for n in names if not n.endswith(".count")]
            if mention.counted and names:
                real = names
            joined = {"and", ",", "with", "plus"} & {*mention.before[-2:]}
            only_table = bool(names) and not real and joined and not self._is_group(mention)
            if only_table and not draft.limit:
                real = names
            if not real or self._is_group(mention):
                continue
            base_table = main.name.partition(".")[0]
            real.sort(key=lambda n: n.partition(".")[0] != base_table)
            query.metrics.append(MetricRef(name=real[0], agg=self._agg(real[0], draft)))
            used.add(index)

    def _add_groups(
        self,
        query: SemanticQuery,
        metric: MetricRef | None,
        mentions: list[Mention],
        draft: Draft,
        table: str,
        used: set[int],
        notes: list[str],
        base: SemanticQuery | None,
    ) -> None:
        if metric is None:
            return
        groups: list[str] = []
        limit_per = None
        info = self.model.metric(metric.name)
        additive = bool(info and info.additivity is Additivity.FULL)
        for index, mention in enumerate(mentions):
            if index in used or mention.counted or self._in_condition(mention, draft):
                continue
            tables = [t.ref for t in mention.of("table")]
            if (
                mention.before[-1:] == ["by"]
                and PASSIVE & {*mention.before[-2:-1]}
                and mention.text != singular(mention.text)
            ):
                continue  # "paid by customers in India" is one figure; "by customer" is a list
            if (
                info
                and info.unit == "share"
                and info.table in tables
                and not self._is_group(mention)
            ):
                continue  # "percentage of active customers" is one figure
            per = bool({"per", "each"} & {*mention.before[-1:]})
            if draft.agg == "avg" and per and tables and additive and not query.average_over:
                query.average_over = tables[0]
                query.metrics[0] = MetricRef(name=metric.name)
                continue
            columns = mention.of("column")
            if not columns and tables:
                target = self.model.table(tables[0])
                if target and target.key and len(target.key) == 1:
                    columns = [Meaning("column", f"{target.name}.{target.key[0]}", 1)]
            if not columns:
                continue
            columns.sort(key=lambda c: -self._rank(c, table))
            best = columns[0]
            rivals = [
                c
                for c in columns[1:]
                if self._rank(c, table) > self._rank(best, table) - 0.65
                and self.model.paths(table, c.ref.partition(".")[0])
            ]
            if rivals:
                listed = join_words([self._say(c.ref) for c in rivals[:3]], "or")
                notes.append(f"“{mention.text}” was read as {self._say(best.ref)}, not {listed}.")
            if best.ref not in groups:
                groups.append(best.ref)
            if {"each", "every"} & {*mention.before[-1:]} or (
                draft.limit and len(groups) > 1 and {"per", "by"} & {*mention.before[-1:]}
            ):
                limit_per = best.ref
        kept = [g for g in query.group_by if g not in groups]
        if base and groups and base.group_by:
            values = {f.field for f in query.filters if len(f.values) > 1}
            kept = [g for g in kept if g in values and g not in base.group_by]
        query.group_by = [*kept, *groups]
        if draft.limit and limit_per and len(query.group_by) > 1:
            query.limit_per = limit_per
            query.group_by = [limit_per, *(g for g in query.group_by if g != limit_per)]
        elif draft.limit and draft.time.grain and query.group_by:
            query.limit_per = draft.time.grain
        if draft.order_value:
            query.average_over = self._order_table(draft.order_value, table)
            if query.average_over is None:
                query.metrics[0] = MetricRef(name=metric.name, agg="avg")

    def _order_table(self, word: str, table: str) -> str | None:
        wanted = set(canonical(word))
        near = [
            t for t in self.model.tables
            if len(t.key) == 1 and (t.name == table or self.model.paths(table, t.name))
        ]  # fmt: skip
        for words in (wanted, ORDER_LIKE):
            for candidate in near:
                if canonical(candidate.entity)[-1] in words:
                    return candidate.name
        return None

    def _key_group(self, table: Table) -> str | None:
        name = table.label_column or (table.key[0] if len(table.key) == 1 else None)
        return f"{table.name}.{name}" if name else None

    def _add_conditions(
        self,
        query: SemanticQuery,
        metric: MetricRef | None,
        mentions: list[Mention],
        draft: Draft,
        table: str,
    ) -> None:
        for condition in draft.conditions:
            named = [
                m for m in mentions
                if m.of("metric")
                and (
                    condition.after.strip().startswith(m.text)
                    or condition.before.strip().endswith((m.text, f"{m.text} is", f"{m.text} of"))
                )
            ]  # fmt: skip
            named.sort(key=lambda m: not condition.after.strip().startswith(m.text))
            refs = [m.ref for m in named[0].of("metric")] if named else []
            refs.sort(key=lambda r: r.partition(".")[0] != table)  # the records' own column first
            counted = metric is not None and metric.name.endswith(".count")
            own = self._own_amount(table) if (counted or metric is None) else None
            if (not refs and own) or (own and own in refs):
                query.filters.append(
                    Filter(field=own, op=condition.op, values=[f"{condition.value:g}"])
                )
                continue
            named_column = self.model.metric(refs[0]) if refs else None
            if (
                (counted or metric is None)
                and named_column and named_column.table == table and named_column.column
            ):  # fmt: skip
                query.filters.append(
                    Filter(
                        field=named_column.column,
                        op=condition.op,
                        values=[f"{condition.value:g}"],
                    )
                )
                continue
            if metric is None or (counted and (not refs or metric.name not in refs)):
                # "How many customers have more than 5 orders?" counts the groups that remain.
                target = self.model.table(table)
                group = self._key_group(target) if target else None
                if group is None:
                    raise QueryError("I can't tell what that limit applies to.")
                query.count_groups = any(m.counted for m in mentions)
                query.kind, query.entity = "summary", None
                query.group_by = [group]
                name = refs[0] if refs else (self.model.primary_metric or "")
                query.metrics = [MetricRef(name=name)]
            elif refs and metric.name not in refs:
                name = refs[0]
                if name not in {m.name for m in query.metrics}:
                    query.metrics.append(MetricRef(name=name))
            else:
                name = metric.name
            if not query.group_by and not query.grain and not draft.time.grain:
                raise QueryError("That limit needs a group, such as customers or products.")
            query.having.append(Having(metric=name, op=condition.op, value=condition.value))

    def _own_amount(self, table: str) -> str | None:
        """The money column of the listed records themselves: "orders over 500"."""
        amounts = [
            m for m in self.model.metrics
            if m.table == table and m.unit == "money" and m.column and m.agg == "sum"
        ]  # fmt: skip
        amounts.sort(key=lambda m: -len({"revenue", "sales"} & {*m.synonyms}))
        return amounts[0].column if amounts else None

    def _add_time(
        self, query: SemanticQuery, draft: Draft, base: SemanticQuery | None, notes: list[str]
    ) -> None:
        time = draft.time
        if time.grain:
            query.grain = time.grain
        elif time.trend and not query.grain:
            query.grain = "month"
        if time.average_over:
            query.average_over = time.average_over
        if draft.compare != "none":
            query.compare = draft.compare
        if len(time.periods) == 1:
            query.period = time.periods[0]
        elif len(time.periods) == 2:
            older, newer = sorted(time.periods, key=lambda p: p.start or date.min)
            query.period, query.compare_period, query.compare = newer, older, "custom"
            query.grain = None
        elif len(time.periods) > 2:
            starts = [p.start for p in time.periods if p.start]
            ends = [p.end for p in time.periods if p.end]
            query.period = Period(start=min(starts), end=max(ends))
        last = self._last_date(query)
        bounded = query.period is not None and query.period.start and query.period.end
        if draft.drivers:
            query.kind = "drivers"
            query.grain, query.limit, query.sort = None, None, None
            if query.compare in {"none", "custom"} and len(time.periods) < 2:
                query.compare = "previous_period"
            if not bounded and last:
                unit = (base.grain if base else None) or "month"
                query.period = self._complete(last, unit)
                notes.append(f"No period was named, so the last complete {unit} was used.")
        elif query.compare in {"previous_period", "previous_year"} and not bounded:
            if query.group_by and not query.grain and last:
                query.period = self._complete(last, "year")
                notes.append("No period was named, so the last complete year was used.")
            elif not query.grain:
                query.grain = "year"

    @staticmethod
    def _complete(last: date, unit: Grain) -> Period:
        start = floor(last, unit)
        period = span(start, unit)
        return period if period.end == last else span(back(start, unit, 1), unit)

    def _add_shape(self, query: SemanticQuery, draft: Draft, base: SemanticQuery | None) -> None:
        if draft.running:
            query.running_total = True
            query.grain = query.grain or "month"
        if draft.share and len(query.metrics) > 1:
            raise QueryError(
                "I can give each group's share of a total, but I can't divide one figure by another."
            )
        if draft.share and query.metrics:
            info = self.model.metric(query.metrics[0].name)
            if info and info.unit == "share":
                pass  # "percentage of products discontinued" is itself the rate
            else:
                query.share = True
                single = [f for f in query.filters if f.op == "=" and len(f.values) == 1]
                if single and not query.group_by:
                    # The share of one value needs the total of all values.
                    query.filters.remove(single[0])
                    query.group_by = [single[0].field]
                    query.show_only = [single[0]]
        if query.kind != "summary" or not (draft.limit or draft.change_order):
            return
        limit = draft.limit or Limit()
        if draft.change_order:
            query.sort = draft.change_order
        elif query.group_by or query.grain:
            query.sort = "metric_desc" if limit.descending else "metric_asc"
        elif query.metrics and query.metrics[0].agg == "default":
            info = self.model.metric(query.metrics[0].name)
            if info and info.agg != "count" and not info.parts:
                name = "max" if limit.descending else "min"
                query.metrics[0] = MetricRef(name=info.name, agg=name)
            return
        query.limit = limit.count or (1 if draft.singular else 10)

    # --- "Customers without orders" -------------------------------------------------------

    def _without(
        self, rest: str, mentions: list[Mention], draft: Draft, base: SemanticQuery | None
    ) -> SemanticQuery | None:
        pattern = (
            r"\b(?:without(?: any)?|with (?:no|zero)|(?:have|has|had) no|"
            r"(?:have |has |had |did |do |does |were |was )?(?:not|never)(?: been)?)\b"
        )
        match = re.search(pattern, rest)
        if not match:
            return None
        cut = len(re.findall(r"~\d+|[^\W_]+|[|,]", rest[: match.start()]))
        left = [m for m in mentions if m.start < cut and (m.of("table") or m.of("column"))]
        right = [m for m in mentions if m.start >= cut and m.of("table")]
        verb = re.search(
            r"\b(order|buy|bought|purchase|sold|sell|rent|place|paid|pay|used?|visit)\w*\b",
            rest[match.end() :],
        )
        event = next(
            (
                t.name
                for t in self.model.tables
                if verb and stem(tokens(t.entity)[-1]) == stem(verb[0])
            ),
            None,
        )
        if not left or not (right or verb):
            return None
        tables = [t.ref for m in left for t in m.of("table")]
        if not tables:
            return None
        entity = tables[0]
        if right:
            other = right[0].of("table")[0].ref
        elif event:
            other = event
        else:
            primary = self.model.metric(self.model.primary_metric or "")
            other = primary.table if primary else ""
        if not self.model.paths(other, entity) or entity == other:
            return None
        counted = any(m.counted for m in left)
        query = SemanticQuery(kind="without", entity=entity, other=other, count_groups=counted)
        rest_mentions = [m for m in mentions if m.of("value")]
        self._add_filters(
            query, [replace(m, excluded=False) for m in rest_mentions], other, set(), []
        )
        query.group_by = []
        if draft.time.periods:
            query.period = draft.time.periods[0]
        return query


def part_of_count(words: list[str]) -> bool:
    """The phrase is itself a count, such as "number of orders"."""
    return words[:2] in (["number", "of"], ["count", "of"]) or words[-1] == "count"


def suggestions(model: SemanticModel) -> list[str]:
    """Example questions that this data can answer."""
    metric = model.metric(model.primary_metric or "")
    if metric is None:
        return []
    table = model.table(metric.table)
    result = []
    entities: list[tuple[int, str]] = []
    groups: list[tuple[int, str]] = []
    for other in model.tables:
        paths = model.paths(metric.table, other.name)
        if len(paths) != 1:
            continue
        for column in other.columns:
            if column.role is not Role.DIMENSION or column.type != "text":
                continue
            if column.name == other.label_column and column.distinct > 5:
                entities.append((len(paths[0]), other.entity))
            elif 2 <= column.distinct <= 30 and "name" not in column.name:
                groups.append((len(paths[0]), label(column.name)))
    if entities:
        result.append(f"Top 5 {plural(min(entities)[1])} by {metric.label}")
    if groups:
        result.append(f"{metric.label.capitalize()} by {min(groups)[1]}")
    if table and table.default_time:
        result.append(f"{metric.label.capitalize()} by month")
        result.append(f"Why did {metric.label} change last month?")
    return result


__all__ = ["GRAINS", "RulePlanner", "suggestions"]
