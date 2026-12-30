"""Conservative evidence requirements for explicit schedules and fees."""

from dataclasses import dataclass
import re

from .retrieval import tokens


_DAY = re.compile(
    r"(?<![个数半几多\d一二三四五六七八九十两])(?:非工作日|工作日)"
    r"|(?:法定)?节假日|周末|双休日|(?:周|星期|礼拜)[一二三四五六日天]"
)
_FEE = re.compile(
    r"多少钱|多少(?:元|块钱|费用|押金|运费|手续费|工本费)|(?:怎么|如何)收费"
    r"|(?:是否|需要|能否|可以|要不要|会不会)(?:免费|收费|免运费)"
    r"|(?:免费|收费|免运费)吗"
    r"|(?:费用|收费|价格|票价|押金|租金|手续费|工本费|运费|收费标准)(?:为|是)?多少"
)
_SPECIFIC = re.compile(r"押金|租金|手续费|工本费|运费|票价")
_PRICE = re.compile(
    r"(?:\d+(?:\.\d+)?|[一二三四五六七八九十百千万两零半]+)\s*(?:元|角|块钱|人民币)"
    r"|[¥￥]\s*\d+|(?<!不)免费|免收|免运费|不收取|不收费|无须付费|无需付费"
)
_SPLIT = re.compile(r"[，,；;。！？\n]")
_EVENT = {
    "遗失": re.compile(r"遗失|丢失|丢了|弄丢|遗落"),
    "损坏": re.compile(r"损坏|破损|损毁|弄坏|摔坏"),
    "逾期": re.compile(r"逾期|超期|超时|过期"),
    "补办": re.compile(r"补办|补发|补领|重办"),
    "续费": re.compile(r"(?<!手)续费|续期|续办|续租|续约"),
    "取消": re.compile(r"取消|撤销|退订"),
    "首次": re.compile(r"首次|首年|初次|初办|新办|第一次"),
}
_COMPENSATION = re.compile(r"赔偿|赔付|赔款|赔多少|免赔")
_NOISE = re.compile(
    r"请问|在哪里|哪[个里儿]|怎么|如何|需要|可以|多少|是否|什么时候|"
    r"能否|有没有|多少钱|免费|收费|费用|什么|时间|从哪|在哪|哪天|"
    r"归还|借用|借来|租用|要赔|得赔|支付|收取"
)


def _topic(text):
    cleaned = _NOISE.sub(" ", _SPECIFIC.sub(" ", _FEE.sub(" ", _DAY.sub(" ", text))))
    # The same action (e.g. late return) can apply to two different items.
    for pattern in (*_EVENT.values(), _COMPENSATION):
        cleaned = pattern.sub(" ", cleaned)
    return frozenset(t for t in tokens(cleaned) if len(t) >= 2)


def _days(text):
    days = set()
    for match in _DAY.finditer(text):
        word = match[0]
        if word in {"周末", "双休日"}:
            days.update(("周六", "周日"))
        elif word.startswith(("星期", "礼拜", "周")):
            days.add("周" + ("日" if word[-1] == "天" else word[-1]))
        else:
            days.add(word.removeprefix("法定"))
    return frozenset(days)


def _events(text):
    found = {name for name, pattern in _EVENT.items() if pattern.search(text)}
    if not found.intersection({"损坏", "遗失"}) and _COMPENSATION.search(text):
        found.add("赔偿")
    return frozenset(found)


@dataclass(frozen=True)
class Detail:
    days: frozenset[str]
    fee: bool
    item: str
    topic: frozenset[str]
    events: frozenset[str]

    @property
    def label(self):
        return "、".join(
            sorted(self.days)
            + sorted(self.events)
            + ([self.item or "收费依据"] if self.fee else [])
        )

    def _fits(self, clause, prior):
        if self.days and not self.days.issubset(_days(clause)):
            return False
        if not self.fee:
            return True
        if self.events:
            if not self.events.issubset(_events(clause)):
                return False
            if self.topic and self.topic.isdisjoint(tokens(clause)):
                # “图书借阅免费，超期后，每日 2 元” omits the subject after the comma.
                omitted = any(pattern.match(clause) for pattern in _EVENT.values())
                if not omitted or self.topic.isdisjoint(tokens(prior)):
                    return False
        if self.item and any(word != self.item for word in _SPECIFIC.findall(clause)):
            return False
        return self.item in clause and bool(_PRICE.search(clause))

    def matches(self, text):
        if self.topic and self.topic.isdisjoint(tokens(text)):
            return False
        if self.days and not self.days.issubset(_days(text)):
            return False
        if not self.fee:
            return True
        return any(
            self._fits(context, prior) for _, _, context, prior in self._contexts(text)
        )

    def _contexts(self, text):
        """Only inherit an unpriced condition across one comma, e.g. 逾期后，每天 1 元."""
        start = 0
        sentence = 0
        prefix = ""
        for boundary in [*_SPLIT.finditer(text), None]:
            end = boundary.start() if boundary else len(text)
            clause = text[start:end]
            inherit = (
                prefix
                and self.events
                and not _events(clause)
                and not _days(clause)
                and re.match(
                    r"\s*(?:每|按|收|免|应|需|须|另|工本费|手续费|赔偿)", clause
                )
            )
            yield (
                start,
                end,
                (prefix + clause if inherit else clause),
                text[sentence:start],
            )
            if not boundary:
                break
            if boundary[0] not in {"，", ","}:
                sentence = boundary.end()
            prefix = (
                clause
                if boundary[0] in {"，", ","} and not _PRICE.search(clause)
                else ""
            )
            start = boundary.end()

    def supports_phrase(self, text, phrase):
        """The model's exact selection must belong to the right local condition."""
        start = text.index(phrase)
        end = start + len(phrase)
        if not self.matches(text) or (self.fee and not _PRICE.search(phrase)):
            return False
        return any(
            left <= start and end <= right and self._fits(context, prior)
            for left, right, context, prior in self._contexts(text)
        )


def requested_detail(query):
    days = _days(query)
    fee = bool(_FEE.search(query))
    if not days and not fee:
        return None
    item = _SPECIFIC.search(query) if fee else None
    return Detail(
        days,
        fee,
        item[0] if item else "",
        _topic(query),
        _events(query) if fee else frozenset(),
    )
