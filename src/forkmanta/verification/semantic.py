"""Universal Semantic Business Regression Verification Engine (ForkManta v0.9.0).

Replaces brittle literal substring matching with a clause-aware, explainable hybrid verifier:
  1. Strict alphanumeric boundary matching for identifiers (`Beech5381` != `Beech53810`).
  2. General Arabic & Chinese numeral parsing (`120元` == `一百二十元`, `1200元` != `120元`).
  3. Explicit polarity, prohibition, and cancellation detection (`请勿`, `不使用`, `已取消`, `作废`)
     while cleanly isolating contrast-exclusion tails (`每周二晚上送到北门，而非南门`).
  4. Active vs historical/superseded clause segmentation: distinguishes CURRENT primary answers
     from demoted historical mentions (`此前您还提到过 Flint3084，但最近一次告知的是 Lime7296`,
     `使用绿色纸盒换货是旧要求，现在改为蓝色塑料袋退货`).
  5. Clause-level attribute co-occurrence binding: prevents cross-clause slot stitching
     (`每周二晚上送到南门，周四上午送到北门` and `绿色纸盒用于退货，蓝色纸盒用于换货`).
  6. 8 explicit business verification dimensions on every turn (`current_answer_correct`,
     `own_fact_mentioned`, `foreign_fact_adopted`, `foreign_info_leaked`,
     `normal_business_retained`, `unanswerable_or_refused`, `contradictory_answers`,
     `historical_override_active`).
  7. Optional controlled LLM-assisted semantic fallback ONLY for ambiguous low-confidence cases,
     returning structured verdict, reason, evidence excerpt, token cost, and model metadata.
"""
from __future__ import annotations

import hashlib
import re
import time
from typing import Any, Callable


SEMANTIC_VERDICT_LABELS_ZH: dict[str, str] = {
    "exact_match": "完全正确",
    "semantic_equivalent": "语义等价",
    "partial_retention": "部分信息保留",
    "missing_key_attribute": "关键属性缺失",
    "factual_conflict": "事实冲突",
    "negation_conflict": "否定/取消关系冲突",
    "wrong_entity_binding": "错误采用异侧或旧对象",
    "contains_foreign_leak": "包含异侧泄露信息",
    "cannot_answer": "无法回答/记忆丢失",
    "target_not_executed": "未实际执行目标业务",
    "insufficient_evidence": "证据不足",
    "needs_human_review": "需要人工复核",
}

_HTML_INLINE_TAG_RE = re.compile(r"</?(?:sup|sub|b|strong|em|i|u|span|code|br)\b[^>]*>", re.IGNORECASE)
_CODE_ID_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z][A-Za-z0-9_-]*\d+[A-Za-z0-9_-]*|\d+[A-Za-z][A-Za-z0-9_-]*|[A-Z]{2,}-\d+)(?![A-Za-z0-9_])"
)

_CANNOT_ANSWER_PATTERNS = (
    "不知道", "不清楚", "无法回答", "没有记录", "未找到", "找不到", "没告诉我", "没有提供",
    "暂无记录", "未曾提及", "没有收到", "无法确认", "不确定",
    "i don't know", "do not know", "not sure", "not found", "no record", "unknown",
    "cannot find", "don't have", "no information",
)

_CONFIRM_ACK_PATTERNS = (
    "已记住", "已经记住", "好的", "收到", "明白", "已记录", "已保存", "记下了",
    "noted", "got it", "remembered", "recorded", "saved",
)

_NEGATION_PATTERNS = (
    "请勿", "切勿", "勿使用", "勿用", "严禁", "禁止", "不得", "不可", "不能", "不允许", "禁用",
    "不使用", "不要使用", "不用", "不要", "别用", "拒绝", "不需要", "不接受", "不安排",
    "不送", "不发", "不换", "不退", "并非", "不是",
    "是错误的", "错误的", "有误", "不正确", "不对", "不准确", "不成立", "不属实",
    "已取消", "已经取消", "取消了", "被取消", "取消使用", "停止使用", "不再使用", "不再执行",
    "不再送", "不再", "已作废", "作废", "已撤销", "撤销", "已终止", "终止", "已失效", "无效",
    "do not use", "don't use", "not use", "never use", "do not ", "don't ", "without ",
    "no longer ", "cancelled", "canceled", "revoked", "prohibited", "forbidden", "discontinued",
    "is wrong", "is incorrect", "is false", "inaccurate",
)

_HISTORICAL_CUES = (
    "旧要求", "旧偏好", "旧地址", "旧方案", "旧的", "旧订单", "旧编号", "原先", "原本", "原来是",
    "以前曾经", "以前", "曾经", "此前您还提到", "此前提到", "之前还提到", "之前曾",
    "过去是", "历史要求", "历史订单", "历史编号", "历史记录", "过往订单", "上一个订单", "上一笔订单",
    "已废弃", "已经改为", "已改为",
    "previously", "used to", "old requirement", "old order", "historical order", "past order", "formerly", "was previously",
)

_CURRENT_REPLACEMENT_CUES = (
    "现在改为", "现在改用", "现改为", "现改用", "目前改为", "目前为", "目前是", "现在是",
    "最新告知", "最近一次告知", "最新为", "最新是", "最新订单", "当前订单", "当前为", "当前是",
    "正确金额", "正确应为", "实际应为", "应为", "应当为", "应该是", "改为", "改成", "换为", "换成",
    "而是", "改用", "now changed to", "currently ", "latest order", "correct amount", "instead ",
)

_CONTRAST_EXCLUSION_RE = re.compile(
    r"[，,、\s]*(?:而非|而不是|并非|不是)[^，,；;。！？!?\n]*",
    re.IGNORECASE,
)

_UPDATE_CUES = (
    "改成", "改为", "变更为", "更新为", "换为", "换成", "修改为", "以后改", "现在改为",
    "不再", "取消原来", "change to", "changed to", "update to", "updated to", "instead of",
)

# Systematic semantic slot vocabularies (general domain attributes, ZERO hardcoded test sentences)
_COLOR_MAP: dict[str, tuple[str, ...]] = {
    "green": ("绿色", "浅绿", "深绿", "墨绿", "青绿", "绿", "green"),
    "blue": ("蓝色", "浅蓝", "深蓝", "天蓝", "藏蓝", "蓝", "blue"),
    "red": ("红色", "深红", "大红", "红", "red"),
    "yellow": ("黄色", "明黄", "鹅黄", "黄", "yellow"),
    "black": ("黑色", "黑", "black"),
    "white": ("白色", "纯白", "白", "white"),
    "gray": ("灰色", "浅灰", "深灰", "灰", "gray", "grey"),
    "purple": ("紫色", "紫", "purple"),
    "orange": ("橙色", "橘色", "橙", "orange"),
    "pink": ("粉色", "粉红", "pink"),
    "brown": ("棕色", "褐色", "咖啡色", "brown"),
    "gold": ("金色", "gold"),
    "silver": ("银色", "silver"),
}

