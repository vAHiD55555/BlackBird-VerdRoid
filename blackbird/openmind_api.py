"""لایهٔ API پنل Open Mind — همهٔ داده از قانون واقعی و موتور واقعی می‌آید."""

from __future__ import annotations

from typing import Any, Dict, Optional

from .rules import ops
from .rules.schema import ConstitutionError, load_constitution, resolved_parameters


def _clause(cl: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": cl.get("id"),
        "text": cl.get("text"),
        "article": cl.get("article"),
        "enforcement": cl.get("enforcement") or {},
        "proof": cl.get("proof") or {},
    }


def panel(cfg=None, account=None) -> Dict[str, Any]:
    """عکس کامل پنل: مقالات، پارامترهای مؤثر، شاهد، پایش و تاریخچه."""
    info = load_constitution()
    doc = info["doc"]
    st = ops.state()
    overrides = st.get("overrides") or {}
    current = resolved_parameters(doc, overrides)
    defaults = resolved_parameters(doc)
    proofs = ops.proof_report()

    articles = []
    for art in doc["articles"]:
        params = []
        for p in art["parameters"]:
            val = current[p["name"]]
            params.append({
                "name": p["name"], "type": p["type"], "min": p["min"], "max": p["max"],
                "default": p["default"], "value": val,
                "changed": val != defaults[p["name"]],
            })
        articles.append({
            "id": art["id"], "title": art["title"], "statement": art["statement"],
            "enforcement": art["enforcement"], "proof": art["proof"],
            "parameters": params,
            "clauses": [_clause(c) for c in art.get("clauses") or []],
        })

    unproven = [p["id"] for p in proofs["articles"] if not p["can_enable"]]
    return {
        "ok": True,
        "mode": "paper",
        "edition": doc.get("edition"),
        "constitution_version": doc.get("version"),
        "enabled": bool(st.get("enabled")),
        "overrides": overrides,
        "articles": articles,
        "clauses": [_clause(c) for c in doc.get("clauses") or []],
        "proofs": proofs,
        "history": list(reversed(ops.history_list()))[:40],
        "monitor": ops.monitor_snapshot(cfg, account),
        "proven_articles": info["proven_articles"],
        "unproven_articles": info["unproven_articles"],
        "can_enable": not unproven,
        "blocked_ids": unproven,
        "cost": {
            "market_pct": round(current["taker_fee"] + current["taker_fee"]
                                + 2 * current["slip_buffer"], 6) * 100,
            "maker_pct": round(current["maker_fee"] + current["taker_fee"]
                               + 2 * current["slip_buffer"], 6) * 100,
        },
    }


def _overrides(raw: Any) -> Dict[str, float]:
    if not isinstance(raw, dict):
        raise ConstitutionError("پارامترها باید نگاشت نام→مقدار باشند")
    out = {}
    for k, v in raw.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ConstitutionError(f"{k}: مقدار باید عددی باشد")
        out[str(k)] = v
    return out


def dryrun(raw: Any, actor: str = "panel") -> Dict[str, Any]:
    try:
        return ops.dryrun(_overrides(raw), actor)
    except (ConstitutionError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}


def propose(raw: Any, actor: str, summary: str = "") -> Dict[str, Any]:
    try:
        return ops.propose(actor, _overrides(raw), summary)
    except (ConstitutionError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}


def enable(actor: str) -> Dict[str, Any]:
    try:
        return ops.enable(actor)
    except (ConstitutionError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}


def disable(actor: str) -> Dict[str, Any]:
    return ops.disable(actor)


def rollback(version: int, actor: str) -> Dict[str, Any]:
    try:
        res = ops.rollback(int(version), actor, ops.dryrun(ops.history_entry(int(version)).get("overrides") or {}, actor))
        return {"ok": True, "entry": res}
    except (ConstitutionError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}


def proofs() -> Dict[str, Any]:
    return ops.run_proofs()
