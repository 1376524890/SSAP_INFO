"""Evidence for links between records of one authorized student."""
from collections import defaultdict
import re

COLUMNS = {
    "成长事件编号": ("成长事件编号", "事件编号"),
    "前序事件编号": ("前序事件编号", "来源事件编号"),
    "关联方式": ("关联方式", "关联类型"),
    "关联依据": ("关联依据", "证据位置"),
    "个人任务": ("个人任务", "个人分工"),
    "能力主题": ("能力主题", "技能主题"),
}
RELATIONS = {"课程应用", "作品复用", "项目延续", "成果转化", "论文引用", "实践应用"}
SKILLS = {"程序设计", "数据分析", "实验设计", "文献检索", "学术写作", "团队协作", "项目管理", "沟通表达", "工程实现"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def links(records):
    # records are scoped before matching. Never search all students for a missing predecessor.
    by_id = defaultdict(list)
    for record in records:
        identifier = record["attrs"].get("成长事件编号", "")
        if isinstance(identifier, str) and IDENTIFIER.fullmatch(identifier):
            by_id[identifier].append(record)
    edges, issues = [], []
    for current in records:
        attrs = current["attrs"]
        prior = attrs.get("前序事件编号")
        if not prior:
            continue
        own = attrs.get("成长事件编号")
        def uncertain(reason):
            issues.append({"group": current["group"], "item": current["item"], "reason": reason})
        if not isinstance(own, str) or len(by_id.get(own, [])) != 1:
            uncertain("当前事件编号缺失或重复")
            continue
        if not isinstance(prior, str) or len(by_id.get(prior, [])) != 1:
            uncertain("可查记录中无法唯一匹配前序事件")
            continue
        previous = by_id[prior][0]
        if not all(r["dated"] for r in (previous, current)):
            uncertain("缺少明确的发生学期")
            continue
        if previous["term"] >= current["term"]:
            uncertain("同一学期内先后顺序未确认" if previous["term"] == current["term"] else "前序事件晚于当前事件")
            continue
        relation, basis = attrs.get("关联方式"), str(attrs.get("关联依据") or "").strip()
        if relation not in RELATIONS or not basis or basis in {"无", "未知", "待核实", "-", "暂无"}:
            uncertain("需要核对关联方式和材料出处")
            continue
        def endpoint(record):
            return {k: record[k] for k in ("group", "item", "term", "category")}
        edges.append({"start": endpoint(previous), "end": endpoint(current), "relation": relation,
                      "basis": basis, "task": attrs.get("个人任务", ""),
                      "skill": attrs.get("能力主题") if attrs.get("能力主题") in SKILLS else ""})
    return {"links": edges, "issues": issues}


def brief(graph):
    # Never forward original titles, identifiers, work descriptions or quoted material.
    return [{"依据组": [edge["start"]["group"], edge["end"]["group"]], "材料登记关系": edge["relation"],
             "能力主题": edge["skill"], "有个人任务记录": bool(edge["task"])} for edge in graph["links"]]
