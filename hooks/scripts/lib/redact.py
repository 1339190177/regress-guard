#!/usr/bin/env python3
"""脱敏（v2.8.40，批243）——进入地层的自由文本先过这里。

地层随仓库走。失败事件的错误摘录、清单需求的引用，都可能带着凭据、带参数的地址、
内网地址或一段像密钥的长串。此前只有约束与纠正摘录对 IPv4 打了码（批237）。

从严：正则脱敏一定会漏（base64、多行、URL 查询串……）。所以分两步——先按已知形态
替换成占位，再看剩下的是不是还像密钥；像，就整条丢弃，不发半脱敏的文本。
宁可少一条摘录，不可漏一个令牌（顾问预审）。
"""
import re

_SECRET_RES = (
    (re.compile(r"(?i)bearer\s+\S+"), "<凭据>"),
    (re.compile(r"(?i)\b(token|secret|password|passwd|pwd|api[_-]?key|access[_-]?key|"
                r"private[_-]?key|cookie|authorization|credential)s?\s*[:=]\s*[^\s,;]+"), "<凭据>"),
    (re.compile(r"https?://[^\s?]*\?[^\s]*"), "<带参数地址>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<地址>"),
    (re.compile(r"-----BEGIN [^-]+-----.*?(?:-----END [^-]+-----|$)", re.S), "<密钥块>"),
)
# 长串：二十个字符以上、同时含字母与数字的连续串（base64、十六进制、随机令牌都是这个样子）。
# 路径与普通词不会同时满足「长」与「字母数字混排」。
_BLOB_RE = re.compile(r"[A-Za-z0-9+/_=-]{20,}")
_PEM_LEFT = re.compile(r"-----BEGIN ")


def _is_blob(token):
    return bool(re.search(r"[A-Za-z]", token)) and bool(re.search(r"\d", token))


def redact(text):
    """按已知形态替换成占位，再把像密钥的长串换成占位。返回替换后的文本。"""
    out = str(text or "")
    for rx, rep in _SECRET_RES:
        out = rx.sub(rep, out)
    return _BLOB_RE.sub(lambda m: "<长串>" if _is_blob(m.group(0)) else m.group(0), out)


def looks_secretish(text):
    """脱敏之后还像密钥吗——像就说明没脱净。"""
    return bool(_PEM_LEFT.search(text)) or any(_is_blob(m.group(0)) for m in _BLOB_RE.finditer(text))


# 提到凭据的失败文本整条不进地层：正则兜不住凭据的所有写法（多行、拼接、转义），
# 与其发一段半脱敏的文本，不如只留「丢弃过」这个事实。
_CRED_KW = re.compile(r"(?i)password|passwd|\bpwd\b|secret|token|bearer|api[_-]?key|"
                      r"private[_-]?key|authorization|cookie|credential")


def error_excerpt(text, cap=200):
    """失败文本 → (摘录, 是否整条丢弃)。

    压成单行、留头部。提到凭据的整条丢弃；其余过脱敏（地址、带参数的地址、长串
    换占位），脱完还像密钥的也丢弃。"""
    if not isinstance(text, str) or not text.strip():
        return "", False
    head = " ".join(text.strip().split())[:cap]
    if _CRED_KW.search(head):
        return "", True
    masked = redact(head)
    if looks_secretish(masked):
        return "", True
    return masked, False
