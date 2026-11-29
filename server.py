# -*- coding: utf-8 -*-
"""费用核对工具 · 本地服务（仅监听 127.0.0.1）"""
import os
import io
import re
import csv
import json
import sys
import time
import shutil
import random
import hashlib
import datetime
import threading
import traceback
import urllib.parse
import urllib.request
import subprocess
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pymupdf
from PIL import Image, ImageDraw

import core

APP_DIR = core.APP_DIR
RESOURCE_DIR = core.RESOURCE_DIR
WEB_DIR = os.path.join(RESOURCE_DIR, "web")
CACHE_DIR = os.path.join(APP_DIR, "cache", "thumbs")
UPLOAD_DIR = core.UPLOAD_DIR
PENDING_DIR = core.PENDING_DIR
os.makedirs(CACHE_DIR, exist_ok=True)

STATE = {"data": None}
LOCK = threading.Lock()
LOG_FILE = os.path.join(core.DATA_DIR, "运行日志.txt")
APP_START = time.time()


def log(msg):
    """无控制台模式下也能留下记录：有 stdout 就打印，同时写日志文件。"""
    text = str(msg)
    try:
        if sys.stdout is not None:
            print(text, flush=True)
    except Exception:
        pass
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 2 * 1024 * 1024:
            os.replace(LOG_FILE, LOG_FILE + ".old")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
    except Exception:
        pass


