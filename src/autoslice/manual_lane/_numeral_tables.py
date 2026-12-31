"""Constant character tables, anchored regexes, and sub-parsers for `numeral_norm`."""

from __future__ import annotations

import re

# ---- Character sets & unit tables ----

_DIGITS_STD = ("零", "一", "二", "三", "四", "五", "六", "七", "八", "九")
_D_1_9: dict[str, int] = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_D_LEAD: dict[str, int] = {**_D_1_9, "两": 2}
_ZERO_CHARS = frozenset("零〇")
_D_0_9: dict[str, int] = {"零": 0, "〇": 0, **_D_1_9}
_N_CN_STR = "零〇一二两三四五六七八九十百千万"
_N_CN = frozenset(_N_CN_STR)
_N_ALL = frozenset(_N_CN_STR + "点0123456789.")
_N_ALL_CLASS = _N_CN_STR + r"点0-9."

UNITS_ANY: tuple[str, ...] = (
    "个小时", "分钟", "小时", "秒钟", "秒", "毫秒",
    "千克", "公斤", "克", "斤", "公里", "千米", "厘米", "毫米", "米",
    "毫升", "升", "块钱", "元", "岁",
)
UNITS_COUNT: tuple[str, ...] = ("个月", "天", "周", "星期", "年")
UNITS_COUNT_SET = frozenset(UNITS_COUNT)
UNITS_ALL_SORTED: tuple[str, ...] = tuple(
    sorted((*UNITS_ANY, *UNITS_COUNT), key=lambda u: (-len(u), (*UNITS_ANY, *UNITS_COUNT).index(u)))
)
_UNIT_ALT = "|".join(re.escape(u) for u in UNITS_ALL_SORTED)

# ---- Anchored lexers (bounded, ReDoS-free) ----

_TITLE_RE = re.compile(r"《[^》]*》")
_WEEKDAY_RE = re.compile(r"(星期|礼拜|周)([一二三四五六日天])")
_ARABIC_INT_END_RE = re.compile(r"(?:^|[^0-9.])([0-9]+)$")

# Left-boundary exemptions (L3) & determiners (L4)
_SHU_EXEMPT_LEFT = frozenset({
    "倒数", "次数", "人数", "分数", "字数", "岁数", "度数", "个数", "天数", "年数",
    "参数", "系数", "读数", "总数", "尾数", "基数", "偶数", "奇数",
})
_JIN_EXEMPT_LEFT = frozenset({"最近", "附近", "靠近", "走近", "临近"})
_SINGLE_ONE_DETERMINERS = frozenset("上下每这那前后同某哪头首次末另唯统万纯清")

# L5: spatial vs duration framing for 四周
_SIZHOU_SPATIAL_LEFT_RE = re.compile(
    r"(?:环顾|看着|看了看|望了望|扫视|注视|打量|张望|审视|观察着?|警惕|防备|查看|检查|"
    r"看|望|向|往|朝|在|绕着?|围着?|沿着?|遍布|布满|照亮|"
    r"房间|屋子|房子|广场|院子|村子|城墙|湖边|公园|学校|操场|桌子|墙壁?|四周)的?$"
)
_SIZHOU_SPATIAL_RIGHT_RE = re.compile(
    r"^(?:围|边|遭|都是|全是|一片|寂静|无人|空无|静悄悄|漆黑|黑暗|弥漫|环绕|"
    r"的(?:环境|风景|墙壁|声音|空气|人|树|房子|情况|动静))"
)
_SIZHOU_DURATION_LEFT_RE = re.compile(
    r"(?:连续|整整|足足|长达|为期|历时|每隔|短短|等了|过了|花了|用了|待了|住了|休了|隔了|"
    r"请了|撑了|坚持了?|持续了?|大概有?|大约|差不多|不到|超过|将近|一共|总共才?|至少|最多|"
    r"已经|快|最近|过去|未来|接下来|这|那|前|后|上|下|每)$"
)
_SIZHOU_DURATION_RIGHT_RE = re.compile(
    r"^(?:后|前|内|以内|以来|左右|上下|时间|多|零|半|都|才|就|里|"
    r"的(?:训练|课程|计划|安排|假期|工期|周期|时间|实习|封闭|集训))"
)

# R1: single-char unit right compound morpheme veto table
_RIGHT_COMPOUND_RE: dict[str, re.Pattern[str]] = {
    "周": re.compile(r"^(?:围|边|遭|全|到|密|旋|折|年|期|岁|末|刊|报|长|角|身|游|转|目)"),
    "天": re.compile(r"^(?:王|下|堂|地|使|才|气|空|亮|黑|梯|台|线|鹅|赋|分|性|命|敌|灾|涯|津|坛|安|猫|秤|蝎|真|然)"),
    "年": re.compile(r"^(?:级|代|度|轻|龄|限|迈|华|关|初|底|末|份|纪|少|轮|假|糕|货|画|鉴|谱|薪|租|会)"),
    "岁": re.compile(r"^(?:月|末|首|寒|除|数)"),
    "元": re.compile(
        r"^(?:[一二三四五六七八九十百]+次|次|旦|年|宵|勋|首|凶|气|神|祖|宝|素|音|论|帅|老|配|朝|代|"
        r"月|日|器件|件|宇宙|方程|函数|线性|多项式|关系|运算|组|号)"
    ),
    "米": re.compile(r"^(?:饭|粥|粉|线|粒|酒|汤|糊|糕|糠|兰|哈|奇|诺)"),
    "克": re.compile(r"^(?:服|制|扣|星|敌|己|隆|劳|格|斯|莱|兰|什|里|拉)"),
    "升": re.compile(r"^(?:级|职|温|高|起|空|学|值|华|腾|降|旗|堂|迁|仙|天)"),
    "斤": re.compile(r"^(?:斤|两)"),
    "秒": re.compile(r"^(?:杀|懂|回|变|删|退|选|射|赞|拍|速|针|表)"),
}

