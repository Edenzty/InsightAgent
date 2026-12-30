"""Narrow, inspectable constraints for the offline handbook workflow."""

import re
from dataclasses import dataclass
from unicodedata import normalize


def compact(value):
    return "".join(normalize("NFKC", value).casefold().split())


_GENERIC = re.compile(
    r"能不能|能否|可以|麻烦|请问|请|拜托|能|可不可以|能帮|方便|帮忙|帮我|帮|给我|"
    r"看看|看一下|看下|怎么弄|怎么处理|怎么办|怎么解决|怎么修复|解决|修复|排查|检查|处理|"
    r"一下|一下子|这个|那个|这里|这边|我这儿|我这|这|它|我|现在|好像|一直|还是|依然|总是|又|"
    r"不行|不对|不成功|用不了|没反应|没用|失败|报错|错误|有问题|出问题|异常|问题|"
    r"了|的|吗|嘛|呢|啊|呀|吧|啦|下|[，,。.!！?？、…~～]"
)


def vague_request(query):
    """Only ask for context when the whole utterance is a generic plea or symptom."""
    value = compact(query)
    return bool(
        re.search(
            r"不行|不对|失败|出问题|有问题|报错|用不了|没反应|不成功|异常|帮忙|帮我",
            value,
        )
        and not _GENERIC.sub("", value)
    )


_SHORT_STATUS = re.compile(
    r"(?:那|如果|要是|还有|改成|换成|改为|换为|其实是|是)*"
    r"([1-5]\d\d)(?:呢|怎么办|怎么处理|怎么排查|是什么意思|是什么|如何处理)?[？?。]?"
)
_CORRECTION = re.compile(
    r"(?:说错了?|写错了?|记错了?|口误|更正|改为|换成|改成|其实是|应该是|而是)"
    r"[\s，,：:。]*"
)


def status_followup(query, previous, http_codes):
    """A new explicit code replaces the earlier one unless a comparison is requested."""
    supplied = http_codes(query)
    if supplied:
        if re.search(r"比较|对比|差别|区别|异同", query):
            if len(supplied) == 1 and re.search(
                "上面|上一个|之前|刚才|前面|这个", query
            ):
                prior = http_codes(previous) - supplied
                if len(prior) == 1:
                    return "HTTP " + next(iter(prior)) + " " + query
            return query
        if re.search(r"不是\s*HTTP", query, re.I):
            last = re.split(r"[,，]\s*(?:而?是|实际为)", query)[-1]
            if http_codes(last):
                return last
        corrections = list(_CORRECTION.finditer(query))
        if corrections:
            corrected = query[corrections[-1].end() :]
            if http_codes(corrected):
                return corrected
        return query
    match = _SHORT_STATUS.fullmatch(compact(query))
    if match and http_codes(previous):
        return "HTTP " + match[1] + " 怎么排查"
    return None


# Require the object of a listing or the event of a date question. Matching an
# incidental term such as "发布" or a course subject cannot support the answer.
_LIST = re.compile(
    r"(?:列出|列举|推荐|查找|罗列|有哪些|展示|清单|名单|列表).{0,42}?"
    r"(?:发布|推出|更新|上架|公布|上映|发行|上线|新增|开放|检索到)的"
    r"([^？?，,。！!；;]{2,24})$"
)
_WHEN = re.compile(
    r"的([^的，,。！？?；;]{2,20}?)(?:安排在|定在|是|在)?"
    r"(?:哪一天|哪天|几号|何时|几月几日|什么时候|几点)"
)
_DAY_IN_TEXT = re.compile(
    r"\d{1,4}[-/.年月]\d{1,2}|[0-9一二三四五六七八九十两]+[号日点时]|"
    r"(?:周|星期|礼拜)[一二三四五六日天]|[0-9]{1,2}[:：][0-9]{2}|当天|次日|每月|每天|工作日"
)


@dataclass(frozen=True)
class Subject:
    term: str
    scheduled: bool
    owner: str = ""

    def present(self, hit, quote):
        return any(
            self.term in compact(part)
            for part in [hit.get("title", ""), hit.get("section", ""), quote]
        ) and (
            not self.owner
            or any(
                self.owner in compact(part)
                for part in [hit.get("title", ""), hit.get("section", ""), quote]
            )
        )

    def supports(self, hit, quote):
        if not self.present(hit, quote):
            return False
        if not self.scheduled:
            return True
        # Do not transfer a deadline from another sentence or event.
        for part in re.split(r"[。！？;\n；!?，,]", quote):
            if self.term not in compact(part) or not self.present(hit, part):
                continue
            if _DAY_IN_TEXT.search(part) and not re.search(
                "未定|待定|另行通知|尚未确定", part
            ):
                return True
        return False


def requested_subject(query):
    value = compact(query).rstrip("?。!")
    if match := _LIST.search(value):
        term = re.sub(r"^(?:所有|全部|最新|新的|新(?=修订|版本))", "", match[1])
        term = re.sub(r"(?:的)?(?:名单|列表|清单|有哪些|都有哪些|吧|呢)$", "", term)
        if len(term) >= 2:
            return Subject(term, False)
    if match := _WHEN.search(value):
        term = match[1]
        if term not in {"时间", "日期", "开放时间", "营业时间", "截止时间", "具体时间"}:
            prefix = re.split(r"[,。?!;]", value[: match.start()])[-1]
            owner = re.sub(r"^(?:请问|请查|这个|这门|那个|那门|我想知道)", "", prefix)
            if not re.fullmatch(
                r".{1,16}(?:课程|校区|分校|门店|分店|学院|部门|项目)", owner
            ):
                owner = ""
            return Subject(term, True, owner)
    return None
