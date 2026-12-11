"""Small, stable retrieval interface for telemetry-aware GTA V guidance.

Preserves `get_tactical_context(telemetry: dict) -> dict` compatibility while adding:
- Verified script-ID -> missions_kb.json catalog-key mapping (case-insensitive).
- Step quality sanitization so Wiki <gallery> tags and truncated stub sentences
  are never treated as verified knowledge hits that block screen-capture fallback.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import unicodedata
from typing import Any


DATA_DIR = Path(__file__).resolve().parent

VERIFIED_SCRIPT_TO_CATALOG_KEY: dict[str, str] = {
    "prologue1": "prologue1",
    "armenian1": "armenian1",
    "armenian2": "armenian2",
    "armenian3": "armenian3",
    "family1": "father_son",
    "family2": "daddy_s_little_girl",
    "family3": "marriage_counseling",
    "family4": "family4",
    "family5": "did_somebody_say_yoga",
    "family6": "reuniting_the_family",
    "lester1": "lester1",
    "jewelry_setup1": "jewelry_setup1",
    "jewelry_prep1a": "carbine_rifles",
    "jewelry_prep1b": "bugstars_equipment",
    "jewelry_prep2a": "bz_gas_grenades",
    "jewelry_heist": "jewelry_heist",
    "trevor1": "trevor1",
    "trevor2": "nervous_ron",
    "trevor3": "friends_reunited",
    "chinese1": "trevor_philips_industries",
    "chinese2": "crystal_maze",
    "fbi1": "dead_man_walking",
    "fbi2": "three_s_company",
    "fbi3": "by_the_book",
    "fbi4_intro": "blitz_play_intro",
    "fbi4_prep1": "trash_truck",
    "fbi4_prep2": "tow_truck",
    "fbi4": "blitz_play",
    "fbi5a": "monkey_business",
    "docks_setup": "scouting_the_port",
    "docks_prep1": "minisub",
    "docks_prep2b": "cargobob",
    "docks_heista": "the_merryweather_heist",
    "docks_heistb": "the_merryweather_heist",
    "carsteal1": "i_fought_the_law",
    "carsteal2": "eye_in_the_sky",
    "carsteal3": "deep_inside",
    "carsteal4": "pack_man",
    "solomon1": "mr_richards",
    "solomon2": "the_ballad_of_rocco",
    "solomon3": "legal_trouble",
    "martin1": "caida_libre",
    "exile1": "minor_turbulence",
    "exile2": "predator",
    "exile3": "derailed",
    "rural_bank_setup": "paleto_score_setup",
    "rural_bank_prep1": "military_hardware",
    "rural_bank_heist": "the_paleto_score",
    "michael1": "bury_the_hatchet",
    "michael2": "fresh_meat",
    "michael3": "the_wrap_up",
    "michael4": "meltdown",
    "agency_heist1": "cleaning_out_the_bureau",
    "agency_heist2": "architect_s_plans",
    "agency_heist3a": "the_bureau_raid",
    "agency_heist3b": "the_bureau_raid",
    "finale_heist1": "surveying_the_score",
    "finale_heist2_intro": "planning_the_big_score",
    "finale_heist_prepa": "stingers",
    "finale_heist_prepb": "gauntlet",
    "finale_heist2a": "the_big_score",
    "finale_heist2b": "the_big_score",
    "finalea": "something_sensible",
    "finaleb": "the_time_s_come",
    "finalec1": "the_third_way",
    "finalec2": "the_third_way",
    "assassin_bus": "assassin_bus",
    "assassin_valet": "assassin_valet",
    "assassin_multi": "the_multi_target_assassination",
    "assassin_hooker": "the_vice_assassination",
    "assassin_rankup": "the_construction_assassination",
    "tonya2": "pulling_another_favor",
    "tonya3": "pulling_favors_again",
    "tonya4": "still_pulling_favors",
    "tonya5": "pulling_one_last_favor",
    "paparazzo2": "paparazzo_the_sex_tape",
    "paparazzo3": "paparazzo_the_partnership",
    "omega2": "the_final_frontier",
}

# Missions with hand-verified stage-aware tactical guidance in copilot_app/mission_guidance.py
SPECIFIC_STAGE_STRATEGY_KEYS: set[str] = {
    "prologue1",
    "armenian1",
    "armenian2",
    "armenian3",
    "lester1",
    "jewelry_setup1",
    "jewelry_heist",
    "trevor1",
    "family4",
    "hood_safari",
    "assassin_bus",
    "assassin_valet",
    "the_multi_target_assassination",
    "the_vice_assassination",
    "the_construction_assassination",
}

_TRUNCATED_ENDING_RE = re.compile(r"(?:\b(?:the|to|a|an|in|on|at|with|for|of|from)\s*[-.]?\s*$|\s\.\s*-\s*$)", re.IGNORECASE)
_CACHE: dict[str, dict[str, Any]] = {}


def _load_json(name: str) -> dict[str, Any]:
    if name in _CACHE:
        return _CACHE[name]
    try:
        value = json.loads((DATA_DIR / name).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if isinstance(value, dict):
        _CACHE[name] = value
        return value
    return {}


def clear_kb_cache() -> None:
    _CACHE.clear()


def resolve_catalog_key(mission_id: str, missions: dict[str, Any] | None = None) -> str | None:
    """Resolve a C# script ID or catalog key into an existing key in `missions_kb.json`."""
    raw = str(mission_id or "").strip()
    if not raw or raw.lower() in ("freeroam", "unknown", "none", "null"):
        return None
    if missions is None:
        missions = _load_json("missions_kb.json").get("missions", {})
    if not isinstance(missions, dict):
        return None

    if raw in missions:
        return raw
    low = raw.lower()
    if low in VERIFIED_SCRIPT_TO_CATALOG_KEY:
        mapped = VERIFIED_SCRIPT_TO_CATALOG_KEY[low]
        if mapped in missions:
            return mapped
    for key, rec in missions.items():
        if str(key).lower() == low:
            return str(key)
        if isinstance(rec, dict) and str(rec.get("script_id") or "").lower() == low:
            return str(key)
    return None