# R2: unit interpolation & half-tail retention
_INTERP_UNITS = frozenset({"米", "斤", "元", "秒", "升", "克", "公斤", "公里", "小时", "个小时"})
_BAN_COMPOUND_RE = re.compile(
    r"^半(?:价|途|夜|天|个|年|月|日|小时|分钟|秒|生|辈|边|空|路|晌|截|死|醉|醒|推|信|真|假|"
    r"斤|两|数|成品|导体|球|径|场|决赛|自动|透明|开放|永久|壁|点|句|步|声|口|张|杯|碗|瓶)"
)
_INTERP_TAIL_RE = re.compile(r"(?:[零〇0][一二三四五六七八九1-9]|[一二三四五六七八九1-9][零〇一二三四五六七八九0-9]?)")
_CLASSIFIER_AFTER_TAIL_RE = re.compile(
    rf"^(?:[{_N_ALL_CLASS}]|{_UNIT_ALT}|"
    r"个|块|张|条|根|件|次|遍|回|趟|场|步|下|份|套|位|名|人|只|头|辆|架|艘|栋|层|间|页|章|节|"
    r"句|字|行|段|题|道|局|把|轮|盘|集|期|季|部|首|支|碗|杯|瓶|袋|盒|箱|包|顿)"
)

# R3: midnight clock predicates on 零点一 / 零点三
_MIDNIGHT_ONE_RE = re.compile(rf"^(?:到(?![{_N_ALL_CLASS}])|过|刚过|整|钟|刻)")
_MIDNIGHT_THREE_RE = re.compile(r"^刻")

# Local yuri role & mahjong context lexers
_MAHJONG_VETO_RE = re.compile(
    r"麻将|日麻|川麻|立直|清一色|混一色|纯一色|绿一色|字一色|凑一色|一色|满贯|跳满|倍满|役满|"
    r"国士无双|九莲宝灯|大三元|小三元|四暗刻|七对子|断幺|自摸|荣和|点炮|放铳|听牌|胡牌|和牌|"
    r"摸牌|打牌|吃牌|碰牌|杠牌|牌山|宝牌|手牌|副牌|牌局|牌型|[一-九1-9][筒索饼]"
)
_ROLE_FOLLOW_PAT = (
    rf"(?:[吗啊呀吧呢嘛哦哇啦嘞，。！？、,.!?…”’\"')）]|\s+(?![{_N_ALL_CLASS}])|\s*$|"
    r"还是|或者|来着|的话|和|跟|或|$)"
)
_ROLE_FOLLOW_RE = re.compile(_ROLE_FOLLOW_PAT)
_ROLE_PAIR_AT_RE = re.compile(
    rf"([一零])(还是|或者|和|跟)([一零])(?![{_N_ALL_CLASS}个种位下次些点]|(?:{_UNIT_ALT}))"
)
_YURI_ANCHOR_RE = re.compile(
    r"攻受|做攻|做受|是攻|是受|攻还是受|百合|女同"
    rf"|(?<![\d.])[1一]\s*(?:还是|或者)\s*[0零](?![\d.])"
    rf"|(?<![\d.])[0零]\s*(?:还是|或者)\s*[1一](?![\d.])"
    rf"|(?:(?<!还是)是|[当做纯偏])[01](?={_ROLE_FOLLOW_PAT})"
)

_LOCAL_YURI_MAX_INDEX_DELTA = 3
_LOCAL_YURI_MAX_GAP_S = 15.0
_GRAMMAR_FRAME_CHARS = frozenset("个半多余几第初前后内里每这那上下左右的了着过吗呢吧啊呀哦哇啦块毛时分秒月日年岁周天")


def is_grammar_numeral_or_unit(name: str) -> bool:
    """True iff `name` consists solely of numeral-grammar chars, units, and quantity framing chars."""
    n = len(name)
    if n == 0:
        return True
    reachable = [False] * (n + 1)
    reachable[0] = True
    for i in range(n):
        if not reachable[i]:
            continue
        if name[i] in _N_ALL or name[i] in _GRAMMAR_FRAME_CHARS:
            reachable[i + 1] = True
        for unit in UNITS_ALL_SORTED:
            if name.startswith(unit, i):
                reachable[i + len(unit)] = True
    return reachable[n]


