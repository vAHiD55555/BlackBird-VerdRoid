"""خوانندهٔ YAML حداقلی و سخت‌گیر (فقط standard library).

پروژه وابستگی خارجی ندارد؛ پس فقط زیرمجموعه‌ای از YAML پشتیبانی می‌شود که
قانون اساسی از آن استفاده می‌کند:

  * نگاشت تودرتو با تودرتویی فاصله‌ای (۲ فاصله)
  * فهرست با `- ` و آیتم‌های نگاشتی (`- id: A1` و کلیدهای بعدی در همان سطح)
  * نگاشت درون‌خطی ساده: `{ module: x, stage: signal }`
  * رشته با کوتیشن دوتایی یا بدون کوتیشن، عدد، بولین، null، کامنت با #
  * رشتهٔ چندخطی `|` (برای متن‌های بلند)

هر چیز دیگری (anchor، tag، چند سند، tab) با خطا رد می‌شود تا قانون اساسیِ
نادرست بی‌صدا پذیرفته نشود.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, List, Tuple


class YamlError(ValueError):
    pass


def _scalar(tok: str, where: str) -> Any:
    t = tok.strip()
    if not t:
        return None
    if t[0] == '"':
        if len(t) < 2 or t[-1] != '"':
            raise YamlError(f"{where}: رشتهٔ ناتمام")
        return t[1:-1]
    low = t.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "~"):
        return None
    try:
        if any(c in t for c in ".eE") and not t.lstrip("-").isdigit():
            return float(t)
        return int(t)
    except ValueError:
        pass
    if t.startswith("{") and t.endswith("}"):
        out = {}
        for part in t[1:-1].split(","):
            if not part.strip():
                continue
            if ":" not in part:
                raise YamlError(f"{where}: نگاشت درون‌خطی نامعتبر: {part!r}")
            k, v = part.split(":", 1)
            out[k.strip()] = _scalar(v, where)
        return out
    if t[0] in "[&*!|>":
        raise YamlError(f"{where}: نحو پشتیبانی‌نشده: {t[:20]!r}")
    return t


def _tokenize(text: str) -> List[Tuple[int, str, int]]:
    rows: List[Tuple[int, str, int]] = []
    for ln, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise YamlError(f"خط {ln}: tab مجاز نیست")
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        body = _strip_comment(raw)
        indent = len(body) - len(body.lstrip(" "))
        if indent % 2:
            raise YamlError(f"خط {ln}: تودرتویی باید مضرب ۲ باشد")
        rows.append((indent, body.strip(), ln))
    return rows


def _strip_comment(line: str) -> str:
    out = []
    in_q = False
    for i, ch in enumerate(line):
        if ch == '"':
            in_q = not in_q
        if ch == "#" and not in_q and (i == 0 or line[i - 1] == " "):
            break
        out.append(ch)
    return "".join(out).rstrip()


def loads(text: str) -> Any:
    rows = _tokenize(text)
    if not rows:
        return {}
    value, idx = _block(rows, 0, rows[0][0])
    if idx != len(rows):
        raise YamlError(f"خط {rows[idx][2]}: محتوای اضافی")
    return value


def _block(rows, i: int, indent: int):
    if rows[i][1].startswith("- "):
        return _list(rows, i, indent)
    return _map(rows, i, indent)


def _list(rows, i: int, indent: int):
    out: List[Any] = []
    while i < len(rows):
        ind, body, ln = rows[i]
        if ind < indent:
            break
        if ind > indent:
            raise YamlError(f"خط {ln}: تودرتویی نامنتظر")
        if not body.startswith("- "):
            break
        item = body[2:].strip()
        if ":" in item and not item.startswith('"'):
            key, rest = item.split(":", 1)
            node = {key.strip(): _scalar(rest, f"خط {ln}")}
            i += 1
            if i < len(rows) and rows[i][0] > indent:
                child, i = _block(rows, i, rows[i][0])
                if isinstance(child, dict):
                    node.update(child)
                else:
                    raise YamlError(f"خط {ln}: آیتم فهرست باید نگاشت باشد")
            out.append(node)
        else:
            out.append(_scalar(item, f"خط {ln}"))
            i += 1
    return out, i


def _map(rows, i: int, indent: int):
    out = {}
    while i < len(rows):
        ind, body, ln = rows[i]
        if ind < indent:
            break
        if ind > indent:
            raise YamlError(f"خط {ln}: تودرتویی نامنتظر")
        if body.startswith("- "):
            break
        if ":" not in body:
            raise YamlError(f"خط {ln}: کلید بدون «:»")
        key, rest = body.split(":", 1)
        key = key.strip()
        if key in out:
            raise YamlError(f"خط {ln}: کلید تکراری {key!r}")
        rest = rest.strip()
        if rest == "|":
            i += 1
            chunk = []
            while i < len(rows) and rows[i][0] > indent:
                chunk.append(rows[i][1])
                i += 1
            out[key] = "\n".join(chunk).strip()
            continue
        if rest:
            out[key] = _scalar(rest, f"خط {ln}")
            i += 1
            continue
        i += 1
        if i < len(rows) and rows[i][0] > indent:
            out[key], i = _block(rows, i, rows[i][0])
        else:
            out[key] = None
    return out, i


def load(path: str | Path) -> Any:
    return loads(Path(path).read_text(encoding="utf-8"))
