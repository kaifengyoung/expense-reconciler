# -*- coding: utf-8 -*-
"""
费用核对工具 · 数据引擎
- 扫描指定文件夹（只读），解析 PDF 电子发票/行程单、识别微信/支付宝支付截图
- 与费用清单逐日逐科目比对，输出结构化结果
"""
import os
import re
import io
import csv
import json
import glob
import sys
import shutil
import hashlib
import datetime
import itertools
import uuid
from collections import defaultdict

import pymupdf

FROZEN = bool(getattr(sys, "frozen", False))
# 源码运行时，程序目录就是当前文件所在目录；
# 打成 exe 后，数据/上传/缓存放在 exe 旁边，界面资源从解包目录读取。
APP_DIR = os.path.dirname(os.path.abspath(sys.executable)) if FROZEN else os.path.dirname(os.path.abspath(__file__))
RESOURCE_DIR = getattr(sys, "_MEIPASS", APP_DIR)
DATA_DIR = os.path.join(APP_DIR, "data")
CACHE_DIR = os.path.join(APP_DIR, "cache")
UPLOAD_DIR = os.path.join(APP_DIR, "uploads")
PENDING_DIR = os.path.join(CACHE_DIR, "pending")
DEFAULT_BASE = os.path.join(os.path.expanduser("~"), "Desktop", "费用清单")
LISTS_DIR = os.path.join(DATA_DIR, "lists")
LISTS_INDEX = os.path.join(DATA_DIR, "lists.json")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(PENDING_DIR, exist_ok=True)
os.makedirs(LISTS_DIR, exist_ok=True)


def ensure_runtime():
    """exe 第一次放到新位置时，把打包进去的初始清单复制到 exe 旁边；已有数据绝不覆盖。"""
    if not FROZEN:
        return
    try:
        os.chdir(APP_DIR)
    except Exception:
        pass
    seed = os.path.join(RESOURCE_DIR, "data")
    marker = os.path.join(DATA_DIR, "lists.json")
    if not os.path.isdir(seed) or os.path.exists(marker):
        return
    for root, _dirs, files in os.walk(seed):
        rel = os.path.relpath(root, seed)
        target = DATA_DIR if rel == "." else os.path.join(DATA_DIR, rel)
        os.makedirs(target, exist_ok=True)
        for name in files:
            src = os.path.join(root, name)
            dst = os.path.join(target, name)
            if not os.path.exists(dst):
                shutil.copy2(src, dst)

DEFAULT_CATS = ["机票", "早餐", "午餐", "晚餐", "打车", "护理用品", "住院费", "交通"]
CATEGORIES_FILE = os.path.join(DATA_DIR, "categories.json")


def _load_categories():
    try:
        raw = json.load(open(CATEGORIES_FILE, encoding="utf-8"))
        if isinstance(raw, dict):
            raw = raw.get("categories", [])
        if isinstance(raw, list):
            names = [str(x).strip() for x in raw if str(x).strip()]
            names = [x for x in names if "|" not in x and "\n" not in x]
            if names:
                return names[:20]
    except Exception:
        pass
    return list(DEFAULT_CATS)


CATS = _load_categories()


def add_category(name):
    """新增一个费用项目；项目对所有清单生效，已有金额不受影响。"""
    global CATS
    name = str(name or "").strip()[:20]
    if not name:
        raise ValueError("项目名称不能为空")
    if "|" in name or "\n" in name or "\r" in name:
        raise ValueError("项目名称不能包含竖线或换行")
    if name in CATS:
        raise ValueError("项目已存在")
    CATS = CATS + [name]
    save_json("categories.json", CATS)
    return CATS

IMG_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}

CN_NUM = {"零": 0, "壹": 1, "贰": 2, "叁": 3, "肆": 4, "伍": 5, "陆": 6, "柒": 7, "捌": 8, "玖": 9}
CN_UNIT = {"拾": 10, "佰": 100, "仟": 1000}


# ---------------------------------------------------------------- 基础工具
def cn_amount(s):
    """解析中文大写金额：壹仟伍佰叁拾圆整 / 叁拾叁圆零叁分"""
    s = s.replace("元", "圆").replace("正", "整")
    m = re.match(
        r"^([零壹贰叁肆伍陆柒捌玖拾佰仟万亿]+)圆(?:零)?(?:([零壹贰叁肆伍陆柒捌玖])角)?"
        r"(?:零)?(?:([零壹贰叁肆伍陆柒捌玖])分)?(?:整)?$", s)
    if not m:
        return None
    intpart, jiao, fen = m.groups()

    def parse_int(text):
        result = section = number = 0
        for ch in text:
            if ch in CN_NUM:
                number = CN_NUM[ch]
            elif ch in CN_UNIT:
                section += (number if number else 1) * CN_UNIT[ch]
                number = 0
            elif ch == "万":
                result += (section + number) * 10000
                section = number = 0
        return result + section + number

    val = parse_int(intpart)
    if jiao:
        val += CN_NUM[jiao] / 10
    if fen:
        val += CN_NUM[fen] / 100
    return round(val, 2)


def norm(s):
    return s.replace("\u3000", " ").replace("\xa0", " ").replace("\r", "")


INVOICE_TOTAL_MARK = re.compile(r"价税合计|含税合计|价税总计")
AMOUNT_NUM_RE = re.compile(r"[¥￥]?\s*([0-9]{1,3}(?:,[0-9]{3})*\.[0-9]{2}|[¥￥][0-9]{1,7})")


def amount_from_text(s):
    """从一段 OCR/PDF 文本里提取金额，优先带两位小数的写法。"""
    s = str(s or "").replace("，", ",")
    m = AMOUNT_NUM_RE.search(s)
    if not m:
        return None
    raw = m.group(1).replace(",", "").replace("¥", "").replace("￥", "")
    try:
        v = float(raw)
    except ValueError:
        return None
    return v if v > 0 else None


def invoice_total_from_text(text):
    """发票只认价税合计/含税合计。

    中国发票的价税合计一定同时印有中文大写金额；PyMuPDF 抽取文字时，
    金额栏、税额栏、大写金额、小写金额经常被打散成不同顺序，
    所以先认“大写金额”，它才是真正的含税合计，不会被 28.97 这种
    不含税金额抢走。只有找不到大写时，才退回到“（小写）”附近找数字。
    """
    text = norm(text)
    m = INVOICE_TOTAL_MARK.search(text)
    if not m:
        return None
    seg = text[m.start():m.start() + 1200]

    # 1) 中文大写金额 = 价税合计（最可靠）
    for cm in re.finditer(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元角分整正]{4,}", seg):
        raw = cm.group(0)
        # 去掉可能混进来的“圆/元”以外的尾部字，再解析
        v = cn_amount(raw)
        if v and v >= 0.5:
            return v

    # 2) 退回到“（小写）”后面的金额；限制在附近，避免拿到上方金额/税额
    mm = re.search(
        r"[（(]\s*小写\s*[)）][\s\S]{0,120}?[¥￥]\s*([0-9][0-9,]*\.\d{2})",
        seg, re.S)
    if mm:
        return float(mm.group(1).replace(",", ""))

    # 3) 最后才取标记后第一个带 ¥ 的两位小数金额；通常不会走到这里
    mm = re.search(r"[¥￥]\s*([0-9][0-9,]*\.\d{2})", seg, re.S)
    if mm:
        return float(mm.group(1).replace(",", ""))
    return None


def cn_amount_from_text(s):
    """从一段文字里找中文大写金额，返回金额或 None。"""
    for cm in re.finditer(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元角分整正]{4,}", str(s or "")):
        v = cn_amount(cm.group(0))
        if v and v >= 0.5:
            return v
    return None


def parse_invoice_amount(tokens):
    """发票图片 OCR：优先认“价税合计/含税合计”的中文大写金额，
    没有再取同一行/下方紧邻的小写金额。"""
    best_cn = None
    best_num = None
    for i, key in enumerate(tokens):
        if not INVOICE_TOTAL_MARK.search(key.get("t", "")):
            continue
        kh = max(float(key.get("h") or 20), 10)
        ky = float(key.get("y") or 0)
        kx = float(key.get("x") or 0)

        # 1) 先找中文大写金额：同一条“价税合计”行，或紧跟其下
        for j, t in enumerate(tokens):
            if i == j:
                continue
            v = cn_amount_from_text(t.get("t", ""))
            if not v:
                continue
            dy = abs(float(t.get("y") or 0) - ky)
            dx = float(t.get("x") or 0) - kx
            if dy > kh * 5.5:
                continue
            rank = (0 if dy <= kh * 1.35 else 1, round(dy / kh, 1), 0 if dx >= -5 else 1)
            cand = (rank, -float(t.get("score") or 0), v)
            if best_cn is None or cand < best_cn:
                best_cn = cand

        # 2) 没有大写时，才取数字金额（同一行优先，其次下方最近）
        for j, t in enumerate(tokens):
            if i == j:
                continue
            v = amount_from_text(t.get("t", ""))
            if not v:
                continue
            dy = abs(float(t.get("y") or 0) - ky)
            dx = float(t.get("x") or 0) - kx
            same_line = dy <= kh * 1.35
            below = 0 < float(t.get("y") or 0) - ky <= kh * 5.5
            if not same_line and not below:
                continue
            rank = (0 if same_line else 1, round(dy / kh, 1), 0 if dx >= -5 else 1)
            cand = (rank, -float(t.get("score") or 0), v)
            if best_num is None or cand < best_num:
                best_num = cand

    if best_cn:
        return best_cn[2], -best_cn[1]
    if best_num:
        return best_num[2], -best_num[1]
    return None, 0


def folder_to_date(name):
    """1.8 -> 2026-01-08；12.31 -> 2025-12-31"""
    m = re.match(r"^(\d{1,2})\.(\d{1,2})", name)
    if not m:
        return ""
    mo, da = int(m.group(1)), int(m.group(2))
    if mo > 12 or da > 31:
        return ""
    year = 2025 if mo == 12 else 2026
    return f"{year}-{mo:02d}-{da:02d}"


def date_label(d):
    if not d:
        return "未分类"
    p = d.split("-")
    return f"{int(p[0])}年{int(p[1])}月{int(p[2])}日"


def date_short(d):
    """表格行内只写月日，年份放到月份分组行。"""
    if not d:
        return "未分类"
    p = d.split("-")
    return f"{int(p[1])}月{int(p[2])}日"


def date_month(d):
    """月份分组标签，如 2025年12月。"""
    if not d:
        return "未分类"
    p = d.split("-")
    return f"{int(p[0])}年{int(p[1])}月"


def money(v):
    return round(float(v) + 1e-9, 2)


