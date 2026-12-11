"""Convert Story Mode walkthrough batches from an archive to the Copilot's JSON format."""

from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import sys
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from data_kb.rag_retriever import normalize_mission_name


def convert_steps(steps: list[dict], mission_id: str) -> list[dict]:
    result = []
    for index, step in enumerate(steps, 1):
        item = {
            "id": f"{mission_id}_{index:02d}",
            "objective": step["o"],
            "action": step["a"],
            "controls": step["k"],
            "completion": step["c"],
            "direction": step["d"],
        }
        if step.get("p"):
            item["tip"] = step["p"]
        if not all(isinstance(item[key], str) and item[key].strip() for key in ("objective", "action", "completion", "direction")):
            raise ValueError(f"Incomplete walkthrough step: {item['id']}")
        if not isinstance(item["controls"], list) or not all(isinstance(key, str) for key in item["controls"]):
            raise ValueError(f"Invalid controls: {item['id']}")
        result.append(item)
    return result


def import_walkthroughs(archive: Path) -> dict:
    import yaml

    catalog = json.loads((ROOT / "data_kb" / "missions_kb.json").read_text(encoding="utf-8-sig"))["missions"]
    name_to_key = {
        normalize_mission_name(title): key
        for key, mission in catalog.items()
        for title in (mission.get("title_en"), mission.get("name"))
        if title
    }
    missions: dict[str, dict] = {}
    ids: set[str] = set()
    with ZipFile(archive) as bundle:
        filenames = bundle.namelist()
        controls_path = next(name for name in filenames if PurePosixPath(name).name == "controls_pc.json")
        controls = json.loads(bundle.read(controls_path))["keys"]
        batches = [name for name in filenames if re.fullmatch(r"b\d+\.ya?ml", PurePosixPath(name).name)]
        for path in sorted(batches):
            for raw in yaml.safe_load(bundle.read(path)):
                mission_id, name = raw["id"], raw["name"]
                key = name_to_key.get(normalize_mission_name(name), mission_id)
                if mission_id in ids or key in missions:
                    raise ValueError(f"Duplicate mission: {mission_id} ({key})")
                ids.add(mission_id)
                mission = {k: v for k, v in raw.items() if k not in ("steps", "approaches", "src")}
                mission["sources"] = raw["src"]
                mission["batch"] = PurePosixPath(path).name
                if raw.get("steps"):
                    mission["steps"] = convert_steps(raw["steps"], mission_id)
                if raw.get("approaches"):
                    mission["approaches"] = {
                        route: {**detail, "steps": convert_steps(detail["steps"], f"{mission_id}_{route}")}
                        for route, detail in raw["approaches"].items()
                    }
                if not (mission.get("steps") or mission.get("approaches")):
                    raise ValueError(f"Walkthrough has no steps: {mission_id}")
                missions[key] = mission

    if not missions:
        raise ValueError("Archive contains no walkthrough missions")
    return {"schema_version": 1, "source_archive": archive.name, "controls_pc": controls, "missions": missions}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "data_kb" / "story_walkthroughs.json")
    args = parser.parse_args()
    data = import_walkthroughs(args.archive)
    args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Imported {len(data['missions'])} walkthrough records into {args.output}")


if __name__ == "__main__":
    main()