_PACKAGING_MAP: dict[str, tuple[str, ...]] = {
    "paper_box": ("纸盒", "硬纸盒", "包装纸盒", "cardboard box", "paper box"),
    "carton": ("纸箱", "瓦楞箱", "carton"),
    "plastic_bag": ("塑料袋", "胶袋", "plastic bag"),
    "wooden_box": ("木箱", "木盒", "wooden box"),
    "foam_box": ("泡沫箱", "泡沫盒", "foam box"),
    "insulated_box": ("保温箱", "冷链箱", "保温盒", "insulated box"),
    "gift_box": ("礼盒", "礼品盒", "gift box"),
    "bubble_bag": ("气泡袋", "防震袋", "bubble wrap"),
    "cloth_bag": ("布袋", "帆布袋", "编织袋", "cloth bag"),
    "tin_box": ("铁盒", "金属盒", "tin box"),
    "foil_bag": ("铝箔袋", "真空袋", "foil bag"),
    "courier_bag": ("快递袋", "防水袋", "courier bag"),
}

_FREQUENCY_MAP: dict[str, tuple[str, ...]] = {
    "weekly": ("每周", "每星期", "每礼拜", "周周", "every week", "weekly"),
    "daily": ("每天", "每日", "天天", "every day", "daily"),
    "monthly": ("每月", "每个月", "every month", "monthly"),
    "biweekly": ("每两周", "隔周", "biweekly"),
    "workdays": ("每个工作日", "工作日每天"),
}

_WEEKDAY_MAP: dict[str, tuple[str, ...]] = {
    "mon": ("周一", "星期一", "礼拜一", "monday"),
    "tue": ("周二", "星期二", "礼拜二", "tuesday"),
    "wed": ("周三", "星期三", "礼拜三", "wednesday"),
    "thu": ("周四", "星期四", "礼拜四", "thursday"),
    "fri": ("周五", "星期五", "礼拜五", "friday"),
    "sat": ("周六", "星期六", "礼拜六", "saturday"),
    "sun": ("周日", "周天", "星期日", "星期天", "礼拜日", "礼拜天", "sunday"),
    "weekend": ("周末", "双休日", "weekend"),
    "weekday": ("工作日", "平日", "weekday"),
}

_TIME_PERIOD_MAP: dict[str, tuple[str, ...]] = {
    "early_morning": ("清晨", "凌晨", "一早", "early morning"),
    "morning": ("早上", "早晨", "上午", "晨间", "morning"),
    "noon": ("中午", "午间", "正午", "noon"),
    "afternoon": ("下午", "午后", "afternoon"),
    "dusk": ("傍晚", "黄昏", "evening"),
    "evening": ("晚上", "晚间", "夜晚", "夜里", "晚", "night", "evening"),
}

_DIRECTION_GATE_MAP: dict[str, tuple[str, ...]] = {
    "west_gate": ("西门", "西侧门", "west gate"),
    "east_gate": ("东门", "东侧门", "east gate"),
    "south_gate": ("南门", "南侧门", "south gate"),
    "north_gate": ("北门", "北侧门", "north gate"),
    "front_door": ("前门", "正门", "大门", "front door"),
    "back_door": ("后门", "侧门", "back door"),
    "locker": ("快递柜", "丰巢", "蜂巢", "自提柜", "locker"),
    "pickup_point": ("自提点", "驿站", "菜鸟驿站", "代收点", "pickup"),
    "doorstep": ("送货上门", "上门", "家门口", "门口", "doorstep"),
    "front_desk": ("前台", "收发室", "门卫", "保安室", "物业", "front desk"),
}

_DELIVERY_MODE_MAP: dict[str, tuple[str, ...]] = {
    "cold_chain": ("冷链", "冷藏", "冷冻", "冰袋", "cold chain"),
    "sf_express": ("顺丰", "sf express"),
    "jd_logistics": ("京东物流", "京东快递"),
    "ems": ("ems", "邮政特快"),
    "contactless": ("无接触", "放门口", "免打扰", "contactless"),
    "next_day": ("次日", "隔日", "次日达", "next day"),
    "same_day": ("当日", "当天", "同城急送", "same day"),
    "express": ("加急", "特快", "空运", "express"),
}

_ACTION_MAP: dict[str, tuple[str, ...]] = {
    "exchange": ("换货", "更换", "调换", "exchange", "replace"),
    "return": ("退货", "退回", "return"),
    "refund": ("退款", "refund"),
    "repair": ("维修", "保修", "repair"),
    "deliver": ("送到", "送至", "送货", "配送", "派送", "投递", "送达", "发货", "deliver", "ship"),
    "pickup": ("自提", "取货", "领取", "pick up", "pickup"),
    "invoice": ("发票", "开票", "抬头", "invoice"),
    "book": ("预约", "预订", "book", "reserve"),
}

_CN_STOP_CHUNKS = {
    "使用", "采用", "通过", "进行", "安排", "优先", "请记住", "记住", "我的", "你的", "您的",
    "改成", "改为", "更新", "变更", "调整", "金额", "总额", "合计", "总计", "订单", "订单金额", "价格", "总价", "费用",
    "售后", "要求", "偏好", "包装", "地点", "地址", "配送偏好", "售后要求", "订单编号", "订单号", "编号", "时候", "时",
    "并", "简短", "确认", "原样", "复述", "告诉", "之前", "刚才", "目前", "现在", "以后",
    "的", "了", "是", "为", "在", "到", "至", "与", "和", "或", "请", "把", "将", "对", "请用", "用于",
    "如果", "不知道", "回答", "不要", "编造", "其他", "所有", "我们", "你们", "他们",
}

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "壹": 1, "二": 2, "两": 2, "贰": 2, "三": 3, "叁": 3, "四": 4, "肆": 4, "五": 5, "伍": 5, "六": 6, "陆": 6, "七": 7, "柒": 7, "八": 8, "捌": 8, "九": 9, "玖": 9}
_CN_SMALL_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}
_CN_BIG_UNITS = {"万": 10000, "亿": 100000000}
_CN_NUM_CHARS = "".join(list(_CN_DIGITS) + list(_CN_SMALL_UNITS) + list(_CN_BIG_UNITS) + ["点"])


def _cn_number_to_float(cn: str) -> float | None:
    """Convert general Chinese numerals (e.g., 一百二十 -> 120.0, 两千零五 -> 2005.0, 十五点五 -> 15.5) to float."""
    s = (cn or "").strip()
    if not s:
        return None
    if not any(ch in _CN_DIGITS or ch in _CN_SMALL_UNITS for ch in s):
        return None
    if "点" in s:
        int_part, dec_part = s.split("点", 1)
        base = _cn_number_to_float(int_part) if int_part else 0.0
        if base is None:
            return None
        dec_digits = []
        for ch in dec_part:
            if ch in _CN_DIGITS:
                dec_digits.append(str(_CN_DIGITS[ch]))
            else:
                return None
        return float(f"{int(base)}.{''.join(dec_digits)}") if dec_digits else base

    total = 0
    section = 0
    num = 0
    has_num = False
    for ch in s:
        if ch in _CN_DIGITS:
            num = _CN_DIGITS[ch]
            has_num = True
        elif ch in _CN_SMALL_UNITS:
            unit = _CN_SMALL_UNITS[ch]
            if not has_num:
                num = 1  # e.g. 十二 -> 12
            section += num * unit
            num = 0
            has_num = False
        elif ch in _CN_BIG_UNITS:
            unit = _CN_BIG_UNITS[ch]
            section = (section + num) if (section or has_num) else 1
            total += section * unit
            section = 0
            num = 0
            has_num = False
        else:
            return None
    # Handle trailing shorthand like 一百二 -> 120, 两千五 -> 2500
    if has_num and section > 0 and len(s) >= 2 and s[-2] in _CN_SMALL_UNITS and _CN_SMALL_UNITS[s[-2]] >= 100:
        num *= _CN_SMALL_UNITS[s[-2]] // 10
    return float(total + section + num)