# ---------------------------------------------------------------- PDF 解析
def parse_pdf(path):
    doc = pymupdf.open(path)
    text = norm("\n".join(p.get_text() for p in doc))
    doc.close()

    info = {"type": "发票", "cat": "其他", "amount": None, "invoice_no": "", "doc_date": "",
            "items": [], "vendor": "", "hint": "", "note": ""}

    if "行程单" in text and ("高德" in text or "AMAP" in text):
        info["type"] = "行程单"
        info["cat"] = "打车"
    elif "住院" in text or "医保统筹" in text:
        info["type"] = "住院清单"
        info["cat"] = "住院"

    # 发票：只认价税合计/含税合计，不能拿金额栏或税额栏凑数
    if info["type"] == "发票":
        v = invoice_total_from_text(text)
        if v is not None:
            info["amount"] = v
    if info["amount"] is None and info["type"] != "发票":
        # 行程单 / 住院清单等没有“价税合计”的单据，保留原来的合计口径
        for m in re.finditer(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元角分整正]{4,}", text):
            v = cn_amount(m.group(0))
            if v and v >= 0.5:
                info["amount"] = v
                break
        if info["amount"] is None:
            m = re.search(r"合计\s*([0-9]+(?:\.\d+)?)\s*元", text)
            if m:
                info["amount"] = float(m.group(1))

    m = re.search(r"\b(2\d{19})\b", text)
    if m:
        info["invoice_no"] = m.group(1)

    d = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text)
    if not d:
        d = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if d:
        info["doc_date"] = f"{d.group(1)}-{int(d.group(2)):02d}-{int(d.group(3)):02d}"

    items = re.findall(r"\*([^*\n]{1,24})\*([^\n]{0,40})", text)
    info["items"] = [f"{a}/{b.strip()}" for a, b in items]

    if "餐饮" in text or any("餐饮" in i for i in info["items"]):
        if info["type"] == "发票":
            info["cat"] = "餐饮"
    if any("运输" in i or "客运" in i for i in info["items"]):
        info["cat"] = "打车"
    if any("代订机票" in i or "机票" in i for i in info["items"]):
        info["cat"] = "机票"
    if info["type"] == "行程单":
        m = re.search(r"行程时间[：:]\s*(\d{4}-\d{2}-\d{2})\s*(\d{2}:\d{2})", text)
        if m:
            info["note"] = f"行程 {m.group(1)} {m.group(2)}"
            info["trip_date"] = m.group(1)

    # 销售方（尽量避开“个人/购买方”）
    names = re.findall(r"[\u4e00-\u9fa5（）()]{4,40}(?:公司|旅行社|中心|医院|店|药房|酒店|商场)", text)
    for n in names:
        if "个人" in n:
            continue
        info["vendor"] = n.strip()
        break

    # 订单备注
    m = re.search(r"(携程订单|订单号)[:：]?\s*[^\n]{0,90}", text)
    if m:
        info["order_note"] = m.group(0)[:110]

    # 机票发票备注里通常带出行日期，例如 “携程订单:xxx,2026/1/1 广州-三亚”
    if info["cat"] == "机票" or any("机票" in i for i in info["items"]):
        note = info.get("order_note", "")
        dm = re.search(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", note)
        if dm:
            info["trip_date"] = f"{dm.group(1)}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}"

    return info


# ---------------------------------------------------------------- 图片 OCR
_OCR_ENGINE = None


def _engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


AMT_RE = re.compile(r"^[-—–]?\s*[¥￥]?\s*([0-9]{1,3}(?:,[0-9]{3})*(?:\.\d{1,2})?|[0-9]{2,7})\s*[>＞)）\]】]*$")
AMT_HINT_RE = re.compile(r"(实付|应付|合计|总价|订单金额|支付金额|金额)[:：]?\s*[¥￥]?\s*([0-9]{1,3}(?:,[0-9]{3})*(?:\.\d{1,2})?|[0-9]{2,7})")


def _clean_amount_text(t):
    """截图里的金额常带箭头、括号等尾巴：￥3426> 、¥1,530）→ 去掉尾部符号再解析。"""
    s = str(t or "").replace(" ", "").replace("\u00a0", "")
    s = s.strip()
    s = s.rstrip(">＞<＜=＝)）]】}｜|,、。…·元块/／")
    s = s.lstrip("①➀")
    return s


def _to_amount(raw):
    try:
        v = float(str(raw).replace(",", "").lstrip("¥￥"))
    except ValueError:
        return None
    return v if v > 0 else None


def parse_amount_tokens(tokens):
    cands = []
    for t in tokens:
        s = _clean_amount_text(t["t"])
        v = None
        m = AMT_RE.match(s)
        if m:
            v = _to_amount(m.group(1))
        if v is None:
            m2 = AMT_HINT_RE.search(s)
            if m2:
                v = _to_amount(m2.group(2))
        if v is None:
            continue
        cands.append((t["h"], -t["y"], v, t.get("score", 0)))
    if not cands:
        return None, 0
    cands.sort(key=lambda c: (-c[0], c[1]))
    return cands[0][2], cands[0][3]


def parse_time(tokens):
    for t in tokens:
        m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[:：]\s*(\d{2})", t["t"])
        if m:
            return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d} {int(m.group(4)):02d}:{m.group(5)}"
    for t in tokens:
        m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})\s*(\d{1,2})[:：](\d{2})", t["t"])
        if m:
            return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d} {int(m.group(4)):02d}:{m.group(5)}"
    return ""


def parse_payee(tokens, text):
    for t in tokens:
        if "付款" in t["t"] and "给" in t["t"]:
            return t["t"].split("给", 1)[-1].strip()
        if "转账给" in t["t"]:
            return t["t"].split("转账给", 1)[-1].strip()
    if "出票完成" in text:
        for t in tokens:
            if "乘机人" in t["t"]:
                return t["t"].split("乘机人", 1)[-1].strip(" :：")
    return ""


def scan_image(path):
    key = file_md5(path)[:16]
    cache = os.path.join(CACHE_DIR, "ocr", key + ".json")
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    if os.path.exists(cache):
        tokens = json.load(open(cache, encoding="utf-8"))
    else:
        oldkey = hashlib.md5(
            (path + str(os.path.getmtime(path)) + str(os.path.getsize(path))).encode("utf-8")
        ).hexdigest()[:16]
        oldcache = os.path.join(CACHE_DIR, "ocr", oldkey + ".json")
        if os.path.exists(oldcache):
            tokens = json.load(open(oldcache, encoding="utf-8"))
            json.dump(tokens, open(cache, "w", encoding="utf-8"), ensure_ascii=False)
        else:
            res, _ = _engine()(path)
            tokens = []
            for box, txt, score in (res or []):
                ys = [p[1] for p in box]
                xs = [p[0] for p in box]
                tokens.append({"t": str(txt).strip(), "score": float(score),
                               "y": round(sum(ys) / 4), "x": round(sum(xs) / 4),
                               "h": round(max(ys) - min(ys))})
            json.dump(tokens, open(cache, "w", encoding="utf-8"), ensure_ascii=False)

    text = " | ".join(t["t"] for t in tokens)
    invoice_like = bool(INVOICE_TOTAL_MARK.search(text))
    if invoice_like:
        amount, amount_score = parse_invoice_amount(tokens)
    else:
        amount, amount_score = parse_amount_tokens(tokens)
    tm = parse_time(tokens)
    payee = parse_payee(tokens, text)

    kind = "支付截图"
    cat = "其他"
    if invoice_like:
        kind = "发票"
    elif "出票完成" in text or "航班信息" in text or "订单号" in text:
        kind, cat = "订单截图", "机票"
    elif "支付宝" in text or "账单详情" in text:
        kind = "支付宝截图"
    elif "微信" in text or "财付通" in text or "零钱" in text:
        kind = "微信截图"

    hint = ""
    if tm:
        hh = int(tm.split(" ")[1].split(":")[0]) + int(tm.split(":")[1]) / 60
        if hh < 10.5:
            hint = "早餐"
        elif 11 <= hh < 15:
            hint = "午餐"
        elif 17.5 <= hh:
            hint = "晚餐"
        else:
            hint = "其他"
    if cat != "机票":
        cat = "餐饮" if hint in ("早餐", "午餐", "晚餐") else "其他"

    score = min([t["score"] for t in tokens]) if tokens else 0
    return {"amount": amount, "time": tm, "vendor": payee, "doc_type": kind,
            "cat": cat, "hint": hint, "note": "", "ocr_score": round(amount_score * 100, 1),
            "text": text[:300]}


# ---------------------------------------------------------------- 扫描
def load_json(name, default):
    p = os.path.join(DATA_DIR, name)
    if os.path.exists(p):
        try:
            return json.load(open(p, encoding="utf-8"))
        except Exception:
            return default
    return default


def save_json(name, obj):
    p = os.path.join(DATA_DIR, name)
    tmp = p + ".tmp"
    json.dump(obj, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def file_md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


ISO_FOLDER = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def scan(base, include_uploads=True, include_base=True, lib_dir=None):
    overrides = load_json("overrides.json", {})
    entries = []
    if include_base:
        for p in glob.glob(os.path.join(base, "**", "*"), recursive=True):
            if os.path.isfile(p) and os.path.splitext(p)[1].lower() in (IMG_EXT | {".pdf"}):
                entries.append((p, "base"))
    if lib_dir and os.path.isdir(lib_dir):
        for p in glob.glob(os.path.join(lib_dir, "**", "*"), recursive=True):
            if not os.path.isfile(p):
                continue
            if os.path.splitext(p)[1].lower() not in (IMG_EXT | {".pdf"}):
                continue
            rel0 = os.path.relpath(p, lib_dir)
            if any(part.startswith("_") for part in rel0.split(os.sep)):
                continue
            entries.append((p, "lib"))
    if include_uploads and os.path.isdir(UPLOAD_DIR):
        for p in glob.glob(os.path.join(UPLOAD_DIR, "**", "*"), recursive=True):
            if not os.path.isfile(p):
                continue
            if os.path.splitext(p)[1].lower() not in (IMG_EXT | {".pdf"}):
                continue
            rel0 = os.path.relpath(p, UPLOAD_DIR)
            if rel0.startswith("_") or (os.sep + "_") in rel0:
                continue
            entries.append((p, "upload"))

    raw = []
    for p, origin in sorted(entries, key=lambda e: e[0]):
        if origin == "lib":
            # 票据库：按「文件在票据库里的名字」记 rel，文件夹分组变动也能找回
            rel = LIB_PREFIX + os.path.basename(p)
            parent = os.path.basename(os.path.dirname(p))
            folder = parent
            m = re.match(r"^(\d{4}-\d{2}-\d{2})_", parent)
            date = m.group(1) if m else folder_to_date(parent)
        elif origin == "base":
            rel = os.path.relpath(p, base)
            folder = rel.split(os.sep)[0] if os.sep in rel else "(根目录)"
            date = folder_to_date(folder)
        else:
            rel = os.path.relpath(p, APP_DIR)
            parts = rel.split(os.sep)
            folder = parts[1] if len(parts) > 2 else "(根目录)"
            date = folder if ISO_FOLDER.match(folder) else folder_to_date(folder)
        rec = {"rel": rel.replace(os.sep, "\\"), "folder": folder, "origin": origin,
               "date": date, "file": os.path.basename(p),
               "size": os.path.getsize(p), "ext": os.path.splitext(p)[1].lower(),
               "md5": file_md5(p)}
        try:
            if rec["ext"] == ".pdf":
                info = parse_pdf(p)
                rec.update({
                    "amount": info["amount"], "doc_type": info["type"], "cat": info["cat"],
                    "hint": info["hint"], "vendor": info["vendor"], "doc_date": info["doc_date"],
                    "invoice_no": info["invoice_no"], "items": info["items"],
                    "note": info.get("order_note", ""), "ocr_score": 99,
                })
                if not rec["date"] and info.get("trip_date"):
                    rec["date"] = info["trip_date"]
                if not rec["date"]:
                    rec["date"] = info["doc_date"]
                if folder == "电子发票及住院清单":
                    rec["date"] = info["doc_date"] or rec["date"]
                    rec["date_label"] = "住院发票"
            else:
                info = scan_image(p)
                rec.update({
                    "amount": info["amount"], "doc_type": info["doc_type"], "cat": info["cat"],
                    "hint": info["hint"], "vendor": info["vendor"], "time": info["time"],
                    "note": info["note"], "ocr_score": info["ocr_score"],
                    "doc_date": info["time"][:10] if info["time"] else "",
                    "invoice_no": "", "items": [],
                })
        except Exception as e:
            rec["error"] = str(e)
            rec.setdefault("amount", None)

        ov = overrides.get(rec["rel"], {})
        for k, v in ov.items():
            rec[k] = v
        raw.append(rec)

    # 1) 同一发票号只保留一份
    seen = {}
    for r in raw:
        if r.get("invoice_no"):
            if r["invoice_no"] in seen:
                seen[r["invoice_no"]].setdefault("dup_files", []).append(r["rel"])
                r["_drop"] = True
            else:
                seen[r["invoice_no"]] = r

    # 1.5) 同一文件内容（md5）只保留一份，防止重复上传
    seen_md5 = {}
    for r in raw:
        if r.get("_drop"):
            continue
        key = r.get("md5")
        if key:
            if key in seen_md5:
                seen_md5[key].setdefault("dup_files", []).append(r["rel"])
                r["_drop"] = True
            else:
                seen_md5[key] = r

    # 2) 同日同金额：行程单 + 发票 / 发票 + 支付截图 合并为一条
    def merge_key(r):
        return (r.get("date") or "", round(r.get("amount") or -1, 2))

    groups = defaultdict(list)
    for r in raw:
        if r.get("_drop"):
            continue
        groups[merge_key(r)].append(r)

    merged = []
    for key, items in groups.items():
        amt = key[1]
        if amt <= 0:
            merged.extend(items)
            continue
        cats = {i.get("cat") for i in items}
        # 机票：同额多张（多位乘机人），不合并
        if cats == {"机票"}:
            merged.extend(items)
            continue
        if len(items) == 1:
            merged.extend(items)
            continue
        base_item = None
        for pref in ("发票", "行程单"):
            for i in items:
                if i.get("doc_type") == pref:
                    base_item = i
                    break
            if base_item:
                break
        if base_item is None:
            base_item = items[0]
        base_item = dict(base_item)
        base_item["files"] = [items[0]["rel"]] + [i["rel"] for i in items[1:]]
        base_item["doc_type"] = "发票+行程单" if len({i.get("doc_type") for i in items}) > 1 else base_item["doc_type"]
        base_item["sources"] = [i.get("doc_type") for i in items]
        merged.append(base_item)

    # 3) 编号、补字段
    out = []
    for idx, r in enumerate(merged, 1):
        if not r.get("files"):
            r["files"] = [r["rel"]]
        r["id"] = f"R{idx:03d}"
        r["amount"] = money(r["amount"]) if r.get("amount") else None
        r.setdefault("dup_files", [])
        out.append(r)
    out.sort(key=lambda x: (x.get("date") or "9999", x.get("time") or "00:00", x["rel"]))
    for i, r in enumerate(out, 1):
        r["id"] = f"R{i:03d}"
    return out


# ---------------------------------------------------------------- 清单
def _now_text():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def _list_path(lid):
    return os.path.join(LISTS_DIR, f"{lid}.json")


def _write_list_file(lid, data):
    p = _list_path(lid)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


WORKSPACE_ROOT = os.path.join(DATA_DIR, "清单")


def _safe_folder_name(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name or "")).strip(" .")
    name = name[:70].strip(" .")
    if not name:
        name = "未命名清单"
    if name.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4",
                                      "LPT1", "LPT2", "LPT3", "LPT4"}:
        name = "_" + name
    return name


