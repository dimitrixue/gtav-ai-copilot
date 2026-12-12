"""Offline tests for mission stage awareness, KB sanitization, async epoch discarding, offline fallback, and resets."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import urllib.error

COPILOT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(COPILOT_ROOT))
sys.path.insert(0, str(COPILOT_ROOT / "copilot_app"))

from async_guide import AsyncGuideController  # noqa: E402
from capture_and_telemetry import CaptureResult  # noqa: E402
from data_kb.rag_retriever import get_mission_guide_for_api, get_tactical_context, sanitize_mission_steps  # noqa: E402
from mission_guidance import MissionCoordinator  # noqa: E402


def _mission_frame(
    *,
    script: str = "prologue1",
    is_mission: bool = True,
    protagonist: str = "Michael",
    hp: int = 100,
    max_hp: int = 100,
    wanted: int = 0,
    vehicle: str = "On Foot",
    speed_mps: float = 0.0,
    x: float = 0.0,
    y: float = 0.0,
    z: float = 10.0,
    objectives: list[dict] | None = None,
    is_dead: bool = False,
    is_vehicle_on_fire: bool = False,
    in_police_sight: bool | None = None,
    stars_flashing: bool | None = None,
) -> dict:
    return {
        "timestamp": 1700000000000,
        "protagonist": protagonist,
        "is_mission_active": is_mission,
        "active_mission_script": script,
        "location": {
            "x": x,
            "y": y,
            "z": z,
            "heading": 0.0,
            "speed_mps": speed_mps,
            "zone_name": "North Yankton",
            "street_name": "Main St",
        },
        "player_status": {
            "hp": hp,
            "max_hp": max_hp,
            "armor": 50,
            "wanted_level": wanted,
            "is_dead": is_dead,
            "is_vehicle_on_fire": is_vehicle_on_fire,
            **({"in_police_sight": in_police_sight} if in_police_sight is not None else {}),
            **({"stars_flashing": stars_flashing} if stars_flashing is not None else {}),
            "vehicle": vehicle,
        },
        "active_objectives": objectives or [],
    }


class TestKnowledgeBaseAndStageGuidance(unittest.TestCase):
    def test_complications_entry_route_is_retrieved_by_live_script_and_chinese_titles(self) -> None:
        for script, question in (
            ("armenian3", "怎么进去房子？"),
            ("", "节外生枝怎么进屋？"),
            ("", "錯綜複雜怎麼翻窗？"),
        ):
            with self.subTest(script=script, question=question):
                guide = get_mission_guide_for_api(script, question)
                self.assertEqual(guide["mission_key"], "armenian3")
                self.assertEqual(guide["requested_section"], "entry_route")
                self.assertIn("皮卡", guide["entry_route"]["inside_yard"])
                self.assertIn("窗户", guide["entry_route"]["inside_yard"])
                self.assertIn("金牌", guide["entry_route"]["optional_gold"])
        live = get_mission_guide_for_api("armenian3")
        self.assertEqual(live["selected_by"], "telemetry")
        self.assertIn("entry_route", live)

    def test_imported_walkthrough_lookup_by_script_or_player_question(self) -> None:
        live = get_mission_guide_for_api("armenian2")
        self.assertEqual(live["selected_by"], "telemetry")
        self.assertEqual(live["walkthrough"]["id"], "m_repossession")
        self.assertIn("car_accelerate", live["controls_pc"])

        named = get_mission_guide_for_api("armenian2", "The Bureau Raid 怎么过？")
        self.assertEqual(named["selected_by"], "player_question")
        self.assertEqual(set(named["walkthrough"]["approaches"]), {"fire_crew", "roof"})
        self.assertEqual(get_mission_guide_for_api(question="序幕怎么过？")["mission_key"], "prologue1")
        self.assertIsNone(get_mission_guide_for_api(question="怎么打开设置？"))

    def test_live_heist_branches_only_load_their_route(self) -> None:
        for script, route in {
            "docks_heista": "freighter", "docks_heistb": "offshore",
            "agency_heist3a": "fire_crew", "agency_heist3b": "roof",
        }.items():
            with self.subTest(script=script):
                guide = get_mission_guide_for_api(script)
                self.assertEqual(guide["approach"], route)
                self.assertEqual(set(guide["walkthrough"]["approaches"]), {route})
                self.assertNotIn("steps", guide)
                live = get_tactical_context({"active_mission_script": script})
                self.assertFalse(live["knowledge_gap"])
                self.assertEqual(len(live["clean_steps"]), live["audit"]["effective_step_count"])
        self.assertFalse(get_tactical_context({"active_mission_script": "jewelry_heist"})["knowledge_gap"])

    def test_correction_expires_and_resets_after_live_mission_switch(self) -> None:
        coord = MissionCoordinator()
        frame = _mission_frame(script="armenian3", is_mission=True, wanted=0, vehicle="On Foot")
        with patch("mission_guidance.time.monotonic", return_value=1000):
            coord.evaluate(frame)
            coord.set_player_correction("节外生枝")
        with patch("mission_guidance.time.monotonic", return_value=1300):
            coord.evaluate(frame)
            self.assertFalse(coord.player_correction)
            coord.set_player_correction("节外生枝")
            coord.evaluate(dict(frame, active_mission_script="family1"), telemetry_stale=True)
            self.assertTrue(coord.player_correction)
            coord.evaluate(dict(frame, active_mission_script="family1"))
            self.assertFalse(coord.player_correction)

    def test_rag_retriever_compatibility_mapping_and_stub_filtering(self) -> None:
        # Preserves get_tactical_context contract & resolves C# script aliases
        ctx_fbi4 = get_tactical_context({"active_mission_script": "fbi4", "location": {"x": 0.0, "y": 0.0}})
        self.assertEqual(ctx_fbi4["mission_id"], "fbi4")
        self.assertEqual(ctx_fbi4["resolved_catalog_key"], "blitz_play")
        self.assertIsInstance(ctx_fbi4["mission"], dict)
        self.assertIsInstance(ctx_fbi4["nearby_pois"], list)

        # Discard the malformed wiki entry and count the separately imported walkthrough.
        ctx_trevor1 = get_tactical_context({"active_mission_script": "trevor1"})
        self.assertEqual(sanitize_mission_steps(ctx_trevor1["mission"]), [])
        self.assertGreaterEqual(ctx_trevor1["audit"]["effective_step_count"], 3)
        self.assertFalse(ctx_trevor1["knowledge_gap"])

        # Father/Son retains all eight imported steps when its wiki version has only stubs.
        ctx_family1 = get_tactical_context({"active_mission_script": "family1"})
        self.assertEqual(ctx_family1["resolved_catalog_key"], "father_son")
        self.assertEqual(ctx_family1["audit"]["clean_step_count"], 0)
        self.assertEqual(len(ctx_family1["clean_steps"]), 8)
        self.assertFalse(ctx_family1["knowledge_gap"])
        self.assertEqual(get_mission_guide_for_api(question="与其父其子怎么过？")["mission_key"], "father_son")

        ctx_tonya1 = get_tactical_context({"active_mission_script": "tonya1"})
        self.assertEqual(ctx_tonya1["resolved_catalog_key"], "pulling_favors")
        self.assertFalse(ctx_tonya1["knowledge_gap"])

    def test_no_time_based_auto_advance_and_player_correction_priority(self) -> None:
        coord = MissionCoordinator()
        # Prologue with no clear blip/cue -> MUST say pending_confirmation, NOT guess Stage 1 -> Stage 2 over time
        f = _mission_frame(script="prologue1", is_mission=True, wanted=0, vehicle="On Foot")
        g1 = coord.evaluate(f, now_ms=1000)
        g2 = coord.evaluate(f, now_ms=60_000)  # 60 seconds later, identical telemetry
        self.assertEqual(g1.mission.stage_confidence, "pending_confirmation")
        self.assertEqual(g2.mission.stage_confidence, "pending_confirmation")
        self.assertEqual(g1.mission.phase, g2.mission.phase)

        # Player correction unconditionally overrides to hostage stage
        coord.set_player_correction("我现在正在用枪瞄准人质进壁橱")
        g3 = coord.evaluate(f, now_ms=61_000)
        self.assertEqual(g3.mission.stage_confidence, "confirmed")
        self.assertEqual(g3.mission.phase, "interaction_or_special")
        self.assertIn("人质", g3.mission.next_action)

    def test_coordination_between_mission_goal_and_urgent_evasion(self) -> None:
        coord = MissionCoordinator()
        # Prologue 5-star shootout with Enemy_Target: mission combat goal leads, general evasion does not hijack
        combat_frame = _mission_frame(
            script="prologue1",
            is_mission=True,
            wanted=5,
            in_police_sight=True,
            stars_flashing=False,
            objectives=[{"role": "Enemy_Target", "name": "Police", "distance_m": 25.0}],
        )
        g_combat = coord.evaluate(combat_frame, now_ms=1000)
        self.assertEqual(g_combat.mission.phase, "combat")
        self.assertEqual(g_combat.primary_source, "mission")
        self.assertIn("北扬克顿", g_combat.mission.current_goal)
        self.assertIn("掩体", g_combat.primary_action)

        # Urgent vehicle fire during driving mission (non-evasion stage) -> temporarily elevates survival while noting mission constraint
        fire_drive = _mission_frame(
            script="prologue1",
            is_mission=True,
            protagonist="Michael",
            wanted=5,
            in_police_sight=True,
            vehicle="Police Rancher (HP: 150/1000)",
            speed_mps=15.0,
            is_vehicle_on_fire=True,
            objectives=[{"role": "Destination_Route", "name": "Pickup", "distance_m": 300.0}],
        )
        g_urgent = coord.evaluate(fire_drive, now_ms=2000)
        self.assertEqual(g_urgent.primary_source, "hybrid_urgent")
        self.assertIn("紧急避险", g_urgent.primary_action)
        self.assertIn("任务约束", g_urgent.primary_action)

    def test_progressive_tiers_l1_l2_l3_no_spoiler_dump(self) -> None:
        coord = MissionCoordinator()
        drive = _mission_frame(
            script="prologue1",
            is_mission=True,
            wanted=5,
            vehicle="Police Rancher (HP: 900/1000)",
            speed_mps=18.0,
            objectives=[{"role": "Destination_Route", "name": "Pickup", "distance_m": 400.0}],
        )
        g = coord.evaluate(drive, now_ms=1000)
        # L1 is strictly 1 concise sentence without spoilers of later barn holdout
        self.assertLess(len(g.l1_text), 90)
        self.assertNotIn("谷仓", g.l1_text)
        # L2 adds rationale & avoid
        self.assertIn("理由：", g.l2_text)
        self.assertIn("避免：", g.l2_text)
        # L3 adds numbered steps + evidence + source
        self.assertIn("1.", g.l3_text)
        self.assertIn("来源：", g.l3_text)


class TestAsyncGuideAndLifecycleResets(unittest.TestCase):
    def test_stale_epoch_response_discarded_and_reading_protection_silent_cache(self) -> None:
        # Test 12: Stale epoch response discarded; reading L1 silently caches instead of jumping UI
        coord = MissionCoordinator()
        frame_a = _mission_frame(
            script="prologue1",
            is_mission=True,
            wanted=5,
            objectives=[{"role": "Enemy_Target", "distance_m": 20.0}],
        )
        g_a = coord.evaluate(frame_a, now_ms=1000)

        ai_payload = {
            "stage_label": "序章 · AI补充",
            "direction": {"title": "AI L1 标题", "body": "AI L1 新正文（不应跳屏替换正在读的L1）"},
            "approach": {"title": "AI L2 标题", "body": "AI L2 详细思路"},
            "walkthrough": {"title": "AI L3 标题", "body": "1. AI 步骤一\n2. AI 步骤二", "source_ref": "AI"},
            "uncertainties": [],
        }

        async_ctrl = AsyncGuideController(
            bundle_fetcher=lambda *args, **kwargs: ai_payload,
            answer_streamer=lambda *args, **kwargs: iter(["旧阶段答复"]),
            screen_capturer=lambda: CaptureResult(ok=True, image_base64="ZmFrZQ==", width=1280, height=720, edition="enhanced"),
            is_configured_fn=lambda: True,
        )

        # 1) Trigger progressive -> instant local L1 + background AI spawned (run synchronously here via spawn_thread=False)
        bundle_now, tier_now, spawned = async_ctrl.trigger_progressive(
            g_a,
            hud_currently_visible=False,
            spawn_thread=False,
        )
        self.assertTrue(spawned)
        self.assertEqual(tier_now, "direction")
        self.assertEqual(bundle_now.source, "local")
        # Player is reading visible L1; process event -> MUST become bundle_silent_cached and NOT overwrite L1!
        evs = async_ctrl.process_pending_events()
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].kind, "bundle_silent_cached")
        self.assertEqual(async_ctrl.active_bundle.source, "local")
        self.assertIsNotNone(async_ctrl.pending_ai_ready_note)

        # Next press of Alt+G (hud_currently_visible=True) seamlessly promotes cached AI bundle to L2!
        bundle_l2, tier_l2, spawned2 = async_ctrl.trigger_progressive(
            g_a,
            hud_currently_visible=True,
            spawn_thread=False,
        )
        self.assertFalse(spawned2)
        self.assertEqual(tier_l2, "approach")
        self.assertEqual(bundle_l2.tiers["approach"]["body"], "AI L2 详细思路")

        # 2) Simulate mission stage switch / epoch bump while an older AI result was queued
        old_epoch = async_ctrl.epoch
        async_ctrl.trigger_question_or_analyze(g_a, question="旧阶段提问", spawn_thread=False)
        self.assertFalse(async_ctrl.events.empty())
        # Mission switches -> invalidate epoch BEFORE UI drains queue
        frame_b = _mission_frame(script="armenian1", is_mission=True, vehicle="9F Cabrio (HP: 950/1000)")
        g_b = coord.evaluate(frame_b, now_ms=2000)
        self.assertIsNotNone(g_b.reset_reason)
        async_ctrl.invalidate_context(coord.context_epoch)
        self.assertGreater(async_ctrl.epoch, old_epoch)

        drained = async_ctrl.process_pending_events()
        self.assertEqual(drained, [])  # Stale response cleanly discarded!
        self.assertIsNone(async_ctrl.active_bundle)

    def test_network_error_or_timeout_keeps_local_guidance_usable(self) -> None:
        # Test 13: Network failure / timeout never blocks local L1/L2/L3 or evasion
        coord = MissionCoordinator()
        g = coord.evaluate(_mission_frame(script="freeroam", is_mission=False, wanted=3, vehicle="Sultan"), now_ms=1000)

        def fail_network(*_args, **_kwargs):
            raise urllib.error.URLError("offline simulated")

        ctrl = AsyncGuideController(
            bundle_fetcher=fail_network,
            screen_capturer=lambda: CaptureResult(ok=False, source="no_gta_window", error="no window"),
            is_configured_fn=lambda: True,
        )
        bundle_l1, tier, _ = ctrl.trigger_progressive(g, hud_currently_visible=False, spawn_thread=False)
        self.assertEqual(tier, "direction")
        self.assertTrue(len(bundle_l1.tiers["direction"]["body"]) > 5)

        evs = ctrl.process_pending_events()
        self.assertEqual(evs[0].kind, "bundle_error")
        self.assertIn("离线本地指导", ctrl.last_offline_note or "")

        # Timeout case too
        ctrl_to = AsyncGuideController(
            answer_streamer=lambda *a, **kw: (_ for _ in ()).throw(TimeoutError("timed out")),
            screen_capturer=lambda: CaptureResult(ok=False, source="no_gta_window"),
            is_configured_fn=lambda: True,
        )
        started, _ = ctrl_to.trigger_question_or_analyze(g, question="怎么甩掉警察？", spawn_thread=False)
        self.assertTrue(started)
        evs2 = ctrl_to.process_pending_events()
        self.assertEqual(evs2[0].kind, "answer_error")
        self.assertIn("timed out", evs2[0].message)

    def test_mission_death_replay_and_restart_reset_state(self) -> None:
        # Test 14: Death (hp=0 / is_dead=True), respawn retry, and mission restart reset all state
        coord = MissionCoordinator()
        coord.set_player_correction("旧纠偏：我在屋顶")
        g1 = coord.evaluate(
            _mission_frame(script="armenian2", is_mission=True, hp=80, max_hp=100, wanted=2, x=100.0, y=100.0),
            now_ms=1000,
        )
        epoch_before = coord.context_epoch

        # Player dies
        g_dead = coord.evaluate(
            _mission_frame(script="armenian2", is_mission=True, hp=0, max_hp=100, is_dead=True, wanted=0, x=100.0, y=100.0),
            now_ms=2000,
        )
        self.assertEqual(g_dead.mission.phase, "failure_or_retry")
        self.assertTrue(g_dead.mission.reset_occurred)
        self.assertGreater(coord.context_epoch, epoch_before)
        self.assertEqual(coord.evasion_tracker.last_phase, "clear")

        # Respawn / retry mission
        g_retry = coord.evaluate(
            _mission_frame(script="armenian2", is_mission=True, hp=100, max_hp=100, wanted=0, x=120.0, y=120.0),
            now_ms=4000,
        )
        self.assertEqual(g_retry.reset_reason, "respawn_or_retry")
        self.assertEqual(coord.player_correction, "")


if __name__ == "__main__":
    unittest.main()