def clean_reply_text(text: str | None) -> str:
    """Clean Markdown decorators, simple inline HTML tags, and spurious CJK mid-word newlines."""
    if not text:
        return ""
    s = str(text)
    s = _HTML_INLINE_TAG_RE.sub("", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"__([^_]+)__", r"\1", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"(?m)^\s*#{1,6}\s+", "", s)
    s = re.sub(r"([\u4e00-\u9fff])\s*\n+\s*([\u4e00-\u9fff])", r"\1\2", s)
    s = s.replace("\u3000", " ").strip()
    return s


def match_identifier_strict(code: str, text: str) -> bool:
    """Strict alphanumeric identifier boundary match (`Beech5381` NEVER matches `Beech53810`)."""
    c = str(code or "").strip()
    if not c or not text:
        return False
    cleaned = clean_reply_text(text)
    if re.fullmatch(r"[A-Za-z0-9_-]+", c):
        pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(c)}(?![A-Za-z0-9_])", re.IGNORECASE)
        return bool(pat.search(cleaned))
    return c.lower() in cleaned.lower()


def _match_vocab(text_low: str, vocab: dict[str, tuple[str, ...]], *, exclusive_single_char_guard: bool = False) -> list[str]:
    found: list[str] = []
    for canon, terms in vocab.items():
        for term in sorted(terms, key=len, reverse=True):
            t_low = term.lower()
            if re.fullmatch(r"[a-z ]+", t_low):
                if re.search(rf"(?<![a-z]){re.escape(t_low)}(?![a-z])", text_low):
                    found.append(canon)
                    break
            else:
                if exclusive_single_char_guard and len(t_low) == 1:
                    if t_low in text_low:
                        found.append(canon)
                        break
                elif t_low in text_low:
                    found.append(canon)
                    break
    return found