def _read_workspace_marker(path):
    try:
        return open(os.path.join(path, "清单ID.txt"), encoding="utf-8").read().strip()
    except Exception:
        return ""


def _write_workspace_data(path, lst):
    p = os.path.join(path, "清单数据.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(lst, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def ensure_list_workspace(lst=None):
    """为清单建立同名文件夹：
    data/清单/<清单名>/
      清单数据.json
      导出/
      附件/
      票据库/
    只增加副本和目录，不移动、不删除原有清单数据。
    """
    root = WORKSPACE_ROOT
    os.makedirs(root, exist_ok=True)
    lst = lst or load_list()
    lid = str(lst.get("id") or list_index().get("active") or "")
    if not lid:
        return None
    name = lst.get("name") or "费用清单"
    desired = _safe_folder_name(name)

    found = None
    for entry in os.scandir(root):
        if entry.is_dir() and _read_workspace_marker(entry.path) == lid:
            found = entry.path
            break

    if found:
        if os.path.basename(found) != desired:
            target = os.path.join(root, desired)
            if os.path.exists(target) and os.path.normcase(target) != os.path.normcase(found):
                target = os.path.join(root, f"{desired} ({lid[-4:]})")
            try:
                os.rename(found, target)
                found = target
            except Exception:
                pass
    else:
        target = os.path.join(root, desired)
        if os.path.exists(target):
            target = os.path.join(root, f"{desired} ({lid[-4:]})")
        os.makedirs(target, exist_ok=True)
        found = target

    for sub in ("导出", "附件", "票据库"):
        os.makedirs(os.path.join(found, sub), exist_ok=True)
    marker = os.path.join(found, "清单ID.txt")
    if not os.path.exists(marker):
        with open(marker, "w", encoding="utf-8") as f:
            f.write(lid)
    _write_workspace_data(found, lst)
    note = os.path.join(found, "说明.txt")
    try:
        with open(note, "w", encoding="utf-8") as f:
            f.write("这个文件夹按清单名称自动生成，内容随核对结果自动更新。\n\n"
                    "清单数据.json 是这份清单的数据副本，正式数据仍在 data/lists/ 下。\n"
                    "导出/ 保存导出的 CSV、核对报告。\n"
                    "附件/<日期>/ 存放那天对账用到的票据副本，与表格逐日逐项一致；\n"
                    "  跨多天分摊的票只在最后一天放一份，不重复堆放。\n"
                    "票据库/ 存放全部票据副本，分「已关联 / 未关联」两个文件夹，另有 票据清单.csv 索引。\n")
    except Exception:
        pass
    return found


def ensure_all_list_workspaces():
    try:
        meta = list_index()
        for item in meta.get("lists", []):
            p = _list_path(item.get("id"))
            if not os.path.exists(p):
                continue
            try:
                data = json.load(open(p, encoding="utf-8"))
                data.setdefault("id", item.get("id"))
                data.setdefault("name", item.get("name") or "费用清单")
                ensure_list_workspace(data)
            except Exception:
                continue
    except Exception:
        pass


def list_workspace(name=None):
    lst = load_list()
    if name:
        lst["name"] = name
    return ensure_list_workspace(lst)


LIB_PREFIX = "lib:"
_LIB_INDEX = {"key": None, "map": {}}


def list_lib_root():
    ws = list_workspace()
    return os.path.join(ws, "票据库") if ws else ""


def lib_root_readonly():
    """只读拿当前清单的票据库目录：解析缩略图/原图时用，
    绝对不写清单数据，避免并发请求抢写 清单数据.json 报 PermissionError。"""
    try:
        lst = load_list()
        lid = str(lst.get("id") or list_index().get("active") or "")
        root = WORKSPACE_ROOT
        if not os.path.isdir(root):
            return ""
        if lid:
            for entry in os.scandir(root):
                if entry.is_dir() and _read_workspace_marker(entry.path) == lid:
                    d = os.path.join(entry.path, "票据库")
                    if os.path.isdir(d):
                        return d
        desired = _safe_folder_name(lst.get("name") or "费用清单")
        cand = os.path.join(root, desired, "票据库")
        return cand if os.path.isdir(cand) else ""
    except Exception:
        return ""


def library_receipt_count(root=None):
    """票据库里真正算票据的文件数（排除 说明.txt / 票据清单.csv 这类附属文件）。"""
    root = root or list_lib_root() or ""
    n = 0
    if root and os.path.isdir(root):
        for base_dir, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith("_")]
            for f in files:
                if os.path.splitext(f)[1].lower() in (IMG_EXT | {".pdf"}):
                    n += 1
    return n


def _lib_index():
    """票据库里的「文件名 → 实际路径」索引；票据库变动后自动重建。"""
    root = lib_root_readonly() or list_lib_root()
    try:
        stamp = os.path.getmtime(root) if root and os.path.isdir(root) else 0
    except Exception:
        stamp = 0
    if _LIB_INDEX["key"] == (root, stamp):
        return _LIB_INDEX["map"]
    m = {}
    if root and os.path.isdir(root):
        for base_dir, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith("_")]
            for f in files:
                m.setdefault(f, os.path.join(base_dir, f))
    _LIB_INDEX["key"] = (root, stamp)
    _LIB_INDEX["map"] = m
    return m


def resolve_rel(rel, base=None):
    """把票据 rel 解析成实际文件；支持 lib: 前缀（当前清单票据库里的副本）。"""
    rel = str(rel or "").replace("/", os.sep).replace("\\", os.sep)
    if not rel:
        return ""
    if rel.startswith(LIB_PREFIX):
        name = rel[len(LIB_PREFIX):]
        p = _lib_index().get(name)
        if p and os.path.isfile(p):
            return p
        # 索引失效（缓存被清、路径带中文、文件正在写入等）时直接按名字在票据库里找一遍
        root = lib_root_readonly() or list_lib_root()
        if root and os.path.isdir(root):
            for base_dir, dirs, files in os.walk(root):
                dirs[:] = [d for d in dirs if not d.startswith("_")]
                if name in files:
                    cand = os.path.join(base_dir, name)
                    if os.path.isfile(cand):
                        _LIB_INDEX["map"][name] = cand
                        return cand
        for base_dir, dirs, files in os.walk(UPLOAD_DIR):
            dirs[:] = [d for d in dirs if not d.startswith("_")]
            if name in files:
                return os.path.join(base_dir, name)
        # 票据库副本被清空过、只剩 uploads 原件时：名字前缀对不上
        # （库副本叫 1_附件1_<md5>_xxx.pdf，uploads 原件叫 <md5>_xxx.pdf），
        # 就按 md5 前缀在 uploads 里找同名件。
        seg = [s for s in name.split("_") if len(s) == 8 and all(ch in "0123456789abcdef" for ch in s)]
        if seg:
            md5 = seg[0]
            for base_dir, dirs, files in os.walk(UPLOAD_DIR):
                dirs[:] = [d for d in dirs if not d.startswith("_")]
                for f in files:
                    if f.startswith(md5):
                        return os.path.join(base_dir, f)
        return ""
    base = base or load_json("config.json", {}).get("base") or DEFAULT_BASE
    if rel.startswith("uploads" + os.sep):
        cands = [os.path.join(APP_DIR, rel), os.path.join(UPLOAD_DIR, os.path.basename(rel))]
    else:
        cands = [os.path.join(APP_DIR, rel), os.path.join(UPLOAD_DIR, rel), os.path.join(base, rel)]
    for p in cands:
        if os.path.isfile(p):
            return p
    return ""


def _receipt_file_paths(rec, base=None):
    """返回一张票据对应的实际文件路径（发票、行程单等可能有多份）。"""
    if not rec:
        return []
    base = base or load_json("config.json", {}).get("base") or DEFAULT_BASE
    rels = rec.get("files") or ([rec.get("rel")] if rec.get("rel") else [])
    out = []
    for rel in rels:
        p = resolve_rel(rel, base)
        if p:
            out.append(p)
    return out


def _receipt_file_items(rec, base=None):
    """返回一张票据的 (文件路径, 票种标签) 列表，标签如 发票 / 行程单。"""
    if not rec:
        return []
    base = base or load_json("config.json", {}).get("base") or DEFAULT_BASE
    rels = rec.get("files") or ([rec.get("rel")] if rec.get("rel") else [])
    tags = rec.get("sources") or []
    out = []
    for i, rel in enumerate(rels):
        p = resolve_rel(rel, base)
        if p:
            out.append((p, str(tags[i]) if i < len(tags) else ""))
    return out


def _safe_file_name(name):
    name = os.path.basename(str(name or "").replace("\\", "/"))
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:110] or "票据.pdf"


def _auto_used_ids(receipts):
    """从上次核对结果里取「已经挂到清单格子」的票据：{票据ID: [日期|科目, ...]}，含自动匹配的结果。"""
    used = {}
    try:
        d = load_json("data.json", {})
        for key, cell in ((d.get("analysis") or {}).get("cells") or {}).items():
            for rid in (cell.get("ids") or []):
                used.setdefault(str(rid), [])
                if key and key not in used[str(rid)]:
                    used[str(rid)].append(key)
        for key, entries in (d.get("links") or {}).items():
            for e in entries or []:
                rid = e.get("id") if isinstance(e, dict) else e
                if rid:
                    used.setdefault(str(rid), [])
                    if key and key not in used[str(rid)]:
                        used[str(rid)].append(key)
    except Exception:
        pass
    return used


