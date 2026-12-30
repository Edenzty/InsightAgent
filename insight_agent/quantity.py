"""Conservative local evidence checks for Chinese quantity questions."""

from dataclasses import dataclass
import re

from .retrieval import tokens


_TIME = ("工作日", "毫秒", "秒钟", "分钟", "小时", "个月", "秒", "天", "周", "年")
_COUNT = tuple("个名位人张台份条件间本辆家组")
_UNITS = (*_TIME, "字符", "字节", "次", "页", "元", "字", "GB", "MB", "KB", *_COUNT)
_UNIT = "|".join(_UNITS)
_ASK = re.compile(rf"(?:多少|几)\s*({_UNIT})|多久|多长时间", re.I)
_VALUE = re.compile(
    rf"(?<![\d.第每])(?:\d+(?:\.\d+)?|[零〇一二三四五六七八九十百千万两]+|半)"
    rf"\s*({_UNIT})",
    re.I,
)
_SENTENCE = re.compile(r"[^。！？；;\n]+[。！？；;]?")
_FILLER = re.compile(
    r"请问|请告诉我|最[多少长短高低大]|上限|下限|可以|允许|需要|应该|"
    r"每[个名位台份间张]|应在|可在|能否|必须|能够|之后|以内|之内|"
    r"有效期|期限|时限|时间|多长|限定|规定|一般|通常"
)
_UPPER = re.compile(r"最多|最长|至多|不超过|不得超过|上限")
_LOWER = re.compile(r"至少|最少|最短|不得少于|下限")
_DURATIONS = (
    re.compile(r"有效期|有效时长|过期|失效"),
    re.compile(r"保留|保存|留存|存储"),
    re.compile(r"耗时|办理|处理时间|用时"),
    re.compile(r"间隔|频率|周期"),
)


def _anchors(text):
    return {t for t in tokens(_FILLER.sub(" ", text)) if len(t) >= 2}


def _scope_matches(subject, context):
    """Require content words in the local clause, not in a title or another fact."""
    terms = _anchors(subject)
    shared = terms.intersection(tokens(context))
    if not shared or len(shared) * 2 < len(terms):
        return False
    # Shared words like “记录保存” cannot make 入库记录 stand in for 出库记录.
    prefix = re.sub(
        r"^(?:在|对于|关于|一个|单个|这个|的)+", "", _FILLER.sub(" ", subject).strip()
    )
    first = re.match(r"[\u4e00-\u9fff]{2}|[A-Za-z][A-Za-z0-9_]+", prefix)
    return not first or first[0].casefold() in context.casefold()


@dataclass(frozen=True)
class Quantity:
    query: str
    before: str
    unit: str
    after: str

    def matches(self, clause):
        if (_UPPER.search(self.before) and _LOWER.search(clause)) or (
            _LOWER.search(self.before) and _UPPER.search(clause)
        ):
            return False
        for value in _VALUE.finditer(clause):
            unit = value[1].lower()
            if self.unit == "时长":
                if unit not in _TIME:
                    continue
            elif unit != self.unit:
                continue
            if unit in _TIME:
                requested = {
                    i
                    for i, pattern in enumerate(_DURATIONS)
                    if pattern.search(self.before)
                }
                present = {
                    i for i, pattern in enumerate(_DURATIONS) if pattern.search(clause)
                }
                if requested and present and requested.isdisjoint(present):
                    continue
            left, right = clause[: value.start()], clause[value.end() :]
            # “每个项目有几名负责人” and its inverse can share every noun.
            # Require the counted object next to the right side of the numeral.
            if self.unit in _COUNT and self.after:
                if not right.lstrip().startswith(self.after):
                    continue
            elif self.after and not _scope_matches(self.after, right):
                continue
            context = left if self.unit in _COUNT else left + " " + right
            if _scope_matches(self.before, context):
                return True
        return False

    def passage(self, text):
        """Return only verbatim text, including conditions in the same sentence."""
        for sentence in _SENTENCE.finditer(text):
            # An omitted subject can carry into “，最多 …”. Never reuse
            # a subject after another measurement or across a sentence break.
            prefix = ""
            for clause in re.split(r"[，,]", sentence.group()):
                if self.matches(clause):
                    return sentence
                if prefix and re.match(
                    r"\s*(?:最多|至多|最长|至少|不得超过|上限)", clause
                ):
                    if self.matches(prefix + " " + clause):
                        return sentence
                prefix = "" if _VALUE.search(clause) else prefix + " " + clause
        return None


def multiple_quantities(query):
    first = _ASK.search(query)
    return bool(first and _ASK.search(query, first.end()))


def exact_count_sentence(question, text):
    """Single short manual only. The whole count sentence must match literally."""
    match = re.fullmatch(
        rf"(每[\u4e00-\u9fff]{{3,15}}(?:最多|至少)[\u4e00-\u9fff]{{1,8}})"
        rf"(?:几|多少)([{''.join(_COUNT)}])([\u4e00-\u9fff]{{2,10}})[？?]?",
        question.strip(),
    )
    if not match or multiple_quantities(question):
        return False
    prefix, unit, target = match.groups()
    main, _, tail = text.strip().partition("。")
    if tail:
        # A second, independent instruction such as “服务器必须登记” is OK.
        # Reject extra measurements, exceptions, and references to this rule.
        if not re.fullmatch(
            r"[\u4e00-\u9fff]{2,8}(?:必须|需要|应当)[\u4e00-\u9fff]{2,8}。?", tail
        ) or (
            re.search(r"该|此|其|上述|除外|取消|作废|废止|特殊|例外|但|调整", tail)
            or _VALUE.search(tail)
            or set(tokens(question)) & set(tokens(tail))
        ):
            return False
    return bool(
        re.fullmatch(
            rf"{prefix}\s*(?:[0-9]{{1,8}}|[一二三四五六七八九十百千万两零]{{1,9}})"
            rf"\s*{unit}{target}",
            main,
        )
    )


def requested_quantity(query):
    ask = _ASK.search(query)
    if not ask:
        return None
    unit = ask[1].lower() if ask[1] else "时长"
    tail = query[ask.end() :].strip(" 。？?呢啊吗")
    tail = re.split(r"[，,。！？；;]", tail)[0]
    tail = re.sub(
        r"^(?:之内|以内|之后|以后|内|后|才|就|应当|需要|必须|可以|会|能|要)+", "", tail
    )
    return Quantity(query, query[: ask.start()], unit, tail)