def notify(title, text, icon=0x40):
    """没有控制台窗口时，用系统弹窗把话说清楚。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(text), str(title), icon)
    except Exception:
        pass



def get_data(force=False):
    with LOCK:
        if STATE["data"] is None or force:
            p = os.path.join(core.DATA_DIR, "data.json")
            if os.path.exists(p):
                STATE["data"] = json.load(open(p, encoding="utf-8"))
            else:
                STATE["data"] = core.build_dataset()
        STATE["data"].setdefault("categories", core.CATS)
        try:
            core.ensure_all_list_workspaces()
            core.sync_list_attachments(core.load_list(), STATE["data"].get("receipts", []),
                                       STATE["data"].get("base"))
        except Exception:
            pass
        return STATE["data"]


def safe_join(base, rel):
    rel = rel.replace("/", os.sep).replace("\\", os.sep)
    p = os.path.normpath(os.path.join(base, rel))
    if not os.path.normpath(p).startswith(os.path.normpath(base)):
        raise ValueError("bad path")
    return p


def resolve_path(rel, base):
    rel_s = str(rel or "")
    if rel_s.startswith(core.LIB_PREFIX):
        return core.resolve_rel(rel_s, base)
    if rel_s.replace("/", os.sep).startswith("uploads" + os.sep):
        return safe_join(APP_DIR, rel)
    return safe_join(base, rel)


def safe_name(name):
    name = os.path.basename(str(name).replace("\\", "/"))
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:110] or "file.pdf"


ZIP_MAX_FILES = 200
ZIP_MAX_BYTES = 400 * 1024 * 1024


def _zip_member_name(zf, info):
    name = info.filename or ""
    if not (info.flag_bits & 0x800):
        try:
            name = name.encode("cp437").decode("gbk")
        except Exception:
            pass
    return name


def unzip_files(payload, exts=None):
    """从 zip 中取出受支持的文件，返回 [(文件名, 字节)]"""
    allowed = exts if exts is not None else (core.IMG_EXT | {".pdf"})
    try:
        zf = zipfile.ZipFile(io.BytesIO(payload))
    except Exception as e:
        raise ValueError(f"压缩包打不开：{e}")
    out, total = [], 0
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = _zip_member_name(zf, info)
            base = os.path.basename(name.replace("\\", "/"))
            if not base or base.startswith(".") or "__MACOSX" in name:
                continue
            ext = os.path.splitext(base)[1].lower()
            if ext not in allowed:
                continue
            if info.flag_bits & 0x1:
                raise ValueError("压缩包已加密，请先解压后再上传")
            if info.file_size > 60 * 1024 * 1024:
                continue
            if len(out) >= ZIP_MAX_FILES:
                raise ValueError(f"压缩包内文件超过 {ZIP_MAX_FILES} 个，请分批上传")
            try:
                data = zf.read(info)
            except Exception:
                continue
            if len(data) > 60 * 1024 * 1024:
                continue
            total += len(data)
            if total > ZIP_MAX_BYTES:
                raise ValueError("压缩包解压后超过 400MB，请分批上传")
            if data:
                out.append((base, data))
    return out


def guess_cat(info):
    cat = info.get("cat") or ""
    hint = info.get("hint") or ""
    if cat == "机票":
        return "机票"
    if cat == "打车":
        return "打车"
    if hint in ("早餐", "午餐", "晚餐"):
        return hint
    if cat == "护理":
        return "护理用品"
    if cat == "餐饮":
        return hint if hint in ("早餐", "午餐", "晚餐") else ""
    return ""



def thumb_bytes(path, size=420):
    st = os.stat(path)
    key = hashlib.md5(f"{path}|{st.st_mtime}|{st.st_size}|{size}".encode("utf-8")).hexdigest()[:20]
    out = os.path.join(CACHE_DIR, key + ".jpg")
    if os.path.exists(out):
        return open(out, "rb").read()
    try:
        if path.lower().endswith(".pdf"):
            doc = pymupdf.open(path)
            page = doc[0]
            zoom = size / max(page.rect.width, 1)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom * 1.4, zoom * 1.4), alpha=False)
            img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            doc.close()
        else:
            img = Image.open(path).convert("RGB")
        img.thumbnail((size, size * 1.6))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=82, optimize=True)
        data = buf.getvalue()
        open(out, "wb").write(data)
        return data
    except Exception:
        # 个别 PDF/图片本身损坏或格式特殊，缩略图渲染失败时给一个占位图，
        # 不要返回 500，否则界面上一大片破图。
        w, h = int(size), int(size * 1.3)
        img = Image.new("RGB", (w, h), (244, 246, 249))
        d = ImageDraw.Draw(img)
        d.rectangle([1, 1, w - 2, h - 2], outline=(214, 221, 230))
        for i in range(0, w, 14):
            d.line([(i, h - 1), (min(w - 1, i + 30), h - 1 - min(30, i))], fill=(224, 230, 238))
        d.rectangle([w // 2 - 22, h // 3 - 16, w // 2 + 22, h // 3 + 16], outline=(176, 186, 199))
        d.line([(w // 2 - 10, h // 3 + 8), (w // 2 + 10, h // 3 - 8)], fill=(150, 162, 178))
        d.text((12, h - 26), "PDF", fill=(150, 162, 178))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=80)
        return buf.getvalue()


def fmt(v):
    return f"{v:,.2f}" if abs(v - round(v)) > 0.004 else f"{v:,.0f}"


class Handler(BaseHTTPRequestHandler):
    server_version = "FeeCheck/1.0"

    def log_message(self, fmt_, *args):
        return

    # -------------------------------------------------- 响应助手
    def send_bytes(self, data, ctype="application/octet-stream", code=200, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_json(self, obj, code=200):
        self.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8", code)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    # -------------------------------------------------- GET
    def do_GET(self):
        try:
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)
            path = u.path
            data = get_data()
            base = data["base"]

            if path == "/" or path == "/index.html":
                return self.send_file(os.path.join(WEB_DIR, "index.html"), "text/html; charset=utf-8")
            if path.startswith("/static/"):
                name = path[len("/static/"):]
                return self.send_file(os.path.join(WEB_DIR, name))

            if path == "/api/data":
                return self.send_json(data)

            if path == "/thumb":
                rel = q.get("p", [""])[0]
                try:
                    p = resolve_path(rel, base)
                except Exception:
                    p = ""
                if not p or not os.path.exists(p):
                    return self.send_bytes(b"", "image/jpeg", 404)
                return self.send_bytes(thumb_bytes(p), "image/jpeg")

            if path == "/pending":
                rel = q.get("p", [""])[0].replace("\\", "/")
                p = os.path.normpath(os.path.join(PENDING_DIR, rel))
                if not p.startswith(os.path.normpath(PENDING_DIR)):
                    return self.send_bytes(b"forbidden", "text/plain", 403)
                if not os.path.exists(p):
                    return self.send_bytes(b"not found", "text/plain", 404)
                ctype = "application/pdf" if p.lower().endswith(".pdf") else "image/jpeg"
                return self.send_file(p, ctype)

            if path == "/file":
                rel = q.get("p", [""])[0]
                try:
                    p = resolve_path(rel, base)
                except Exception:
                    p = ""
                if not p or not os.path.exists(p):
                    return self.send_bytes(b"not found", "text/plain", 404)
                ctype = "application/pdf" if p.lower().endswith(".pdf") else "image/jpeg"
                return self.send_file(p, ctype)

            if path == "/api/open":
                rel = q.get("p", [""])[0]
                p = resolve_path(rel, base)
                if os.path.exists(p):
                    if os.name == "nt":
                        os.startfile(p)
                    return self.send_json({"ok": True})
                return self.send_json({"ok": False})

            if path == "/api/reveal":
                rel = q.get("p", [""])[0]
                p = resolve_path(rel, base)
                if os.path.exists(p):
                    if os.path.isdir(p):
                        os.startfile(p)
                    else:
                        subprocess.Popen(["explorer.exe", "/select,", p])
                    return self.send_json({"ok": True})
                return self.send_json({"ok": False})

            if path == "/export.csv":
                return self.export_csv(data)

            if path == "/export.xlsx":
                return self.export_xlsx(data)

            if path == "/export.pdf":
                return self.export_pdf(data)

            if path == "/report":
                return self.send_bytes(self.report_html(data).encode("utf-8"),
                                       "text/html; charset=utf-8")

            if path == "/health":
                return self.send_json({"ok": True})

            if path == "/api/list/folder":
                return self.list_folder()

            self.send_bytes(b"not found", "text/plain", 404)
        except Exception as e:
            log(traceback.format_exc())
            self.send_bytes(f"error: {e}".encode("utf-8"), "text/plain; charset=utf-8", 500)

    def do_HEAD(self):
        self.do_GET()

    # -------------------------------------------------- POST
    def do_POST(self):
        try:
            u = urllib.parse.urlparse(self.path)
            ctype = self.headers.get("Content-Type", "")
            if "multipart/form-data" in ctype:
                fields, files = self.read_multipart()
                if u.path == "/api/upload":
                    return self.handle_upload(fields, files)
                if u.path == "/api/import_sheet":
                    return self.handle_import_sheet(files)
                return self.send_json({"ok": False, "error": "unknown"}, 404)

            body = self.read_json()
            data = get_data()

            if u.path == "/api/link":
                links = core.load_links()
                key = str(body.get("key") or "")
                if "|" not in key:
                    return self.send_json({"ok": False, "error": "费用项无效"}, 400)
                entries = body.get("entries")
                if entries is None:
                    entries = [{"id": i} for i in body.get("ids", [])]
                norm = []
                seen = set()
                for e in entries or []:
                    rid = str(e.get("id") if isinstance(e, dict) else e or "")
                    if not rid or rid in seen:
                        continue
                    amt = e.get("amount") if isinstance(e, dict) else None
                    item = {"id": rid}
                    if amt not in (None, ""):
                        item["amount"] = core.money(core.to_num(amt))
                    norm.append(item)
                    seen.add(rid)
                ids = seen
                old_ids = {e.get("id") if isinstance(e, dict) else e for e in (links.get(key) or [])}
                move_ids = {rid for rid in ids if rid not in old_ids}
                # 新挂进来的票从其他格子移走；本格原有的跨天分摊保留在别的日期
                for k in list(links.keys()):
                    keep = []
                    for old in links[k] or []:
                        old_id = old.get("id") if isinstance(old, dict) else old
                        if old_id not in move_ids:
                            keep.append(old)
                    if keep:
                        links[k] = keep
                    else:
                        links.pop(k, None)
                if norm:
                    links[key] = norm
                else:
                    links.pop(key, None)
                # 手工挂进来的票，撤销“取消关联”的记忆
                for item in norm:
                    core.remove_exclusion(key, item["id"])
                core.save_links(links)
                core.clear_confirm(key)
                data["links"] = links
                data["list"]["confirms"] = core.load_list().get("confirms", {})
                data["list"]["excludes"] = core.load_excludes()
                data["analysis"] = core.analyze(data["list"], data["receipts"], links)
                core.save_json("data.json", data)
                try:
                    core.sync_list_attachments(core.load_list(), data["receipts"], data["base"])
                except Exception:
                    pass
                STATE["data"] = data
                return self.send_json({"ok": True, "analysis": data["analysis"], "links": links})

            if u.path == "/api/unlink":
                return self.unlink(body)

            if u.path == "/api/receipts/revive":
                return self.receipts_revive(body)

            if u.path == "/api/receipts/delete":
                return self.receipts_delete(body)

            if u.path == "/api/cell/clear":
                key = str(body.get("key") or "")
                links = core.load_links()
                links.pop(key, None)
                core.save_links(links)
                core.clear_exclusions(key)
                core.clear_confirm(key)
                data["links"] = links
                data["list"]["confirms"] = core.load_list().get("confirms", {})
                data["list"]["excludes"] = core.load_excludes()
                data["analysis"] = core.analyze(data["list"], data["receipts"], links)
                core.save_json("data.json", data)
                STATE["data"] = data
                return self.send_json({"ok": True, "data": data})

            if u.path == "/api/cell/note":
                key = str(body.get("key") or "")
                if "|" not in key:
                    return self.send_json({"ok": False, "error": "费用项无效"}, 400)
                core.set_note(key, body.get("note"))
                d = core.build_dataset()
                STATE["data"] = d
                return self.send_json({"ok": True, "data": d})

            if u.path == "/api/cell/confirm":
                return self.cell_confirm(body)

            if u.path == "/api/cell/amount":
                return self.cell_amount(body)

            if u.path == "/api/allocate":
                return self.allocate(body)

            if u.path == "/api/receipt/reassign":
                return self.reassign(body)

            if u.path == "/api/rescan":
                # 只扫上传的票据（不读源票据文件夹），并把这个选择记下来
                core.set_ignore_base(True, "重新扫描只扫上传")
                try:
                    files = core.library_receipt_count()
                except Exception:
                    files = 0
                if files == 0:
                    # 票据库是空的（只剩 说明.txt / 票据清单.csv 也算空）：
                    # 不去翻 uploads，也不重算数据集，直接提示先上传
                    return self.send_json({"ok": True, "empty": True})
                d = core.build_dataset(include_base=False)
                STATE["data"] = d
                return self.send_json({"ok": True, "data": d})

            if u.path == "/api/rescan/base":
                # 需要连源票据文件夹一起扫时用（界面暂未开放）
                core.set_ignore_base(False)
                d = core.build_dataset(include_base=True)
                STATE["data"] = d
                return self.send_json({"ok": True, "data": d})

            if u.path == "/api/confirm_upload":
                return self.confirm_upload(body)

            if u.path == "/api/apply_sheet":
                return self.apply_sheet(body)

            if u.path == "/api/check":
                return self.check_amount(body)

            if u.path == "/api/list/create":
                return self.list_create(body)

            if u.path == "/api/list/switch":
                return self.list_switch(body)

            if u.path == "/api/list/delete":
                return self.list_delete(body)

            if u.path == "/api/list/rename":
                return self.list_rename(body)

            if u.path == "/api/list/folder":
                return self.list_folder()

            if u.path == "/api/list/clear":
                return self.list_clear(body)

            if u.path == "/api/cat/add":
                return self.cat_add(body)

            if u.path == "/api/cat/delete":
                return self.cat_delete(body)

            if u.path == "/api/cat/rename":
                return self.cat_rename(body)

            if u.path == "/api/cat/move":
                return self.cat_move(body)

            if u.path == "/api/receipts/clear":
                return self.receipts_clear(body)

            if u.path == "/api/libraries/clear_all":
                return self.libraries_clear_all(body)

            if u.path == "/api/day/save":
                return self.day_save(body)

            if u.path == "/api/day/delete":
                return self.day_delete(body)

            if u.path == "/api/day/date":
                return self.day_date(body)

            if u.path == "/api/quit":
                self.send_json({"ok": True})
                log("用户在界面上点了退出，工具即将关闭。")
                threading.Timer(0.5, lambda: os._exit(0)).start()
                return

            self.send_json({"ok": False, "error": "unknown"}, 404)
        except Exception as e:
            log(traceback.format_exc())
            self.send_json({"ok": False, "error": str(e)}, 500)

    # -------------------------------------------------- 上传 / Excel / 金额核对
    def read_multipart(self):
        ctype = self.headers.get("Content-Type", "")
        m = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', ctype)
        if not m:
            raise ValueError("缺少 multipart boundary")
        boundary = (m.group(1) or m.group(2)).strip().encode("utf-8")
        n = int(self.headers.get("Content-Length") or 0)
        if n > 300 * 1024 * 1024:
            raise ValueError("上传内容过大")
        body = self.rfile.read(n)
        fields, files = {}, []
        for chunk in body.split(b"--" + boundary):
            chunk = chunk.lstrip(b"\r\n")
            if not chunk or chunk.startswith(b"--"):
                continue
            if b"\r\n\r\n" not in chunk:
                continue
            head, payload = chunk.split(b"\r\n\r\n", 1)
            if payload.endswith(b"\r\n"):
                payload = payload[:-2]
            headtext = head.decode("utf-8", "ignore")
            name_m = re.search(r'name="([^"]*)"', headtext)
            if not name_m:
                continue
            fn = re.search(r'filename="([^"]*)"', headtext)
            if fn:
                files.append((name_m.group(1), fn.group(1), payload))
            else:
                fields[name_m.group(1)] = payload.decode("utf-8", "ignore")
        return fields, files

    def handle_upload(self, fields, files):
        raw = [(n, fn, b) for (n, fn, b) in files if b]
        if not raw:
            return self.send_json({"ok": False, "error": "没有收到文件"}, 400)
        expanded = []
        for (field, filename, payload) in raw:
            if filename.lower().endswith(".zip"):
                try:
                    members = unzip_files(payload)
                except ValueError as e:
                    return self.send_json({"ok": False, "error": str(e)}, 400)
                zname = safe_name(filename)
                for mname, data in members:
                    expanded.append((field, mname, data, zname))
            else:
                expanded.append((field, filename, payload, ""))
        if not expanded:
            return self.send_json({"ok": False, "error": "压缩包里没有 PDF / 图片文件"}, 400)
        files = expanded
        batch = "b" + time.strftime("%Y%m%d%H%M%S") + "".join(random.choice("abcdef") for _ in range(4))
        bdir = os.path.join(PENDING_DIR, batch)
        os.makedirs(bdir, exist_ok=True)
        meta = {"batch": batch, "items": []}
        items = []
        for idx, (_, filename, payload, zipsrc) in enumerate(files, 1):
            ext = os.path.splitext(filename)[1].lower()
            key = f"f{idx:02d}"
            if ext not in (core.IMG_EXT | {".pdf"}):
                items.append({"key": key, "name": filename, "error": "不支持的文件类型", "amount": None, "date": ""})
                continue
            if len(payload) > 60 * 1024 * 1024:
                items.append({"key": key, "name": filename, "error": "文件超过 60MB", "amount": None, "date": ""})
                continue
            tmp = os.path.join(bdir, key + ext)
            with open(tmp, "wb") as f:
                f.write(payload)
            item = {"key": key, "name": safe_name(filename), "zip": zipsrc, "ext": ext, "tmp": tmp,
                    "size": len(payload), "amount": None, "date": "", "cat": "",
                    "doc_type": "", "vendor": "", "ocr_score": 0, "error": ""}
            try:
                if ext == ".pdf":
                    info = core.parse_pdf(tmp)
                    item.update({"amount": info.get("amount"), "doc_type": info.get("type"),
                                 "vendor": info.get("vendor") or "",
                                 "date": info.get("trip_date") or info.get("doc_date") or "",
                                 "cat": guess_cat(info), "ocr_score": 99})
                else:
                    info = core.scan_image(tmp)
                    item.update({"amount": info.get("amount"), "doc_type": info.get("doc_type"),
                                 "vendor": info.get("vendor") or "",
                                 "date": (info.get("time") or "")[:10],
                                 "cat": guess_cat(info), "ocr_score": info.get("ocr_score") or 0})
                if not item["amount"]:
                    item["error"] = "没识别出金额，请手动填写"
            except Exception as e:
                item["error"] = f"解析失败：{e}"
            # 提示同额记录
            lst = core.load_list()
            if item["amount"]:
                hits, _ = core.search_amount(lst, [], item["amount"], item["date"] or None)
                item["match"] = hits[:3]
            items.append(item)
        meta["items"] = items
        with open(os.path.join(bdir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        public = [{k: v for k, v in it.items() if k != "tmp"} for it in items]
        for pub, it in zip(public, items):
            if it.get("tmp"):
                pub["pv"] = f"{batch}/{it['key']}{it['ext']}"
        # 同时给「当前清单的票据库」放一份待入库副本，确认入库后会被正式归档
        try:
            lib = core.list_lib_root()
            if lib:
                mirror = os.path.join(lib, "未关联", "_待入库", batch)
                os.makedirs(mirror, exist_ok=True)
                for it in items:
                    if it.get("tmp") and os.path.exists(it["tmp"]):
                        shutil.copy2(it["tmp"], os.path.join(mirror, it["key"] + it["ext"]))
                core._LIB_INDEX["key"] = None
        except Exception:
            pass
        return self.send_json({"ok": True, "batch": batch, "items": public})

    def confirm_upload(self, body):
        batch = str(body.get("batch") or "")
        if not re.fullmatch(r"b[0-9a-z]+", batch):
            return self.send_json({"ok": False, "error": "批次号无效"}, 400)
        bdir = os.path.join(PENDING_DIR, batch)
        meta_path = os.path.join(bdir, "meta.json")
        if not os.path.exists(meta_path):
            return self.send_json({"ok": False, "error": "批次已失效，请重新上传"}, 400)
        meta = json.load(open(meta_path, encoding="utf-8"))
        rows = {r.get("key"): r for r in body.get("rows", [])}
        before = get_data()
        old_receipts = before.get("receipts") or []
        old_links = before.get("links") or {}
        lst = core.load_list()
        overrides = core.load_json("overrides.json", {})
        moved, created, errors = 0, 0, []
        moved_rels = []
        for item in meta["items"]:
            key = item["key"]
            if key not in rows:
                continue
            row = rows.get(key, {})
            if row.get("keep") is False or row.get("skip"):
                continue
            if item.get("error") and not item.get("tmp"):
                continue
            tmp = item.get("tmp")
            if not tmp or not os.path.exists(tmp):
                continue
            date = str(row.get("date") or item.get("date") or "").strip()
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                date = ""
            cat = str(row.get("cat") or item.get("cat") or "").strip()
            amount = core.to_num(row.get("amount")) if row.get("amount") not in (None, "") else (item.get("amount") or 0)
            folder = date or "未识别"
            dest_dir = os.path.join(UPLOAD_DIR, folder)
            os.makedirs(dest_dir, exist_ok=True)
            digest = hashlib.md5(open(tmp, "rb").read()).hexdigest()[:8]
            dest = os.path.join(dest_dir, f"{digest}_{safe_name(item['name'])}")
            if os.path.exists(dest):
                errors.append(f"{item['name']} 已存在，跳过")
                continue
            shutil.move(tmp, dest)
            rel = os.path.relpath(dest, APP_DIR).replace(os.sep, "\\")
            moved_rels.append(rel)
            if cat in ("早餐", "午餐", "晚餐"):
                overrides[rel] = {"cat": "餐饮", "hint": cat}
            elif cat == "机票":
                overrides[rel] = {"cat": "机票", "hint": ""}
            elif cat == "打车":
                overrides[rel] = {"cat": "打车", "hint": ""}
            elif cat == "护理用品":
                overrides[rel] = {"cat": "护理", "hint": ""}
            moved += 1
            if row.get("as_expense") and cat in core.CATS and amount > 0:
                row_data = next((x for x in lst["rows"] if x["date"] == date), None)
                existing = float(((row_data or {}).get("values", {}) or {}).get(cat, 0) or 0)
                if existing <= 0:
                    core.add_expense(lst, date, cat, amount)
                    created += 1
        core.save_json("overrides.json", overrides)
        core.save_list(lst)
        shutil.rmtree(bdir, ignore_errors=True)
        # 清掉这次上传放进票据库的「待入库」镜像，正式副本由归档逻辑生成
        try:
            mirror = os.path.join(core.list_lib_root() or "", "未关联", "_待入库", batch)
            if os.path.isdir(mirror):
                shutil.rmtree(mirror, ignore_errors=True)
            core._LIB_INDEX["key"] = None
        except Exception:
            pass
        d = core.build_dataset(include_uploads=True)
        new_links = core.remap_links_by_rel(old_links, old_receipts, d["receipts"])
        if new_links != old_links:
            core.save_links(new_links)
            d["links"] = new_links
            d["analysis"] = core.analyze(d["list"], d["receipts"], new_links)
            core.save_json("data.json", d)
        added = []
        for rel in moved_rels:
            r = next((x for x in d["receipts"] if rel == x.get("rel") or rel in (x.get("files") or [])), None)
            if r and not any(a["id"] == r["id"] for a in added):
                added.append({"id": r["id"], "rel": r.get("rel"), "amount": r.get("amount"),
                              "date": r.get("date"), "cat": r.get("cat"), "doc_type": r.get("doc_type")})
        STATE["data"] = d
        return self.send_json({"ok": True, "moved": moved, "created": created,
                               "errors": errors, "added": added, "data": d})

    def handle_import_sheet(self, files):
        files = [(fn, b) for (_, fn, b) in files if b]
        if not files:
            return self.send_json({"ok": False, "error": "没有收到文件"}, 400)
        filename, payload = files[0]
        ext = os.path.splitext(filename)[1].lower()
        if ext == ".zip":
            try:
                members = unzip_files(payload, {".xlsx", ".xls", ".csv"})
            except ValueError as e:
                return self.send_json({"ok": False, "error": str(e)}, 400)
            sheets = [(n, b) for n, b in members if os.path.splitext(n)[1].lower() in (".xlsx", ".xls", ".csv")]
            if not sheets:
                return self.send_json({"ok": False, "error": "压缩包里没有 xlsx / xls / csv 表格"}, 400)
            filename, payload = sheets[0]
            ext = os.path.splitext(filename)[1].lower()
        if ext not in (".xlsx", ".xls", ".csv"):
            return self.send_json({"ok": False, "error": "只支持 .xlsx / .xls / .csv"}, 400)
        if len(payload) > 30 * 1024 * 1024:
            return self.send_json({"ok": False, "error": "表格超过 30MB"}, 400)
        token = "s" + time.strftime("%Y%m%d%H%M%S") + "".join(random.choice("abcdef") for _ in range(3))
        os.makedirs(PENDING_DIR, exist_ok=True)
        path = os.path.join(PENDING_DIR, token + ext)
        with open(path, "wb") as f:
            f.write(payload)
        try:
            result = core.parse_sheet(path)
        except Exception as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        if not result.get("rows"):
            return self.send_json({"ok": False, "error": "没有识别到任何费用数据"}, 400)
        with open(os.path.join(PENDING_DIR, token + ".json"), "w", encoding="utf-8") as f:
            json.dump({"token": token, "path": path, "name": filename}, f, ensure_ascii=False)
        result.pop("path", None)
        result.update({"ok": True, "token": token, "name": filename})
        return self.send_json(result)

    def cell_confirm(self, body):
        key = str(body.get("key") or "")
        if "|" not in key:
            return self.send_json({"ok": False, "error": "费用项无效"}, 400)
        lst = core.load_list()
        confirms = lst.get("confirms") or {}
        if body.get("confirmed"):
            confirms[key] = True
        else:
            confirms.pop(key, None)
        lst["confirms"] = confirms
        core.save_list(lst)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def list_clear(self, body):
        """清空当前清单：行、关联、确认标记、备注全清；票据本体留在票据库，变成未入账。"""
        lst = core.load_list()
        had = len(lst.get("rows") or [])
        self.backup_list(lst)
        lst["rows"] = []
        lst["links"] = {}
        lst["confirms"] = {}
        lst["notes"] = {}
        core.save_list(lst)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d, "cleared": had,
                               "receipts": len(d.get("receipts") or [])})

    def cell_amount(self, body):
        """抽屉里直接改某一格清单金额（允许负数）。"""
        date = str(body.get("date") or "").strip()
        cat = str(body.get("cat") or "").strip()
        raw = str(body.get("amount")).strip().replace(",", "").replace("，", "").replace("¥", "").replace("￥", "")
        if not re.fullmatch(r"-?\d+(?:\.\d+)?", raw):
            return self.send_json({"ok": False, "error": "金额格式不正确"}, 400)
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            return self.send_json({"ok": False, "error": "日期不合法"}, 400)
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            return self.send_json({"ok": False, "error": "日期不合法"}, 400)
        if cat not in core.CATS:
            return self.send_json({"ok": False, "error": "费用科目无效"}, 400)
        amount = core.money(float(raw))
        lst = core.load_list()
        row = next((r for r in lst["rows"] if r["date"] == date), None)
        if row is None:
            return self.send_json({"ok": False, "error": "这一天不在清单里"}, 400)
        self.backup_list(lst)
        vals = row.setdefault("values", {})
        if abs(amount) >= 0.005:
            vals[cat] = amount
        else:
            vals.pop(cat, None)
        lst.setdefault("confirms", {}).pop(f"{date}|{cat}", None)
        core.save_list(lst)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def apply_sheet(self, body):
        token = str(body.get("token") or "")
        if not re.fullmatch(r"s[0-9a-z]+", token):
            return self.send_json({"ok": False, "error": "导入凭证无效"}, 400)
        meta_path = os.path.join(PENDING_DIR, token + ".json")
        if not os.path.exists(meta_path):
            return self.send_json({"ok": False, "error": "文件已过期，请重新上传"}, 400)
        meta = json.load(open(meta_path, encoding="utf-8"))
        if not os.path.exists(meta["path"]):
            return self.send_json({"ok": False, "error": "文件已过期，请重新上传"}, 400)
        parsed = core.parse_sheet(meta["path"])
        if not parsed.get("rows"):
            return self.send_json({"ok": False, "error": "表格里没有可导入的费用"}, 400)
        mode = body.get("mode") or "replace"
        lst = core.load_list()
        # 备份当前清单，便于回退
        backup = os.path.join(core.DATA_DIR, "list.backup.json")
        with open(backup, "w", encoding="utf-8") as f:
            json.dump(lst, f, ensure_ascii=False, indent=1)
        if mode == "replace":
            lst["rows"] = parsed["rows"]
            lst["links"] = {}
        else:
            for row in parsed["rows"]:
                for cat, v in row.get("values", {}).items():
                    if cat in core.CATS and v > 0:
                        core.add_expense(lst, row["date"], cat, v)
        lst["confirms"] = {}
        lst["rows"].sort(key=lambda r: r["date"])
        core.save_list(lst)
        d = core.build_dataset()
        STATE["data"] = d
        try:
            os.remove(meta["path"])
            os.remove(meta_path)
        except Exception:
            pass
        return self.send_json({"ok": True, "data": d, "mode": mode, "dates": len(parsed["rows"])})

    def check_amount(self, body):
        amount = core.to_num(body.get("amount"))
        if amount <= 0:
            return self.send_json({"ok": False, "error": "请输入大于 0 的金额"}, 400)
        date = str(body.get("date") or "").strip() or None
        data = get_data()
        list_hits, rec_hits = core.search_amount(data["list"], data["receipts"], amount, date)
        if list_hits and rec_hits:
            verdict = "已对上：清单里有这笔，也有等额票据"
            level = "ok"
        elif list_hits:
            verdict = "清单里有这笔，但没有找到等额票据"
            level = "warn"
        elif rec_hits:
            verdict = "有等额票据，但清单里没有这笔"
            level = "warn"
        else:
            verdict = "清单和票据里都没有这个金额"
            level = "bad"
        receipts = []
        for r in rec_hits[:8]:
            receipts.append({"id": r["id"], "date": r.get("date") or "", "amount": r.get("amount"),
                             "doc_type": r.get("doc_type") or "", "vendor": r.get("vendor") or "",
                             "rel": r.get("rel")})
        return self.send_json({"ok": True, "amount": amount, "verdict": verdict, "level": level,
                               "list": list_hits, "receipts": receipts})


    # -------------------------------------------------- 多日期分摊
    def allocate(self, body):
        rid = str(body.get("receipt_id") or "").strip()
        data = get_data()
        receipt = next((r for r in data["receipts"] if r["id"] == rid), None)
        if receipt is None:
            return self.send_json({"ok": False, "error": "票据不存在，请刷新后重试"}, 400)
        amount = core.money(receipt.get("amount") or 0)
        if amount <= 0:
            return self.send_json({"ok": False, "error": "这张票没有识别出金额，无法分摊"}, 400)
        raw = body.get("allocations")
        if raw is None:
            raw = []
        if not isinstance(raw, list) or len(raw) > 40:
            return self.send_json({"ok": False, "error": "分摊行数无效"}, 400)
        dates = {row["date"] for row in data["list"].get("rows", [])}
        norm, seen = [], set()
        for item in raw:
            date = str((item or {}).get("date") or "").strip()
            cat = str((item or {}).get("cat") or "").strip()
            amt = core.to_num((item or {}).get("amount"))
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                return self.send_json({"ok": False, "error": "分摊行的日期不合法"}, 400)
            if date not in dates:
                return self.send_json({"ok": False, "error": f"{date} 不在清单里，请先添加这一天"}, 400)
            if cat not in core.CATS:
                return self.send_json({"ok": False, "error": f"科目「{cat}」不在清单内"}, 400)
            if abs(amt) < 0.005:
                return self.send_json({"ok": False, "error": "分摊金额不能为 0"}, 400)
            key = f"{date}|{cat}"
            if key in seen:
                return self.send_json({"ok": False, "error": f"{core.date_label(date)}的{cat}重复了，请合并成一行"}, 400)
            seen.add(key)
            norm.append({"date": date, "cat": cat, "key": key, "amount": core.money(amt)})
        total = core.money(sum(x["amount"] for x in norm))
        diff = core.money(total - amount)
        if norm and abs(diff) > 0.006:
            return self.send_json({
                "ok": False,
                "error": f"分摊合计 {total:.2f} 元，票面 {amount:.2f} 元，"
                         f"{'还差' if diff < 0 else '超出'} {abs(diff):.2f} 元，请调整到完全一致",
            }, 400)
        links = core.load_links()
        core.save_json("links.backup.json", links)
        for k in list(links.keys()):
            keep = [e for e in (links[k] or [])
                    if (e.get("id") if isinstance(e, dict) else e) != rid]
            if keep:
                links[k] = keep
            else:
                links.pop(k, None)
        for x in norm:
            links.setdefault(x["key"], []).append({"id": rid, "amount": x["amount"]})
        core.save_links(links)
        data["links"] = links
        data["analysis"] = core.analyze(data["list"], data["receipts"], links)
        core.save_json("data.json", data)
        try:
            core.sync_list_attachments(core.load_list(), data["receipts"], data["base"])
        except Exception:
            pass
        STATE["data"] = data
        return self.send_json({"ok": True, "allocated": total, "amount": amount,
                               "data": data, "analysis": data["analysis"]})

    def reassign(self, body):
        """把一张票的全部分摊整体改挂到另一张票（金额原样保留）。"""
        src = str(body.get("from") or "").strip()
        dst = str(body.get("to") or "").strip()
        if not src or not dst or src == dst:
            return self.send_json({"ok": False, "error": "参数无效"}, 400)
        data = get_data()
        target = next((r for r in data["receipts"] if r["id"] == dst), None)
        if target is None:
            return self.send_json({"ok": False, "error": "目标票据不存在，请刷新后重试"}, 400)
        links = core.load_links()
        keys, total = [], 0.0
        for k, entries in list(links.items()):
            for e in entries or []:
                eid = e.get("id") if isinstance(e, dict) else e
                if eid == src:
                    if k not in keys:
                        keys.append(k)
                    if isinstance(e, dict) and e.get("amount") is not None:
                        total += core.money(e.get("amount") or 0)
        if not keys:
            return self.send_json({"ok": False, "error": "这张票还没有分摊到任何格子，无需改挂"}, 400)
        total = core.money(total)
        tgt_amount = core.money(target.get("amount") or 0)
        if abs(total - tgt_amount) > 0.006:
            return self.send_json({
                "ok": False,
                "error": f"原票分摊合计 {total:.2f} 元，目标票面 {tgt_amount:.2f} 元，"
                         f"金额对不上，改挂后会对不齐，请先确认是不是选错了票",
            }, 400)
        core.save_json("links.backup.json", links)
        for k in keys:
            entries = links.get(k) or []
            has_dst = any((e.get("id") if isinstance(e, dict) else e) == dst for e in entries)
            new = []
            for e in entries:
                eid = e.get("id") if isinstance(e, dict) else e
                if eid == src:
                    if not has_dst:
                        item = {"id": dst}
                        if isinstance(e, dict) and e.get("amount") is not None:
                            item["amount"] = e.get("amount")
                        new.append(item)
                        has_dst = True
                else:
                    new.append(e)
            links[k] = new
        core.save_links(links)
        for k in keys:
            core.clear_confirm(k)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "keys": keys, "data": d})

    # -------------------------------------------------- 多份清单
    def list_create(self, body):
        name = str(body.get("name") or "").strip()[:40]
        if not name:
            return self.send_json({"ok": False, "error": "请填写清单名称"}, 400)
        mode = "copy" if body.get("mode") == "copy" else "blank"
        core.create_list(name, mode)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d, "name": name, "mode": mode})

    def list_switch(self, body):
        lid = str(body.get("id") or "").strip()
        try:
            core.switch_list(lid)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def list_delete(self, body):
        lid = str(body.get("id") or "").strip()
        try:
            core.delete_list(lid)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def list_rename(self, body):
        name = str(body.get("name") or "").strip()[:40]
        if not name:
            return self.send_json({"ok": False, "error": "清单名称不能为空"}, 400)
        core.rename_list(name)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def list_folder(self):
        try:
            p = core.list_workspace()
            if not (p and os.path.isdir(p)):
                return self.send_json({"ok": False, "error": "清单文件夹还没有生成，点一下「重新扫描」会重建"})
            opened = False
            # explorer 会主动把窗口提到最前，os.startfile 有时被浏览器挡住
            try:
                flags = 0x08000000 if os.name == "nt" else 0
                subprocess.Popen(["explorer", os.path.normpath(p)],
                                 creationflags=flags, close_fds=True)
                opened = True
            except Exception:
                opened = False
            if not opened:
                os.startfile(p)
            return self.send_json({"ok": True, "path": p, "name": os.path.basename(p.rstrip("\\/"))})
        except Exception as e:
            log(traceback.format_exc())
            return self.send_json({"ok": False, "error": f"打开失败：{e}"}, 500)

    def unlink(self, body):
        """取消关联：从该格子摘掉这张票，并记住不要再自动匹配回来。"""
        key = str(body.get("key") or "")
        rid = str(body.get("id") or "")
        if "|" not in key or not rid:
            return self.send_json({"ok": False, "error": "参数无效"}, 400)
        links = core.load_links()
        entries = [e for e in (links.get(key) or [])
                   if (e.get("id") if isinstance(e, dict) else e) != rid]
        if entries:
            links[key] = entries
        else:
            links.pop(key, None)
        core.save_links(links)
        core.add_exclusion(key, rid)
        core.clear_confirm(key)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def receipts_revive(self, body):
        """让之前点过「取消关联」的票据重新参与自动匹配。"""
        rid = str(body.get("id") or "").strip()
        core.clear_exclusions(rid or None)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def receipts_delete(self, body):
        """删除票据（单张或批量）：只删当前清单票据库里的副本，uploads 原件不动，并清掉它的关联。"""
        ids = body.get("ids")
        if not isinstance(ids, list) or not ids:
            ids = [body.get("id")]
        ids = [str(x) for x in ids if x]
        before = get_data()
        recs = {r.get("id"): r for r in (before.get("receipts") or [])}
        targets = [recs.get(i) for i in ids]
        targets = [t for t in targets if t]
        if not targets:
            return self.send_json({"ok": False, "error": "找不到要删除的票据"}, 404)
        removed = []
        for rec in targets:
            rid = rec.get("id")
            rel = str(rec.get("rel") or "")
            stem = os.path.basename(rel.split(":", 1)[-1])
            p = resolve_path(rel, before.get("base") or "")
            if p and os.path.isfile(p):
                try:
                    os.remove(p)
                    removed.append(p)
                except Exception:
                    pass
                d = os.path.dirname(p)
                try:
                    if os.path.isdir(d) and not os.listdir(d):
                        os.rmdir(d)
                except Exception:
                    pass
            # uploads 里的原件保留不动（用户只清当前清单的票据库）
            # 清掉引用这张票的关联、确认、排除记忆
            links = core.load_links()
            for k in list(links.keys()):
                arr = [e for e in (links.get(k) or []) if (e.get("id") if isinstance(e, dict) else e) != rid]
                if arr:
                    links[k] = arr
                else:
                    links.pop(k, None)
            core.save_links(links)
            lst = core.load_list()
            confirms = lst.get("confirms") or {}
            for k in list(confirms.keys()):
                if rid in str(k):
                    confirms.pop(k, None)
            lst["confirms"] = confirms
            core.save_list(lst)
            core.clear_exclusions(rid)
            overrides = core.load_json("overrides.json", {})
            for k in (rel, stem):
                overrides.pop(k, None)
            core.save_json("overrides.json", overrides)
        core._LIB_INDEX["key"] = None
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "removed": removed, "data": d})

    def cat_add(self, body):
        name = str(body.get("name") or "").strip()[:20]
        try:
            core.add_category(name)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def cat_delete(self, body):
        name = str(body.get("name") or "").strip()
        force = bool(body.get("force"))
        try:
            core.remove_category(name, force=force)
        except ValueError as e:
            total, keys = (0, 0)
            try:
                total, keys = core.category_usage(name)
            except Exception:
                pass
            return self.send_json({"ok": False, "error": str(e),
                                   "usage": {"amount": total, "keys": keys}}, 400)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def cat_rename(self, body):
        old = str(body.get("old") or "").strip()
        new = str(body.get("new") or "").strip()
        try:
            core.rename_category(old, new)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        core.sync_list_attachments(core.load_list(), None, None)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def cat_move(self, body):
        name = str(body.get("name") or "").strip()
        delta = int(body.get("delta") or 0)
        try:
            core.move_category(name, delta)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def receipts_clear(self, body):
        removed = core.clear_list_library()
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "removed": removed, "data": d})

    def libraries_clear_all(self, body):
        """清空所有清单的票据库副本 + uploads 里的上传件（桌面源文件夹不动）。"""
        try:
            info = core.clear_all_list_libraries(clear_uploads=True)
        except Exception as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d,
                               "lists": info.get("lists", 0),
                               "removed": info.get("removed", 0),
                               "uploads": info.get("uploads", 0),
                               "backup": info.get("backup", "")})

    # -------------------------------------------------- 按天管理
    def backup_list(self, lst):
        p = os.path.join(core.DATA_DIR, "list.backup.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(lst, f, ensure_ascii=False, indent=1)
        return p

    def day_date(self, body):
        """把某一天的日期改掉（清单值不动，关联/备注/确认一并迁移）。"""
        old = str(body.get("old") or "").strip()
        new = str(body.get("new") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", old) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", new):
            return self.send_json({"ok": False, "error": "请填写完整日期"}, 400)
        try:
            datetime.date.fromisoformat(new)
        except ValueError:
            return self.send_json({"ok": False, "error": "日期不合法"}, 400)
        lst = core.load_list()
        self.backup_list(lst)
        try:
            core.update_row_date(old, new)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "data": d})

    def day_save(self, body):
        date = str(body.get("date") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            return self.send_json({"ok": False, "error": "请选择日期"}, 400)
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            return self.send_json({"ok": False, "error": "日期不合法"}, 400)
        lst = core.load_list()
        self.backup_list(lst)
        row = next((r for r in lst["rows"] if r["date"] == date), None)
        created = row is None
        if created:
            row = {"date": date, "label": core.date_label(date), "values": {}, "note": ""}
            lst["rows"].append(row)
        values = body.get("values") or {}
        vals = {}
        for cat in core.CATS:
            v = core.to_num(values.get(cat))
            if abs(v) >= 0.005:
                vals[cat] = core.money(v)
        row["values"] = vals
        row["label"] = core.date_label(date)
        row["note"] = str(body.get("note") or "").strip()[:80]
        for cat in core.CATS:
            lst.setdefault("confirms", {}).pop(f"{date}|{cat}", None)
        lst["rows"].sort(key=lambda r: r["date"])
        core.save_list(lst)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "created": created, "data": d})

    def day_delete(self, body):
        date = str(body.get("date") or "").strip()
        lst = core.load_list()
        row = next((r for r in lst["rows"] if r["date"] == date), None)
        if row is None:
            return self.send_json({"ok": False, "error": "这一天不在清单里"}, 400)
        self.backup_list(lst)
        lst["rows"] = [r for r in lst["rows"] if r["date"] != date]
        for key in list((lst.get("confirms") or {}).keys()):
            if key.split("|", 1)[0] == date:
                lst["confirms"].pop(key, None)
        for key in list((lst.get("notes") or {}).keys()):
            if key.split("|", 1)[0] == date:
                lst["notes"].pop(key, None)
        for key in list((lst.get("excludes") or {}).keys()):
            if key.split("|", 1)[0] == date:
                lst["excludes"].pop(key, None)
        core.save_list(lst)
        links = core.load_links()
        removed = [k for k in links if k.split("|")[0] == date]
        for k in removed:
            links.pop(k, None)
        core.save_links(links)
        d = core.build_dataset()
        STATE["data"] = d
        return self.send_json({"ok": True, "removed_links": len(removed), "data": d})


    # -------------------------------------------------- 文件
    def send_file(self, p, ctype=None):
        if not os.path.exists(p):
            return self.send_bytes(b"not found", "text/plain", 404)
        if ctype is None:
            ext = os.path.splitext(p)[1].lower()
            ctype = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                     ".css": "text/css; charset=utf-8", ".json": "application/json",
                     ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml"}.get(ext, "application/octet-stream")
        with open(p, "rb") as f:
            self.send_bytes(f.read(), ctype)

    # -------------------------------------------------- 导出 CSV
    def export_csv(self, data):
        a = data["analysis"]
        s = a["summary"]
        cs = core.category_summary(data)
        list_name = data["list"].get("name") or "费用清单"
        rows = [["费用清单 · 票据核对报告"], [f"清单：{list_name}"],
                [f"数据目录：{data['base']}"], [f"生成时间：{data['scanned_at']}"], []]
        rows.append(["按类别汇总"])
        rows.append(["费用科目", "清单金额", "已入账票据金额", "差额", "占清单比例", "票据张数", "覆盖率", "对账情况"])
        for c in cs:
            ratio = (c["listed"] / s["list_total"] * 100) if s["list_total"] else 0
            rows.append([c["cat"], f"{c['listed']:.2f}", f"{c['matched']:.2f}", f"{c['diff']:.2f}",
                         f"{ratio:.1f}%", c["count"], f"{c['coverage']}%", cat_status_text(c)])
        rows.append(["合计", f"{s['list_total']:.2f}", f"{s['matched_total']:.2f}",
                     f"{s['matched_total'] - s['list_total']:.2f}", "100.0%",
                     s["receipt_count"], f"{s['coverage']}%",
                     f"缺票 {s['missing_count']} 项 / 未入账 {s['unlinked_count']} 笔"])
        rows.append([])
        rows.append(["逐日对账"])
        rows.append(["日期", "费用科目", "清单金额", "票据金额", "差额", "状态", "票据数量", "票据文件", "备注"])
        for d in a["dates"]:
            for cat in core.CATS:
                c = a["cells"].get(f"{d['date']}|{cat}")
                if not c or c["status"] == "empty":
                    continue
                status = {"ok": "一致", "diff": "金额不符", "missing": "缺票", "adjust": "调整"}.get(c["status"], c["status"])
                rows.append([d["label"], cat, f"{c['listed']:.2f}", f"{c['matched']:.2f}",
                             f"{c['diff']:.2f}", status, len(c["ids"]),
                             "；".join(core.cell_files(data, c["ids"])), c.get("note", "")])
        for rid in a["unlinked"]:
            r = next((x for x in data["receipts"] if x["id"] == rid), None)
            if r:
                rows.append([r.get("date", ""), "清单外", "0.00", f"{r['amount'] or 0:.2f}",
                             f"{r['amount'] or 0:.2f}", "未入账", 1, r["rel"], ""])
        rows.append([])
        rows.append(["合计", "清单合计", f"{s['list_total']:.2f}", f"{s['matched_total']:.2f}",
                     f"{s['list_total'] - s['matched_total']:.2f}",
                     f"覆盖率 {s['coverage']}%", "", "", ""])

        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerows(rows)
        content = "\ufeff" + buf.getvalue()
        name = time.strftime("费用对账_%Y%m%d.csv")
        try:
            export_dir = _export_dir()
            with open(os.path.join(export_dir, f"{core._safe_file_name(list_name)}_费用对账_{time.strftime('%Y%m%d')}.csv"),
                      "w", encoding="utf-8-sig") as f:
                f.write(buf.getvalue())
        except Exception:
            pass
        extra = {"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(name)}"}
        return self.send_bytes(content.encode("utf-8"), "text/csv; charset=utf-8", extra=extra)

    # -------------------------------------------------- 导出 Excel / PDF
    def export_xlsx(self, data):
        try:
            blob = _xlsx_bytes(data)
        except Exception as e:
            log(traceback.format_exc())
            return self.send_bytes(f"生成 Excel 失败：{e}".encode("utf-8"), "text/plain; charset=utf-8", 500)
        name = _save_export(data, "xlsx", blob)
        extra = {"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(name)}"}
        return self.send_bytes(blob, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", extra=extra)

    def export_pdf(self, data):
        try:
            blob = _pdf_bytes(data)
        except Exception as e:
            log(traceback.format_exc())
            return self.send_bytes(f"生成 PDF 失败：{e}".encode("utf-8"), "text/plain; charset=utf-8", 500)
        name = _save_export(data, "pdf", blob)
        extra = {"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(name)}"}
        return self.send_bytes(blob, "application/pdf", extra=extra)

    # -------------------------------------------------- 打印报告
    def report_html(self, data):
        a = data["analysis"]
        s = a["summary"]
        cs = core.category_summary(data)
        cats = list(core.CATS)
        ncol = len(cats) + 4
        cat_totals = {c["cat"]: c["listed"] for c in cs}

        # ---- 逐日对账（保持原来的完整日期，不做月份合并）
        rows_html = ""
        for d in a["dates"]:
            tds = ""
            for cat in cats:
                c = a["cells"].get(f"{d['date']}|{cat}")
                if not c or c["status"] == "empty":
                    tds += '<td class="c e">—</td>'
                elif c["status"] == "ok":
                    mk = '<em class="star">*</em>' if c.get("cross") else '<em class="tick">√</em>'
                    tds += f'<td class="c ok">{fmt(c["listed"])}{mk}</td>'
                elif c["status"] == "diff":
                    tds += f'<td class="c df">{fmt(c["listed"])}<em>差 {fmt(c["diff"])}</em></td>'
                elif c["status"] == "adjust":
                    tds += f'<td class="c ad">{fmt(c["listed"])}<em>调整</em></td>'
                else:
                    tds += f'<td class="c ms">{fmt(c["listed"])}<em>无票</em></td>'
            dstat = {"ok": "gd", "diff": "bd"}.get(d["status"], "")
            dtxt = "—" if abs(d["listed_total"]) < 0.005 else fmt(d["diff"])
            note = f'<span class="dnote">{d["note"]}</span>' if d.get("note") else ""
            rows_html += (f'<tr><td class="dt">{core.date_label(d["date"])}{note}</td>{tds}'
                          f'<td class="n sub">{fmt(d["listed_total"])}</td>'
                          f'<td class="n sub">{fmt(d["matched_total"])}</td>'
                          f'<td class="n sub {dstat}">{dtxt}</td></tr>')
        foot_cells = "".join(f'<td class="n">{fmt(cat_totals.get(cat, 0))}</td>' for cat in cats)
        rows_html += (f'<tr class="tfoot"><td class="dt">合计</td>{foot_cells}'
                      f'<td class="n">{fmt(s["list_total"])}</td>'
                      f'<td class="n">{fmt(s["matched_total"])}</td>'
                      f'<td class="n">{fmt(s["matched_total"] - s["list_total"])}</td></tr>')

        # ---- 按类别汇总
        sum_rows = ""
        for c in cs:
            ratio = (c["listed"] / s["list_total"] * 100) if s["list_total"] else 0
            pct = max(0.0, min(100.0, c["coverage"]))
            barcls = "full" if pct >= 99.5 else ("mid" if pct >= 85 else "low")
            sum_rows += (
                f'<tr><td class="dt">{c["cat"]}</td>'
                f'<td class="n">{fmt(c["listed"])}</td>'
                f'<td class="n">{fmt(c["matched"])}</td>'
                f'<td class="n {"gd" if abs(c["diff"]) < 0.005 else "bd"}">{fmt(c["diff"])}</td>'
                f'<td class="n muted">{ratio:.1f}%</td>'
                f'<td class="n">{c["count"]}</td>'
                f'<td class="cov"><div class="bar {barcls}"><i style="width:{pct:.1f}%"></i></div>'
                f'<span class="{barcls}">{c["coverage"]}%</span></td>'
                f'<td class="st">{cat_status_text(c)}</td></tr>')
        sum_foot = (
            f'<tr class="tfoot"><td class="dt">合计</td><td class="n">{fmt(s["list_total"])}</td>'
            f'<td class="n">{fmt(s["matched_total"])}</td>'
            f'<td class="n">{fmt(s["matched_total"] - s["list_total"])}</td>'
            f'<td class="n muted">100.0%</td><td class="n">{s["receipt_count"]}</td>'
            f'<td class="cov"><div class="bar full"><i style="width:{min(100, s["coverage"]):.1f}%"></i></div>'
            f'<span class="full">{s["coverage"]}%</span></td>'
            f'<td class="st">缺票 {s["missing_count"]} 项 / 未入账 {s["unlinked_count"]} 笔</td></tr>')

        miss_rows = "".join(
            f'<tr><td class="dt">{core.date_label(m["date"])}</td><td>{m["cat"]}</td>'
            f'<td class="n bd">{fmt(m["amount"])}</td><td class="st"><span class="tag bad">缺票</span></td></tr>'
            for m in a["missing"]) or '<tr><td colspan="4" class="empty">没有缺票，全部对上了</td></tr>'

        unl_rows = ""
        for rid in a["unlinked"]:
            r = next((x for x in data["receipts"] if x["id"] == rid), None)
            if r:
                unl_rows += (f'<tr><td class="dt mono">{rid}</td><td>{r.get("date", "")}</td>'
                             f'<td>{r.get("doc_type", "")}</td><td class="n">{fmt(r["amount"] or 0)}</td>'
                             f'<td class="st file">{r["rel"]}</td></tr>')
        if not unl_rows:
            unl_rows = '<tr><td colspan="5" class="empty">没有未入账票据</td></tr>'

        cross_note = ("带 <b>*</b> 的格子含非本类票据（如个人转账）凑成，金额虽对得上，建议人工确认。"
                      if any(c.get("cross") for c in a["cells"].values() if c) else "")

        css = """