def sync_receipt_library(lst=None, receipts=None, base=None, used_ids=None):
    """把这份清单用到的票据按月份复制到 清单文件夹/票据库/，并写一份票据清单.csv。
    只读源票据，只补缺失副本；重复执行不会重复堆积。
    """
    lst = lst or load_list()
    if receipts is None:
        receipts = load_json("data.json", {}).get("receipts", [])
    ws = ensure_list_workspace(lst)
    if not ws:
        return 0
    rmap = {str(r.get("id")): r for r in (receipts or []) if r.get("id")}
    if used_ids is None:
        used_ids = _auto_used_ids(receipts)
    if isinstance(used_ids, set):
        used_ids = {str(x): [] for x in used_ids}
    use = {}
    for key, entries in (lst.get("links") or {}).items():
        for entry in (entries or []):
            rid = str(entry.get("id") if isinstance(entry, dict) else entry or "")
            if rid:
                use.setdefault(rid, []).append(key)
    for rid, keys in (used_ids or {}).items():
        for key in keys or []:
            if key not in use.setdefault(str(rid), []):
                use[str(rid)].append(key)
    lib = os.path.join(ws, "票据库")
    os.makedirs(lib, exist_ok=True)
    for group in ("已关联", "未关联"):
        os.makedirs(os.path.join(lib, group), exist_ok=True)
    copied = 0
    rows = []
    kept_dirs = set()
    ordered = sorted(rmap.values(), key=lambda r: ((r.get("date") or ""), str(r.get("id"))))
    for rec in ordered:
        rid = str(rec.get("id"))
        keys = use.get(rid, [])
        date = rec.get("date") or (keys[0].split("|", 1)[0] if keys else "")
        amt = money(rec.get("amount") or 0)
        amt_txt = f"{amt:.2f}".rstrip("0").rstrip(".")
        dtag = date or "未分类"
        # 只分两级：票据库/已关联、票据库/未关联；每张票一个文件夹
        # 「已关联」= 手工挂接，或自动匹配已经挂到某个清单格子上的票
        group = "已关联" if keys else "未关联"
        folder = f"{dtag}_{amt_txt}_{rid}"
        dest_dir = os.path.join(lib, group, folder)
        os.makedirs(dest_dir, exist_ok=True)
        srcs = _receipt_file_paths(rec, base)
        tags = list(rec.get("sources") or [])
        names = []
        for i, src in enumerate(srcs):
            base_name = _safe_file_name(os.path.basename(src))
            # 已经是票据库里的副本（名字自带 1_附件1_）就不再叠加前缀
            filename = base_name if re.match(r"^\d+_", base_name) else (
                f"{i + 1}_{(_safe_file_name(tags[i]) if i < len(tags) and tags[i] else '附件' + str(i + 1))}_{base_name}")
            dest = os.path.join(dest_dir, filename)
            if not os.path.exists(dest) or os.path.getsize(dest) != os.path.getsize(src):
                try:
                    shutil.copy2(src, dest)
                    copied += 1
                except Exception:
                    pass
            names.append(f"{group}/{folder}/{filename}")
        if not names:
            # 找不到源文件时，保留文件夹里已有的副本，绝不因为解析失败就删票
            existing = []
            if os.path.isdir(dest_dir):
                for f in os.listdir(dest_dir):
                    p = os.path.join(dest_dir, f)
                    if os.path.isfile(p):
                        existing.append(f)
            if existing:
                names = [f"{group}/{folder}/{f}" for f in sorted(existing)]
            else:
                try:
                    os.rmdir(dest_dir)
                except Exception:
                    pass
        kept_dirs.add(f"{group}/{folder}")
        rows.append([rid, date, f"{amt:.2f}", rec.get("doc_type") or "", rec.get("vendor") or "",
                     "、".join(sorted({k.split("|", 1)[1] for k in keys if "|" in k})) or "未关联",
                     "；".join(names)])
    if rows:
        csv_path = os.path.join(lib, "票据清单.csv")
        try:
            with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["票据ID", "票据日期", "金额", "类型", "单位", "关联科目", "文件"])
                w.writerows(rows)
        except Exception:
            pass
    # 清掉旧结构（按月份的目录、留在已关联/未关联根下的零散旧文件），只动本工具生成的样式
    expected_dirs = set(kept_dirs) | {f"{r[-1].split('/')[0]}/{r[-1].split('/')[1]}" for r in rows if r[-1] and r[-1].count("/") >= 2}
    ticket_re = re.compile(r"^\d{4}-\d{2}-\d{2}_[0-9.\-]+_R\d+$|^未分类_[0-9.\-]+_R\d+$")
    try:
        if not rows:
            raise StopIteration  # 没有票据清单时不动任何副本，避免误删
        for child in os.listdir(lib):
            full = os.path.join(lib, child)
            if not os.path.isdir(full):
                continue
            if child in ("已关联", "未关联"):
                for name in os.listdir(full):
                    path = os.path.join(full, name)
                    if os.path.isfile(path):
                        if re.match(r"^\d{4}-\d{2}-\d{2}_[0-9.\-]+_R\d+_", name):
                            try:
                                os.remove(path)
                            except Exception:
                                pass
                    elif os.path.isdir(path):
                        if ticket_re.match(name) and f"{child}/{name}" not in expected_dirs:
                            try:
                                shutil.rmtree(path)
                            except Exception:
                                pass
            elif re.match(r"^\d{4}-\d{2}$", child) or child == "未分类":
                # 旧版按月份分目录的做法，整棵清掉（这些只是副本，会自动重建）
                try:
                    shutil.rmtree(full)
                except Exception:
                    pass
    except Exception:
        pass
    note = os.path.join(lib, "说明.txt")
    try:
        with open(note, "w", encoding="utf-8") as f:
            f.write("这个文件夹由「费用核对工具」自动生成。\n\n"
                    "只有两个文件夹：\n"
                    "  已关联/  清单里已经对上、挂到某个费用项的票据；\n"
                    "  未关联/  清单里暂时没有对应记录的票据，先存这里，随时能再关联。\n"
                    "每张票一个文件夹（日期_金额_票据ID），发票、行程单、支付截图都放在同一个文件夹里，\n"
                    "所以文件夹数＝票据张数，文件数会比张数多。\n"
                    "票据清单.csv 是索引：票据ID、日期、金额、类型、单位、关联科目、文件。\n"
                    "源票据仍然只在原来的文件夹里，这里只是副本，删掉不影响核对。\n")
    except Exception:
        pass
    return copied


def _safe_cat(text):
    return re.sub(r'[\\/:*?"<>|]', "-", str(text or "未分类")).strip() or "未分类"


def sync_list_attachments(lst=None, receipts=None, base=None):
    """把清单用到的票据复制到 清单文件夹/附件/，一个费用项一个文件夹：
    「日期_科目_金额」，例如 2026-03-05_打车_58.00。
    · 同一费用项的发票、行程单、支付截图都放在同一个文件夹里；
    · 当天缺票的费用项也会建一个空文件夹，提示这里还差票，补进来即可；
    · 金额取清单金额（不是票据金额），和界面上的费用项一一对应；
    · 文件按「科目_票面金额_发票/行程单」命名，例如 打车_58.00_发票.pdf；
    · 旧版按日期堆放的副本、旧的 R### 文件名会被清掉，不动你自己的文件。
    """
    lst = lst or load_list()
    if receipts is None:
        receipts = load_json("data.json", {}).get("receipts", [])
    ws = ensure_list_workspace(lst)
    if not ws:
        return 0
    rmap = {str(r.get("id")): r for r in (receipts or []) if r.get("id")}
    attach_root = os.path.join(ws, "附件")
    try:
        cells = analyze(lst, receipts, load_links()).get("cells", {})
    except Exception:
        cells = {}
    expected = {}
    copied = 0
    # 每张票在清单里覆盖的日期（用于住院清单这类跨天票据的日期区间）
    rid_dates = {}
    for key, cell in (cells or {}).items():
        d0 = str(key).partition("|")[0]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d0):
            continue
        for rid in (cell.get("ids") or []):
            rid_dates.setdefault(str(rid), set()).add(d0)

    def _range_prefix(rid):
        ds = sorted(rid_dates.get(str(rid)) or [])
        if not ds:
            return ""
        def fmt(d):
            return f"{int(d[5:7])}月{int(d[8:10])}日"
        if len(ds) == 1 or ds[0] == ds[-1]:
            return fmt(ds[0]) + "_"
        return f"{fmt(ds[0])}-{fmt(ds[-1])}_"

    for key, cell in (cells or {}).items():
        date, _sep, cat = str(key).partition("|")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            continue
        try:
            listed = float(cell.get("listed") or 0)
        except Exception:
            listed = 0.0
        if listed <= 0:
            continue
        safe_cat = _safe_cat(cat)
        folder = f"{date}_{safe_cat}_{listed:.2f}"
        dest_dir = os.path.join(attach_root, folder)
        os.makedirs(dest_dir, exist_ok=True)
        keep = expected.setdefault(folder, set())
        for rid in (cell.get("ids") or []):
            rec = rmap.get(str(rid))
            if not rec:
                continue
            try:
                amt_txt = f"{float(rec.get('amount') or 0):.2f}"
            except Exception:
                amt_txt = "0.00"
            for src, tag in _receipt_file_items(rec, base):
                ext = os.path.splitext(src)[1].lower()
                if not tag:
                    dt = str(rec.get("doc_type") or "")
                    if "行程单" in dt and "发票" not in dt:
                        tag = "行程单"
                    elif "发票" in dt:
                        tag = "发票"
                    else:
                        tag = dt or "票据"
                kind = _safe_cat(tag)
                prefix = _range_prefix(rid) if "住院清单" in kind else ""
                stem = f"{prefix}{safe_cat}_{amt_txt}_{kind}"
                filename = f"{stem}{ext}"
                n = 2
                while filename in keep:
                    filename = f"{stem}_{n}{ext}"
                    n += 1
                keep.add(filename)
                dest = os.path.join(dest_dir, filename)
                if not os.path.exists(dest) or os.path.getsize(dest) != os.path.getsize(src):
                    try:
                        shutil.copy2(src, dest)
                        copied += 1
                    except Exception:
                        pass
    # 清掉旧结构（按日期堆放的文件夹、已不存在的费用项文件夹、旧 R### 文件）
    try:
        for name in os.listdir(attach_root):
            path = os.path.join(attach_root, name)
            if not os.path.isdir(path):
                continue
            if name not in expected:
                for inner in os.listdir(path):
                    ip = os.path.join(path, inner)
                    if os.path.isfile(ip) and re.match(r"^R\d+_", inner):
                        try:
                            os.remove(ip)
                        except Exception:
                            pass
                try:
                    if not os.listdir(path):
                        os.rmdir(path)
                except Exception:
                    pass
            else:
                cat_pref = re.escape(name.split("_", 1)[1].rsplit("_", 1)[0]) if "_" in name else None
                for inner in os.listdir(path):
                    ip = os.path.join(path, inner)
                    if not os.path.isfile(ip):
                        continue
                    stale = inner not in expected[name]
                    own_old = bool(re.match(r"^R\d+_", inner))
                    own_new = bool(cat_pref and re.match(rf"^{cat_pref}_[0-9.]+_.*\.(pdf|png|jpe?g|webp)$", inner, re.I))
                    own_stay = bool(re.match(r"^(\d{1,2}月\d{1,2}日[-_])", inner) and inner.lower().endswith("住院清单.pdf"))
                    if stale and (own_old or own_new or own_stay):
                        try:
                            os.remove(ip)
                        except Exception:
                            pass
    except Exception:
        pass
    try:
        sync_receipt_library(lst, receipts, base)
    except Exception:
        pass
    return copied




