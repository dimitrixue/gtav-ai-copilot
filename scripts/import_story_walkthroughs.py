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


def _strings(values: object) -> bool:
    return isinstance(values, list) and all(isinstance(value, str) and value.strip() for value in values)


def _validate_items(mission: dict, mission_id: str) -> None:
    for field in ("fails", "gold", "prereq"):
        if field not in mission:
            continue
        items = mission[field]
        if field == "fails":
            if not isinstance(items, list) or any(
                not isinstance(item, dict) or item.keys() != {"issue", "fix"}
                or not all(isinstance(text, str) and text.strip() for text in item.values())
                for item in items
            ):
                raise ValueError(f"{mission_id}.fails: expected only non-empty issue and fix strings")
        elif not _strings(items):
            raise ValueError(f"{mission_id}.{field}: expected a list of non-empty strings")


def _load_batch(yaml, payload: bytes) -> list:
    class UniqueKeysLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            self.flatten_mapping(node)
            keys = [self.construct_object(key) for key, _ in node.value]
            if any(not isinstance(key, str) or not key for key in keys) or len(set(keys)) != len(keys):
                raise ValueError(f"Invalid or duplicate YAML key at line {node.start_mark.line + 1}")
            return super().construct_mapping(node, deep=deep)

    batch = yaml.load(payload, Loader=UniqueKeysLoader)
    if not isinstance(batch, list) or not all(isinstance(record, dict) for record in batch):
        raise ValueError("Walkthrough batch must be a list of mission records")
    return batch


def convert_steps(steps: list[dict], mission_id: str) -> list[dict]:
    if not isinstance(steps, list) or not steps:
        raise ValueError(f"{mission_id}: expected a non-empty step list")
    result = []
    for index, step in enumerate(steps, 1):
        required = {"o", "a", "k", "c", "d"}
        if not isinstance(step, dict) or not required <= step.keys() <= required | {"p"}:
            raise ValueError(f"{mission_id}: invalid keys in step {index}")
        if "p" in step and (not isinstance(step["p"], str) or not step["p"].strip()):
            raise ValueError(f"{mission_id}: invalid tip in step {index}")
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
        if not _strings(item["controls"]):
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
            for raw in _load_batch(yaml, bundle.read(path)):
                mission_id, name = raw.get("id"), raw.get("name")
                if not _strings([mission_id, name]) or not _strings(raw.get("src")) or not raw["src"]:
                    raise ValueError(f"{path}: expected a mission id, name and source list")
                _validate_items(raw, mission_id)
                approaches = raw.get("approaches", {})
                if not isinstance(approaches, dict):
                    raise ValueError(f"{mission_id}: approaches must be a mapping")
                for route, detail in approaches.items():
                    if not isinstance(detail, dict) or not detail.get("steps"):
                        raise ValueError(f"{mission_id}.{route}: missing approach steps")
                    _validate_items(detail, f"{mission_id}.{route}")
                gold_by_approach = raw.get("gold_by_approach", {})
                if (not isinstance(gold_by_approach, dict) or not gold_by_approach.keys() <= approaches.keys()
                        or not all(_strings(gold) for gold in gold_by_approach.values())):
                    raise ValueError(f"{mission_id}: invalid gold_by_approach")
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
                        for route, detail in approaches.items()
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
