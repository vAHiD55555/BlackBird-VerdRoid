"""اعتبارسنجی سخت‌گیر قانون اساسی — هیچ فیلد ناشناخته‌ای پذیرفته نمی‌شود."""

from __future__ import annotations

from typing import Any, Dict, List

from . import yamlite

ARTICLE_FIELDS = {"id", "title", "statement", "enforcement", "parameters", "proof", "clauses"}
PARAM_FIELDS = {"name", "type", "default", "min", "max"}
ENFORCE_FIELDS = {"module", "stage"}
PROOF_FIELDS = {"status", "test", "note"}
CLAUSE_FIELDS = {"id", "text", "article", "enforcement", "proof"}
ROOT_FIELDS = {"version", "mode", "edition", "articles", "clauses"}

STAGES = {"signal", "sizing", "entry", "exit", "risk", "ops"}
TYPES = {"int", "float", "bool", "str"}
STATUSES = {"proven", "unproven"}
ARTICLE_COUNT = 9


class ConstitutionError(ValueError):
    """قانون اساسی نامعتبر است؛ موتور نباید با آن بالا بیاید."""


def _check_keys(obj: Dict[str, Any], allowed: set, where: str, problems: List[str]) -> None:
    unknown = set(obj) - allowed
    if unknown:
        problems.append(f"{where}: فیلد ناشناخته {sorted(unknown)}")


def _check_enum(val: Any, allowed: set, where: str, problems: List[str]) -> None:
    if val not in allowed:
        problems.append(f"{where}: مقدار {val!r} مجاز نیست (مجاز: {sorted(allowed)})")


def validate(doc: Any) -> Dict[str, Any]:
    problems: List[str] = []
    if not isinstance(doc, dict):
        raise ConstitutionError("ریشه باید نگاشت باشد")
    _check_keys(doc, ROOT_FIELDS, "root", problems)

    if doc.get("version") != 1:
        problems.append("version باید 1 باشد")
    if doc.get("mode") != "paper":
        problems.append("mode باید paper باشد (نسخهٔ Open Mind فقط کاغذی است)")

    articles = doc.get("articles") or []
    if not isinstance(articles, list):
        raise ConstitutionError("articles باید فهرست باشد")
    if len(articles) != ARTICLE_COUNT:
        problems.append(f"تعداد مقالات باید دقیقاً {ARTICLE_COUNT} باشد، نه {len(articles)}")

    ids: List[str] = []
    seen_params: Dict[str, str] = {}
    for art in articles:
        if not isinstance(art, dict):
            problems.append("هر مقاله باید نگاشت باشد")
            continue
        aid = art.get("id", "?")
        where = f"article {aid}"
        _check_keys(art, ARTICLE_FIELDS, where, problems)
        for req in ("id", "title", "statement"):
            if not art.get(req):
                problems.append(f"{where}: «{req}» الزامی است")
        ids.append(aid)

        enf = art.get("enforcement") or {}
        _check_keys(enf, ENFORCE_FIELDS, f"{where}.enforcement", problems)
        if not enf.get("module"):
            problems.append(f"{where}.enforcement: module الزامی است")
        _check_enum(enf.get("stage"), STAGES, f"{where}.enforcement.stage", problems)

        params = art.get("parameters") or []
        if not isinstance(params, list) or not params:
            problems.append(f"{where}: دست‌کم یک پارامتر لازم است")
        for p in params:
            pw = f"{where}.param {p.get('name', '?')}"
            _check_keys(p, PARAM_FIELDS, pw, problems)
            name = p.get("name")
            if not name:
                problems.append(f"{pw}: نام الزامی است")
                continue
            if name in seen_params:
                problems.append(f"{pw}: پارامتر تکراری (قبلاً در {seen_params[name]})")
            seen_params[name] = aid
            _check_enum(p.get("type"), TYPES, f"{pw}.type", problems)
            lo, hi, default = p.get("min"), p.get("max"), p.get("default")
            if p.get("type") in ("int", "float"):
                if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)):
                    problems.append(f"{pw}: min/max عددی الزامی است")
                elif lo > hi:
                    problems.append(f"{pw}: min > max")
                if not isinstance(default, (int, float)):
                    problems.append(f"{pw}: default عددی الزامی است")
                elif isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
                    if not (lo <= default <= hi):
                        problems.append(f"{pw}: default={default} خارج از [{lo}, {hi}]")
                if p.get("type") == "int" and isinstance(default, float) and default != int(default):
                    problems.append(f"{pw}: default برای int باید صحیح باشد")

        proof = art.get("proof") or {}
        _check_keys(proof, PROOF_FIELDS, f"{where}.proof", problems)
        _check_enum(proof.get("status"), STATUSES, f"{where}.proof.status", problems)
        if proof.get("status") == "proven" and not proof.get("test"):
            problems.append(f"{where}.proof: وضعیت proven بدون آزمون شاهد مجاز نیست")

        for cl in art.get("clauses") or []:
            _check_clause(cl, f"{where}.clause", problems, articles_ids=ids)

    if len(set(ids)) != len(ids):
        problems.append("شناسهٔ مقاله تکراری است")
    expected = [f"A{i}" for i in range(1, ARTICLE_COUNT + 1)]
    if sorted(ids) != sorted(expected):
        problems.append(f"شناسه‌ها باید {expected} باشند، نه {ids}")

    clause_ids = set()
    for cl in doc.get("clauses") or []:
        _check_clause(cl, "clause", problems, articles_ids=ids)
        if cl.get("article") not in ids:
            problems.append(f"clause {cl.get('id')}: article ناموجود {cl.get('article')!r}")
        if cl.get("id") in clause_ids:
            problems.append(f"clause {cl.get('id')}: شناسهٔ تکراری")
        clause_ids.add(cl.get("id"))

    proven = sum(1 for a in articles if (a.get("proof") or {}).get("status") == "proven")
    if problems:
        raise ConstitutionError("قانون اساسی نامعتبر:\n- " + "\n- ".join(problems))
    return {"doc": doc, "proven_articles": proven,
            "unproven_articles": len(articles) - proven,
            "parameter_count": len(seen_params)}