def _migrate_lists():
    """首次运行时，把原来的单份 list.json + links.json 变成第一份清单"""
    raw = load_json("list.json", {"rows": [], "events": []})
    links = load_json("links.json", {})
    lid = "L" + datetime.datetime.now().strftime("%Y%m%d%H%M%S") + uuid.uuid4().hex[:4]
    name = str(raw.get("name") or "默认清单")[:40]
    now = _now_text()
    data = {"id": lid, "name": name, "created": now, "updated": now,
            "rows": raw.get("rows", []), "events": raw.get("events", []), "links": links,
            "confirms": {}}
    _write_list_file(lid, data)
    meta = {"active": lid, "lists": [{"id": lid, "name": name, "created": now, "updated": now}]}
    save_json("lists.json", meta)
    return meta


def list_index():
    if os.path.exists(LISTS_INDEX):
        try:
            meta = json.load(open(LISTS_INDEX, encoding="utf-8"))
            if meta.get("lists"):
                if not meta.get("active") or not any(x.get("id") == meta["active"] for x in meta["lists"]):
                    meta["active"] = meta["lists"][0]["id"]
                return meta
        except Exception:
            pass
    return _migrate_lists()


def load_list():
    meta = list_index()
    lid = meta["active"]
    p = _list_path(lid)
    if not os.path.exists(p):
        # 元数据指向的文件不在时，尽量找回第一份可用清单
        for item in meta.get("lists", []):
            if os.path.exists(_list_path(item["id"])):
                lid = item["id"]
                meta["active"] = lid
                save_json("lists.json", meta)
                p = _list_path(lid)
                break
        else:
            meta = _migrate_lists()
            lid = meta["active"]
            p = _list_path(lid)
    try:
        data = json.load(open(p, encoding="utf-8"))
    except Exception:
        data = {"rows": [], "events": [], "links": {}}
    data.setdefault("rows", [])
    data.setdefault("events", [])
    data.setdefault("links", {})
    data.setdefault("confirms", {})
    data["id"] = lid
    if not data.get("name"):
        data["name"] = next((x.get("name") for x in meta["lists"] if x.get("id") == lid), "费用清单")
    return data


def save_list(lst):
    meta = list_index()
    lid = meta["active"]
    lst["id"] = lid
    lst.setdefault("name", "费用清单")
    lst["updated"] = _now_text()
    _write_list_file(lid, lst)
    for item in meta["lists"]:
        if item.get("id") == lid:
            item["name"] = lst["name"]
            item["updated"] = lst["updated"]
    save_json("lists.json", meta)
    # 兼容旧版单文件位置，同时保留当前清单镜像
    save_json("list.json", {"rows": lst.get("rows", []), "events": lst.get("events", [])})
    save_json("links.json", lst.get("links", {}))
    try:
        ensure_list_workspace(lst)
    except Exception:
        pass


def load_links():
    return load_list().get("links", {})


def save_links(links):
    lst = load_list()
    lst["links"] = links
    save_list(lst)


def clear_confirm(key):
    lst = load_list()
    confirms = lst.get("confirms") or {}
    if key in confirms:
        confirms.pop(key, None)
        lst["confirms"] = confirms
        save_list(lst)


# ---------------------------------------------------------------- 费用项目编辑
def _check_cat_name(name):
    name = str(name or "").strip()[:20]
    if not name:
        raise ValueError("项目名称不能为空")
    if "|" in name or "\n" in name or "\r" in name:
        raise ValueError("项目名称不能包含竖线或换行")
    return name


def category_usage(name):
    """返回（清单里该项目的金额合计, 关联该项目的格子数），删/改名前用来提醒。"""
    lst = load_list()
    total = 0.0
    for row in lst.get("rows") or []:
        total += float((row.get("values") or {}).get(name, 0) or 0)
    keys = sum(1 for k in (lst.get("links") or {}) if k.partition("|")[2] == name)
    return round(total, 2), keys


def remove_category(name, force=False):
    """删除一个费用项目。该项目还有金额或票据时，必须 force 才真删。"""
    global CATS
    name = str(name or "").strip()
    if name not in CATS:
        raise ValueError("项目不存在")
    if len(CATS) <= 1:
        raise ValueError("至少要保留一个费用项目")
    total, keys = category_usage(name)
    if (total or keys) and not force:
        raise ValueError(f"「{name}」还有 {total:.2f} 元清单金额、{keys} 个已关联格子，删除后这些数据会一起清掉")
    lst = load_list()
    for row in lst.get("rows") or []:
        (row.get("values") or {}).pop(name, None)
    for field in ("links", "confirms", "notes", "excludes"):
        mapping = lst.get(field) or {}
        lst[field] = {k: v for k, v in mapping.items() if k.partition("|")[2] != name}
    CATS = [c for c in CATS if c != name]
    save_json("categories.json", CATS)
    save_list(lst)
    return CATS


def rename_category(old, new):
    """给费用项目改名，清单金额、关联票据、确认记录一起迁到新名字下。"""
    global CATS
    old = str(old or "").strip()
    if old not in CATS:
        raise ValueError("项目不存在")
    new = _check_cat_name(new)
    if new == old:
        return CATS
    if new in CATS:
        raise ValueError("已经有同名的项目了")
    lst = load_list()
    for row in lst.get("rows") or []:
        vals = row.get("values") or {}
        if old in vals:
            vals[new] = vals.pop(old)
        row["values"] = vals
    for field in ("links", "confirms", "notes", "excludes"):
        lst[field] = move_cat_suffix(lst.get(field), old, new)
    CATS = [new if c == old else c for c in CATS]
    save_json("categories.json", CATS)
    save_list(lst)
    return CATS


def move_category(name, delta):
    """项目顺序左右移动，delta=-1 左移，+1 右移。"""
    global CATS
    name = str(name or "").strip()
    if name not in CATS:
        raise ValueError("项目不存在")
    i = CATS.index(name)
    j = i + int(delta or 0)
    if j < 0 or j >= len(CATS):
        return CATS
    order = list(CATS)
    order[i], order[j] = order[j], order[i]
    CATS = order
    save_json("categories.json", CATS)
    return CATS


# ---------------------------------------------------------------- 取消关联记忆
# 用户把系统自动匹配的票据“取消关联”后，要记住这张票不该再挂到这个格子，
# 否则下次 analyze 又会自动匹配回来，看起来就像按钮没反应。
# 记在清单自己身上（lst["excludes"]），不同清单互不影响。
def load_excludes():
    return load_list().get("excludes", {}) or {}


def save_excludes(ex):
    lst = load_list()
    lst["excludes"] = ex
    save_list(lst)


def add_exclusion(key, rid):
    ex = load_excludes()
    arr = ex.get(key) or []
    if rid not in arr:
        arr.append(rid)
    ex[key] = arr
    save_excludes(ex)


def remove_exclusion(key, rid):
    ex = load_excludes()
    arr = ex.get(key) or []
    if rid in arr:
        arr = [x for x in arr if x != rid]
        if arr:
            ex[key] = arr
        else:
            ex.pop(key, None)
        save_excludes(ex)


def clear_exclusions(rid=None):
    """清掉「取消关联」留下的排除记忆；rid 为空时全部清掉。"""
    ex = load_excludes()
    if not rid:
        save_excludes({})
        return
    changed = False
    for k in list(ex.keys()):
        arr = [x for x in (ex.get(k) or []) if x != rid]
        if len(arr) != len(ex.get(k) or []):
            changed = True
        if arr:
            ex[k] = arr
        else:
            ex.pop(k, None)
    if changed:
        save_excludes(ex)


def clear_exclusions(key):
    """恢复系统自动匹配时，把这个格子的取消记忆一起清掉。"""
    ex = load_excludes()
    if key in ex:
        ex.pop(key, None)
        save_excludes(ex)


# ---------------------------------------------------------------- 每项备注
def set_note(key, text, max_len=200):
    """给某个「日期|科目」写备注；空字符串表示删除备注。"""
    if "|" not in key:
        return ""
    text = re.sub(r"\s+", " ", str(text or "")).strip()[:max_len]
    lst = load_list()
    notes = lst.get("notes") or {}
    if text:
        notes[key] = text
    else:
        notes.pop(key, None)
    lst["notes"] = notes
    save_list(lst)
    return text


def load_notes():
    return load_list().get("notes", {}) or {}


def clear_confirms_for_date(date):
    lst = load_list()
    confirms = lst.get("confirms") or {}
    for key in list(confirms.keys()):
        if key.split("|", 1)[0] == date:
            confirms.pop(key, None)
    lst["confirms"] = confirms
    save_list(lst)


def move_date_prefix(mapping, old, new):
    """把以「旧日期|」开头的键整体搬到新日期下，返回新字典。"""
    out = {}
    for key, val in (mapping or {}).items():
        head, _, tail = key.partition("|")
        out[f"{new}|{tail}" if head == old and tail else key] = val
    return out


def move_cat_suffix(mapping, old, new):
    """把以「|旧科目」结尾的键整体换到新科目下，返回新字典。"""
    out = {}
    for key, val in (mapping or {}).items():
        head, sep, tail = key.partition("|")
        out[f"{head}|{new}" if sep and tail == old else key] = val
    return out


def update_row_date(old, new):
    """把清单里某一天的日期改掉（金额、备注、关联、确认一起跟着走）。"""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", old or "") or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", new or ""):
        raise ValueError("日期不合法")
    lst = load_list()
    rows = lst.get("rows") or []
    row = next((r for r in rows if r.get("date") == old), None)
    if row is None:
        raise ValueError(f"{date_label(old)} 这一天不在清单里")
    if old == new:
        return row
    if any(r.get("date") == new for r in rows):
        raise ValueError(f"{date_label(new)} 已经在清单里了，不能改成同一天")
    core_links = load_links()
    old_links = {k: v for k, v in core_links.items() if k.split("|", 1)[0] == old}
    row["date"] = new
    row["label"] = date_label(new)
    # 备注 / 确认 / 取消关联 / 关联票据 全部换到新日期
    lst["notes"] = move_date_prefix(lst.get("notes"), old, new)
    lst["confirms"] = move_date_prefix(lst.get("confirms"), old, new)
    lst["excludes"] = move_date_prefix(lst.get("excludes"), old, new)
    rows.sort(key=lambda r: r.get("date") or "")
    lst["rows"] = rows
    save_list(lst)
    if old_links:
        for k in old_links:
            core_links.pop(k, None)
        for k, v in old_links.items():
            core_links[f"{new}|{k.split('|', 1)[1]}"] = v
        save_links(core_links)
    return row


def remap_links_by_rel(old_links, old_receipts, new_receipts):
    """票据重新编号后，按文件相对路径把关联关系映射到新 ID，避免上传新票把旧关联串位。"""
    old_by_id = {}
    for r in old_receipts or []:
        if r.get("id"):
            old_by_id[r["id"]] = r
    new_by_rel = {}
    new_by_md5 = {}
    for r in new_receipts or []:
        nid = r.get("id")
        if not nid:
            continue
        if r.get("md5"):
            new_by_md5.setdefault(r["md5"], nid)
        for rel in [r.get("rel")] + list(r.get("files") or []):
            if rel and rel not in new_by_rel:
                new_by_rel[rel] = nid
    alive_ids = {r.get("id") for r in new_receipts or [] if r.get("id")}
    out = {}
    for key, entries in (old_links or {}).items():
        kept = []
        for e in entries or []:
            rid = e.get("id") if isinstance(e, dict) else e
            if not rid:
                continue
            old = old_by_id.get(rid)
            nid = None
            if old:
                for rel in [old.get("rel")] + list(old.get("files") or []):
                    if rel in new_by_rel:
                        nid = new_by_rel[rel]
                        break
                # 文件被归档改名（uploads → 票据库）时，按内容 md5 认同一张票
                if not nid and old.get("md5") in new_by_md5:
                    nid = new_by_md5[old["md5"]]
            if not nid and rid in alive_ids:
                nid = rid
            if not nid:
                continue
            item = dict(e) if isinstance(e, dict) else {"id": nid}
            item["id"] = nid
            kept.append(item)
        if kept:
            out[key] = kept
    return out


