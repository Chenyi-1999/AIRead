"""Private, non-rendering per-proposal work in progress.

Only differences in the operator's checkboxes and acting overrides are saved.
The line stamp is computed here, never supplied by a client. It guards against
reusing choices after a manual edit, lock, role reassignment or rename.
"""
from __future__ import annotations

try:
    from . import acting, prosody
    from .story_analysis import digest
    from .story_provider import StoryError
except ImportError:
    import acting
    import prosody
    from story_analysis import digest
    from story_provider import StoryError


_ALLOWED = {"role", "listenerId", "emotion", "intensity", "delivery", "direction", "keep"}


def _stamp(row, edit, names):
    roles = [row["original"]["role"], row["speakerId"], edit.get("role")]
    if edit.get("listenerId"):
        roles.append(edit["listenerId"])
    return digest([row["original"], row["suggested"], row["review"], row["protected"],
                   [(key, names.get(key)) for key in roles]])


def names(report):
    return {role["id"]: role["name"] for role in report["roles"] + report["characters"] + report.get("listeners", [])}


def _row(report, n):
    if type(n) is not int or not 1 <= n <= len(report["lines"]):
        raise StoryError("草稿对应的台词序号无效。", 409)
    return report["lines"][n - 1]


def _validate(edit, names, speakers, narrator, row):
    if not isinstance(edit, dict) or set(edit) - _ALLOWED:
        raise StoryError("核对草稿仅保存角色、演绎和勾选状态。")
    role = edit.get("role", "")
    if not isinstance(role, str) or (role and role not in speakers):
        raise StoryError("草稿中的说话人不在本章建议或全书角色中。")
    other = edit.get("listenerId", "")
    if not isinstance(other, str) or other and (
            other not in names or other in (narrator, edit.get("role", row["speakerId"]))):
        raise StoryError("请为本句选择有效的对话对象。")
    if type(edit.get("keep", False)) is not bool:
        raise StoryError("草稿的保留选项无效。")
    direction = edit.get("direction", "")
    if not isinstance(direction, str) or len(direction) > 300 or "\x00" in direction:
        raise StoryError("演绎指令不能超过 300 字。")
    mode = edit.get("delivery", "auto")
    if not isinstance(mode, str) or mode not in prosody.DELIVERIES:
        raise StoryError("无效的演绎节奏。")
    try:
        direction.encode("utf-8")
        acting.fields(edit)
    except UnicodeError:
        raise StoryError("演绎指令包含无效字符。") from None
    except ValueError as exc:
        raise StoryError(str(exc)) from None


def prepare(report, rows):
    if not isinstance(rows, list) or len(rows) > len(report["lines"]):
        raise StoryError("核对草稿的台词范围无效。")
    roles, seen, changes = names(report), set(), []
    speakers = {r["id"] for r in report["roles"] + report["characters"]}
    for item in rows:
        if not isinstance(item, dict) or set(item) - {"n", "pick", "edit", "assigned"}:
            raise StoryError("核对草稿格式无效。")
        n = item.get("n")
        row = _row(report, n)
        if n in seen or row["locked"] or row["applied"]:
            raise StoryError(f"第 {n} 句重复、已锁定或已校对，请重新核对。", 409)
        seen.add(n)
        edit = item.get("edit", {})
        _validate(edit, roles, speakers, report.get("narratorId"), row)
        assigned = item.get("assigned", False)
        if (type(item.get("pick")) is not bool or type(assigned) is not bool or
                assigned and (set(edit) != {"role"} or not edit["role"])):
            raise StoryError("草稿的勾选或人物分配状态无效。")
        if edit or item["pick"] != row["suggested"]:
            changes.append(dict(item, stamp=_stamp(row, edit, roles)))
    return changes


def restore(report, token, saved):
    roles = names(report)
    speakers = {r["id"] for r in report["roles"] + report["characters"]}
    restored, skipped = [], []
    for item in saved:
        row = _row(report, item.get("n"))
        if row["applied"]:
            continue
        edit = item.get("edit", {})
        if row["locked"] or item.get("stamp") != _stamp(row, edit, roles):
            skipped.append(row["n"])
            continue
        _validate(edit, roles, speakers, report.get("narratorId"), row)
        restored.append({key: item[key] for key in ("n", "pick", "edit", "assigned") if key in item})
    return {"token": token, "rows": restored, "skipped": skipped}