:root{--brand:#0f766e;--brand-soft:#ecf7f5;--ink:#16202e;--ink2:#3c4a5c;--muted:#78869a;
--line:#e4eaf2;--bg:#f2f5f9;--ok:#0e9f6e;--ok-soft:#eefbf4;--warn:#b45309;--warn-soft:#fff8eb;
--bad:#c0392b;--bad-soft:#fdf1ef;}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{background:var(--bg);color:var(--ink);font:13px/1.55 "Microsoft YaHei UI","Microsoft YaHei","PingFang SC",system-ui,sans-serif;
-webkit-font-smoothing:antialiased;padding:26px 18px 40px}
.sheet{max-width:1240px;margin:0 auto;background:#fff;border:1px solid var(--line);border-radius:18px;
box-shadow:0 6px 20px rgba(22,32,46,.05);padding:28px 32px 24px}
/* 头部 */
.rhead{display:flex;align-items:flex-start;gap:14px;padding-bottom:18px;border-bottom:1px solid var(--line)}
.brand{width:42px;height:42px;border-radius:11px;background:#0f766e;
display:flex;align-items:center;justify-content:center;flex:0 0 auto}
.brand svg{width:22px;height:22px;stroke:#fff;fill:none;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.htxt{flex:1;min-width:0}
h1{margin:0;font-size:21px;letter-spacing:.4px;font-weight:700}
.meta{display:flex;flex-wrap:wrap;gap:6px 8px;margin-top:8px}
.chip{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border:1px solid var(--line);
border-radius:999px;background:#fafbfd;font-size:11.5px;color:var(--ink2);max-width:100%}
.chip i{font-style:normal;color:var(--muted)}
.chip code{font:11px/1.4 Consolas,"Courier New",monospace;color:#475569;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.score{flex:0 0 auto;text-align:right}
.score b{display:block;font-size:22px;color:var(--brand);line-height:1.1}
.score span{font-size:11px;color:var(--muted)}
/* KPI */
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:18px 0 4px}
.kpi{position:relative;border:1px solid var(--line);border-radius:14px;padding:14px 16px 13px;background:#fff;overflow:hidden}
.kpi:before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:#dbe3ee}
.kpi.k1:before{background:#334155}.kpi.k2:before{background:var(--ok)}
.kpi.k3:before{background:#d97706}.kpi.k4:before{background:#b91c1c}
.k-lab{font-size:11.5px;color:var(--muted);display:flex;align-items:center;gap:6px}
.k-lab u{width:6px;height:6px;border-radius:50%;background:#94a3b8;display:inline-block}
.kpi.k2 .k-lab u{background:var(--ok)}.kpi.k3 .k-lab u{background:#d97706}.kpi.k4 .k-lab u{background:#b91c1c}
.kpi b{display:block;margin:6px 0 3px;font-size:23px;font-weight:700;letter-spacing:.2px;font-variant-numeric:tabular-nums}
.kpi.k2 b{color:#0b7a56}.kpi.k3 b{color:#a35a06}.kpi.k4 b{color:#a02a1f}
.k-sub{font-size:11px;color:var(--muted)}
/* 区块标题 */
.sec{margin-top:26px}
.shead{display:flex;align-items:center;gap:9px;margin-bottom:10px}
.no{font:600 11px/1 Consolas,monospace;color:var(--brand);background:var(--brand-soft);
border:1px solid #cfe9e5;border-radius:7px;padding:4px 7px}
h2{margin:0;font-size:15px;font-weight:700}
.hint{font-size:11.5px;color:var(--muted);margin-left:2px}
.tnote{margin:8px 2px 0;color:var(--muted);font-size:10.5px;line-height:1.6}
.tnote b{color:#b45309;font-weight:700}
.legend{margin-left:auto;display:flex;gap:12px;font-size:11px;color:var(--muted)}
.legend .lg{display:inline-flex;align-items:center;gap:4px;padding:2.5px 10px;border-radius:999px;font-size:11px;font-weight:600;letter-spacing:.2px}
.legend .lg-ok{background:#e8f8f0;color:#0e7a56}
.legend .lg-df{background:#fff4dd;color:#a35a06}
.legend .lg-ms{background:#fdecea;color:#a02a1f}
/* 表格 */
.grid{width:100%;border-collapse:separate;border-spacing:0;border:1px solid var(--line);
border-radius:12px;overflow:hidden;font-size:12px}
.grid th{background:#f7f9fc;color:var(--ink2);font-weight:600;font-size:11.5px;
padding:9px 8px;border-bottom:1px solid var(--line);white-space:nowrap}
.grid td{padding:7px 8px;border-bottom:1px solid #f0f3f8;text-align:center;vertical-align:middle}
.grid tbody tr:nth-child(even) td{background:#fcfdfe}
.grid tbody tr:hover td{background:#f7fbfa}
.grid td.n,.grid th.n{text-align:right;font-variant-numeric:tabular-nums}
.grid td.dt{text-align:left;font-weight:600;white-space:nowrap}
.grid td.c{font-variant-numeric:tabular-nums}
.grid td.e{color:#c8d2df}
.grid td.ok{background:#f6fdf9}
.grid td.df{background:var(--warn-soft)}
.grid td.ms{background:var(--bad-soft)}
.grid td.ad{background:#f5f7fb}
.grid em{display:block;font-style:normal;font-size:10px;color:#a06a1c;margin-top:1px}
.grid td.ok em.tick{display:inline;color:#0e9f6e;margin-left:2px;font-size:10.5px}
.grid td.ok em.star{display:inline;color:#b45309;font-weight:700;font-size:12px;margin-left:2px}
.grid td.ms em{color:#b03a2e}
.grid td.gd{color:var(--ok);font-weight:600}
.grid td.bd{color:var(--bad);font-weight:600}
.grid td.muted{color:var(--muted)}
.grid td.sub{color:var(--ink2)}
.grid tr.mrow td{background:#eef4f8 !important;color:#41556b;font-weight:700;font-size:11.5px;
text-align:left;padding:5px 10px;letter-spacing:.3px}
.grid tr.tfoot td{background:#f2f7f6 !important;font-weight:700;border-top:1px solid #cfe0dd}
.grid td.cov{min-width:112px}
.bar{height:6px;border-radius:99px;background:#eef1f6;overflow:hidden;display:inline-block;
width:64px;vertical-align:middle;margin-right:6px}
.bar i{display:block;height:100%;border-radius:99px}
.bar.full i{background:linear-gradient(90deg,#10b981,#0e9f6e)}
.bar.mid i{background:linear-gradient(90deg,#f59e0b,#d97706)}
.bar.low i{background:linear-gradient(90deg,#f87171,#dc2626)}
.cov span{font-size:11px;font-variant-numeric:tabular-nums;color:var(--ink2)}
.cov span.full{color:var(--ok);font-weight:600}.cov span.mid{color:#a35a06}.cov span.low{color:var(--bad)}
.grid td.st{text-align:left;font-size:11.5px;color:var(--ink2)}
.tag{display:inline-block;padding:1px 7px;border-radius:999px;font-size:10.5px;line-height:1.6}
.tag.bad{background:var(--bad-soft);color:#a02a1f;border:1px solid #f3c9c2}
.grid td.empty{color:var(--muted);padding:16px;font-size:12px}
.dnote{display:block;font-size:10px;color:#9a6a12;font-weight:400;margin-top:1px}
.mono{font-family:Consolas,monospace;font-size:11px}
.file{font-size:10.5px;color:var(--muted);text-align:left;max-width:520px;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap}
/* 备注 */
.note-box{margin-top:22px;padding:12px 14px;border:1px dashed #d8e3ef;border-radius:12px;
background:#fbfcfe;color:#6b7a90;font-size:11.5px;line-height:1.7}
.note-box b{color:#8a5a12}
.rfoot{margin-top:16px;display:flex;justify-content:space-between;color:#9aa7b8;font-size:10.5px}
/* 打印 */
@page{size:A4 landscape;margin:9mm}
@media print{
 *{-webkit-print-color-adjust:exact;print-color-adjust:exact}
 body{background:#fff;padding:0}
 .sheet{box-shadow:none;border:0;border-radius:0;max-width:none;padding:0}
 .kpis{gap:8px}
 .kpi{break-inside:avoid}
 .grid{font-size:10px;border-radius:0}
 .grid th{padding:5px 4px}.grid td{padding:4px}
 .sec{break-inside:auto}
 tr{break-inside:avoid}
 .note-box{break-inside:avoid}
}
@media (max-width:900px){.kpis{grid-template-columns:repeat(2,1fr)}.sheet{padding:20px 16px}}
"""

        return_html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>费用票据核对报告 · {data["list"].get("name") or ""}</title>
<style>{css}</style></head><body>
<div class="sheet">
  <header class="rhead">
    <div class="brand"><svg viewBox="0 0 24 24"><path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 12h5M10 16h5"/></svg></div>
    <div class="htxt">
      <h1>费用票据核对报告</h1>
      <div class="meta">
        <span class="chip"><i>清单</i>{data["list"].get("name") or "未命名清单"}</span>
        <span class="chip"><i>数据目录</i><code>{data["base"]}</code></span>
        <span class="chip"><i>生成时间</i>{data["scanned_at"]}</span>
      </div>
    </div>
    <div class="score"><b>{s["coverage"]}%</b><span>票据覆盖率</span></div>
  </header>

  <section class="kpis">
    <div class="kpi k1"><span class="k-lab"><u></u>清单合计</span><b>¥{fmt(s["list_total"])}</b><span class="k-sub">共 {s["cell_count"]} 个费用项</span></div>
    <div class="kpi k2"><span class="k-lab"><u></u>有票据支持</span><b>¥{fmt(s["matched_total"])}</b><span class="k-sub">{s["ok_count"]} 项完全一致 · 覆盖率 {s["coverage"]}%</span></div>
    <div class="kpi k3"><span class="k-lab"><u></u>缺票金额</span><b>¥{fmt(s["missing_amount"])}</b><span class="k-sub">{s["missing_count"]} 项找不到对应票据</span></div>
    <div class="kpi k4"><span class="k-lab"><u></u>未入账票据</span><b>{s["unlinked_count"]} 笔</b><span class="k-sub">清单中没有对应金额 ¥{fmt(s["unlinked_amount"])}</span></div>
  </section>

  <section class="sec">
    <div class="shead"><span class="no">01</span><h2>按类别汇总</h2><span class="hint">每个科目的清单金额、票据覆盖与对账情况</span></div>
    <table class="grid">
      <thead><tr><th style="text-align:left">费用科目</th><th class="n">清单金额</th><th class="n">已入账票据</th>
      <th class="n">差额</th><th class="n">占清单比例</th><th class="n">票据张数</th><th>覆盖率</th>
      <th style="text-align:left">对账情况</th></tr></thead>
      <tbody>{sum_rows}{sum_foot}</tbody>
    </table>
  </section>

  <section class="sec">
    <div class="shead"><span class="no">02</span><h2>逐日对账</h2><span class="hint">金额单位：元　·　差额 = 票据 − 清单　·　* 见下方说明</span>
      <div class="legend"><span class="lg lg-ok">√ 金额一致</span><span class="lg lg-df">差额</span><span class="lg lg-ms">无票据</span></div>
    </div>
    <table class="grid">
      <thead><tr><th style="text-align:left">日期</th>{"".join(f"<th>{c}</th>" for c in cats)}
      <th class="n">清单小计</th><th class="n">票据小计</th><th class="n">差额</th></tr></thead>
      <tbody>{rows_html}</tbody>
    </table>
    <div class="tnote"><b>*</b> 表示这一格的金额是由其他科目的票据凑成的（比如用晚餐票抵午餐），总额虽然对得上，建议人工确认一下。</div>
  </section>

  <section class="sec">
    <div class="shead"><span class="no">03</span><h2>缺票明细</h2><span class="hint">清单里有金额、但没找到对应票据的项</span></div>
    <table class="grid" style="max-width:720px">
      <thead><tr><th style="text-align:left">日期</th><th>费用科目</th><th class="n">金额</th><th style="text-align:left">状态</th></tr></thead>
      <tbody>{miss_rows}</tbody>
    </table>
  </section>

  <section class="sec">
    <div class="shead"><span class="no">04</span><h2>未入账票据</h2><span class="hint">有票据、清单里没有对应金额的</span></div>
    <table class="grid">
      <thead><tr><th style="text-align:left">票据ID</th><th>日期</th><th>类型</th><th class="n">金额</th><th style="text-align:left">文件</th></tr></thead>
      <tbody>{unl_rows}</tbody>
    </table>
  </section>

  <div class="note-box">
    自动匹配规则：同日同额优先，其次 2–4 张票据组合等额；差额栏为「票据金额 − 清单金额」。可用软件内「手动关联 / 分摊改挂」修正后再导出。{cross_note}
  </div>
  <div class="rfoot"><span>费用核对工具 · 本地数据，仅保存在本机</span><span>清单：{data["list"].get("name") or ""}　·　{data["scanned_at"]}</span></div>
</div>
</body></html>"""
        try:
            export_dir = _export_dir()
            list_name = core._safe_file_name(data["list"].get("name") or "费用清单")
            with open(os.path.join(export_dir, f"{list_name}_核对报告.html"),
                      "w", encoding="utf-8") as f:
                f.write(return_html)
        except Exception:
            pass
        return return_html


def cat_status_text(c):
    """把一个科目的对账情况压成一句话，报告/导出共用。"""
    parts = []
    if c.get("ok"):
        parts.append(f'{c["ok"]} 天一致')
    if c.get("diff_days"):
        parts.append(f'{c["diff_days"]} 天差额')
    if c.get("missing"):
        parts.append(f'{c["missing"]} 天缺票')
    if c.get("adjust"):
        parts.append(f'{c["adjust"]} 天调整')
    return "、".join(parts) or "—"


def _export_dir():
    ws = core.list_workspace()
    d = os.path.join(ws, "导出")
    os.makedirs(d, exist_ok=True)
    return d


def _save_export(data, ext, blob):
    fname = f"{core._safe_file_name(data['list'].get('name') or '费用清单')}_核对报告_{time.strftime('%Y%m%d')}.{ext}"
    try:
        with open(os.path.join(_export_dir(), fname), "wb") as f:
            f.write(blob)
    except Exception:
        log(traceback.format_exc())
    return fname


def _xlsx_bytes(data):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    a = data["analysis"]
    s = a["summary"]
    cs = core.category_summary(data)
    wb = Workbook()
    thin = Side(style="thin", color="DDE3EC")
    BD = Border(left=thin, right=thin, top=thin, bottom=thin)
    HEAD = PatternFill("solid", fgColor="0F766E")
    FOOT = PatternFill("solid", fgColor="F1F5F9")
    OKF = PatternFill("solid", fgColor="F0FDF4")
    DFF = PatternFill("solid", fgColor="FFFBEB")
    MSF = PatternFill("solid", fgColor="FEF2F2")
    CENTER = Alignment(horizontal="center", vertical="center")
    MONEY = "#,##0.00"

    def title(ws, text):
        ws["A1"] = text
        ws["A1"].font = Font(size=15, bold=True, color="1A2433")
        ws["A2"] = f"清单：{data['list'].get('name') or ''}"
        ws["A3"] = f"数据目录：{data['base']}　·　生成时间：{data['scanned_at']}"
        ws["A2"].font = Font(size=9, color="6B7A90")
        ws["A3"].font = Font(size=9, color="6B7A90")

    def head(ws, row, values):
        for i, v in enumerate(values, 1):
            c = ws.cell(row=row, column=i, value=v)
            c.font = Font(bold=True, color="FFFFFF", size=10)
            c.fill = HEAD
            c.alignment = CENTER
            c.border = BD

    def widths(ws, ws_widths):
        for i, w in enumerate(ws_widths, 1):
            ws.column_dimensions[chr(64 + i) if i <= 26 else "A"].width = w

    # ---------------- 表1 按类别汇总
    ws = wb.active
    ws.title = "按类别汇总"
    title(ws, "费用清单 · 票据核对报告")
    ws["A5"] = f"清单合计 {s['list_total']:,.2f}　已入账 {s['matched_total']:,.2f}　覆盖率 {s['coverage']}%　" \
               f"缺票 {s['missing_count']} 项 {s['missing_amount']:,.2f}　未入账 {s['unlinked_count']} 笔 {s['unlinked_amount']:,.2f}"
    ws["A5"].font = Font(size=10, bold=True, color="0F766E")
    head(ws, 7, ["费用科目", "清单金额", "已入账票据", "差额", "占清单比例", "票据张数", "覆盖率", "对账情况"])
    r = 8
    for c in cs:
        ratio = (c["listed"] / s["list_total"] * 100) if s["list_total"] else 0
        vals = [c["cat"], c["listed"], c["matched"], c["diff"], ratio / 100, c["count"], c["coverage"] / 100, cat_status_text(c)]
        for i, v in enumerate(vals, 1):
            cell = ws.cell(row=r, column=i, value=v)
            cell.border = BD
            cell.alignment = CENTER if i != 8 else Alignment(horizontal="left", vertical="center")
            if i in (2, 3, 4):
                cell.number_format = MONEY
            if i in (5, 7):
                cell.number_format = "0.0%"
            if i == 4:
                cell.fill = OKF if abs(c["diff"]) < 0.005 else DFF
        r += 1
    foot = ["合计", s["list_total"], s["matched_total"], s["matched_total"] - s["list_total"], 1, s["receipt_count"],
            s["coverage"] / 100, f"缺票 {s['missing_count']} 项 / 未入账 {s['unlinked_count']} 笔"]
    for i, v in enumerate(foot, 1):
        cell = ws.cell(row=r, column=i, value=v)
        cell.font = Font(bold=True)
        cell.fill = FOOT
        cell.border = BD
        cell.alignment = CENTER
        if i in (2, 3, 4):
            cell.number_format = MONEY
        if i in (5, 7):
            cell.number_format = "0.0%"
    widths(ws, [16, 15, 16, 13, 12, 10, 10, 30])
    ws.freeze_panes = "A8"

    # ---------------- 表2 逐日对账
    ws2 = wb.create_sheet("逐日对账")
    title(ws2, "费用清单 · 逐日对账")
    cols = ["日期"] + list(core.CATS) + ["清单小计", "票据小计", "差额", "备注"]
    head(ws2, 5, cols)
    r = 6
    for d in a["dates"]:
        ws2.cell(row=r, column=1, value=core.date_label(d["date"])).border = BD
        for j, cat in enumerate(core.CATS, 2):
            c = a["cells"].get(f"{d['date']}|{cat}")
            cell = ws2.cell(row=r, column=j)
            cell.border = BD
            cell.alignment = CENTER
            if not c or c["status"] == "empty":
                cell.value = "—"
                cell.font = Font(color="C3CCD8")
            else:
                cell.value = c["listed"]
                cell.number_format = MONEY
                if c["status"] == "ok":
                    cell.fill = OKF
                elif c["status"] == "diff":
                    cell.fill = DFF
                elif c["status"] == "missing":
                    cell.fill = MSF
                    cell.comment = None
        n = len(core.CATS) + 2
        for k, v in enumerate([d["listed_total"], d["matched_total"], d["diff"]], n):
            cell = ws2.cell(row=r, column=k, value=v)
            cell.number_format = MONEY
            cell.border = BD
            cell.alignment = CENTER
        note = ws2.cell(row=r, column=n + 3, value=d.get("note") or "")
        note.border = BD
        r += 1
    tot = ["合计"] + [next((x["listed"] for x in cs if x["cat"] == cat), 0) for cat in core.CATS] + \
          [s["list_total"], s["matched_total"], s["matched_total"] - s["list_total"], ""]
    for i, v in enumerate(tot, 1):
        cell = ws2.cell(row=r, column=i, value=v)
        cell.font = Font(bold=True)
        cell.fill = FOOT
        cell.border = BD
        cell.alignment = CENTER
        if 2 <= i <= n:
            cell.number_format = MONEY
    widths(ws2, [20] + [11] * len(core.CATS) + [13, 13, 11, 34])
    ws2.freeze_panes = "B6"

    # ---------------- 表3 缺票明细
    ws3 = wb.create_sheet("缺票明细")
    title(ws3, "缺票明细（清单有金额、未找到对应票据）")
    head(ws3, 5, ["日期", "费用科目", "金额", "说明"])
    r = 6
    for m in a["missing"]:
        vals = [core.date_label(m["date"]), m["cat"], m["amount"], "未找到对应票据"]
        for i, v in enumerate(vals, 1):
            cell = ws3.cell(row=r, column=i, value=v)
            cell.border = BD
            cell.alignment = CENTER if i != 4 else Alignment(horizontal="left", vertical="center")
            if i == 3:
                cell.number_format = MONEY
                cell.fill = MSF
        r += 1
    if r == 6:
        ws3.cell(row=6, column=1, value="无").font = Font(color="6B7A90")
    widths(ws3, [20, 14, 14, 30])

    # ---------------- 表4 未入账票据
    ws4 = wb.create_sheet("未入账票据")
    title(ws4, "未入账票据（有票据、清单中没有对应金额）")
    head(ws4, 5, ["票据ID", "日期", "类型", "单位", "金额", "文件"])
    r = 6
    for rid in a["unlinked"]:
        rec = next((x for x in data["receipts"] if x["id"] == rid), None)
        if not rec:
            continue
        vals = [rid, rec.get("date") or "", rec.get("doc_type") or "", rec.get("vendor") or "",
                rec.get("amount") or 0, "；".join(rec.get("files") or [rec.get("rel") or ""])]
        for i, v in enumerate(vals, 1):
            cell = ws4.cell(row=r, column=i, value=v)
            cell.border = BD
            cell.alignment = CENTER if i != 6 else Alignment(horizontal="left", vertical="center")
            if i == 5:
                cell.number_format = MONEY
        r += 1
    if r == 6:
        ws4.cell(row=6, column=1, value="无").font = Font(color="6B7A90")
    widths(ws4, [10, 12, 10, 26, 13, 60])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _pdf_bytes(data):
    """A4 横向核对报告：留白更松、字号更大，按区块分页。"""
    a = data["analysis"]
    s = a["summary"]
    cs = core.category_summary(data)
    W, H, M = 842, 595, 44
    CW = W - 2 * M
    font_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    reg_file = os.path.join(font_dir, "msyh.ttc")
    bold_file = os.path.join(font_dir, "msyhbd.ttc")
    if not os.path.exists(reg_file):
        reg_file = os.path.join(font_dir, "simhei.ttf")
    if not os.path.exists(bold_file):
        bold_file = reg_file if os.path.exists(reg_file) else None
    reg_file = reg_file if os.path.exists(reg_file) else None
    REG = pymupdf.Font(fontfile=reg_file) if reg_file else None
    BOLD = pymupdf.Font(fontfile=bold_file) if bold_file else None
    doc = pymupdf.open()
    st = {"p": None, "y": 0}
    ink = (0.10, 0.14, 0.20)
    gray = (0.44, 0.50, 0.58)
    line = (0.88, 0.91, 0.95)
    zebra = (0.985, 0.989, 0.994)
    brand = (0.06, 0.46, 0.42)

    def tw(t, size, bold=False):
        f = BOLD if (bold and BOLD) else REG
        if f:
            return f.text_length(str(t), size)
        try:
            return pymupdf.get_text_length(str(t), fontname="china-s", fontsize=size)
        except Exception:
            return sum(size if ord(ch) > 127 else size * 0.56 for ch in str(t))

    def clip(t, size, maxw):
        t = str(t if t is not None else "")
        if tw(t, size) <= maxw:
            return t
        while t and tw(t + "…", size) > maxw:
            t = t[:-1]
        return t + "…"

    def new_page(running=False):
        p = doc.new_page(width=W, height=H)
        if reg_file:
            p.insert_font(fontname="R", fontfile=reg_file)
            p.insert_font(fontname="B", fontfile=bold_file or reg_file)
            st["fn"], st["fnb"] = "R", "B"
        else:
            st["fn"], st["fnb"] = "china-s", "china-s"
        st["p"] = p
        st["y"] = M
        if running:
            p.insert_text((M, M - 14), "费用票据核对报告 · 续", fontname=st["fn"], fontsize=7.6, color=gray)
            p.draw_line((M, M - 8), (W - M, M - 8), color=line, width=0.5)
            st["y"] = M + 4

    def txt(x, y, t, size=8.6, color=ink, bold=False):
        st["p"].insert_text((x, y), str(t), fontname=st["fnb"] if bold else st["fn"],
                            fontsize=size, color=color)

    def heading(no, title, hint=""):
        if st["y"] + 62 > H - 34:
            new_page(running=True)
        st["y"] += 20
        y0 = st["y"]
        st["p"].draw_rect(pymupdf.Rect(M, st["y"], M + 3.2, st["y"] + 14), color=None, fill=brand)
        txt(M + 10, st["y"] + 11.4, f"{no}　{title}", 11.4, bold=True)
        if hint:
            txt(M + 10 + tw(f"{no}　{title}", 11.4, True) + 10, st["y"] + 11.2, hint, 7.8, gray)
        st["y"] += 22
        return y0

    def legend(y0):
        """右上角图例：和软件界面的三个色块保持一致。"""
        items = [("√ 金额一致", (0.04, 0.48, 0.35), (0.93, 0.98, 0.95)),
                 ("差额", (0.64, 0.35, 0.02), (1.0, 0.97, 0.89)),
                 ("无票据", (0.63, 0.16, 0.13), (0.99, 0.93, 0.91))]
        size, pad, gap, h = 7.8, 9, 7, 15
        widths = [tw(t, size, True) + 2 * pad for t, _, _ in items]
        x = W - M - (sum(widths) + gap * (len(items) - 1))
        for (t, fg, bg), w in zip(items, widths):
            y = y0 + 0.5
            r = h / 2
            pg = st["p"]
            pg.draw_rect(pymupdf.Rect(x + r, y, x + w - r, y + h), color=None, fill=bg, width=0)
            pg.draw_circle((x + r, y + r), r, color=None, fill=bg, width=0)
            pg.draw_circle((x + w - r, y + r), r, color=None, fill=bg, width=0)
            txt(x + w / 2 - tw(t, size, True) / 2, y + h * 0.7, t, size, fg, bold=True)
            x += w + gap

    def table(cols, rows, aligns, headers, size=8.2, row_h=19, head_h=21, width=None):
        total = sum(cols)
        tw_all = width or CW
        wid = [c / total * tw_all for c in cols]
        xs = [M]
        for w in wid:
            xs.append(xs[-1] + w)

        def draw_head():
            pg = st["p"]
            y = st["y"]
            pg.draw_rect(pymupdf.Rect(M, y, M + tw_all, y + head_h), color=line, fill=(0.966, 0.975, 0.982), width=0.5)
            for i, h in enumerate(headers):
                if i:
                    pg.draw_line((xs[i], y), (xs[i], y + head_h), color=line, width=0.3)
                ht = clip(h, size, wid[i] - 10)
                txt(xs[i] + wid[i] / 2 - tw(ht, size, True) / 2, y + head_h * 0.7,
                    ht, size, (0.25, 0.31, 0.39), bold=True)
            st["y"] += head_h

        draw_head()
        for ri, row in enumerate(rows):
            if st["y"] + row_h > H - 36:
                new_page(running=True)
                draw_head()
            pg = st["p"]
            y = st["y"]
            is_tot = str(row[0] if not isinstance(row[0], tuple) else row[0][0]).startswith("合计")
            fill = (0.955, 0.976, 0.972) if is_tot else (zebra if ri % 2 else None)
            pg.draw_rect(pymupdf.Rect(M, y, M + tw_all, y + row_h), color=line, fill=fill, width=0.4)
            for i, cell in enumerate(row):
                if i:
                    pg.draw_line((xs[i], y), (xs[i], y + row_h), color=line, width=0.3)
                color = ink
                bold = is_tot
                if isinstance(cell, tuple):
                    if len(cell) == 2:
                        cell, color = cell
                    else:
                        cell, color, bold = cell
                t = clip(cell, size, wid[i] - 12)
                if aligns[i] == "l":
                    x = xs[i] + 6
                elif aligns[i] == "r":
                    x = xs[i] + wid[i] - 6 - tw(t, size, bold)
                else:
                    x = xs[i] + wid[i] / 2 - tw(t, size, bold) / 2
                txt(x, y + row_h * 0.69, t, size, color, bold)
            st["y"] += row_h
        st["y"] += 10

    def money_txt(v):
        return f"{float(v or 0):,.2f}"

    # ---------------- 标题区
    new_page()
    st["p"].draw_rect(pymupdf.Rect(M, M + 1, M + 4, M + 21), color=None, fill=brand)
    txt(M + 14, M + 19, "费用票据核对报告", 22, bold=True)
    txt(M + 14, M + 38, f"清单：{data['list'].get('name') or ''}　·　生成时间：{data['scanned_at']}", 9.2, gray)
    txt(M + 14, M + 52, f"数据目录：{data['base']}", 9.2, gray)
    st["y"] = M + 70

    # ---------------- 概览卡
    kpis = [("清单合计", f"¥{money_txt(s['list_total'])}", f"共 {s['cell_count']} 个费用项", ink),
            ("有票据支持", f"¥{money_txt(s['matched_total'])}", f"{s['ok_count']} 项完全一致 · 覆盖率 {s['coverage']}%", (0.05, 0.48, 0.34)),
            ("缺票金额", f"¥{money_txt(s['missing_amount'])}", f"{s['missing_count']} 项找不到对应票据", (0.66, 0.36, 0.04)),
            ("未入账票据", f"{s['unlinked_count']} 笔", f"清单里没有对应金额 ¥{money_txt(s['unlinked_amount'])}", (0.62, 0.19, 0.16))]
    gap = 10
    bw = (CW - 3 * gap) / 4
    for i, (label, val, sub, color) in enumerate(kpis):
        x = M + i * (bw + gap)
        st["p"].draw_rect(pymupdf.Rect(x, st["y"], x + bw, st["y"] + 58), color=line, fill=(0.988, 0.991, 0.996), width=0.5)
        st["p"].draw_rect(pymupdf.Rect(x, st["y"], x + 3, st["y"] + 58), color=None, fill=color)
        txt(x + 13, st["y"] + 17, label, 8.8, gray)
        txt(x + 13, st["y"] + 38, val, 15.5, color, bold=True)
        txt(x + 13, st["y"] + 50, clip(sub, 7.9, bw - 24), 7.9, gray)
    st["y"] += 72

    # ---------------- 一、按类别汇总
    heading("一", "按类别汇总", "每个科目的清单金额、票据覆盖与对账情况")
    headers = ["费用科目", "清单金额", "已入账票据", "差额", "占清单比例", "票据张数", "覆盖率", "对账情况"]
    rows = []
    for c in cs:
        ratio = (c["listed"] / s["list_total"] * 100) if s["list_total"] else 0
        rows.append([c["cat"], money_txt(c["listed"]), money_txt(c["matched"]),
                     (money_txt(c["diff"]), ink if abs(c["diff"]) < 0.005 else (0.66, 0.36, 0.04)),
                     f"{ratio:.1f}%", str(c["count"]), f"{c['coverage']}%", cat_status_text(c)])
    rows.append(["合计", money_txt(s["list_total"]), money_txt(s["matched_total"]),
                 money_txt(s["matched_total"] - s["list_total"]), "100.0%", str(s["receipt_count"]),
                 f"{s['coverage']}%", f"缺票 {s['missing_count']} 项 / 未入账 {s['unlinked_count']} 笔"])
    table([13, 12, 13, 12, 11, 9, 9, 26], rows, ["c"] * 8, headers, size=9.4, row_h=24, head_h=24)

    # ---------------- 二、逐日对账
    if st["y"] + 150 > H - 36:
        new_page(running=True)
    heading("二", "逐日对账", "金额单位：元　·　* 用其他科目的票据凑成，总额对得上，建议复核")
    legend(st["y"] - 22)
    headers = ["日期"] + list(core.CATS) + ["清单小计", "票据小计", "差额"]
    rows = []
    for d in a["dates"]:
        row = [core.date_label(d["date"])]
        for cat in core.CATS:
            c = a["cells"].get(f"{d['date']}|{cat}")
            if not c or c["status"] == "empty":
                row.append("")
            elif c["status"] == "ok":
                row.append((money_txt(c["listed"]) + ("*" if c.get("cross") else ""), (0.04, 0.48, 0.35)))
            elif c["status"] == "diff":
                row.append((money_txt(c["listed"]), (0.66, 0.36, 0.04)))
            else:
                row.append((money_txt(c["listed"]), (0.68, 0.17, 0.14)))
        dcol = {"ok": (0.04, 0.48, 0.35), "diff": (0.66, 0.36, 0.04),
                "missing": (0.68, 0.17, 0.14)}.get(d.get("status"), ink)
        row += [money_txt(d["listed_total"]), money_txt(d["matched_total"]),
                (money_txt(d["diff"]), dcol if abs(d["diff"]) >= 0.005 else (0.04, 0.48, 0.35))]
        rows.append(row)
    rows.append(["合计"] + [money_txt(next((x["listed"] for x in cs if x["cat"] == cat), 0)) for cat in core.CATS] +
                [money_txt(s["list_total"]), money_txt(s["matched_total"]), money_txt(s["matched_total"] - s["list_total"])])
    table([12] + [8.2] * len(core.CATS) + [10.4, 10.4, 9.8], rows,
          ["c"] * (len(core.CATS) + 4), headers, size=8.8, row_h=20, head_h=21)
    st["y"] += 4
    if st["y"] + 24 < H - 34:
        note = "* 表示这一格的金额由其他科目的票据凑成（比如用晚餐票抵午餐），总额虽然对得上，建议人工确认一下。"
        txt(M + 2, st["y"] + 8, note, 7.6, (0.44, 0.50, 0.58))
        st["y"] += 16

    # ---------------- 三、缺票明细
    if st["y"] + 300 > H - 36:
        new_page(running=True)
    heading("三", "缺票明细", "清单里有金额、但没找到对应票据的项")
    headers = ["日期", "费用科目", "金额"]
    rows = [[core.date_label(m["date"]), m["cat"], money_txt(m["amount"])] for m in a["missing"]] or [["无", "", ""]]
    table([17, 18, 14], rows, ["c"] * 3, headers, size=9.4, row_h=22, width=440)

    # ---------------- 四、未入账票据
    heading("四", "未入账票据", "有票据、清单里没有对应金额的")
    headers = ["票据ID", "日期", "类型", "金额", "文件"]
    rows = []
    for rid in a["unlinked"]:
        rec = next((x for x in data["receipts"] if x["id"] == rid), None)
        if rec:
            rows.append([rid, rec.get("date") or "", rec.get("doc_type") or "",
                         money_txt(rec.get("amount")), "；".join(rec.get("files") or [rec.get("rel") or ""])])
    table([10, 12, 10, 12, 56], rows or [["无", "", "", "", ""]], ["c"] * 5, headers, size=9.2, row_h=22)

    # ---------------- 说明 & 页脚
    cross_note = "　·　带 * 的格子含非本类票据（如个人转账）凑成，金额虽对得上，建议人工确认。" \
        if any(c.get("cross") for c in a["cells"].values() if c) else ""
    note = ("自动匹配规则：同日同额优先，其次 2–4 张票据组合等额；差额栏为「票据金额 − 清单金额」。" + cross_note)
    if st["y"] + 26 > H - 34:
        new_page(running=True)
    st["y"] += 8
    st["p"].draw_rect(pymupdf.Rect(M, st["y"], W - M, st["y"] + 26), color=line, fill=(0.984, 0.988, 0.994), width=0.4)
    txt(M + 10, st["y"] + 17, clip(note, 8.4, CW - 20), 8.4, gray)

    total_pages = doc.page_count
    for i, page in enumerate(doc):
        page.insert_text((M, H - 20),
                         f"费用核对工具 · {data['list'].get('name') or ''} · 第 {i + 1} / {total_pages} 页",
                         fontname="R" if reg_file else "china-s", fontsize=8.0, color=(0.58, 0.63, 0.70))
    try:
        doc.subset_fonts()
    except Exception:
        pass
    return doc.tobytes()


def already_running():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8765/health", timeout=2) as r:
            return json.loads(r.read().decode("utf-8")).get("ok") is True
    except Exception:
        return False


def main():
    try:
        if sys.stdout:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    core.ensure_runtime()
    if already_running():
        log("费用核对工具已经在运行，直接打开浏览器。")
        webbrowser.open("http://127.0.0.1:8765")
        return
    data = get_data()
    log(f"费用核对工具已启动：{data['base']}  浏览器地址 http://127.0.0.1:8765")
    if not os.environ.get("FEECHECK_NO_BROWSE"):
        threading.Timer(1.2, lambda: webbrowser.open("http://127.0.0.1:8765")).start()
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    except OSError as e:
        log(f"启动失败：端口 8765 被占用，或没有权限。{e}")
        notify("费用核对工具启动失败",
               f"端口 8765 被占用，或没有权限。\n{e}\n\n常见原因：另一份核对工具（或旧的 black 窗口）还在运行。"
               f"可以先运行「关闭核对工具.bat」再重新打开。", 0x30)
        try:
            if sys.stdin is not None and sys.stdin.isatty():
                input("按 Enter 退出...")
        except Exception:
            pass
        return
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