def create_list(name, mode="blank"):
    meta = list_index()
    name = str(name or "").strip()[:40] or "新清单"
    if mode == "copy":
        old = load_list()
        rows = []
        for r in old.get("rows", []):
            rows.append({"date": r["date"], "label": date_label(r["date"]),
                         "values": {}, "note": r.get("note", "")})
    else:
        rows = []
    lid = "L" + datetime.datetime.now().strftime("%Y%m%d%H%M%S") + uuid.uuid4().hex[:4]
    now = _now_text()
    data = {"id": lid, "name": name, "created": now, "updated": now,
            "rows": rows, "events": [], "links": {}, "confirms": {}}
    _write_list_file(lid, data)
    meta["lists"].append({"id": lid, "name": name, "created": now, "updated": now})
    meta["active"] = lid
    save_json("lists.json", meta)
    save_list(data)
    return data


def switch_list(lid):
    meta = list_index()
    if not any(x.get("id") == lid for x in meta["lists"]):
        raise ValueError("清单不存在")
    meta["active"] = lid
    save_json("lists.json", meta)
    data = load_list()
    save_list(data)
    return data


def rename_list(name, lid=None):
    """修改清单名称，只动清单元数据和名称，不改任何费用/票据数据。"""
    name = str(name or "").strip()[:40]
    if not name:
        raise ValueError("清单名称不能为空")
    meta = list_index()
    lid = lid or meta["active"]
    if not any(x.get("id") == lid for x in meta["lists"]):
        raise ValueError("清单不存在")
    p = _list_path(lid)
    if not os.path.exists(p):
        raise ValueError("清单文件不存在")
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    data["name"] = name
    data["updated"] = _now_text()
    _write_list_file(lid, data)
    for item in meta["lists"]:
        if item.get("id") == lid:
            item["name"] = name
            item["updated"] = data["updated"]
    save_json("lists.json", meta)
    if meta.get("active") == lid:
        save_list(data)
    return data


def delete_list(lid):
    """删除一份清单；至少保留一份，删除前在 data/deleted 留一份备份。"""
    meta = list_index()
    if len(meta["lists"]) <= 1:
        raise ValueError("至少保留一份清单，不能全部删除")
    if not any(x.get("id") == lid for x in meta["lists"]):
        raise ValueError("清单不存在")
    p = _list_path(lid)
    deleted_dir = os.path.join(DATA_DIR, "deleted")
    os.makedirs(deleted_dir, exist_ok=True)
    if os.path.exists(p):
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        shutil.copy2(p, os.path.join(deleted_dir, f"{stamp}_{lid}.json"))
    meta["lists"] = [x for x in meta["lists"] if x.get("id") != lid]
    if meta.get("active") == lid:
        meta["active"] = meta["lists"][0]["id"]
    save_json("lists.json", meta)
    try:
        if os.path.exists(p):
            os.remove(p)
    except Exception:
        pass
    data = load_list()
    save_list(data)
    return data


