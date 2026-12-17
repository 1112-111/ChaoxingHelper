#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
智能搜题模块 —— smart_solver.py
================================================================
配套 chaoxing_homework.py 使用，提供以下能力：

1. 题干文本归一化与相似度匹配（用于把页面题目和本地题库 answers.json 对上号）。
2. 学习通页面复制文本解析（parse_questions_from_text，把整页文本拆成题干）。
3. 网页搜索（必应 / 搜狗 / 360，纯标准库实现，无需额外依赖）。
4. 大模型问答（OpenAI 兼容协议：DeepSeek、通义千问、硅基流动、Kimi、
   智谱、OpenAI、Ollama 本地模型或任意自定义 base_url）。
5. 答案缓存（solved_cache.json，同一道题只搜一次）。

仅依赖 Python 标准库。作者：WorkBuddy，2026-12-17。
"""
from __future__ import annotations

import difflib
import gzip
import html as _html
import json
import os
import re
import socket
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

# 路径适配：源码运行=脚本目录；打包后=%APPDATA%/ChaoxingHelper（见 app_paths.py）
try:
    from app_paths import data_dir as _data_dir
    BASE_DIR = _data_dir()
except Exception:  # 单独拷贝本文件使用时的兜底
    BASE_DIR = Path(__file__).resolve().parent
try:
    BASE_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"
DEFAULT_CACHE_PATH = BASE_DIR / "solved_cache.json"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")

# --------------------------------------------------------------------------
# 默认配置
# --------------------------------------------------------------------------
DEFAULT_CONFIG = {
    "llm": {
        "provider": "auto",      # auto | deepseek | dashscope | siliconflow | moonshot | zhipu | openai | custom | ollama | none
        "api_key": "",           # 也可用环境变量（见 PRESETS）
        "base_url": "",          # provider=custom 时必填；其余可留空使用预设
        "model": "",             # 留空使用预设模型
        "timeout": 60,
        "temperature": 0.3,
        "max_tokens": 900,
    },
    "search": {
        "enabled": True,         # 是否允许网页搜索
        "timeout": 10,
        "max_results": 6,
        "use_as_context": True,  # 调用大模型时是否把搜索摘要作为参考资料
    },
    "cache": {
        "enabled": False,
        "path": "solved_cache.json",
    },
}

# 各 LLM 厂商预设（均为 OpenAI 兼容的 /chat/completions 接口）
PRESETS = {
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "env": "DEEPSEEK_API_KEY",
        "label": "DeepSeek 开放平台",
    },
    "dashscope": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "env": "DASHSCOPE_API_KEY",
        "label": "阿里云百炼（通义千问）",
    },
    "siliconflow": {
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen2.5-7B-Instruct",
        "env": "SILICONFLOW_API_KEY",
        "label": "硅基流动",
    },
    "moonshot": {
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
        "env": "MOONSHOT_API_KEY",
        "label": "月之暗面 Kimi",
    },
    "zhipu": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
        "env": "ZHIPUAI_API_KEY",
        "label": "智谱 AI",
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "env": "OPENAI_API_KEY",
        "label": "OpenAI",
    },
    "ollama": {
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:7b",
        "env": None,
        "label": "Ollama 本地模型",
    },
}
ENV_AUTO_ORDER = ["deepseek", "dashscope", "siliconflow", "moonshot", "zhipu", "openai"]

# 常见题型词（题干开头或学习通题型标签）
TYPE_WORDS = ("简答题|简答|论述题|论述|名词解释|计算题|计算|分析题|分析|综合题|综合|"
              "单选题|单选|多选题|多选|判断题|判断|填空题|填空|问答题|问答")
EDITOR_JUNK_LINES = ("段落格式", "字体", "字号")


class SolverError(RuntimeError):
    """智能搜题失败（没有可用通道、网络异常、模型报错等）。"""


# --------------------------------------------------------------------------
# 配置读写
# --------------------------------------------------------------------------
def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path=None) -> dict:
    p = Path(path) if path else DEFAULT_CONFIG_PATH
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if p.exists():
        try:
            user_cfg = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(user_cfg, dict):
                cfg = _deep_merge(cfg, user_cfg)
        except Exception as exc:
            raise SolverError("配置文件解析失败 %s: %s" % (p, exc))
    return cfg


def save_config(cfg: dict, path=None) -> Path:
    p = Path(path) if path else DEFAULT_CONFIG_PATH
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


# --------------------------------------------------------------------------
# 文本归一化 / 清洗 / 匹配
# --------------------------------------------------------------------------
def normalize_text(text: str) -> str:
    """用于相似度比较：全半角统一、转小写、只保留字母数字与汉字。"""
    t = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(ch for ch in t if ch.isalnum())


def clean_question_text(text: str, strip_prefix: bool = True) -> str:
    """把从剪贴板/OCR 得到的题干文本清洗成一行自然文本。

    - 去掉零宽字符、换行、制表符；
    - 去掉 OCR 在中文字符之间插入的多余空格（保留英文/数字之间的空格）；
    - strip_prefix=True 时去掉开头的题号（如 “1.”）与题型标签（如 “简答”）。
    """
    t = (text or "").replace("\ufffc", "").replace("\u200b", "").replace("\u2060", "")
    t = re.sub(r"[\t\r\n]+", " ", t)
    # OCR 常把 “简 答 请 简 述” 识别成带空格的形式：去掉紧邻汉字的空格
    t = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fffA-Za-z0-9])", "", t)
    t = re.sub(r"(?<=[A-Za-z0-9])\s+(?=[\u4e00-\u9fff])", "", t)
    t = re.sub(r"\s+([,，。.；;：:！!？?、）)])", r"\1", t)
    t = re.sub(r"\s+", " ", t).strip()
    if strip_prefix:
        t = re.sub(r"^第?\s*\d{1,2}\s*题?\s*[.．、,，:：)）]\s*", "", t)
        t = re.sub(r"^[\(（【\[]\s*(?:%s)\s*[\)）】\]]\s*[:：]?\s*" % TYPE_WORDS, "", t)
        t = re.sub(r"^(?:%s)\s*[:：]?\s*" % TYPE_WORDS, "", t)
        # 去掉粘贴/OCR 末尾带上的下一节标题（如 “一. 简答题（100分）”）与纯数字题号串
        t = re.sub(r"\s*[一二三四五六七八九十]\s*[.．、]\s*(?:%s)题?\s*[（(][^）)]*[）)].*$" % TYPE_WORDS, "", t)
        t = re.sub(r"\s*\d{5,}\s*$", "", t)
        t = t.strip()
    return t


def clean_ocr_stem(raw: str) -> str:
    """清洗 OCR 识别出的题干：丢弃工具栏行，从题号处截取，再去掉题号/题型。"""
    lines = []
    for ln in (raw or "").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        compact = re.sub(r"\s+", "", ln)
        if any(k in compact for k in EDITOR_JUNK_LINES):
            continue
        lines.append(ln)
    text = " ".join(lines)
    m = re.search(r"(?:^|\s)(\d{1,2})\s*[.．、,，:：)）]\s*(?=(?:%s)|[\u4e00-\u9fffA-Za-z])"
                  % TYPE_WORDS, text)
    if m:
        text = text[m.start():].strip()
    return clean_question_text(text)


def make_search_query(question: str) -> str:
    """把题干压缩成适合搜索引擎的查询词：去掉“请简述/什么是”等引导语。"""
    q = clean_question_text(question)
    q = re.sub(r"^(?:请)?(?:简述|简要说明|简要叙述|简要介绍|简要回答|试述|论述|叙述|说明|"
               r"写出|列举|回答|解释|介绍|分析|比较|什么是|什么叫)+", "", q)
    q = q.strip("？?。.！!：: ")
    if len(q) < 4:
        q = clean_question_text(question)
    return q[:80]


def parse_questions_from_text(text: str) -> dict:
    """从学习通作答页“全选复制”的文本里解析出各题题干。

    返回 {题号: {"text": 题干, "qtype": 题型}}。解析规则：
    - 行首形如 “1.” / “1、” / “1．” 的行视为一道新题的开始；
    - 随后各行并入当前题干，直到遇到 UEditor 工具栏文字（段落格式/字体/字号）
      或下一道题的题号。工具栏之后的内容（编辑器里的答案）会被忽略。
    """
    t = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    t = t.replace("\u00a0", " ").replace("\u2060", "").replace("\ufffc", "")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in t.split("\n")]
    lines = [ln for ln in lines if ln]

    num_re = re.compile(r"^(\d{1,2})\s*[.．、,，:：)）]\s*(.*)$")
    # 题型大标题，如 “一. 单选题（共12题，70.5分）”“二. 填空题（共2题，11.8分）”
    section_re = re.compile(r"^[一二三四五六七八九十]+\s*[.．、]\s*\S*题")
    buckets: dict[int, list[str]] = {}
    cur = None
    started = False   # 进入题型大标题后才开始认题号，避免把页面标题（如 “7.电机”）当成第 7 题
    for ln in lines:
        if section_re.match(ln):
            started = True
            cur = None
            continue
        if not started:
            continue
        m = num_re.match(ln)
        if m:
            n = int(m.group(1))
            rest = m.group(2).strip()
            # 题号范围限定 1~99，且同一题号只认首次出现
            if 1 <= n <= 99 and n not in buckets:
                buckets[n] = [rest] if rest else []
                cur = n
                continue
        if cur is None:
            continue
        if (ln in EDITOR_JUNK_LINES or ln.startswith("段落格式")
                or ln.startswith("字体") or ln.startswith("字号")):
            cur = None
            continue
        # 底部纯数字题号串（如 123456789101112）停止收集当前题
        if re.fullmatch(r"\d{5,}", ln):
            cur = None
            continue
        buckets[cur].append(ln)

    out = {}
    for n in sorted(buckets):
        raw_lines = buckets[n]
        if not raw_lines:
            continue
        first = raw_lines[0]
        qtype = ""
        m = re.match(r"^[\(（【\[]?\s*(%s)\s*[\)）】\]]?\s*[:：]?\s*(.*)$" % TYPE_WORDS, first)
        if m:
            qtype = m.group(1)
            first_rest = m.group(2).strip()
            body = " ".join(([first_rest] if first_rest else []) + raw_lines[1:]).strip()
        else:
            body = " ".join(raw_lines).strip()
        if not body:
            continue
        kind = _qtype_kind(qtype)

        options = {}
        if kind in ("single", "multi", "judge"):
            # 选项在剪贴板文本中通常是 “A” 单独一行、下一行是选项内容
            stem_lines, cur = [], None
            for ln in raw_lines:
                s = ln.strip()
                if not s:
                    continue
                if s == first and m:
                    if first_rest:
                        s = first_rest
                    else:
                        continue
                if re.fullmatch(r"[A-H][\.．、:：]?", s):
                    cur = s[0]
                    options.setdefault(cur, "")
                    continue
                m2 = re.match(r"^([A-H])[\.．、:：]\s*(.+)$", s)
                if m2 and cur is None and not stem_lines:
                    cur = m2.group(1)
                    options[cur] = m2.group(2).strip()
                    continue
                if cur is not None:
                    options[cur] = (options[cur] + " " + s).strip()
                else:
                    stem_lines.append(s)
            body = " ".join(stem_lines).strip()
            options = {k: re.sub(r"\s+", " ", v).strip() for k, v in options.items() if v.strip()}
            if len(options) < 2:
                options = {}
        body = re.sub(r"\s+", " ", body).strip()
        if len(body) < 3 and not options:
            continue
        out[n] = {"text": body, "qtype": qtype or "简答", "options": options}
    return out


def match_bank(bank_questions, stem: str, threshold: float = 0.82):
    """用题干在题库里找最相似的题目；找不到返回 None。

    返回 {"item": 题库条目, "score": 相似度 0~1}。先比归一化后的文本，
    完全相同直接 1.0；否则用 difflib 相似度 + 包含关系取较大值。
    """
    target = normalize_text(clean_question_text(stem))
    if not target:
        return None
    best, best_score = None, 0.0
    for q in bank_questions:
        cand = normalize_text(q.get("question") or "")
        if not cand:
            continue
        if target == cand:
            return {"item": q, "score": 1.0}
        score = difflib.SequenceMatcher(None, target, cand).ratio()
        if target in cand or cand in target:
            ratio = min(len(target), len(cand)) / max(len(target), len(cand))
            score = max(score, ratio)
        if score > best_score:
            best, best_score = q, score
    if best is not None and best_score >= threshold:
        return {"item": best, "score": round(best_score, 3)}
    return None


# --------------------------------------------------------------------------
# 答案缓存
# --------------------------------------------------------------------------
class AnswerCache:
    """已搜到答案的缓存（solved_cache.json），键为归一化后的题干。"""

    def __init__(self, path=None, enabled: bool = True):
        self.enabled = enabled
        self.path = Path(path) if path else DEFAULT_CACHE_PATH
        self.items: dict[str, dict] = {}
        if self.enabled and self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data.get("items"), dict):
                    self.items = data["items"]
            except Exception:
                self.items = {}

    @staticmethod
    def key_of(question: str) -> str:
        return normalize_text(clean_question_text(question))

    def get(self, question: str):
        if not self.enabled:
            return None
        rec = self.items.get(self.key_of(question))
        if rec and rec.get("answer"):
            return rec
        return None

    def put(self, question: str, record: dict) -> None:
        if not self.enabled:
            return
        key = self.key_of(question)
        if not key:
            return
        self.items[key] = record
        try:
            self.path.write_text(
                json.dumps({"version": 1, "updated_at": datetime.now().isoformat(timespec="seconds"),
                            "items": self.items}, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception:
            pass

    def __len__(self):
        return len(self.items)


# --------------------------------------------------------------------------
# HTTP 与网页搜索
# --------------------------------------------------------------------------
def _http_get(url: str, timeout: float = 10.0) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Encoding": "gzip",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
        return data.decode("utf-8", "replace")


def _strip_html(fragment: str) -> str:
    s = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", fragment or "")
    # 行内高亮标签直接去掉，避免把 “嵌入<em>式</em>系统” 拆成带空格的形式
    s = re.sub(r"</?(?:em|strong|b|i|span|font|mark|u|small|big|sup|sub|wbr)[^>]*>", "", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = _html.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+([,，。.；;：:！!？?、）)])", r"\1", s)
    return s


def _parse_bing(html_text: str):
    out = []
    for block in re.findall(r'<li class="b_algo"[\s\S]*?</li>', html_text):
        tm = re.search(r"<h2[^>]*>([\s\S]*?)</h2>", block)
        if not tm:
            continue
        title = _strip_html(tm.group(1))
        um = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"', block)
        url = _html.unescape(um.group(1)) if um else ""
        ps = re.findall(r"<p[^>]*>([\s\S]*?)</p>", block)
        snippet = " ".join(_strip_html(p) for p in ps)
        snippet = re.sub(r"(阅读更多|网页快照|百度快照)$", "", snippet).strip()
        if title and len(snippet) >= 10:
            out.append({"title": title, "snippet": snippet[:280], "url": url, "engine": "bing"})
    return out


def _parse_sogou(html_text: str):
    out = []
    for seg in html_text.split('class="vrwrap')[1:]:
        seg = seg[:8000]
        tm = re.search(r"<h3[^>]*>([\s\S]*?)</h3>", seg)
        if not tm:
            continue
        title = _strip_html(tm.group(1))
        if not title or "大家还在搜" in title:
            continue
        sm = re.search(r'class="[^"]*(?:summary|space-txt|text-layout)[^"]*"[^>]*>([\s\S]*?)</div>', seg)
        snippet = _strip_html(sm.group(1)) if sm else ""
        if len(snippet) < 10:
            rest = re.sub(r'<a[^>]*class="[^"]*cite[^"]*"[\s\S]*?</a>', " ", seg[tm.end():])
            snippet = _strip_html(rest)
        if len(snippet) < 10:
            continue
        um = re.search(r'<h3[^>]*>[\s\S]*?<a[^>]+href="([^"]+)"', seg)
        out.append({"title": title, "snippet": snippet[:280],
                    "url": _html.unescape(um.group(1)) if um else "", "engine": "sogou"})
    return out


def _parse_so360(html_text: str):
    out = []
    for block in re.findall(r'<li[^>]+class="res-list[^"]*"[\s\S]*?</li>', html_text):
        block = re.sub(r"<style[\s\S]*?</style>", " ", block)
        tm = re.search(r"<h3[^>]*>([\s\S]*?)</h3>", block)
        if not tm:
            continue
        title = _strip_html(tm.group(1))
        if not title or len(title) > 120:
            continue
        rest = block[tm.end():]
        sm = re.search(r'<p[^>]*class="[^"]*(?:res-desc|mh-desc)[^"]*"[^>]*>([\s\S]*?)</p>', rest)
        snippet = _strip_html(sm.group(1)) if sm else _strip_html(rest)
        snippet = re.sub(r"(反馈|举报|广告)+$", "", snippet).strip()
        if len(snippet) < 10:
            continue
        out.append({"title": title, "snippet": snippet[:280], "url": "", "engine": "360"})
    return out


def _bigrams(s: str) -> set:
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) >= 2 else set()


def web_search(question: str, timeout: float = 10.0, max_results: int = 6, logger=None):
    """用题干检索网页，返回按关键词相关度排序的 [{title, snippet, url, engine}]。"""
    q = make_search_query(question)
    enc = urllib.parse.quote(q)
    engines = [
        ("必应", "https://cn.bing.com/search?q=%s&setlang=zh-cn&count=10" % enc, _parse_bing),
        ("搜狗", "https://www.sogou.com/web?query=%s" % enc, _parse_sogou),
        ("360", "https://www.so.com/s?q=%s" % enc, _parse_so360),
    ]
    pool = []
    for name, url, parser in engines:
        try:
            got = parser(_http_get(url, timeout=timeout))
        except Exception as exc:
            if logger:
                logger("网页搜索(%s)不可用: %s" % (name, exc))
            continue
        pool.extend(got[:8])
        if len(pool) >= max_results * 2:
            break

    grams = _bigrams(normalize_text(clean_question_text(question)))

    def score(item):
        text = normalize_text(item.get("title", "") + item.get("snippet", ""))
        return sum(1 for g in grams if g in text)

    pool.sort(key=score, reverse=True)
    seen, out = set(), []
    for item in pool:
        key = normalize_text(item["snippet"])[:48]
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
        if len(out) >= max_results:
            break
    return out


def snippets_to_answer(refs, max_refs: int = 3, max_chars: int = 600) -> str:
    """没有大模型时的降级方案：把搜索摘要整理成“参考要点”。"""
    lines = []
    total = 0
    for i, item in enumerate(refs[:max_refs], 1):
        snippet = (item.get("snippet") or "").strip()
        if not snippet:
            continue
        line = "%d. %s" % (i, snippet)
        if total + len(line) > max_chars and lines:
            break
        lines.append(line)
        total += len(line)
    if not lines:
        return ""
    return "（以下内容整理自网页搜索摘要，仅供参考，请核对后使用）\n" + "\n".join(lines)


# --------------------------------------------------------------------------
# 大模型客户端（OpenAI 兼容）
# --------------------------------------------------------------------------
class LLMError(RuntimeError):
    pass


def _port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def _error_text(body: str) -> str:
    try:
        j = json.loads(body)
        err = j.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)[:200]
        if isinstance(err, str):
            return err[:200]
        if j.get("message"):
            return str(j["message"])[:200]
    except Exception:
        pass
    return (body or "")[:200]


def detect_llm_candidates(cfg: dict, logger=None) -> list:
    """根据配置/环境变量/本地 Ollama 解析可用的大模型通道列表（按优先级）。"""
    llm = cfg.get("llm") or {}
    prov = (llm.get("provider") or "auto").strip().lower()
    cands = []

    def add(name, base_url, model, api_key, label):
        cands.append({"provider": name, "base_url": base_url.rstrip("/"), "model": model,
                      "api_key": api_key or "", "label": label})

    def say(msg):
        if logger:
            logger(msg)

    if prov not in ("auto", "none", ""):
        if prov == "custom":
            base, model = (llm.get("base_url") or "").strip(), (llm.get("model") or "").strip()
            key = (llm.get("api_key") or os.environ.get("CHAOXING_LLM_API_KEY") or "").strip()
            if base and model and key:
                add("custom", base, model, key, "自定义 OpenAI 兼容接口")
            else:
                say("配置的 custom 接口不完整：需要 base_url、model 和 api_key")
        elif prov in PRESETS:
            preset = PRESETS[prov]
            key = (llm.get("api_key") or (os.environ.get(preset["env"]) if preset.get("env") else "") or "").strip()
            base = (llm.get("base_url") or preset["base_url"]).strip()
            model = (llm.get("model") or preset["model"]).strip()
            if prov == "ollama" or key:
                add(prov, base, model, key, preset["label"])
            else:
                say("未找到 %s 的 API Key（环境变量 %s 或 config.json 的 llm.api_key）"
                    % (preset["label"], preset["env"]))
        elif prov == "none":
            return []
        else:
            say("未知的 llm.provider=%r，已忽略" % prov)

    if not cands:
        # 自动探测环境变量里的各家 Key
        for name in ENV_AUTO_ORDER:
            preset = PRESETS[name]
            key = (os.environ.get(preset["env"]) or "").strip()
            if key:
                add(name, preset["base_url"], preset["model"], key, preset["label"])
        # 配置文件中直接给了 api_key + base_url + model
        cfg_key = (llm.get("api_key") or "").strip()
        cfg_base = (llm.get("base_url") or "").strip()
        cfg_model = (llm.get("model") or "").strip()
        if cfg_key and cfg_base and cfg_model and not any(c["api_key"] == cfg_key for c in cands):
            add("custom", cfg_base, cfg_model, cfg_key, "自定义 OpenAI 兼容接口")
        # 本地 Ollama
        if _port_open("127.0.0.1", 11434):
            model = (llm.get("model") or os.environ.get("OLLAMA_MODEL") or PRESETS["ollama"]["model"]).strip()
            add("ollama", PRESETS["ollama"]["base_url"], model, "", PRESETS["ollama"]["label"])
    return cands


def _extract_content(data: dict) -> str:
    choices = data.get("choices") or []
    if not choices:
        raise LLMError("模型返回中没有 choices 字段")
    msg = choices[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    if not content:
        content = msg.get("reasoning_content") or ""
    return str(content or "")


def clean_llm_answer(text: str) -> str:
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t = re.sub(r"__(.+?)__", r"\1", t)
    t = re.sub(r"`", "", t)
    t = re.sub(r"^#{1,6}\s*", "", t, flags=re.M)
    t = re.sub(r"^\s*[-*]\s+", "· ", t, flags=re.M)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _chat_once(cand: dict, messages: list, timeout: float, temperature: float, max_tokens: int) -> str:
    url = cand["base_url"] + "/chat/completions"
    payload = {"model": cand["model"], "messages": messages, "temperature": temperature, "stream": False}
    if max_tokens:
        payload["max_tokens"] = max_tokens
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA}
    if cand.get("api_key"):
        headers["Authorization"] = "Bearer " + cand["api_key"]
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = _error_text(exc.read().decode("utf-8", "replace"))
        raise LLMError("HTTP %d: %s" % (exc.code, detail))
    except urllib.error.URLError as exc:
        raise LLMError("网络错误: %s" % (exc.reason,))
    try:
        data = json.loads(raw)
    except Exception:
        raise LLMError("返回内容不是 JSON: %s" % raw[:120])
    if isinstance(data, dict) and data.get("error") and not data.get("choices"):
        raise LLMError(_error_text(raw))
    content = clean_llm_answer(_extract_content(data))
    if not content:
        raise LLMError("模型返回了空答案")
    return content


SYSTEM_PROMPT = (
    "你是一名认真负责的大学课程助教，正在为学生作业中的题目撰写参考答案。请严格遵守：\n"
    "1. 用中文作答，直接给出答案本身，不要复述题目，不要寒暄客套。\n"
    "2. 简答/论述题：先用一句话给出核心结论，再分点（1）（2）（3）展开，覆盖关键得分点，条理清晰，篇幅约150~350字。\n"
    "3. 名词解释、选择、判断、填空、计算等题型：按题型给出准确简洁的答案；计算题写出必要步骤和结果。\n"
    "4. 只输出纯文本，不要使用 Markdown 标记（如 #、*、` 等），分点用（1）（2）（3）或 1. 2. 3.。\n"
    "5. 如果提供了“参考资料”，请优先参考其中与题目相关的事实；与题目无关的内容直接忽略，以你掌握的专业知识为准。\n"
    "6. 答案务必准确、严谨，不确定的细节不要编造。"
)


CHOICE_QTYPES = ("单选", "多选", "不定项", "选择")
JUDGE_QTYPES = ("判断",)
BLANK_QTYPES = ("填空",)


def _qtype_kind(qtype: str) -> str:
    q = (qtype or "").strip()
    if any(k in q for k in ("多选", "不定项")):
        return "multi"
    if any(k in q for k in ("单选", "选择")):
        return "single"
    if any(k in q for k in JUDGE_QTYPES):
        return "judge"
    if any(k in q for k in BLANK_QTYPES):
        return "blank"
    return "text"


def extract_choice_letters(text: str, multi: bool = False) -> str:
    """从大模型回答里提取选项字母：单选取一个，多选按字母序拼接（如 ACD）。"""
    t = (text or "").strip()
    if not t:
        return ""
    # 优先匹配明显的“答案：B” / “选 B” / “B.” 形式
    m = re.search(r"(?:答案|选项|应选|选择|选)\s*[:：是为]?\s*([A-Ha-h](?:\s*[,，、和与]?\s*[A-Ha-h])*)", t)
    if m:
        letters = re.findall(r"[A-Ha-h]", m.group(1))
    else:
        m = re.fullmatch(r"[\s\(\（\[\【]*([A-Ha-h](?:\s*[,，、和与]?\s*[A-Ha-h])*)[\s\)\）\]\】\.。、!！]*", t)
        if m:
            letters = re.findall(r"[A-Ha-h]", m.group(1))
        else:
            letters = re.findall(r"\b([A-H])\b", t) or re.findall(r"[（(]?([A-H])[）)]?\s*[\.、．]", t)
    letters = sorted({x.upper() for x in letters})
    if not letters:
        return ""
    if not multi:
        return letters[0]
    return "".join(letters)


def build_messages(question: str, qtype: str = "简答", course: str = "", refs=None,
                   options=None) -> list:
    kind = _qtype_kind(qtype)
    sys_prompt = SYSTEM_PROMPT
    if kind == "single":
        sys_prompt += "\n7. 本题是单选题：只输出正确选项的 1 个大写字母（如 B），不要输出任何其他文字或解释。"
    elif kind == "multi":
        sys_prompt += "\n7. 本题是多选题：按字母顺序输出所有正确选项的大写字母（如 ACD），不要输出任何其他文字或解释。"
    elif kind == "judge":
        sys_prompt += "\n7. 本题是判断题：只输出 1 个大写字母——A 表示“对”，B 表示“错”，不要输出任何其他文字。"
    elif kind == "blank":
        sys_prompt += "\n7. 本题是填空题：只输出应填入空白处的答案（一个词或短语），不要解释，不要加引号或句号。"

    user = []
    if course:
        user.append("课程：%s" % course)
    if qtype:
        user.append("题型：%s" % qtype)
    user.append("题目：%s" % clean_question_text(question))
    if options:
        if isinstance(options, dict):
            opt_lines = ["%s. %s" % (k, v) for k, v in sorted(options.items())]
        else:
            opt_lines = [str(x) for x in options]
        user.append("选项：\n" + "\n".join(opt_lines))
    if refs and kind in ("text", "blank"):
        lines = ["参考资料（来自网页搜索，可能不完整或含噪声，仅供核实）："]
        for i, r in enumerate(refs[:5], 1):
            lines.append("- 【%s】%s" % ((r.get("title") or "")[:40], (r.get("snippet") or "")[:220]))
        user.append("\n".join(lines))
    return [{"role": "system", "content": sys_prompt},
            {"role": "user", "content": "\n".join(user)}]


# --------------------------------------------------------------------------
# 智能搜题器
# --------------------------------------------------------------------------
class SmartSolver:
    """把 “网页搜索 + 大模型 + 缓存” 串起来的统一入口。

    solver_mode:
      - "auto"   : 有 LLM 通道时：搜索增强 + 大模型作答；没有/失败时降级为网页摘要
      - "llm"    : 只用大模型（不搜索）
      - "search" : 只用网页搜索摘要（不调用大模型）
      - "bank"   : 不进行智能搜题（应返回 None）
    """

    def __init__(self, config=None, solver_mode: str = "auto", use_search: bool = True,
                 use_cache: bool = True, cache_path=None, course: str = "", logger=None):
        self.logger = logger or (lambda msg: None)
        self.mode = (solver_mode or "auto").lower()
        self.cfg = config if config is not None else load_config()
        self.course = course or ""
        self.search_cfg = self.cfg.get("search") or {}
        cache_cfg = self.cfg.get("cache") or {}
        cpath = cache_path or (BASE_DIR / cache_cfg.get("path", "solved_cache.json"))
        self.cache = AnswerCache(cpath, enabled=bool(use_cache and cache_cfg.get("enabled", False)))
        self.use_search = use_search
        self.llm_candidates = []
        if self.mode in ("auto", "llm"):
            self.llm_candidates = detect_llm_candidates(self.cfg, logger=self.logger)

    # -- 对外说明 ---------------------------------------------------------
    def describe(self) -> str:
        if self.mode == "bank":
            return "仅题库（不调用智能搜题）"
        if self.mode == "search":
            return "网页搜索摘要（可用通道：必应/搜狗/360）"
        names = ["%s(%s)" % (c["label"], c["model"]) for c in self.llm_candidates]
        if self.mode == "llm":
            return "大模型：" + ("、".join(names) if names else "未配置任何可用通道")
        head = "大模型：" + ("、".join(names) if names else "未配置 API Key，将仅使用网页搜索摘要")
        if self.search_cfg.get("enabled", True) and self.use_search:
            head += " + 网页搜索增强"
        return head

    # -- 搜索 -------------------------------------------------------------
    def _search(self, question: str):
        timeout = float(self.search_cfg.get("timeout", 10) or 10)
        max_results = int(self.search_cfg.get("max_results", 6) or 6)
        try:
            return web_search(question, timeout=timeout, max_results=max_results, logger=self.logger)
        except Exception as exc:
            self.logger("网页搜索失败: %s" % exc)
            return []

    # -- 主流程 -----------------------------------------------------------
    def solve(self, question: str, qtype: str = "简答", options=None):
        """返回 {"question","answer","source","provider","cached"}；失败抛 SolverError。"""
        if self.mode == "bank":
            return None
        qtext = clean_question_text(question)
        kind = _qtype_kind(qtype)
        if kind == "text" and len(qtext) < 3:
            raise SolverError("题干文本为空或过短，无法搜题")
        if len(qtext) < 2:
            raise SolverError("题干文本为空或过短，无法搜题")
        cache_key = qtext if kind in ("text", "blank") else "[%s] %s" % (qtype, qtext)

        cached = self.cache.get(cache_key)
        if cached:
            rec = dict(cached)
            rec["cached"] = True
            rec["question"] = qtext
            rec.setdefault("qtype", qtype)
            return rec

        want_search = self.mode == "search" or (
            self.mode == "auto" and self.use_search and self.search_cfg.get("enabled", True))
        refs = []
        if want_search and kind in ("text", "blank"):
            refs = self._search(qtext)

        errors = []
        if self.mode in ("auto", "llm") and self.llm_candidates:
            use_refs = refs if (self.mode == "auto" and self.search_cfg.get("use_as_context", True)) else None
            messages = build_messages(qtext, qtype=qtype, course=self.course, refs=use_refs,
                                      options=options)
            llm_cfg = self.cfg.get("llm") or {}
            timeout = float(llm_cfg.get("timeout", 60) or 60)
            temperature = float(llm_cfg.get("temperature", 0.3))
            max_tokens = int(llm_cfg.get("max_tokens", 900) or 900)
            for cand in self.llm_candidates:
                try:
                    answer = _chat_once(cand, messages, timeout, temperature, max_tokens)
                except Exception as exc:
                    errors.append("%s: %s" % (cand["provider"], exc))
                    self.logger("大模型通道 %s 调用失败: %s" % (cand["provider"], exc))
                    continue
                answer = (answer or "").strip()
                if kind in ("single", "multi", "judge"):
                    letters = extract_choice_letters(answer, multi=(kind == "multi"))
                    if not letters:
                        errors.append("%s: 未能从回答中提取选项字母" % cand["provider"])
                        continue
                    answer = letters
                elif kind == "blank":
                    answer = re.sub(r"^[\s“”\"'‘’]+|[\s“”\"'‘’。.]+$", "", answer.splitlines()[0] if answer else "")
                    if not answer:
                        errors.append("%s: 返回空答案" % cand["provider"])
                        continue
                rec = {
                    "question": qtext,
                    "qtype": qtype,
                    "answer": answer,
                    "source": "llm:%s" % cand["provider"],
                    "provider": "%s(%s)" % (cand["label"], cand["model"]),
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                }
                self.cache.put(cache_key, rec)
                return dict(rec, cached=False)

        # 没有可用的大模型 / 大模型全部失败 → 网页摘要降级（仅对文字题有意义）
        if kind in ("text", "blank") and self.mode in ("auto", "search") and refs:
            answer = snippets_to_answer(refs)
            if answer:
                return {
                    "question": qtext,
                    "qtype": qtype,
                    "answer": answer,
                    "source": "search:网页摘要",
                    "provider": "网页搜索（必应/搜狗/360）",
                    "cached": False,
                }

        if self.mode == "search":
            raise SolverError("网页搜索没有找到相关资料")
        if not self.llm_candidates and self.mode == "llm":
            raise SolverError("未配置任何可用的大模型通道（请运行 config --set-key 或在环境变量中设置 API Key）")
        if errors:
            raise SolverError("大模型调用失败且无可用搜索摘要：" + "；".join(errors))
        raise SolverError("未配置大模型 API Key，且网页搜索未找到可用摘要")


# --------------------------------------------------------------------------
# 自测入口
# --------------------------------------------------------------------------
if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    q = " ".join(sys.argv[1:]) or "请简述STM32定时器PWM输出功能的典型应用场景。"
    solver = SmartSolver(course="嵌入式系统设计", logger=lambda m: print("[搜题]", m))
    print("通道:", solver.describe())
    rec = solver.solve(q)
    print("来源:", rec["source"], "| 缓存:", rec["cached"])
    print(rec["answer"])