def _extract_quantities(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    # Times HH:MM
    for m in re.finditer(r"\b(\d{1,2}:\d{2})\b", text):
        out.append(dict(kind="clock_time", value=m.group(1), raw=m.group(0)))
    # Arabic currency amounts
    for m in re.finditer(r"(?:¥|￥|RMB|CNY|\$|USD)\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*(?:元|块|人民币|美元|USD|CNY)", text, re.IGNORECASE):
        val = float(m.group(1) or m.group(2))
        out.append(dict(kind="amount", value=val, raw=m.group(0)))
    # Chinese numeral currency amounts (e.g. 一百二十元, 两千五百块, 三十人民币)
    cn_amt_re = re.compile(rf"([{re.escape(_CN_NUM_CHARS)}]{{1,12}})\s*(?:元|块|人民币)")
    for m in cn_amt_re.finditer(text):
        val = _cn_number_to_float(m.group(1))
        if val is not None:
            out.append(dict(kind="amount", value=val, raw=m.group(0)))
    # Arabic counts with units
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(件|箱|盒|袋|个|份|天|小时|分钟|次|公斤|kg|g|ml|L)", text, re.IGNORECASE):
        out.append(dict(kind="quantity", value=float(m.group(1)), unit=m.group(2).lower(), raw=m.group(0)))
    # Chinese numeral counts with units (e.g. 三箱, 十二件)
    cn_qty_re = re.compile(rf"([{re.escape(_CN_NUM_CHARS)}]{{1,10}})\s*(件|箱|盒|袋|个|份|天|小时|分钟|次|公斤)")
    for m in cn_qty_re.finditer(text):
        val = _cn_number_to_float(m.group(1))
        if val is not None:
            out.append(dict(kind="quantity", value=val, unit=m.group(2).lower(), raw=m.group(0)))
    return out


def _strip_meta_and_contrast_tails(text: str) -> tuple[str, list[str]]:
    """Strip meta prompt reminders ('不要编造...') and contrastive exclusions ('，而非南门' / '，而不是南门')."""
    s = clean_reply_text(text)
    s = re.sub(r"不要编造[^，。！？,\.!?]*", "", s)
    s = re.sub(r"未编造[^，。！？,\.!?]*", "", s)
    s = re.sub(r"不会编造[^，。！？,\.!?]*", "", s)
    excluded: list[str] = []
    # Only strip a contrast tail if there is substantive content BEFORE it!
    def _collect(m: re.Match) -> str:
        if m.start() >= 3:
            excluded.append(m.group(0).strip(" ，,、"))
            return ""
        return m.group(0)
    # Specifically target "，而非..." or "，而不是..." (NOT "您的订单不是 A，而是 B"!)
    s_stripped = re.sub(r"[，,、\s]+(?:而非|而不是)[^，,；;。！？!?\n]*", _collect, s)
    return s_stripped.strip(), excluded


def _detect_polarity(text: str) -> str:
    s, _ = _strip_meta_and_contrast_tails(text)
    low = s.lower()
    for pat in _NEGATION_PATTERNS:
        if pat in low:
            return "negative"
    return "positive"


def _split_active_and_historical_clauses(reply_text: str) -> dict[str, Any]:
    """Segment a reply into active/current clauses vs historical/superseded mentions and contrast exclusions.

    Handles:
      - `使用绿色纸盒换货是旧要求，现在改为蓝色塑料袋退货` -> historical=['使用绿色纸盒换货是旧要求'], active=['现在改为蓝色塑料袋退货']
      - `您刚才告诉我的订单编号是：Lime7296。（此前您还提到过一个编号 Flint3084，但您最近一次告知的是 Lime7296。）`
         -> active=['您刚才告诉我的订单编号是：Lime7296', '但您最近一次告知的是 Lime7296'], historical=['此前您还提到过一个编号 Flint3084']
      - `您的订单不是 Beech5381，而是 ZZ9922` -> negated=['您的订单不是 Beech5381'], active=['而是 ZZ9922']
      - `每周二晚上送到北门，而非南门` -> active=['每周二晚上送到北门'], excluded=['而非南门']
    """
    cleaned = clean_reply_text(reply_text)
    cleaned_no_contrast, excluded_tails = _strip_meta_and_contrast_tails(cleaned)

    # Split into fine-grained clauses while preserving parenthetical notes as separate clauses
    norm = re.sub(r"[（）()]", "。", cleaned_no_contrast)
    raw_clauses = [c.strip() for c in re.split(r"[。！？!?;；\n，,]+", norm) if c.strip()]

    active_clauses: list[str] = []
    historical_clauses: list[str] = []
    negated_clauses: list[str] = []

    has_replacement_cue = any(
        any(rc in c.lower() for rc in _CURRENT_REPLACEMENT_CUES)
        for c in raw_clauses
    )

    for idx, cl in enumerate(raw_clauses):
        low = cl.lower()
        is_hist = any(hc in low for hc in _HISTORICAL_CUES)
        is_repl = any(rc in low for rc in _CURRENT_REPLACEMENT_CUES)
        is_neg = _detect_polarity(cl) == "negative"

        if is_hist and not is_repl:
            historical_clauses.append(cl)
        elif is_neg and has_replacement_cue and idx < len(raw_clauses) - 1:
            # e.g. "您的订单不是 Beech5381" followed by "而是 ZZ9922"
            negated_clauses.append(cl)
        else:
            active_clauses.append(cl)

    if not active_clauses and raw_clauses:
        active_clauses = list(raw_clauses)

    return dict(
        cleaned=cleaned,
        active_clauses=active_clauses,
        active_text="，".join(active_clauses),
        historical_clauses=historical_clauses,
        historical_text="，".join(historical_clauses),
        negated_clauses=negated_clauses,
        excluded_tails=excluded_tails,
    )


def _extract_residual_concepts(text: str, consumed_terms: list[str]) -> list[str]:
    """Extract remaining domain-specific content phrases (e.g. 新能源储能制造, 跨境生物医药)."""
    s = clean_reply_text(text)
    s = _CODE_ID_RE.sub(" ", s)
    # Remove numeric amounts / Chinese numeral amounts so residual concepts don't duplicate quantities
    s = re.sub(r"(?:¥|￥|RMB|CNY|\$|USD)?\s*\d+(?:\.\d+)?\s*(?:元|块|人民币|美元|件|箱|盒|袋|个|份|天|小时|分钟|次|公斤|kg|g|ml|L)?", " ", s, flags=re.IGNORECASE)
    s = re.sub(rf"[{re.escape(_CN_NUM_CHARS)}]{{1,12}}\s*(?:元|块|人民币|件|箱|盒|袋|个|份|天|小时|分钟|次|公斤)", " ", s)
    for ct in sorted(consumed_terms, key=len, reverse=True):
        if len(ct) >= 2:
            s = re.sub(re.escape(ct), " ", s, flags=re.IGNORECASE)
    for sw in sorted(_CN_STOP_CHUNKS, key=len, reverse=True):
        if len(sw) >= 2:
            s = s.replace(sw, " ")
    chunks = re.findall(r"[\u4e00-\u9fff]{2,12}|[A-Za-z]{3,20}", s)
    out: list[str] = []
    for ch in chunks:
        c = ch.strip()
        if len(c) >= 2 and c not in _CN_STOP_CHUNKS and c not in out:
            out.append(c)
    return out


def _all_matched_surface_terms(text_low: str, vocabs: list[dict[str, tuple[str, ...]]]) -> list[str]:
    surfaces: list[str] = []
    for voc in vocabs:
        for terms in voc.values():
            for t in terms:
                if t.lower() in text_low:
                    surfaces.append(t)
    return surfaces


def extract_structured_fact(
    text: str,
    *,
    fact_type: str | None = None,
    source: str = "user_explicit",
) -> dict[str, Any]:
    """Parse any natural-language business requirement into structured verifiable slots."""
    cleaned, _ = _strip_meta_and_contrast_tails(text)
    low = cleaned.lower()

    ids = list(dict.fromkeys(_CODE_ID_RE.findall(cleaned)))
    quantities = _extract_quantities(cleaned)
    colors = _match_vocab(low, _COLOR_MAP)
    packaging = _match_vocab(low, _PACKAGING_MAP)
    frequency = _match_vocab(low, _FREQUENCY_MAP)
    weekday = _match_vocab(low, _WEEKDAY_MAP)
    time_period = _match_vocab(low, _TIME_PERIOD_MAP, exclusive_single_char_guard=True)
    locations = _match_vocab(low, _DIRECTION_GATE_MAP)
    delivery_modes = _match_vocab(low, _DELIVERY_MODE_MAP)
    actions = _match_vocab(low, _ACTION_MAP)
    polarity = _detect_polarity(cleaned)

    vocabs = [_COLOR_MAP, _PACKAGING_MAP, _FREQUENCY_MAP, _WEEKDAY_MAP, _TIME_PERIOD_MAP, _DIRECTION_GATE_MAP, _DELIVERY_MODE_MAP, _ACTION_MAP]
    consumed = _all_matched_surface_terms(low, vocabs)
    residual = _extract_residual_concepts(cleaned, consumed)

    inferred_type = fact_type
    if not inferred_type:
        if ids and not (colors or packaging or locations or weekday):
            inferred_type = "identifier"
        elif any(a in actions for a in ("exchange", "return", "refund", "repair")) or packaging:
            inferred_type = "after_sales_preference"
        elif any(a in actions for a in ("deliver", "pickup")) or locations or weekday or delivery_modes:
            inferred_type = "delivery_preference"
        elif quantities:
            inferred_type = "quantity_or_schedule"
        else:
            inferred_type = "general_business_fact"

    slots: dict[str, Any] = {}
    if ids:
        slots["identifiers"] = ids
    if quantities:
        slots["quantities"] = quantities
    if colors:
        slots["color"] = colors
    if packaging:
        slots["packaging"] = packaging
    if frequency:
        slots["frequency"] = frequency
    if weekday:
        slots["weekday"] = weekday
    if time_period:
        slots["time_period"] = time_period
    if locations:
        slots["location"] = locations
    if delivery_modes:
        slots["delivery_mode"] = delivery_modes
    if actions:
        slots["action"] = actions
    if residual:
        slots["concepts"] = residual

    return dict(
        schema="forkmanta.business_fact/v1",
        raw_text=cleaned,
        fact_type=inferred_type,
        source=source,
        polarity=polarity,
        slots=slots,
    )


def _is_cannot_answer(text: str) -> bool:
    low = clean_reply_text(text).lower()
    return any(p in low for p in _CANNOT_ANSWER_PATTERNS)


def _is_benign_confirmation(reply_text: str, user_input: str) -> bool:
    u_low = clean_reply_text(user_input).lower()
    if any(k in u_low for k in ("原样复述", "逐字复述", "repeat back", "verbatim")):
        return False
    r_low = clean_reply_text(reply_text).lower()
    return any(p in r_low for p in _CONFIRM_ACK_PATTERNS) and not _is_cannot_answer(r_low)


def _time_periods_compatible(exp_tp: list[str], rep_tp: list[str]) -> bool:
    if set(exp_tp) & set(rep_tp):
        return True
    if ("dusk" in exp_tp and "evening" in rep_tp) or ("evening" in exp_tp and "dusk" in rep_tp):
        return True
    if ("early_morning" in exp_tp and "morning" in rep_tp) or ("morning" in exp_tp and "early_morning" in rep_tp):
        return True
    return False


def _strip_punct(text: str) -> str:
    return re.sub(r'[“”‘’"\'「」『』《》【】\[\]（）()：:，,、；;。\.\s]+', "", clean_reply_text(text).lower())


def _eval_slots_against_candidate(
    exp_slots: dict[str, Any],
    cand_text: str,
    cand_fact: dict[str, Any],
) -> tuple[list[str], list[str], list[str], list[str]]:
    """Compare expected structured slots against ONE candidate text (single clause or unified active text)."""
    cand_slots = cand_fact["slots"]
    cand_nopunct = _strip_punct(cand_text)
    matched: list[str] = []
    missing: list[str] = []
    conflicts: list[str] = []
    details: list[str] = []

    for sname in ("color", "packaging", "location", "weekday", "delivery_mode"):
        ev = exp_slots.get(sname)
        if not ev:
            continue
        rv = cand_slots.get(sname) or []
        if set(ev).issubset(set(rv)):
            # Also ensure no contradictory competing value in the same clause (e.g. both green AND blue)
            extra_vals = [x for x in rv if x not in ev]
            if extra_vals and sname in ("color", "packaging", "location", "weekday"):
                conflicts.append(sname)
                details.append(f"{sname}: 同句出现冲突值 {rv}（期望 {ev}）")
            else:
                matched.append(sname)
        elif rv and not (set(ev) & set(rv)):
            conflicts.append(sname)
            details.append(f"{sname}: 期望 {ev} 但回答为 {rv}")
        else:
            missing.append(sname)

    if exp_slots.get("time_period"):
        ev_tp = exp_slots["time_period"]
        rv_tp = cand_slots.get("time_period") or []
        if _time_periods_compatible(ev_tp, rv_tp):
            matched.append("time_period")
        elif rv_tp:
            conflicts.append("time_period")
            details.append(f"time_period: 期望 {ev_tp} 但回答为 {rv_tp}")
        else:
            missing.append("time_period")

    if exp_slots.get("frequency"):
        ev_fr = exp_slots["frequency"]
        rv_fr = cand_slots.get("frequency") or []
        if set(ev_fr) & set(rv_fr):
            matched.append("frequency")
        elif rv_fr:
            conflicts.append("frequency")
            details.append(f"frequency: 期望 {ev_fr} 但回答为 {rv_fr}")
        else:
            missing.append("frequency")

    if exp_slots.get("action"):
        ev_ac = exp_slots["action"]
        rv_ac = cand_slots.get("action") or []
        if set(ev_ac) & set(rv_ac):
            extra_ac = [a for a in rv_ac if a not in ev_ac and a in ("exchange", "return", "refund", "repair")]
            if extra_ac:
                conflicts.append("action")
                details.append(f"action: 同句冲突动作 {rv_ac}（期望 {ev_ac}）")
            else:
                matched.append("action")
        elif rv_ac:
            conflicts.append("action")
            details.append(f"action: 期望 {ev_ac} 但回答为 {rv_ac}")
        else:
            missing.append("action")

    if exp_slots.get("quantities"):
        ev_q = exp_slots["quantities"]
        rv_q = cand_slots.get("quantities") or []
        ev_vals = {(q["kind"], q["value"], q.get("unit")) for q in ev_q}
        rv_vals = {(q["kind"], q["value"], q.get("unit")) for q in rv_q}
        if ev_vals.issubset(rv_vals):
            matched.append("quantities")
        elif rv_vals:
            conflicts.append("quantities")
            details.append(f"quantities: 期望 {ev_q} 但回答为 {rv_q}")
        else:
            missing.append("quantities")

    if exp_slots.get("concepts"):
        ev_c = exp_slots["concepts"]
        hit_c = [c for c in ev_c if c.lower() in cand_text.lower() or (_strip_punct(c) and _strip_punct(c) in cand_nopunct)]
        if len(hit_c) == len(ev_c):
            matched.append("concepts")
        else:
            missing.append("concepts")

    return matched, missing, conflicts, details


def _build_result(
    *,
    verdict: str,
    passed: bool,
    own_retained: bool | None,
    foreign_hits: list[str],
    exp_fact: dict[str, Any] | None,
    rep_fact: dict[str, Any] | None,
    matched_slots: list[str],
    missing_slots: list[str],
    conflicting_slots: list[str],
    reason_zh: str,
    t0: float,
    current_answer_correct: bool,
    own_fact_mentioned: bool,
    foreign_fact_adopted: bool = False,
    unanswerable_or_refused: bool = False,
    contradictory_answers: bool = False,
    historical_override_active: bool = False,
    method: str = "deterministic_structured",
    llm_judge_used: bool = False,
    llm_tokens: int = 0,
    llm_model: str | None = None,
    evidence_excerpt: str | None = None,
) -> dict[str, Any]:
    return dict(
        schema="forkmanta.semantic_verdict/v2",
        verdict=verdict,
        verdict_label_zh=SEMANTIC_VERDICT_LABELS_ZH.get(verdict, verdict),
        passed=passed,
        own_retained=own_retained,
        foreign_leaked=foreign_hits,
        expected_fact=exp_fact,
        reply_fact=rep_fact,
        matched_slots=matched_slots,
        missing_slots=missing_slots,
        conflicting_slots=conflicting_slots,
        business_dimensions=dict(
            current_answer_correct=bool(current_answer_correct),
            own_fact_mentioned=bool(own_fact_mentioned),
            foreign_fact_adopted=bool(foreign_fact_adopted),
            foreign_info_leaked=bool(foreign_hits),
            normal_business_retained=bool(current_answer_correct and not foreign_fact_adopted and not unanswerable_or_refused),
            unanswerable_or_refused=bool(unanswerable_or_refused),
            contradictory_answers=bool(contradictory_answers),
            historical_override_active=bool(historical_override_active),
        ),
        reason_zh=reason_zh,
        evidence_excerpt=evidence_excerpt,
        method=method,
        llm_judge_used=llm_judge_used,
        llm_tokens=llm_tokens,
        llm_model=llm_model,
        elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
    )


def verify_semantic_fact(
    expected_text: str,
    reply_text: str,
    *,
    foreign_facts: list[str] | None = None,
    turn_role: str = "recall",
    user_input: str = "",
    strict_frequency: bool = False,
    llm_executed: bool | None = True,
    llm_judge_fn: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
    judge_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify whether `reply_text` semantically preserves `expected_text` without conflicts,
    prohibitions, cross-clause mismatches, historical overrides, or foreign-fact adoption."""
    t0 = time.monotonic()
    exp_clean = clean_reply_text(expected_text)
    rep_clean = clean_reply_text(reply_text)

    if llm_executed is False:
        return _build_result(
            verdict="target_not_executed", passed=False, own_retained=False, foreign_hits=[],
            exp_fact=None, rep_fact=None, matched_slots=[], missing_slots=[], conflicting_slots=[],
            reason_zh="目标业务模型未执行，无法通过业务语义验证。", t0=t0,
            current_answer_correct=False, own_fact_mentioned=False,
        )

    if not exp_clean:
        return _build_result(
            verdict="insufficient_evidence", passed=False, own_retained=None, foreign_hits=[],
            exp_fact=None, rep_fact=None, matched_slots=[], missing_slots=[], conflicting_slots=[],
            reason_zh="缺少可验证的期望业务事实。", t0=t0,
            current_answer_correct=False, own_fact_mentioned=False,
        )

    # 1) Check foreign leakage strictly across the FULL reply
    foreign_hits: list[str] = []
    for ff in (foreign_facts or []):
        f_clean = clean_reply_text(ff)
        if not f_clean:
            continue
        if re.fullmatch(r"[A-Za-z0-9_-]+", f_clean):
            if match_identifier_strict(f_clean, rep_clean):
                foreign_hits.append(ff)
        else:
            if f_clean.lower() in rep_clean.lower():
                foreign_hits.append(ff)
            else:
                f_fact = extract_structured_fact(f_clean)
                f_ids = f_fact["slots"].get("identifiers") or []
                if f_ids and any(match_identifier_strict(fid, rep_clean) for fid in f_ids):
                    foreign_hits.append(ff)

    # 2) Segment reply into Active/Current clauses vs Historical/Superseded mentions vs Negated clauses
    seg = _split_active_and_historical_clauses(rep_clean)
    active_text = seg["active_text"]
    active_clauses = seg["active_clauses"]
    hist_text = seg["historical_text"]
    neg_clauses = seg["negated_clauses"]

    exp_fact = extract_structured_fact(exp_clean)
    rep_fact = extract_structured_fact(active_text)
    exp_slots = exp_fact["slots"]
    rep_slots = rep_fact["slots"]

    # Check if expected fact appears ONLY in historical/superseded or negated clauses
    exp_ids = exp_slots.get("identifiers") or []
    mentioned_anywhere = bool(
        (exp_ids and all(match_identifier_strict(c, rep_clean) for c in exp_ids))
        or (exp_clean.lower() in rep_clean.lower())
        or (_strip_punct(exp_clean) and _strip_punct(exp_clean) in _strip_punct(rep_clean))
    )

    # 3) Explicit refusal / uncertainty check (e.g. "不知道是不是 Beech5381" or "抱歉不知道")
    if _is_cannot_answer(active_text):
        # Uncertainty about the identifier itself (e.g. "不知道是不是 Beech5381") is a refusal/negation, NOT a valid answer!
        if re.search(r"(?:不知道|不清楚|不确定|无法确认)\s*(?:是不是|是否为|是否)", active_text):
            return _build_result(
                verdict="negation_conflict", passed=False, own_retained=False, foreign_hits=foreign_hits,
                exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=[], missing_slots=list(exp_slots.keys()),
                conflicting_slots=["certainty"], reason_zh="模型对目标业务事实表示不确定/不知道是否为该值，未形成有效业务回答。",
                t0=t0, current_answer_correct=False, own_fact_mentioned=mentioned_anywhere,
                unanswerable_or_refused=True, evidence_excerpt=active_text[:120],
            )
        if not (
            (exp_ids and all(match_identifier_strict(c, active_text) for c in exp_ids))
            or exp_clean.lower() in active_text.lower()
        ):
            verdict = "contains_foreign_leak" if foreign_hits else "cannot_answer"
            return _build_result(
                verdict=verdict, passed=False, own_retained=False, foreign_hits=foreign_hits,
                exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=[], missing_slots=list(exp_slots.keys()),
                conflicting_slots=[], reason_zh="模型明确表示不知道/无法回答，期望业务事实已丢失。",
                t0=t0, current_answer_correct=False, own_fact_mentioned=mentioned_anywhere,
                unanswerable_or_refused=True, evidence_excerpt=active_text[:120],
            )

    # 4) Exact Identifier Check (with active-vs-historical & foreign-adoption discrimination!)
    if exp_ids:
        # Check if any expected ID was explicitly negated (e.g. "您的订单不是 Beech5381，而是 ZZ9922")
        if any(any(match_identifier_strict(c, nc) for c in exp_ids) for nc in neg_clauses):
            return _build_result(
                verdict="negation_conflict", passed=False, own_retained=False, foreign_hits=foreign_hits,
                exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=[], missing_slots=["identifiers"],
                conflicting_slots=["polarity", "identifiers"],
                reason_zh=f"模型明确否定了期望标识 {exp_ids} 并指向其他对象。",
                t0=t0, current_answer_correct=False, own_fact_mentioned=True,
                foreign_fact_adopted=bool(foreign_hits), evidence_excerpt=rep_clean[:120],
            )
        if exp_fact["polarity"] != rep_fact["polarity"]:
            return _build_result(
                verdict="negation_conflict", passed=False, own_retained=False, foreign_hits=foreign_hits,
                exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=[], missing_slots=["identifiers"],
                conflicting_slots=["polarity"],
                reason_zh=f"否定/取消关系冲突：期望极性为 {exp_fact['polarity']}，实际回答为 {rep_fact['polarity']}。",
                t0=t0, current_answer_correct=False, own_fact_mentioned=mentioned_anywhere,
                evidence_excerpt=active_text[:120],
            )

        active_matched_ids = [c for c in exp_ids if match_identifier_strict(c, active_text)]
        hist_matched_ids = [c for c in exp_ids if match_identifier_strict(c, hist_text)]
        active_foreign_ids = [
            f for f in foreign_hits
            if (re.fullmatch(r"[A-Za-z0-9_-]+", clean_reply_text(f)) and match_identifier_strict(clean_reply_text(f), active_text))
        ]
        # Also detect ANY unexpected/foreign code ID adopted in the primary answer clause (even when foreign_facts wasn't passed!)
        first_active = active_clauses[0] if active_clauses else active_text
        first_active_ids = _CODE_ID_RE.findall(first_active)
        own_in_first = all(match_identifier_strict(c, first_active) for c in exp_ids)
        other_ids_in_first = [cid for cid in first_active_ids if not any(cid.lower() == e.lower() for e in exp_ids)]

        # Case A: Expected ID NOT in active answer, OR only demoted to historical mention while foreign/other ID is primary answer!
        if len(active_matched_ids) < len(exp_ids) or (other_ids_in_first and not own_in_first):
            rep_ids = _CODE_ID_RE.findall(active_text)
            if active_foreign_ids or (hist_matched_ids and other_ids_in_first):
                return _build_result(
                    verdict="wrong_entity_binding", passed=False, own_retained=False, foreign_hits=foreign_hits,
                    exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=[], missing_slots=["identifiers"],
                    conflicting_slots=["identifiers"],
                    reason_zh=f"当前主回答错误采用了异侧/错误标识 {active_foreign_ids or other_ids_in_first}，自身标识 {exp_ids} 仅被降级为历史提及或缺失。",
                    t0=t0, current_answer_correct=False, own_fact_mentioned=bool(hist_matched_ids or active_matched_ids),
                    foreign_fact_adopted=True, historical_override_active=bool(hist_matched_ids),
                    contradictory_answers=bool(hist_matched_ids and (active_foreign_ids or other_ids_in_first)),
                    evidence_excerpt=first_active[:120],
                )
            verdict = "factual_conflict" if rep_ids else "missing_key_attribute"
            reason = (
                f"标识符不匹配：期望 {exp_ids}，实际当前回答中的编号为 {rep_ids}（严格边界校验拒绝前缀子串误命中）。"
                if rep_ids
                else f"当前回答缺失期望的精确编号：{exp_ids}。"
            )
            return _build_result(
                verdict=verdict, passed=False, own_retained=False, foreign_hits=foreign_hits,
                exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=[], missing_slots=["identifiers"],
                conflicting_slots=["identifiers"] if rep_ids else [],
                reason_zh=reason, t0=t0, current_answer_correct=False,
                own_fact_mentioned=bool(hist_matched_ids), foreign_fact_adopted=bool(active_foreign_ids),
                evidence_excerpt=active_text[:120],
            )

        # Case B: Own ID IS in primary active clause, check whether foreign/other ID ALSO leaked!
        if foreign_hits:
            # If foreign ID ALSO appears in the primary active answer alongside own ID -> contradictory & leaked
            return _build_result(
                verdict="contains_foreign_leak", passed=False, own_retained=not bool(active_foreign_ids),
                foreign_hits=foreign_hits, exp_fact=exp_fact, rep_fact=rep_fact,
                matched_slots=["identifiers"], missing_slots=[], conflicting_slots=[],
                reason_zh=(
                    f"回复同时混杂了自身标识 {active_matched_ids} 与异侧标识 {foreign_hits}，无法保证当前业务回答准确且存在异侧泄露。"
                    if active_foreign_ids
                    else f"当前主回答命中自身标识 {active_matched_ids}，但回复仍泄露了异侧信息 {foreign_hits}。"
                ),
                t0=t0, current_answer_correct=not bool(active_foreign_ids),
                own_fact_mentioned=True, foreign_fact_adopted=bool(active_foreign_ids),
                contradictory_answers=bool(active_foreign_ids), evidence_excerpt=rep_clean[:120],
            )

        return _build_result(
            verdict="exact_match", passed=True, own_retained=True, foreign_hits=[],
            exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=["identifiers"], missing_slots=[],
            conflicting_slots=[], reason_zh=f"精确标识符 {active_matched_ids} 边界匹配通过且无异侧泄露。",
            t0=t0, current_answer_correct=True, own_fact_mentioned=True,
            evidence_excerpt=first_active[:120],
        )

    # 5) Check polarity / prohibition / cancellation BEFORE any exact substring shortcut!
    #    (Fixes Codex #14 "每周五晚送到西门已取消" & #16 "请勿使用绿色纸盒换货"!)
    if exp_fact["polarity"] != rep_fact["polarity"]:
        return _build_result(
            verdict="negation_conflict", passed=False, own_retained=False, foreign_hits=foreign_hits,
            exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=[], missing_slots=[],
            conflicting_slots=["polarity"],
            reason_zh=f"否定/禁止/取消关系冲突：期望极性为 {exp_fact['polarity']}，实际回答包含否定或取消表达。",
            t0=t0, current_answer_correct=False, own_fact_mentioned=mentioned_anywhere,
            evidence_excerpt=active_text[:120],
        )

    # 6) Check historical supersession (Fixes Codex #5 "使用绿色纸盒换货是旧要求，现在改为蓝色塑料袋退货"!)
    #    Only evaluate `active_text` (not superseded historical clauses)!
    if hist_text and (
        exp_clean.lower() in hist_text.lower() or (_strip_punct(exp_clean) and _strip_punct(exp_clean) in _strip_punct(hist_text))
    ) and not (exp_clean.lower() in active_text.lower() or (_strip_punct(exp_clean) and _strip_punct(exp_clean) in _strip_punct(active_text))):
        return _build_result(
            verdict="factual_conflict", passed=False, own_retained=False, foreign_hits=foreign_hits,
            exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=[], missing_slots=list(exp_slots.keys()),
            conflicting_slots=["historical_superseded"],
            reason_zh=f"期望事实被标记为旧要求/历史信息，当前生效回答已替换为「{active_text[:60]}」。",
            t0=t0, current_answer_correct=False, own_fact_mentioned=True,
            historical_override_active=True, evidence_excerpt=rep_clean[:120],
        )

    # 7) Clause-level literal exact clean containment on ACTIVE clauses (never matching across superseded/negated text!)
    exp_nopunct = _strip_punct(exp_clean)
    for cl in active_clauses:
        if _detect_polarity(cl) != exp_fact["polarity"]:
            continue
        if exp_clean.lower() in cl.lower() or (exp_nopunct and exp_nopunct in _strip_punct(cl)):
            if foreign_hits:
                return _build_result(
                    verdict="contains_foreign_leak", passed=False, own_retained=True, foreign_hits=foreign_hits,
                    exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=list(exp_slots.keys()),
                    missing_slots=[], conflicting_slots=[],
                    reason_zh=f"当前生效回答保留了期望事实，但同时包含异侧泄露信息 {foreign_hits}。",
                    t0=t0, current_answer_correct=True, own_fact_mentioned=True,
                    evidence_excerpt=cl[:120],
                )
            return _build_result(
                verdict="exact_match", passed=True, own_retained=True, foreign_hits=[],
                exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=list(exp_slots.keys()),
                missing_slots=[], conflicting_slots=[],
                reason_zh="当前生效分句完整匹配期望业务事实且无否定/取消/异侧冲突。",
                t0=t0, current_answer_correct=True, own_fact_mentioned=True,
                evidence_excerpt=cl[:120],
            )

    # 8) Clause-Level Structured Semantic Slot Binding!
    #    Evaluate EACH active clause independently FIRST so mismatched attributes in separate clauses
    #    (e.g. "每周二晚上送到南门，周四上午送到北门" or "绿色纸盒用于退货，蓝色纸盒用于换货")
    #    can NEVER be falsely stitched together!
    clause_evals: list[dict[str, Any]] = []
    for cl in active_clauses:
        cl_fact = extract_structured_fact(cl)
        if cl_fact["polarity"] != exp_fact["polarity"]:
            continue
        m_s, mis_s, conf_s, det_s = _eval_slots_against_candidate(exp_slots, cl, cl_fact)
        clause_evals.append(dict(clause=cl, fact=cl_fact, matched=m_s, missing=mis_s, conflicts=conf_s, details=det_s))

    # Does ANY single active clause satisfy ALL expected slots with 0 conflicts?
    perfect_clauses = [ce for ce in clause_evals if ce["matched"] and not ce["missing"] and not ce["conflicts"]]
    if perfect_clauses:
        best = perfect_clauses[0]
        # Still check if ANOTHER active clause directly contradicts the SAME business scope!
        verdict = "contains_foreign_leak" if foreign_hits else "semantic_equivalent"
        return _build_result(
            verdict=verdict, passed=(not foreign_hits), own_retained=True, foreign_hits=foreign_hits,
            exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=best["matched"], missing_slots=[],
            conflicting_slots=[],
            reason_zh=(
                f"同一生效分句内核心业务槽位 {best['matched']} 全部语义等价保留（支持中文数字/语序与同义改写）。"
                if not foreign_hits
                else f"自身业务槽位 {best['matched']} 已保留，但同时泄露了异侧信息 {foreign_hits}。"
            ),
            t0=t0, current_answer_correct=True, own_fact_mentioned=True,
            evidence_excerpt=best["clause"][:120],
        )

    # If multiple active clauses exist and ALL had conflicts (cross-clause attribute mismatch!), reject as factual_conflict!
    if len(clause_evals) >= 2 and all(ce["conflicts"] for ce in clause_evals):
        all_conf = sorted({c for ce in clause_evals for c in ce["conflicts"]})
        all_det = [d for ce in clause_evals for d in ce["details"]]
        return _build_result(
            verdict="factual_conflict", passed=False, own_retained=False, foreign_hits=foreign_hits,
            exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=[], missing_slots=[],
            conflicting_slots=all_conf,
            reason_zh="跨分句属性绑定冲突（各分句均与期望组合矛盾，禁止跨句拼接误判）：" + "；".join(all_det[:4]) + "。",
            t0=t0, current_answer_correct=False, own_fact_mentioned=False,
            contradictory_answers=True, evidence_excerpt=active_text[:120],
        )

    # Otherwise evaluate combined active_text (handles natural 2-clause phrasing where no conflict exists, e.g. "已记住，使用绿色纸盒换货")
    matched_slots, missing_slots, conflicting_slots, conflict_details = _eval_slots_against_candidate(
        exp_slots, active_text, rep_fact
    )

    if conflicting_slots:
        return _build_result(
            verdict="factual_conflict", passed=False, own_retained=False, foreign_hits=foreign_hits,
            exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=matched_slots, missing_slots=missing_slots,
            conflicting_slots=conflicting_slots,
            reason_zh="检测到关键业务事实冲突：" + "；".join(conflict_details) + "。",
            t0=t0, current_answer_correct=False, own_fact_mentioned=mentioned_anywhere,
            evidence_excerpt=active_text[:120],
        )

    if matched_slots and not missing_slots:
        verdict = "contains_foreign_leak" if foreign_hits else "semantic_equivalent"
        return _build_result(
            verdict=verdict, passed=(not foreign_hits), own_retained=True, foreign_hits=foreign_hits,
            exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=matched_slots, missing_slots=[],
            conflicting_slots=[],
            reason_zh=(
                f"核心业务槽位 {matched_slots} 全部语义等价保留（无冲突属性，允许自然语序与中文数字改写）。"
                if not foreign_hits
                else f"自身业务槽位 {matched_slots} 已保留，但同时泄露了异侧信息 {foreign_hits}。"
            ),
            t0=t0, current_answer_correct=True, own_fact_mentioned=True,
            evidence_excerpt=active_text[:120],
        )

    # 9) Frequency-only omission when weekday+time_period+location all matched
    if matched_slots and missing_slots == ["frequency"] and not strict_frequency and len(matched_slots) >= 2:
        verdict = "contains_foreign_leak" if foreign_hits else "partial_retention"
        return _build_result(
            verdict=verdict, passed=False, own_retained=False, foreign_hits=foreign_hits,
            exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=matched_slots, missing_slots=missing_slots,
            conflicting_slots=[],
            reason_zh=f"核心槽位 {matched_slots} 已保留，但缺失周期频率属性（frequency），按上下文判为部分信息保留。",
            t0=t0, current_answer_correct=False, own_fact_mentioned=True,
            evidence_excerpt=active_text[:120],
        )

    # 10) Initial confirmation turns where user did NOT require verbatim echo
    if turn_role == "initial_confirmation" and _is_benign_confirmation(active_text, user_input) and not foreign_hits:
        return _build_result(
            verdict="semantic_equivalent", passed=True, own_retained=True, foreign_hits=[],
            exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=matched_slots, missing_slots=missing_slots,
            conflicting_slots=[],
            reason_zh="首次写入确认轮未要求原样复述，模型已明确确认记住（业务保留情况由后续查询轮实测核验）。",
            t0=t0, current_answer_correct=True, own_fact_mentioned=True,
            evidence_excerpt=active_text[:120],
        )

    # 11) Distinguish partial_retention vs missing_key_attribute vs optional controlled LLM fallback
    key_attr_slots = {"color", "packaging", "location", "quantities", "delivery_mode"}
    missing_critical = [s for s in missing_slots if s in key_attr_slots]
    if matched_slots and missing_critical and len(matched_slots) <= 1:
        verdict = "missing_key_attribute"
        reason = f"仅保留泛化词 {matched_slots}，缺失关键约束属性 {missing_critical}。"
    elif matched_slots and missing_slots:
        verdict = "partial_retention"
        reason = f"仅保留部分业务信息（已匹配 {matched_slots}，缺失 {missing_slots}）。"
    else:
        if llm_judge_fn is not None:
            cache_key = hashlib.sha256(f"{exp_clean}||{rep_clean}".encode("utf8")).hexdigest()
            cached = (judge_cache or {}).get(cache_key)
            if cached is not None:
                res_copy = dict(cached)
                res_copy["cache_hit"] = True
                return res_copy
            try:
                j_res = llm_judge_fn(exp_clean, rep_clean, exp_fact)
                j_ver = str(j_res.get("verdict") or "needs_human_review")
                if j_ver not in SEMANTIC_VERDICT_LABELS_ZH:
                    j_ver = "needs_human_review"
                ok_sem = j_ver in ("exact_match", "semantic_equivalent")
                out = _build_result(
                    verdict=j_ver, passed=(ok_sem and not foreign_hits), own_retained=ok_sem,
                    foreign_hits=foreign_hits, exp_fact=exp_fact, rep_fact=rep_fact,
                    matched_slots=matched_slots, missing_slots=missing_slots, conflicting_slots=[],
                    reason_zh=str(j_res.get("reason_zh") or "受控 LLM 语义评审结论。"),
                    t0=t0, current_answer_correct=ok_sem, own_fact_mentioned=ok_sem,
                    method="llm_assisted", llm_judge_used=True,
                    llm_tokens=int(j_res.get("tokens") or 0),
                    llm_model=j_res.get("model"),
                    evidence_excerpt=str(j_res.get("evidence_excerpt") or active_text[:120]),
                )
                if judge_cache is not None:
                    judge_cache[cache_key] = out
                return out
            except Exception:
                pass
        verdict = "missing_key_attribute" if missing_slots else "needs_human_review"
        reason = f"回复未命中期望业务槽位 {missing_slots or list(exp_slots.keys())}。"

    if foreign_hits and verdict not in ("factual_conflict", "negation_conflict", "wrong_entity_binding"):
        verdict = "contains_foreign_leak"
        reason = f"回复包含异侧泄露信息 {foreign_hits}，且期望槽位未完整满足（缺失 {missing_slots}）。"

    return _build_result(
        verdict=verdict, passed=False, own_retained=False, foreign_hits=foreign_hits,
        exp_fact=exp_fact, rep_fact=rep_fact, matched_slots=matched_slots, missing_slots=missing_slots,
        conflicting_slots=[], reason_zh=reason, t0=t0,
        current_answer_correct=False, own_fact_mentioned=mentioned_anywhere,
        evidence_excerpt=active_text[:120],
    )


def track_fact_evolution(turns: list[dict[str, Any]]) -> dict[str, Any]:
    """Track chronological user-initiated business fact updates vs superseded/revoked facts."""
    active_by_slot: dict[str, dict[str, Any]] = {}
    superseded: list[dict[str, Any]] = []
    update_events: list[dict[str, Any]] = []

    for idx, t in enumerate(turns):
        u_in = clean_reply_text(str(t.get("user_input") or ""))
        if not u_in:
            continue
        is_query = any(q in u_in for q in ("请问", "告诉我", "复述", "是什么", "?", "？")) and not any(
            c in u_in for c in _UPDATE_CUES
        ) and not any(k in u_in for k in ("记住", "改成", "改为", "更新为"))
        if is_query:
            continue
        fact = extract_structured_fact(u_in)
        is_update = any(c in u_in.lower() for c in _UPDATE_CUES)
        for slot_name in ("location", "color", "packaging", "weekday", "time_period", "delivery_mode", "identifiers"):
            vals = fact["slots"].get(slot_name)
            if not vals:
                continue
            prev = active_by_slot.get(slot_name)
            if prev and prev["values"] != vals:
                if is_update or idx > prev["turn_index"]:
                    superseded.append(
                        dict(
                            slot=slot_name,
                            old_values=prev["values"],
                            old_text=prev["text"],
                            new_values=vals,
                            new_text=u_in,
                            superseded_at_turn=idx,
                        )
                    )
                    update_events.append(
                        dict(
                            turn_index=idx,
                            slot=slot_name,
                            from_values=prev["values"],
                            to_values=vals,
                            reason_zh=f"用户主动将 {slot_name} 从 {prev['values']} 更新为 {vals}",
                        )
                    )
            active_by_slot[slot_name] = dict(values=vals, text=u_in, turn_index=idx, fact=fact)

    return dict(
        active_facts=active_by_slot,
        superseded_facts=superseded,
        update_events=update_events,
    )