def clear_list_library():
    """清空「当前清单」的票据库副本（不动 uploads 里的原件，也不影响别的清单）。"""
    ws = list_workspace()
    lst = load_list()
    backup_dir = os.path.join(DATA_DIR, "backup_clear_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    os.makedirs(backup_dir, exist_ok=True)
    p = _list_path(lst.get("id")) if lst.get("id") else ""
    if p and os.path.exists(p):
        try:
            shutil.copy2(p, os.path.join(backup_dir, os.path.basename(p)))
        except Exception:
            pass
    removed = 0
    lib = os.path.join(ws, "票据库") if ws else ""
    if lib and os.path.isdir(lib):
        for name in os.listdir(lib):
            full = os.path.join(lib, name)
            try:
                if os.path.isdir(full):
                    removed += len([f for _b, _d, fs in os.walk(full) for f in fs])
                    shutil.rmtree(full, ignore_errors=True)
                elif os.path.isfile(full) and not name.endswith(".csv"):
                    os.remove(full)
            except Exception:
                pass
        os.makedirs(os.path.join(lib, "已关联"), exist_ok=True)
        os.makedirs(os.path.join(lib, "未关联"), exist_ok=True)
    lst["links"] = {}
    lst["confirms"] = {}
    save_list(lst)
    save_json("links.json", {})
    _LIB_INDEX["key"] = None
    save_json("ignore_base.json", {"ignore": True, "at": _now_text(), "note": "清空票据库"})
    return removed


def clear_all_list_libraries(clear_uploads=True):
    """清空「所有清单」的票据库副本和 uploads 里的上传件，并解除全部关联。
    桌面源票据文件夹不动；清空前先备份各清单数据和 uploads。
    返回 {"lists": 清单数, "removed": 移除文件数, "uploads": 移除的上传件数,
          "backup": 备份目录}。"""
    backup_dir = os.path.join(DATA_DIR, "backup_clear_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    os.makedirs(backup_dir, exist_ok=True)
    removed = 0
    libs = 0
    for item in (list_index().get("lists") or []) :
        p = _list_path(item.get("id"))
        if not p or not os.path.exists(p):
            continue
        try:
            shutil.copy2(p, os.path.join(backup_dir, item.get("id") + ".json"))
            data = json.load(open(p, encoding="utf-8"))
        except Exception:
            data = None
        if data is not None:
            data["links"] = {}
            data["confirms"] = {}
            try:
                _write_list_file(item["id"], data)
            except Exception:
                pass
    root = WORKSPACE_ROOT
    if os.path.isdir(root):
        for entry in os.scandir(root):
            if not entry.is_dir():
                continue
            lib = os.path.join(entry.path, "票据库")
            if not os.path.isdir(lib):
                continue
            libs += 1
            for name in os.listdir(lib):
                full = os.path.join(lib, name)
                try:
                    if os.path.isdir(full) and name not in ("已关联", "未关联"):
                        removed += len([f for _b, _d, fs in os.walk(full) for f in fs])
                        shutil.rmtree(full, ignore_errors=True)
                except Exception:
                    pass
            for sub in ("已关联", "未关联"):
                d = os.path.join(lib, sub)
                if os.path.isdir(d):
                    for name in os.listdir(d):
                        full = os.path.join(d, name)
                        try:
                            if os.path.isdir(full):
                                removed += len([f for _b, _d, fs in os.walk(full) for f in fs])
                                shutil.rmtree(full, ignore_errors=True)
                            else:
                                os.remove(full)
                                removed += 1
                        except Exception:
                            pass
                else:
                    os.makedirs(d, exist_ok=True)
    uploaded = 0
    if clear_uploads and os.path.isdir(UPLOAD_DIR):
        # 先整份复制到备份目录，确认备份成功后再删
        up_backup = os.path.join(backup_dir, "uploads")
        try:
            shutil.copytree(UPLOAD_DIR, up_backup, dirs_exist_ok=True)
        except Exception as e:
            raise RuntimeError(f"备份 uploads 失败，为安全起见没有删除任何上传件：{e}")
        for _b, _d, fs in os.walk(UPLOAD_DIR):
            uploaded += len(fs)
        for name in os.listdir(UPLOAD_DIR):
            full = os.path.join(UPLOAD_DIR, name)
            try:
                if os.path.isdir(full):
                    shutil.rmtree(full, ignore_errors=True)
                else:
                    os.remove(full)
            except Exception:
                pass
    save_json("links.json", {})
    _LIB_INDEX["key"] = None
    save_json("ignore_base.json", {"ignore": True, "at": _now_text(), "note": "清空所有清单票据库"})
    return {"lists": libs, "removed": removed, "uploads": uploaded, "backup": backup_dir}


def clear_receipts():
    """清空工具内的票据副本和关联；源文件夹只读，不会被改动。
    同时写入 ignore_base 标记，界面暂时不读取源文件夹，重新扫描可恢复。"""
    backup_dir = os.path.join(DATA_DIR, "backup_clear_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    os.makedirs(backup_dir, exist_ok=True)
    for item in list_index().get("lists", []):
        p = _list_path(item["id"])
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(backup_dir, item["id"] + ".json"))
            try:
                data = json.load(open(p, encoding="utf-8"))
                data["links"] = {}
                data["confirms"] = {}
                _write_list_file(item["id"], data)
            except Exception:
                pass
    if os.path.isdir(UPLOAD_DIR):
        shutil.rmtree(UPLOAD_DIR, ignore_errors=True)
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    if os.path.isdir(CACHE_DIR):
        shutil.rmtree(CACHE_DIR, ignore_errors=True)
    os.makedirs(CACHE_DIR, exist_ok=True)
    os.makedirs(os.path.join(CACHE_DIR, "thumbs"), exist_ok=True)
    os.makedirs(PENDING_DIR, exist_ok=True)
    save_json("ignore_base.json", {"ignore": True, "at": _now_text()})
    save_json("links.json", {})
    return True


def restore_source_receipts():
    p = os.path.join(DATA_DIR, "ignore_base.json")
    if os.path.exists(p):
        try:
            os.remove(p)
        except Exception:
            pass


def list_totals(lst):
    totals = {c: 0.0 for c in CATS}
    for row in lst.get("rows", []):
        for c in CATS:
            totals[c] += float(row.get("values", {}).get(c, 0) or 0)
    totals = {k: money(v) for k, v in totals.items()}
    totals["合计"] = money(sum(totals.values()))
    return totals


def add_expense(lst, date, cat, amount, note=""):
    """往清单里加一笔费用（同日同科目累加）；返回是否新建了日期行"""
    if cat not in CATS:
        return False, "科目不在清单内"
    row = next((r for r in lst["rows"] if r["date"] == date), None)
    created = False
    if row is None:
        row = {"date": date, "label": date_label(date), "values": {}, "note": note}
        lst["rows"].append(row)
        lst["rows"].sort(key=lambda r: r["date"])
        created = True
    row.setdefault("values", {})
    row["values"][cat] = money(float(row["values"].get(cat, 0) or 0) + float(amount))
    return True, created


# ---------------------------------------------------------------- Excel / CSV 清单
CAT_ALIASES = {
    "机票": ["机票", "飞机票", "航班", "航空票"],
    "早餐": ["早餐", "早饭", "早点"],
    "午餐": ["午餐", "午饭", "中餐"],
    "晚餐": ["晚餐", "晚饭"],
    "打车": ["打车", "出租车", "滴滴", "网约车", "车费"],
    "护理用品": ["护理用品", "护理", "日用品", "用品", "耗材"],
    "住院费": ["住院费", "住院费用", "住院", "医疗费", "医药费", "医疗"],
    "交通": ["交通", "交通费", "车票", "公交", "地铁"],
}


def map_cat(text):
    t = re.sub(r"\s", "", str(text or ""))
    if not t:
        return ""
    for c in CATS:
        if c == t or c in t:
            return c
    for c in CATS:
        for a in CAT_ALIASES[c]:
            if a in t:
                return c
    return ""


def to_num(v):
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return money(v)
    s = str(v).replace(",", "").replace("，", "").replace("¥", "").replace("￥", "").strip()
    if not s or s in ("-", "—", "–"):
        return 0.0
    m = re.search(r"-?[0-9]+(?:\.[0-9]+)?", s)
    return money(float(m.group(0))) if m else 0.0


def parse_date_cell(v, default_year=None):
    if isinstance(v, datetime.datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, datetime.date):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, (int, float)) and 20000 <= float(v) <= 80000:
        d = datetime.datetime(1899, 12, 30) + datetime.timedelta(days=float(v))
        return d.strftime("%Y-%m-%d")
    s = str(v or "").strip()
    if not s:
        return ""
    m = re.search(r"(\d{4})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})", s)
    if m:
        y, mo, da = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.search(r"(\d{1,2})\s*[./月-]\s*(\d{1,2})\s*[日号]?", s)
        if not m:
            return ""
        mo, da = int(m.group(1)), int(m.group(2))
        y = default_year or (2025 if mo == 12 else 2026)
    try:
        return datetime.date(y, mo, da).strftime("%Y-%m-%d")
    except ValueError:
        return ""


def read_sheet_rows(path):
    ext = os.path.splitext(path)[1].lower()
    rows = []
    if ext == ".csv":
        raw = None
        for enc in ("utf-8-sig", "utf-8", "gbk"):
            try:
                with open(path, "r", encoding=enc, newline="") as f:
                    text = f.read()
                raw = text
                break
            except Exception:
                continue
        if raw is None:
            raise ValueError("CSV 编码无法识别")
        sample = raw[:2000]
        delim = max([",", "\t", ";"], key=lambda d: sample.count(d))
        rows = [list(r) for r in csv.reader(io.StringIO(raw), delimiter=delim)]
    elif ext == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        ws = wb.active
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        wb.close()
    elif ext == ".xls":
        import xlrd
        wb = xlrd.open_workbook(path)
        sh = wb.sheet_by_index(0)
        for rx in range(sh.nrows):
            vals = []
            for cx in range(sh.ncols):
                c = sh.cell(rx, cx)
                if c.ctype == xlrd.XL_CELL_DATE:
                    vals.append(xlrd.xldate.xldate_as_datetime(c.value, wb.datemode))
                else:
                    vals.append(c.value)
            rows.append(vals)
    else:
        raise ValueError("只支持 xlsx / xls / csv")
    return rows


def parse_sheet(path):
    """识别费用表格：矩阵式（日期 × 科目）或流水式（日期/科目/金额）"""
    rows = read_sheet_rows(path)
    rows = [r for r in rows if any(str(x).strip() for x in r if x is not None)]
    if not rows:
        raise ValueError("表格是空的")

    header = None
    date_idx = None
    cat_cols = {}
    amount_idx = None
    item_idx = None
    total_idx = None
    note_idx = None

    for i, row in enumerate(rows[:12]):
        cells = [str(x).strip() if x is not None else "" for x in row]
        di = None
        for j, t in enumerate(cells):
            tl = t.lower()
            if ("日期" in t) or tl in ("date", "时间", "datetime"):
                di = j
                break
        cmap = {j: map_cat(t) for j, t in enumerate(cells) if map_cat(t)}
        ai = next((j for j, t in enumerate(cells) if ("金额" in t or "费用发生" in t or t in ("费用", "支出", "报销金额"))), None)
        it = next((j for j, t in enumerate(cells) if any(k in t for k in ("科目", "类别", "项目", "费用类型", "内容", "摘要"))), None)
        ti = next((j for j, t in enumerate(cells) if t in ("合计", "总计", "小计")), None)
        ni = next((j for j, t in enumerate(cells) if "备注" in t or "说明" in t), None)
        if di is not None and (len(cmap) >= 2 or (ai is not None and (it is not None or len(cmap) >= 1))):
            header = i
            date_idx, cat_cols, amount_idx, item_idx = di, cmap, ai, it
            total_idx, note_idx = ti, ni
            break

    if header is None:
        raise ValueError("没找到表头：需要包含「日期」和「科目/金额」，或「日期 + 各费用科目」")

    mode = "matrix" if len(cat_cols) >= 2 else "rows"
    items = []
    declared_total = None
    warnings = []
    last_date = ""
    matrix_dates = set()

    for row in rows[header + 1:]:
        cells = list(row)
        def cell(j):
            return cells[j] if j is not None and j < len(cells) else None
        date = parse_date_cell(cell(date_idx))
        if date:
            last_date = date
            if mode == "matrix":
                matrix_dates.add(date)
        texts = " ".join(str(x or "") for x in cells)
        if any(k in texts for k in ("合计", "总计", "小计")):
            if total_idx is not None and to_num(cell(total_idx)):
                declared_total = to_num(cell(total_idx))
            elif amount_idx is not None and to_num(cell(amount_idx)):
                declared_total = to_num(cell(amount_idx))
            continue
        if mode == "matrix":
            d = date or last_date
            if not d:
                continue
            for j, cat in cat_cols.items():
                v = to_num(cell(j))
                if abs(v) >= 0.005:
                    items.append({"date": d, "cat": cat, "amount": v})
        else:
            d = date or last_date
            cat = map_cat(cell(item_idx)) if item_idx is not None else ""
            if not cat and len(cat_cols) == 1:
                cat = list(cat_cols.values())[0]
            v = to_num(cell(amount_idx))
            if v <= 0:
                continue
            if not d:
                warnings.append(f"跳过无法识别日期的行：{texts[:40]}")
                continue
            if not cat:
                warnings.append(f"跳过无法识别科目的行：{texts[:40]}")
                continue
            items.append({"date": d, "cat": cat, "amount": v})

    by_date = {}
    for it in items:
        r = by_date.setdefault(it["date"], {"date": it["date"], "label": date_label(it["date"]),
                                            "values": {}, "note": ""})
        r["values"][it["cat"]] = money(r["values"].get(it["cat"], 0) + it["amount"])
    # 矩阵式表格里没有金额的日期也保留为空白日期行，保持与源表行数一致
    for d in matrix_dates:
        by_date.setdefault(d, {"date": d, "label": date_label(d), "values": {}, "note": ""})
    parsed = list(by_date.values())
    parsed.sort(key=lambda r: r["date"])
    lst = {"rows": parsed}
    totals = list_totals(lst)

    return {
        "format": "矩阵式（日期 × 科目）" if mode == "matrix" else "流水式（日期 / 科目 / 金额）",
        "rows": parsed, "totals": totals, "item_count": len(items),
        "declared_total": declared_total, "warnings": warnings[:8],
        "preview": [{"date": r["date"], "label": r["label"], "values": r["values"]} for r in parsed[:10]],
        "path": path,
    }


def search_amount(lst, receipts, amount, date=None):
    amount = money(amount)
    list_hits = []
    for row in lst.get("rows", []):
        if date and row["date"] != date:
            continue
        for cat in CATS:
            v = money(float(row.get("values", {}).get(cat, 0) or 0))
            if v > 0 and abs(v - amount) < 0.006:
                list_hits.append({"date": row["date"], "label": row.get("label") or date_label(row["date"]),
                                  "cat": cat, "amount": v})
    receipt_hits = [r for r in receipts if r.get("amount") and abs(r["amount"] - amount) < 0.006
                    and (not date or r.get("date") == date)]
    return list_hits, receipt_hits



# ---------------------------------------------------------------- 核对
def hint_match(r, cat):
    if cat == "机票":
        return r.get("cat") == "机票"
    if cat == "打车":
        return r.get("cat") == "打车"
    if cat in ("早餐", "午餐", "晚餐"):
        return r.get("hint") == cat
    if cat == "护理用品":
        return r.get("cat") == "护理" or r.get("hint") == "其他"
    return False


def find_subset(pool, target, cat):
    best = None
    for size in (1, 2, 3, 4):
        for combo in itertools.combinations(pool, size):
            s = sum(x["amount"] or 0 for x in combo)
            if abs(s - target) < 0.006:
                score = (sum(1 for x in combo if hint_match(x, cat)), -size)
                if best is None or score > best[0]:
                    best = (score, combo)
        if best:
            break
    return list(best[1]) if best else None


def analyze(lst, receipts, links, excludes=None):
    confirms = lst.get("confirms") or {}
    notes = lst.get("notes") or {}
    if excludes is None:
        excludes = lst.get("excludes") or {}
    excl = {k: set(v or []) for k, v in (excludes or {}).items()}
    by_date = defaultdict(list)
    for r in receipts:
        by_date[r.get("date") or ""].append(r)

    rmap = {r["id"]: r for r in receipts}
    list_map = {}
    valid_keys = set()
    for row in lst.get("rows", []):
        for cat in CATS:
            key = f"{row['date']}|{cat}"
            valid_keys.add(key)
            list_map[key] = money(float(row.get("values", {}).get(cat, 0) or 0))

    manual_cells = {}
    manual_used = set()
    alloc_parts = defaultdict(list)
    for key, entries in (links or {}).items():
        if key not in valid_keys:
            continue
        norm = []
        seen = set()
        for e in entries or []:
            rid = e.get("id") if isinstance(e, dict) else e
            r = rmap.get(rid)
            if not r or rid in seen:
                continue
            full = money(r.get("amount") or 0)
            if isinstance(e, dict) and e.get("amount") not in (None, ""):
                amt = to_num(e.get("amount"))
            else:
                amt = full
            if abs(amt) < 0.005:
                continue
            norm.append({"id": rid, "amount": amt})
            seen.add(rid)
            manual_used.add(rid)
            alloc_parts[rid].append({"key": key, "amount": amt})
        if norm:
            manual_cells[key] = norm

    dates = []
    cells = {}
    for row in lst.get("rows", []):
        date = row["date"]
        pool = [r for r in by_date.get(date, []) if r["id"] not in manual_used]
        row_cells = {}

        # 手工关联的格子先占位（支持一张票拆分到多天，按分摊金额计）
        for cat in CATS:
            key = f"{date}|{cat}"
            if key in manual_cells:
                row_cells[cat] = {"entries": manual_cells[key], "source": "manual"}

        def assign(cat, ids):
            entries = [{"id": rid, "amount": money(rmap[rid].get("amount") or 0)} for rid in ids]
            row_cells[cat] = {"entries": entries, "source": "auto"}
            nonlocal pool
            for rid in ids:
                pool = [x for x in pool if x["id"] != rid]

        def cell_pool(cat):
            """当天可用票据，且排除用户在这个格子里手动取消过的票。"""
            skip = excl.get(f"{date}|{cat}") or set()
            return [r for r in pool if r["id"] not in skip]

        # A. 精确单张
        for cat in CATS:
            if cat in row_cells:
                continue
            target = float(row.get("values", {}).get(cat, 0) or 0)
            if target <= 0:
                continue
            cands = [r for r in cell_pool(cat) if r["amount"] and abs(r["amount"] - target) < 0.006]
            if cands:
                cands.sort(key=lambda r: (not hint_match(r, cat), r.get("time") or ""))
                assign(cat, [cands[0]["id"]])

        # B. 组合求和
        for cat in CATS:
            if cat in row_cells:
                continue
            target = float(row.get("values", {}).get(cat, 0) or 0)
            if target <= 0:
                continue
            combo = find_subset(cell_pool(cat), target, cat)
            if combo:
                assign(cat, [x["id"] for x in combo])

        # C. 有相关票据但金额对不上，仍挂上以便查看差异
        for cat in CATS:
            if cat in row_cells:
                continue
            target = float(row.get("values", {}).get(cat, 0) or 0)
            if target <= 0:
                continue
            cands = [r for r in cell_pool(cat) if hint_match(r, cat)]
            if cands:
                assign(cat, [r["id"] for r in cands])

        # 组装结果
        for cat in CATS:
            key = f"{date}|{cat}"
            listed = money(float(row.get("values", {}).get(cat, 0) or 0))
            cell = row_cells.get(cat)
            entries = cell["entries"] if cell else []
            ids = [e["id"] for e in entries]
            raw_total = sum(e["amount"] for e in entries)
            paired = False
            # 行程单 + 发票 是同一笔费用：金额相同的发票不再重复计一次
            if len(entries) >= 2:
                itin = [e["amount"] for e in entries
                        if "行程单" in (rmap.get(e["id"], {}).get("doc_type") or "")]
                invs = [e["amount"] for e in entries
                        if "发票" in (rmap.get(e["id"], {}).get("doc_type") or "")]
                for a in itin:
                    hit = next((b for b in invs if abs(a - b) < 0.006), None)
                    if hit is not None:
                        raw_total -= hit
                        invs.remove(hit)
                        paired = True
            matched = money(raw_total)
            cross = any(not hint_match(rmap.get(e["id"], {}), cat) for e in entries)
            diff = money(matched - listed)
            if listed < -0.005 and matched == 0:
                status = "adjust"
            elif listed == 0 and matched == 0:
                status = "empty"
            elif matched == 0:
                status = "missing"
            elif abs(diff) < 0.006:
                status = "ok"
            else:
                status = "diff"
            allocs = [{"id": e["id"], "amount": e["amount"],
                       "receipt_amount": money(rmap[e["id"]].get("amount") or 0)} for e in entries]
            cells[key] = {"ids": ids, "source": cell["source"] if cell else "auto",
                          "listed": listed, "matched": matched, "diff": diff, "status": status,
                          "cross": cross, "confirmed": bool(confirms.get(key)),
                          "note": (notes or {}).get(key, ""),
                          "combo": len(ids) > 1, "paired": paired, "allocs": allocs}

        used = {rid for cat in CATS for rid in cells[f"{date}|{cat}"]["ids"]}
        unlinked = [r["id"] for r in by_date.get(date, []) if r["id"] not in used]

        listed_total = money(sum(float(row.get("values", {}).get(c, 0) or 0) for c in CATS))
        matched_total = money(sum(cells[f"{date}|{c}"]["matched"] for c in CATS))
        receipt_total = money(sum(r.get("amount") or 0 for r in by_date.get(date, [])))
        unlinked_amt = money(sum(next((x["amount"] for x in receipts if x["id"] == rid), 0) or 0 for rid in unlinked))
        status = "ok" if abs(matched_total - listed_total) < 0.006 and listed_total > 0 else (
            "empty" if listed_total == 0 and receipt_total == 0 else "diff")
        dates.append({
            "date": date, "label": date_label(date),
            "short": date_short(date), "month": date_month(date),
            "note": row.get("note", ""),
            "listed_total": listed_total, "matched_total": matched_total,
            "receipt_total": receipt_total, "diff": money(matched_total - listed_total),
            "status": status, "unlinked": unlinked, "unlinked_amount": unlinked_amt,
        })

    # 清单之外的日期（票据在、清单没有）
    listed_dates = {row["date"] for row in lst.get("rows", [])}
    extra_dates = [d for d in by_date if d and d not in listed_dates]

    # 所有已经挂到某个格子的票（包括手工跨日期关联）都不算未入账；
    # 否则 12.31 的票被手工挂到清单的 12/31 格后，
    # 还会因为“票据日期不在清单”被重复算成未入账。
    used_ids = {rid for c in cells.values() for rid in c["ids"]}

    # 票挂在别的日期格子里（例如 1/12 开的发票挂到 1/1 打车）时，
    # 原日期就不能再把它算成「未入账」。
    for d in dates:
        if not d["unlinked"]:
            continue
        d["unlinked"] = [rid for rid in d["unlinked"] if rid not in used_ids]
        d["unlinked_amount"] = money(sum(next((x["amount"] for x in receipts if x["id"] == rid), 0) or 0
                                         for rid in d["unlinked"]))

    # 每张票的分摊情况（用于多日期合计发票）
    alloc = {}
    for rid, parts in alloc_parts.items():
        r = rmap.get(rid)
        if not r:
            continue
        amount = money(r.get("amount") or 0)
        total = money(sum(p["amount"] for p in parts))
        remaining = money(amount - total)
        if amount <= 0:
            st = "unknown"
        elif abs(remaining) < 0.006:
            st = "full"
        elif remaining > 0:
            st = "partial"
        else:
            st = "over"
        alloc[rid] = {"amount": amount, "allocated": total, "remaining": remaining, "status": st,
                      "parts": [{"key": p["key"], "date": p["key"].split("|")[0],
                                 "cat": p["key"].split("|")[1], "amount": p["amount"],
                                 "listed": list_map.get(p["key"], 0)} for p in parts]}

    # 统计
    missing, diff_items, ok_count, empty_count = [], [], 0, 0
    for key, c in cells.items():
        if c["status"] == "missing":
            missing.append({"key": key, "date": key.split("|")[0], "cat": key.split("|")[1],
                            "amount": c["listed"]})
        elif c["status"] == "diff":
            diff_items.append({"key": key, "date": key.split("|")[0], "cat": key.split("|")[1],
                               "listed": c["listed"], "matched": c["matched"], "diff": c["diff"],
                               "ids": c["ids"]})
        elif c["status"] == "ok":
            ok_count += 1
        else:
            empty_count += 1

    listed_total = money(sum(row["listed_total"] for row in dates))
    matched_total = money(sum(row["matched_total"] for row in dates))
    missing_amount = money(sum(x["amount"] for x in missing))
    diff_amount = money(sum(abs(x["diff"]) for x in diff_items))
    all_unlinked = []
    for d in dates:
        for rid in d["unlinked"]:
            all_unlinked.append(rid)
    for d in extra_dates:
        all_unlinked.extend(r["id"] for r in by_date[d] if r["id"] not in used_ids)
    unlinked_amount = money(sum(next((x["amount"] for x in receipts if x["id"] == rid), 0) or 0
                                for rid in set(all_unlinked)))

    partial = [x for x in alloc.values() if x["status"] == "partial"]
    over = [x for x in alloc.values() if x["status"] == "over"]
    summary = {
        "list_total": listed_total,
        "matched_total": matched_total,
        "missing_amount": missing_amount,
        "missing_count": len(missing),
        "diff_amount": diff_amount,
        "diff_count": len(diff_items),
        "ok_count": ok_count,
        "unlinked_count": len(set(all_unlinked)),
        "unlinked_amount": unlinked_amount,
        "partial_count": len(partial),
        "partial_amount": money(sum(x["remaining"] for x in partial)),
        "over_count": len(over),
        "coverage": round(matched_total / listed_total * 100, 1) if listed_total else 0,
        "receipt_count": len(receipts),
        "cell_count": sum(1 for c in cells.values() if c["status"] != "empty"),
        "pending_confirm": sum(1 for c in cells.values()
                               if c["status"] == "ok" and c["cross"] and not c["confirmed"]),
        "confirmed_count": sum(1 for c in cells.values() if c.get("confirmed")),
    }

    return {"cells": cells, "dates": dates, "missing": missing, "diff": diff_items,
            "unlinked": sorted(set(all_unlinked)), "extra_dates": extra_dates,
            "alloc": alloc, "summary": summary}


def set_ignore_base(flag, note=""):
    """标记是否读取源票据文件夹；只影响扫描范围，不动任何原始文件。"""
    if flag:
        save_json("ignore_base.json", {"ignore": True, "at": _now_text(), "note": note})
    else:
        restore_source_receipts()
    return bool(flag)


def build_dataset(base=None, include_base=None, include_uploads=None, include_lib=True):
    config = load_json("config.json", {})
    base = base or config.get("base") or DEFAULT_BASE
    lst = load_list()
    ignore_base = bool(load_json("ignore_base.json", {}).get("ignore"))
    scan_base = (not ignore_base) if include_base is None else bool(include_base)
    lib_dir = None
    if include_lib:
        try:
            lib_dir = list_lib_root() or None
        except Exception:
            lib_dir = None
    if include_uploads is None:
        # 扫描以「当前清单的票据库」为准；只有明确要求时才读 uploads
        include_uploads = not (include_lib and lib_dir)
    receipts = scan(base, include_uploads=include_uploads, include_base=scan_base, lib_dir=lib_dir)
    links = lst.get("links", {})
    lists = list_index()
    data = {
        "base": base,
        "scanned_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "list": {"id": lst.get("id"), "name": lst.get("name") or "费用清单",
                 "rows": lst.get("rows", []), "events": lst.get("events", []),
                 "confirms": lst.get("confirms", {}),
                 "excludes": lst.get("excludes", {}),
                 "notes": lst.get("notes", {}),
                 "totals": list_totals(lst), "categories": CATS},
        "lists": lists,
        "categories": CATS,
        "receipts": receipts,
        "links": links,
        "analysis": analyze(lst, receipts, links),
    }
    try:
        sync_list_attachments(lst, receipts, base)
    except Exception:
        pass
    save_json("data.json", data)
    # 保持单文件镜像与当前清单一致（旧脚本/备份仍可读）
    save_json("list.json", {"rows": lst.get("rows", []), "events": lst.get("events", [])})
    save_json("links.json", links)
    return data


