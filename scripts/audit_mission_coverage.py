"""Audit actual mission knowledge coverage across missions_kb.json and GTAVTelemetryServer.cs."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys


COPILOT_ROOT = Path(__file__).resolve().parents[1]
if str(COPILOT_ROOT) not in sys.path:
    sys.path.insert(0, str(COPILOT_ROOT))

from data_kb.rag_retriever import (  # noqa: E402
    SCRIPT_TO_APPROACH,
    audit_mission_record,
    get_mission_guide_for_api,
    story_knowledge,
    resolve_catalog_key,
)


def extract_cs_scripts(cs_path: Path) -> list[str]:
    text = cs_path.read_text(encoding="utf-8")
    block = text.split("KnownMissionScripts")[1].split("};")[0]
    return re.findall(r'"([A-Za-z0-9_]+)"', block)


def build_coverage_report() -> dict:
    kb_path = COPILOT_ROOT / "data_kb" / "missions_kb.json"
    cs_path = COPILOT_ROOT / "gtav-telemetry-mod" / "GTAVTelemetryServer.cs"

    kb_data = json.loads(kb_path.read_text(encoding="utf-8"))
    missions = kb_data.get("missions", {})
    cs_scripts = extract_cs_scripts(cs_path)

    kb_entries: list[dict] = []
    kb_tier_counts: Counter[str] = Counter()
    for key, rec in sorted(missions.items()):
        audit = audit_mission_record(key, rec)
        kb_tier_counts[audit["coverage_tier"]] += 1
        kb_entries.append(
            {
                "catalog_key": key,
                "kind": rec.get("kind"),
                "title_en": rec.get("title_en") or rec.get("name"),
                "title_zh": rec.get("title_zh"),
                **audit,
            }
        )

    cs_entries: list[dict] = []
    cs_tier_counts: Counter[str] = Counter()
    story = story_knowledge()["missions"]
    story_entries = [row for row in kb_entries if row["kind"] == "story"]
    story_alias_misses = []
    for row in story_entries:
        key = row["catalog_key"]
        for title in (missions[key]["title_zh"], missions[key]["title_zh_hant"]):
            guide = get_mission_guide_for_api(question=title)
            if not guide or guide["mission_key"] != key:
                story_alias_misses.append((key, title))

    for sid in cs_scripts:
        ckey = resolve_catalog_key(sid, missions)
        rec = missions.get(ckey) if ckey else None
        audit = audit_mission_record(ckey, rec, approach=SCRIPT_TO_APPROACH.get(sid.lower()))
        cs_tier_counts[audit["coverage_tier"]] += 1
        cs_entries.append(
            {
                "script_id": sid,
                "resolved_catalog_key": ckey,
                "title_en": (rec or {}).get("title_en") or (rec or {}).get("name"),
                **audit,
            }
        )

    return {
        "story_total": len(story_entries),
        "story_structured_total": sum(row["catalog_key"] in story for row in story_entries),
        "story_alias_misses": story_alias_misses,
        "story_zero_steps": [row["catalog_key"] for row in story_entries if not row["effective_step_count"]],
        "cs_zero_steps": [row["script_id"] for row in cs_entries if not row["effective_step_count"]],
        "missions_kb_total": len(missions),
        "missions_kb_tier_counts": dict(kb_tier_counts),
        "cs_scripts_total": len(cs_scripts),
        "cs_scripts_tier_counts": dict(cs_tier_counts),
        "kb_entries": kb_entries,
        "cs_entries": cs_entries,
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Output full JSON report")
    args = parser.parse_args()

    report = build_coverage_report()
    failed = bool(report["story_total"] != 73 or report["story_structured_total"] != 73
                  or report["story_alias_misses"] or report["story_zero_steps"] or report["cs_zero_steps"])
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return int(failed)

    print("=== GTA V 任务知识库实际覆盖清单 ===")
    print(f"missions_kb.json 目录总数: {report['missions_kb_total']}")
    for tier, label in (
        ("specific_stage_strategy", "1. 已有具体阶段策略"),
        ("generic_stage_strategy", "2. 可使用通用阶段策略（含有效清洗步骤）"),
        ("screen_or_player_needed", "3. 只能依赖画面或玩家补充（含残句/仅概要）"),
        ("missing_data", "4. 尚缺资料（无有效攻略步骤）"),
    ):
        cnt = report["missions_kb_tier_counts"].get(tier, 0)
        print(f"  - {label}: {cnt}")

    print(f"\nGTAVTelemetryServer.cs 监控脚本总数: {report['cs_scripts_total']}")
    for tier, label in (
        ("specific_stage_strategy", "1. 已有具体阶段策略"),
        ("generic_stage_strategy", "2. 可使用通用阶段策略"),
        ("screen_or_player_needed", "3. 只能依赖画面或玩家补充"),
        ("missing_data", "4. 尚缺资料 / 脚本未收录"),
    ):
        cnt = report["cs_scripts_tier_counts"].get(tier, 0)
        items = [e["script_id"] for e in report["cs_entries"] if e["coverage_tier"] == tier]
        preview = ", ".join(items[:10]) + (" ..." if len(items) > 10 else "")
        print(f"  - {label}: {cnt} ({preview})")
    print(f"主线结构化覆盖: {report['story_structured_total']}/{report['story_total']}")
    print(f"主线简繁标题检索缺失: {report['story_alias_misses']}")
    print(f"主线零步缺口: {report['story_zero_steps']}")
    print(f"监控脚本零步缺口: {report['cs_zero_steps']}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