def _check_clause(cl: Any, where: str, problems: List[str], articles_ids: List[str]) -> None:
    if not isinstance(cl, dict):
        problems.append(f"{where}: باید نگاشت باشد")
        return
    cid = cl.get("id", "?")
    where = f"{where} {cid}"
    _check_keys(cl, CLAUSE_FIELDS, where, problems)
    if not cl.get("text"):
        problems.append(f"{where}: text الزامی است")
    enf = cl.get("enforcement") or {}
    _check_keys(enf, ENFORCE_FIELDS, f"{where}.enforcement", problems)
    _check_enum(enf.get("stage"), STAGES, f"{where}.enforcement.stage", problems)
    proof = cl.get("proof") or {}
    _check_keys(proof, PROOF_FIELDS, f"{where}.proof", problems)
    _check_enum(proof.get("status"), STATUSES, f"{where}.proof.status", problems)
    if proof.get("status") == "proven" and not proof.get("test"):
        problems.append(f"{where}.proof: proven بدون آزمون مجاز نیست")


def load_constitution(path: str = "constitution/constitution.yaml") -> Dict[str, Any]:
    doc = yamlite.load(path)
    return validate(doc)


def resolved_parameters(doc: Dict[str, Any], overrides: Dict[str, float] | None = None) -> Dict[str, Any]:
    """پیش‌فرض‌های قانون + بازنویسی‌های مجاز (فقط نام‌های موجود، داخل بازه)."""
    out: Dict[str, Any] = {}
    bounds: Dict[str, tuple] = {}
    for art in doc["articles"]:
        for p in art["parameters"]:
            out[p["name"]] = p["default"]
            bounds[p["name"]] = (p["type"], p["min"], p["max"])
    for k, v in (overrides or {}).items():
        if k not in out:
            raise ConstitutionError(f"پارامتر ناشناخته: {k}")
        typ, lo, hi = bounds[k]
        if typ == "bool":
            if not isinstance(v, bool) and v not in (0, 1):
                raise ConstitutionError(f"{k}: باید بولین باشد")
            out[k] = bool(v)
            continue
        if not isinstance(v, (int, float)):
            raise ConstitutionError(f"{k}: باید عددی باشد")
        if not (lo <= v <= hi):
            raise ConstitutionError(f"{k}={v} خارج از بازهٔ [{lo}, {hi}]")
        out[k] = int(v) if typ == "int" else float(v)
    return out