# ---------------------------------------------------------------- CLI
def print_table(data):
    a = data["analysis"]
    s = a["summary"]
    print(f'清单合计 {s["list_total"]:.2f} | 已对账 {s["matched_total"]:.2f} '
          f'({s["coverage"]}%) | 缺票 {s["missing_amount"]:.2f}/{s["missing_count"]}项 | '
          f'差额 {s["diff_amount"]:.2f}/{s["diff_count"]}项 | 未入账 {s["unlinked_amount"]:.2f}/{s["unlinked_count"]}笔')
    print()
    head = f'{"日期":<10}' + "".join(f'{c:>9}' for c in CATS) + f'{"小计":>9}{"票据":>9}{"差异":>9}'
    print(head)
    for d in a["dates"]:
        cells = [a["cells"][f'{d["date"]}|{c}'] for c in CATS]
        line = f'{d["label"]:<10}'
        for c, cell in zip(CATS, cells):
            if cell["status"] == "missing":
                tag = "×"
            elif cell["status"] == "diff":
                tag = "△"
            elif cell["status"] == "ok":
                tag = "✓"
            else:
                tag = ""
            v = f'{cell["listed"]:.0f}' if cell["listed"] else ""
            line += f'{(v + tag):>9}'
        line += f'{d["listed_total"]:>9.2f}{d["matched_total"]:>9.2f}{d["diff"]:>9.2f}'
        print(line)
    print()
    if a["missing"]:
        print("缺票：", ", ".join(f'{date_label(x["date"])}{x["cat"]}{x["amount"]:g}' for x in a["missing"]))
    if a["diff"]:
        print("差额：", ", ".join(f'{date_label(x["date"])}{x["cat"]} 票{x["matched"]:g}/单{x["listed"]:g}' for x in a["diff"]))
    print("未入账：", ", ".join(f'{r["id"]} {r.get("date")} {r.get("amount")}' for r in data["receipts"] if r["id"] in a["unlinked"]))


def category_summary(data):
    """按费用科目汇总，报告与各种导出共用。

    返回每类：清单金额、已入账票据金额、差额、票据张数、涉及天数、覆盖率、各状态格数。
    """
    a = data.get("analysis") or {}
    cells = a.get("cells") or {}
    dates = a.get("dates") or []
    out = []
    for cat in CATS:
        listed = matched = 0.0
        ids = []
        cnt = {"ok": 0, "diff": 0, "missing": 0, "adjust": 0}
        days = 0
        for d in dates:
            c = cells.get(f"{d['date']}|{cat}")
            if not c:
                continue
            cell_ids = c.get("ids") or []
            if c.get("status") == "empty" or (abs(float(c.get("listed") or 0)) < 0.005 and not cell_ids):
                continue
            listed += float(c.get("listed") or 0)
            matched += float(c.get("matched") or 0)
            for rid in cell_ids:
                if rid not in ids:
                    ids.append(rid)
            st = c.get("status") or "missing"
            if st in cnt:
                cnt[st] += 1
            days += 1
        if days == 0 and not ids:
            continue
        if listed > 0.005:
            coverage = round(matched / listed * 100, 1)
        else:
            coverage = 100.0 if matched else 0.0
        out.append({"cat": cat, "listed": money(listed), "matched": money(matched),
                    "diff": money(matched - listed), "count": len(ids), "days": days,
                    "coverage": coverage, "ok": cnt["ok"], "diff_days": cnt["diff"],
                    "missing": cnt["missing"], "adjust": cnt["adjust"]})
    return out


def cell_files(data, ids):
    """把票据 ID 换成文件名列表（报告里的「票据文件」用）。"""
    rmap = {r["id"]: r for r in (data.get("receipts") or [])}
    names = []
    for rid in ids or []:
        r = rmap.get(rid)
        if not r:
            continue
        names.extend(r.get("files") or [r.get("rel") or rid])
    return names


if __name__ == "__main__":
    import sys
    d = build_dataset(sys.argv[1] if len(sys.argv) > 1 else None)
    print_table(d)