def normalize_mission_name(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).casefold().replace("'", "").replace("’", "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text))


def _named_mission_key(question: str, catalog: dict, walkthroughs: dict) -> str | None:
    if not question.strip():
        return None
    query = normalize_mission_name(question)
    candidates: list[tuple[int, str]] = []
    for key in catalog.keys() | walkthroughs.keys():
        entry = catalog.get(key, {})
        walkthrough = walkthroughs.get(key, {})
        titles = [key, entry.get("title_en"), entry.get("title_zh"), entry.get("name"), walkthrough.get("name")]
        if key == "prologue1":
            titles.extend(("序幕", "序章"))
        for title in titles:
            if not title:
                continue
            for name in title.split(" / "):
                alias = normalize_mission_name(name)
                if re.search(r"[\u3400-\u9fff]", alias):
                    matches = len(alias) >= 2 and alias in query
                else:
                    matches = len(alias) >= 4 and f" {alias} " in f" {query} "
                if matches:
                    candidates.append((len(alias), key))
    if not candidates:
        return None
    longest = max(length for length, _ in candidates)
    keys = {key for length, key in candidates if length == longest}
    return next(iter(keys)) if len(keys) == 1 else None


def get_mission_guide_for_api(mission_id: str = "", question: str = "") -> dict[str, Any] | None:
    """Select the mission explicitly named by the player or identified by live telemetry."""
    catalog = _load_json("missions_kb.json").get("missions", {})
    imported = _load_json("story_walkthroughs.json")
    walkthroughs = imported.get("missions", {})
    named = _named_mission_key(question, catalog, walkthroughs)
    key = named or resolve_catalog_key(mission_id, catalog)
    if key is None:
        return None
    entry = catalog.get(key, {})
    walkthrough = walkthroughs.get(key)
    result: dict[str, Any] = {
        "mission_key": key,
        "mission_name": entry.get("title_en") or (walkthrough or {}).get("name") or key,
        "selected_by": "player_question" if named else "telemetry",
        "steps": sanitize_mission_steps(entry),
        "source": entry.get("source"),
    }
    if walkthrough:
        route_steps = [step for route in walkthrough.get("approaches", {}).values() for step in route["steps"]]
        control_ids = {key for step in (walkthrough.get("steps", []) + route_steps) for key in step.get("controls", [])}
        prerequisite_ids = set(walkthrough.get("prereq", []))
        for route in walkthrough.get("approaches", {}).values():
            prerequisite_ids.update(route.get("prereq", []))
        result["walkthrough"] = walkthrough
        result["controls_pc"] = {
            key: value for key, value in imported.get("controls_pc", {}).items()
            if key in control_ids and not value.casefold().startswith("unverified")
        }
        prerequisite_names = {
            item["id"]: item["name"] for item in walkthroughs.values() if item["id"] in prerequisite_ids
        }
        result["prerequisite_names"] = prerequisite_names
        unresolved_ids = prerequisite_ids - prerequisite_names.keys()
        if unresolved_ids:
            result["unresolved_prerequisite_ids"] = sorted(unresolved_ids)
    return result


def classify_step_quality(action_text: str) -> str:
    """Classify a mission step string as 'valid', 'wiki_markup_garbage', or 'truncated_stub'."""
    text = str(action_text or "").strip()
    if not text:
        return "wiki_markup_garbage"
    low = text.lower()
    if "<gallery" in low or "===video" in low or ".png|" in low or ".jpg|" in low:
        return "wiki_markup_garbage"
    if _TRUNCATED_ENDING_RE.search(text) or len(text) < 28 or " . -" in text:
        return "truncated_stub"
    return "valid"


def sanitize_mission_steps(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Return only clean, non-truncated, non-markup steps from a mission KB record."""
    steps = record.get("steps") or []
    clean: list[dict[str, Any]] = []
    if not isinstance(steps, list):
        return clean
    for step in steps:
        if not isinstance(step, dict):
            continue
        action = str(step.get("action") or "").strip()
        if classify_step_quality(action) == "valid":
            clean.append(
                {
                    "stage": step.get("stage"),
                    "title": str(step.get("title") or f"Stage {step.get('stage') or len(clean) + 1}"),
                    "action": action,
                }
            )
    return clean


def audit_mission_record(catalog_key: str | None, record: dict[str, Any] | None) -> dict[str, Any]:
    """Audit a mission KB record honestly and determine its coverage tier & knowledge_gap flag."""
    if not catalog_key or not isinstance(record, dict) or not record:
        return {
            "catalog_key": catalog_key,
            "coverage_tier": "missing_data",
            "knowledge_gap": True,
            "clean_step_count": 0,
            "raw_step_count": 0,
            "stub_step_count": 0,
            "garbage_step_count": 0,
            "has_description": False,
            "has_gold_criteria": False,
            "has_stock_guide": False,
        }

    raw_steps = record.get("steps") or []
    clean_count = 0
    stub_count = 0
    garbage_count = 0
    for st in raw_steps:
        act = str(st.get("action") or "") if isinstance(st, dict) else str(st)
        q = classify_step_quality(act)
        if q == "valid":
            clean_count += 1
        elif q == "truncated_stub":
            stub_count += 1
        else:
            garbage_count += 1

    has_desc = bool(str(record.get("description") or "").strip())
    has_gold = bool(record.get("gold_medal_requirements") or record.get("gold_medal_criteria"))
    has_stock = bool(record.get("stock_guide"))
    has_tips = bool(record.get("key_tips"))

    if catalog_key in SPECIFIC_STAGE_STRATEGY_KEYS:
        tier = "specific_stage_strategy"
        gap = clean_count < 2 and not has_stock
    elif clean_count >= 2 or (clean_count >= 1 and (has_desc or has_gold or has_tips)):
        tier = "generic_stage_strategy"
        gap = clean_count < 3
    elif has_gold or has_stock or stub_count > 0:
        tier = "screen_or_player_needed"
        gap = True
    else:
        tier = "missing_data"
        gap = True

    return {
        "catalog_key": catalog_key,
        "coverage_tier": tier,
        "knowledge_gap": gap,
        "clean_step_count": clean_count,
        "raw_step_count": len(raw_steps),
        "stub_step_count": stub_count,
        "garbage_step_count": garbage_count,
        "has_description": has_desc,
        "has_gold_criteria": has_gold,
        "has_stock_guide": has_stock,
    }


def get_tactical_context(telemetry: dict) -> dict:
    """Return matching mission guidance, coverage audit, and nearby POIs for one telemetry frame."""
    raw_mission_id = str((telemetry or {}).get("active_mission_script") or "").strip()
    missions = _load_json("missions_kb.json").get("missions", {})
    if not isinstance(missions, dict):
        missions = {}

    resolved_key = resolve_catalog_key(raw_mission_id, missions)
    mission = missions.get(resolved_key, {}) if resolved_key else {}
    if not isinstance(mission, dict):
        mission = {}

    clean_steps = sanitize_mission_steps(mission) if mission else []
    audit = audit_mission_record(resolved_key, mission)

    location = (telemetry or {}).get("location") or {}
    try:
        x, y = float(location["x"]), float(location["y"])
    except (KeyError, TypeError, ValueError):
        x = y = None

    matches: list[dict[str, Any]] = []
    pois = _load_json("world_pois.json").get("pois", [])
    if x is not None and y is not None and isinstance(pois, list):
        for poi in pois:
            if not isinstance(poi, dict):
                continue
            try:
                distance = ((float(poi["x"]) - x) ** 2 + (float(poi["y"]) - y) ** 2) ** 0.5
            except (KeyError, TypeError, ValueError):
                continue
            if distance <= float(poi.get("radius_m", 500)):
                matches.append({**poi, "distance_m": round(distance, 1)})
    matches.sort(key=lambda item: item["distance_m"])

    return {
        "mission_id": raw_mission_id,
        "resolved_catalog_key": resolved_key,
        "mission": mission,
        "clean_steps": clean_steps,
        "coverage_tier": audit["coverage_tier"],
        "knowledge_gap": audit["knowledge_gap"],
        "audit": audit,
        "nearby_pois": matches[:10],
    }
