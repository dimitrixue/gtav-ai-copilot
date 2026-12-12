from pathlib import Path
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "copilot_app"))

from data_kb.rag_retriever import ASSASSINATION_KEYS, get_mission_guide_for_api, story_knowledge
from mission_guidance import MissionCoordinator
from scripts.audit_mission_coverage import build_coverage_report
from scripts.build_strategy_kb import build_story_knowledge
from scripts.import_story_walkthroughs import _load_batch, _validate_items


class StoryKnowledgeTests(unittest.TestCase):
    def test_localized_catalog_and_monitored_scripts(self):
        report = build_coverage_report()
        self.assertEqual(report["story_structured_total"], 73)
        self.assertEqual(report["cs_zero_steps"], [])
        self.assertEqual(report["story_alias_misses"], [])
        self.assertEqual(get_mission_guide_for_api(question="誤踩陷阱怎麼過")["mission_key"], "the_long_stretch")
        self.assertEqual(get_mission_guide_for_api(question="拉瑪遇險")["mission_key"], "lamar_down")

    def test_yaml_rejects_embedded_comma_mapping_and_duplicate_keys(self):
        dirty = b"- fails: [{issue: Missing photo, fix: Step back, camera and vent: null}]"
        with self.assertRaisesRegex(ValueError, "issue and fix"):
            _validate_items(_load_batch(yaml, dirty)[0], "jewelry_setup1")
        with self.assertRaisesRegex(ValueError, "duplicate YAML key"):
            _load_batch(yaml, b"- id: a\n  id: b")
        clean = b'- fails: [{issue: Missing photo, fix: "Step back, frame camera and vent."}]'
        _validate_items(_load_batch(yaml, clean)[0], "jewelry_setup1")

    def test_finale_nine_and_all_stock_guides(self):
        data = story_knowledge()
        self.assertEqual(data, build_story_knowledge())
        keys = (
            "planning_the_big_score", "stingers", "gauntlet", "driller", "sidetracked",
            "the_big_score", "something_sensible", "the_time_s_come", "the_third_way",
        )
        for key in keys:
            with self.subTest(key=key):
                self.assertEqual(data["missions"][key]["chapter"], 6)
                guide = get_mission_guide_for_api(key)
                self.assertIn("walkthrough", guide)
        for script, route in {"finale_heist2a": "subtle", "finale_heist2b": "obvious"}.items():
            guide = get_mission_guide_for_api(script)
            self.assertEqual(list(guide["walkthrough"]["approaches"]), [route])
        for key in ASSASSINATION_KEYS:
            stock = get_mission_guide_for_api(key)["stock_guide"]
            self.assertEqual([row["timing"] for row in stock], ["任务前", "任务后"])
        self.assertEqual(data["controls_pc"]["detonate_sticky"], "G")
        self.assertEqual(data["controls_pc"]["air_hook"], "E")

    def test_coordinator_uses_live_structured_stage_and_pc_binding(self):
        coord = MissionCoordinator()
        frame = {
            "active_mission_script": "finale_heist_prepd",
            "is_mission_active": True,
            "objective_text": "用天吊运车头",
            "player_status": {"hp": 100, "max_hp": 100, "vehicle": "Skylift (HP: 1000/1000)"},
        }
        guide = coord.evaluate(frame)
        self.assertEqual(guide.mission.stage_confidence, "confirmed")
        self.assertEqual(guide.mission.stage_id, "sidetracked_02")
        self.assertIn("挂磁铁", guide.l1_text)
        self.assertLessEqual(len(guide.l1_text), 45)
        self.assertIn("任务字幕", guide.l2_text)
        self.assertIn("第一辆拖板收到车头", guide.l3_text)
        self.assertIn("按 E 启用磁铁", guide.l3_text)

    def test_stage_change_within_one_phase_invalidates_cached_guidance(self):
        coordinator = MissionCoordinator()
        steps = story_knowledge()["missions"]["the_big_score"]["approaches"]["subtle"]["steps"]
        frame = {"is_mission_active": True, "active_mission_script": "finale_heist2a"}
        first = coordinator.evaluate(dict(frame, objective_text=steps[1]["objective"]))
        epoch = coordinator.context_epoch
        coordinator.evaluate(dict(frame, objective_text=steps[1]["objective"]))
        self.assertEqual(coordinator.context_epoch, epoch)

        second = coordinator.evaluate(dict(frame, objective_text=steps[2]["objective"]))
        self.assertEqual(first.mission.phase, second.mission.phase)
        self.assertNotEqual(first.mission.stage_id, second.mission.stage_id)
        self.assertGreater(coordinator.context_epoch, epoch)

    def test_progress_gate_and_nearby_optional_mission(self):
        self.assertIsNone(get_mission_guide_for_api(question="第三条路", max_chapter=2))
        self.assertIsNone(get_mission_guide_for_api("finale_heist2_intro", "第三条路", max_chapter=6))
        self.assertIsNotNone(get_mission_guide_for_api("finalec1", max_chapter=6))
        coordinator = MissionCoordinator()
        frame = {"is_mission_active": False, "available_mission_script": "assassin_bus"}
        self.assertIn("先别接", coordinator.evaluate(frame).l1_text)
        coordinator.evaluate({"is_mission_active": True, "active_mission_script": "finalec1"})
        self.assertNotIn("先别接", coordinator.evaluate(frame).l1_text)