# ---- Standard encoder [0, 10^8) for bijection verification ----

def _encode_sub_wan(n: int, *, is_init: bool) -> str:
    if n <= 0:
        return ""
    if n < 10:
        return _DIGITS_STD[n]
    if n < 20:
        u = n % 10
        prefix = "十" if is_init else "一十"
        return prefix + ("" if u == 0 else _DIGITS_STD[u])
    if n < 100:
        t, u = divmod(n, 10)
        return _DIGITS_STD[t] + "十" + ("" if u == 0 else _DIGITS_STD[u])
    if n < 1000:
        h, r = divmod(n, 100)
        if r == 0:
            return _DIGITS_STD[h] + "百"
        if r < 10:
            return _DIGITS_STD[h] + "百零" + _DIGITS_STD[r]
        return _DIGITS_STD[h] + "百" + _encode_sub_wan(r, is_init=False)
    k, r = divmod(n, 1000)
    if r == 0:
        return _DIGITS_STD[k] + "千"
    if r < 100:
        return _DIGITS_STD[k] + "千零" + _encode_sub_wan(r, is_init=False)
    return _DIGITS_STD[k] + "千" + _encode_sub_wan(r, is_init=False)


def _encode_std_cn(n: int) -> str:
    if n == 0:
        return "零"
    if n < 10_000:
        return _encode_sub_wan(n, is_init=True)
    w, r = divmod(n, 10_000)
    head = _encode_sub_wan(w, is_init=True) + "万"
    if r == 0:
        return head
    if r < 1000:
        return head + "零" + _encode_sub_wan(r, is_init=False)
    return head + _encode_sub_wan(r, is_init=False)


def _canonical_cn_int_surface(text: str) -> str:
    s = text.replace("两", "二").replace("〇", "零")
    if s.startswith("一十"):
        s = s[1:]
    return s


# ---- Strict explicit-place-value G_card sub-parsers ----

def _parse_tens_init(s: str) -> int | None:
    if s == "十":
        return 10
    if len(s) == 2 and s[0] == "十" and s[1] in _D_1_9:
        return 10 + _D_1_9[s[1]]
    if len(s) == 2 and s[0] in _D_1_9 and s[1] == "十":
        return 10 * _D_1_9[s[0]]
    if len(s) == 3 and s[0] in _D_1_9 and s[1] == "十" and s[2] in _D_1_9:
        return 10 * _D_1_9[s[0]] + _D_1_9[s[2]]
    return None


def _parse_tens_inner(s: str) -> int | None:
    if len(s) == 2 and s[0] in _D_1_9 and s[1] == "十":
        return 10 * _D_1_9[s[0]]
    if len(s) == 3 and s[0] in _D_1_9 and s[1] == "十" and s[2] in _D_1_9:
        return 10 * _D_1_9[s[0]] + _D_1_9[s[2]]
    return None


def _parse_hundred(s: str) -> int | None:
    if len(s) < 2 or s[0] not in _D_LEAD or s[1] != "百":
        return None
    base = 100 * _D_LEAD[s[0]]
    rest = s[2:]
    if not rest:
        return base
    if len(rest) == 2 and rest[0] in _ZERO_CHARS and rest[1] in _D_1_9:
        return base + _D_1_9[rest[1]]
    ti = _parse_tens_inner(rest)
    return None if ti is None else base + ti


def _parse_thousand(s: str) -> int | None:
    if len(s) < 2 or s[0] not in _D_LEAD or s[1] != "千":
        return None
    base = 1000 * _D_LEAD[s[0]]
    rest = s[2:]
    if not rest:
        return base
    if len(rest) == 2 and rest[0] in _ZERO_CHARS and rest[1] in _D_1_9:
        return base + _D_1_9[rest[1]]
    if rest[0] in _ZERO_CHARS:
        ti = _parse_tens_inner(rest[1:])
        return None if ti is None else base + ti
    h = _parse_hundred(rest)
    return None if h is None else base + h


def _parse_sub_wan(s: str) -> int | None:
    if not s:
        return None
    if len(s) == 1 and s in _D_LEAD:
        return _D_LEAD[s]
    for parser in (_parse_tens_init, _parse_hundred, _parse_thousand):
        val = parser(s)
        if val is not None:
            return val
    return None


def _parse_wan_rem(rest: str) -> int | None:
    if not rest:
        return 0
    if len(rest) == 2 and rest[0] in _ZERO_CHARS and rest[1] in _D_1_9:
        return _D_1_9[rest[1]]
    if rest[0] in _ZERO_CHARS:
        sub = rest[1:]
        h = _parse_hundred(sub)
        if h is not None:
            return h
        return _parse_tens_inner(sub)
    return _parse_thousand(rest)


def _parse_year_4digit(text: str) -> tuple[str, int, bool] | None:
    if len(text) != 4 or text[0] not in ("一", "二"):
        return None
    if not all(ch in _D_0_9 for ch in text):
        return None
    rendered = "".join(str(_D_0_9[ch]) for ch in text)
    if rendered in ("1234", "2345"):
        return None
    return rendered, int(rendered), False
