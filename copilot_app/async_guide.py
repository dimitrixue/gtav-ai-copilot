"""Non-blocking async L1/L2/L3 bundle orchestrator with TTL cache, epoch cancellation, and reading protection."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
import queue
import threading
import time
from typing import Any, Callable

if __package__:
    from .capture_and_telemetry import CaptureResult, capture_gta_window
    from .deepseek_client import (
        ANALYSIS_PROMPT, QUESTION_PROMPT, describe_api_error, is_llm_configured,
        request_structured_bundle, stream_multimodal,
    )
    from .mission_guidance import CoordinatedGuidance, HintLevel
else:
    from capture_and_telemetry import CaptureResult, capture_gta_window
    from deepseek_client import (
        ANALYSIS_PROMPT, QUESTION_PROMPT, describe_api_error, is_llm_configured,
        request_structured_bundle, stream_multimodal,
    )
    from mission_guidance import CoordinatedGuidance, HintLevel


TIER_ORDER: tuple[HintLevel, ...] = ("direction", "approach", "walkthrough")


@dataclass
class GuideBundle:
    context_key: tuple[Any, ...]
    epoch: int
    created_mono: float
    ttl_sec: float
    source: str  # "local" | "ai" | "ai_screen"
    stage_label: str
    tiers: dict[HintLevel, dict[str, Any]]
    uncertainties: list[str] = field(default_factory=list)
    used_screen: bool = False
    screen_note: str | None = None

    def is_expired(self, now_mono: float | None = None) -> bool:
        now = time.monotonic() if now_mono is None else now_mono
        return (now - self.created_mono) > self.ttl_sec


@dataclass
class AsyncEvent:
    kind: str
    epoch: int
    request_id: int
    bundle: GuideBundle | None = None
    message: str = ""
    question: str = ""
    requested_tier: HintLevel = "direction"
    used_screen: bool = False
    screen_note: str | None = None
    guide_note: str | None = None


def build_local_bundle(
    coordinated: CoordinatedGuidance,
    context_key: tuple[Any, ...],
    epoch: int,
    *,
    now_mono: float | None = None,
    ttl_sec: float = 35.0,
) -> GuideBundle:
    ts = time.monotonic() if now_mono is None else now_mono
    m = coordinated.mission
    return GuideBundle(
        context_key=context_key,
        epoch=epoch,
        created_mono=ts,
        ttl_sec=ttl_sec,
        source="local",
        stage_label=m.phase_label,
        tiers={
            "direction": {
                "title": coordinated.hud_title,
                "body": coordinated.l1_text,
                "source_ref": None,
            },
            "approach": {
                "title": f"{coordinated.hud_title} · 方法与条件",
                "body": coordinated.l2_text,
                "source_ref": None,
            },
            "walkthrough": {
                "title": f"{coordinated.hud_title} · 详细步骤与来源",
                "body": coordinated.l3_text,
                "source_ref": m.source_ref or "本地实时规则",
            },
        },
        uncertainties=list(coordinated.uncertainties),
        used_screen=False,
    )


def merge_ai_bundle_payload(
    raw_ai: dict[str, Any],
    fallback_local: GuideBundle,
    *,
    used_screen: bool,
    screen_note: str | None,
    now_mono: float | None = None,
    ttl_sec: float = 40.0,
) -> GuideBundle:
    ts = time.monotonic() if now_mono is None else now_mono
    stage_label = str(raw_ai.get("stage_label") or fallback_local.stage_label)
    tiers: dict[HintLevel, dict[str, Any]] = {}
    for lvl in TIER_ORDER:
        loc_tier = fallback_local.tiers[lvl]
        ai_tier = raw_ai.get(lvl) if isinstance(raw_ai.get(lvl), dict) else {}
        ai_title = str(ai_tier.get("title") or "").strip()
        ai_body = str(ai_tier.get("body") or "").strip()
        tiers[lvl] = {
            "title": ai_title or loc_tier["title"],
            "body": ai_body or loc_tier["body"],
            "source_ref": ai_tier.get("source_ref") if lvl == "walkthrough" else None,
        }
        if lvl == "walkthrough" and not tiers[lvl]["source_ref"]:
            tiers[lvl]["source_ref"] = loc_tier.get("source_ref")

    ai_unc = raw_ai.get("uncertainties")
    uncertainties = [str(u) for u in ai_unc] if isinstance(ai_unc, list) else list(fallback_local.uncertainties)
    return GuideBundle(
        context_key=fallback_local.context_key,
        epoch=fallback_local.epoch,
        created_mono=ts,
        ttl_sec=ttl_sec,
        source="ai_screen" if used_screen else "ai",
        stage_label=stage_label,
        tiers=tiers,
        uncertainties=uncertainties,
        used_screen=used_screen,
        screen_note=screen_note,
    )


class AsyncGuideController:
    """Manages local-first instant L1 display, background AI L1/L2/L3 bundle caching, and stale discard."""

    def __init__(
        self,
        *,
        bundle_fetcher: Callable[..., dict[str, Any]] | None = None,
        answer_streamer: Callable[..., Iterator[str]] | None = None,
        screen_capturer: Callable[[], CaptureResult] | None = None,
        is_configured_fn: Callable[[], bool] | None = None,
        clock_fn: Callable[[], float] | None = None,
        cache_ttl_sec: float = 35.0,
    ) -> None:
        self._bundle_fetcher = bundle_fetcher or request_structured_bundle
        self._answer_streamer = answer_streamer or stream_multimodal
        self._screen_capturer = screen_capturer or capture_gta_window
        self._is_configured = is_configured_fn or is_llm_configured
        self._clock = clock_fn or time.monotonic
        self.cache_ttl_sec = cache_ttl_sec

        self.epoch: int = 1
        self._req_seq: int = 0
        self._in_flight_cancel: threading.Event | None = None
        self._in_flight_req_id: int | None = None
        self._cache: dict[tuple[Any, ...], GuideBundle] = {}
        self.active_bundle: GuideBundle | None = None
        self.active_tier_idx: int = 0
        self.visible_l1_reading: bool = False
        self.pending_ai_ready_note: str | None = None
        self.last_offline_note: str | None = None
        self.events: queue.Queue[AsyncEvent] = queue.Queue()

    def build_context_key(self, coordinated: CoordinatedGuidance) -> tuple[Any, ...]:
        m = coordinated.mission
        e = coordinated.evasion
        return (
            m.mission_key,
            m.phase,
            m.stage_confidence,
            e.phase if e.wanted_level > 0 else "no_wanted",
            e.wanted_level,
            coordinated.evidence[0] if m.evidence and m.evidence[0].startswith("[玩家纠偏]") else "",
        )

    def invalidate_context(self, new_epoch: int | None = None) -> None:
        """Cancel in-flight requests and clear active bundle when mission/stage/death resets."""
        self.epoch = new_epoch if new_epoch is not None else (self.epoch + 1)
        if self._in_flight_cancel is not None:
            self._in_flight_cancel.set()
        self._in_flight_cancel = None
        self._in_flight_req_id = None
        self._cache.clear()
        self.active_bundle = None
        self.active_tier_idx = 0
        self.visible_l1_reading = False
        self.pending_ai_ready_note = None

    def get_cached_bundle(self, key: tuple[Any, ...]) -> GuideBundle | None:
        now = self._clock()
        entry = self._cache.get(key)
        if entry is None:
            return None
        if entry.epoch != self.epoch or entry.is_expired(now):
            self._cache.pop(key, None)
            return None
        return entry

    def on_hud_hidden(self) -> None:
        self.visible_l1_reading = False
        self.active_tier_idx = 0
        self.pending_ai_ready_note = None

    def trigger_progressive(
        self,
        coordinated: CoordinatedGuidance,
        *,
        hud_currently_visible: bool,
        force_ai_screen: bool = False,
        allow_ai: bool = True,
        game_context: dict[str, Any] | None = None,
        spawn_thread: bool = True,
    ) -> tuple[GuideBundle, HintLevel, bool]:
        """Instant local L1 / cached tier switch, plus optional background AI bundle generation.

        Returns `(bundle_to_render_now, tier_to_render, spawned_background_ai)`.
        """
        key = self.build_context_key(coordinated)
        now = self._clock()

        # Cycle tier if HUD is visible on the same non-expired bundle (and not forced re-analyze)
        if (
            hud_currently_visible
            and not force_ai_screen
            and self.active_bundle is not None
            and self.active_bundle.context_key == key
            and self.active_bundle.epoch == self.epoch
            and not self.active_bundle.is_expired(now)
            and (allow_ai or self.active_bundle.source == "local")
        ):
            self.active_tier_idx = (self.active_tier_idx + 1) % 3
            next_tier = TIER_ORDER[self.active_tier_idx]
            # If cached AI upgrade arrived silently while player was reading L1, promote it now!
            cached = self.get_cached_bundle(key) if allow_ai else None
            if cached is not None and cached.source != "local":
                self.active_bundle = cached
            self.visible_l1_reading = (next_tier == "direction")
            if next_tier != "direction":
                self.pending_ai_ready_note = None
            return self.active_bundle, next_tier, False

        # Starting fresh from L1
        self.active_tier_idx = 0
        self.pending_ai_ready_note = None
        cached = self.get_cached_bundle(key) if allow_ai and not force_ai_screen else None
        if cached is not None and cached.source != "local":
            self.active_bundle = cached
            self.visible_l1_reading = True
            return cached, "direction", False

        local_bundle = build_local_bundle(
            coordinated,
            key,
            self.epoch,
            now_mono=now,
            ttl_sec=self.cache_ttl_sec,
        )
        self.active_bundle = local_bundle
        self.visible_l1_reading = not force_ai_screen

        # Decide whether to fetch AI bundle in background whenever LLM is configured
        # (shows local L1 immediately, then silently caches AI L1/L2/L3 while reading L1)
        if not allow_ai:
            return local_bundle, "direction", False
        should_fetch_ai = self._is_configured()
        if not should_fetch_ai:
            self.last_offline_note = "离线本地指导（未配置模型密钥）"
            return local_bundle, "direction", False

        include_screen = force_ai_screen or coordinated.mission.knowledge_gap or coordinated.mission.stage_confidence == "pending_confirmation"
        self._start_request(
            coordinated=coordinated,
            local_bundle=local_bundle,
            include_screen=include_screen,
            game_context=game_context,
            spawn_thread=spawn_thread,
        )
        return local_bundle, "direction", True

    def trigger_question_or_analyze(
        self,
        coordinated: CoordinatedGuidance,
        *,
        question: str = "",
        player_correction: str = "",
        requested_tier: HintLevel = "approach",
        include_screen: bool = True,
        game_context: dict[str, Any] | None = None,
        spawn_thread: bool = True,
    ) -> tuple[bool, str | None]:
        """Start an explicit user question or screen-analysis request. Returns (started, error_if_not_started)."""
        if not self._is_configured():
            self.last_offline_note = "模型配置不可用"
            return False, "请检查 .env 中的 API 密钥、模型名和服务地址。"

        self.last_offline_note = None
        self._start_request(
            coordinated=coordinated,
            include_screen=include_screen,
            player_question=question,
            player_correction=player_correction,
            requested_tier=requested_tier,
            game_context=game_context,
            spawn_thread=spawn_thread,
        )
        return True, None

    def _start_request(
        self,
        *,
        coordinated: CoordinatedGuidance,
        include_screen: bool,
        local_bundle: GuideBundle | None = None,
        player_question: str = "",
        player_correction: str = "",
        requested_tier: HintLevel = "direction",
        game_context: dict[str, Any] | None = None,
        spawn_thread: bool = True,
    ) -> None:
        if self._in_flight_cancel is not None:
            self._in_flight_cancel.set()

        self._req_seq += 1
        req_id = self._req_seq
        req_epoch = self.epoch
        cancel_ev = threading.Event()
        self._in_flight_cancel = cancel_ev
        self._in_flight_req_id = req_id

        context_payload = {
            "mission_key": coordinated.mission.mission_key,
            "mission_title": coordinated.mission.mission_title,
            "stage_label": coordinated.mission.phase_label,
            "stage_confidence": coordinated.mission.stage_confidence,
            "local_l1": coordinated.l1_text,
            "local_l2": coordinated.l2_text,
            "evasion_phase": coordinated.evasion.phase_label,
            "wanted_level": coordinated.evasion.wanted_level,
            "evidence": coordinated.evidence,
            "uncertainties": coordinated.uncertainties,
            "avoid_actions": coordinated.avoid_actions,
            **(game_context or {}),
        }

        def _worker() -> None:
            try:
                screenshot_b64: str | None = None
                used_screen = False
                screen_note: str | None = None
                if include_screen:
                    cap = self._screen_capturer()
                    if cap.ok and cap.image_base64:
                        screenshot_b64 = cap.image_base64
                        used_screen = True
                        screen_note = f"已截取 GTA 窗口 ({cap.edition or 'unknown'}: {cap.width}x{cap.height})"
                    else:
                        screen_note = cap.error or "未能截取 GTA 窗口，已仅基于遥测与知识库分析"

                if cancel_ev.is_set():
                    return

                if local_bundle is None:
                    if include_screen and not used_screen and not player_question and not context_payload.get("telemetry_current"):
                        raise RuntimeError("缺少可用的游戏截图与实时遥测")
                    prompt = ANALYSIS_PROMPT
                    if player_question:
                        detail = {
                            "direction": "只给最重要的一步。",
                            "approach": "给出方法和简短理由。",
                            "walkthrough": "列出当前阶段的必要步骤及完成标志。",
                        }[requested_tier]
                        prompt = f"{QUESTION_PROMPT}\n{detail}\n\n玩家的问题：{player_question}"
                    if player_correction:
                        context_payload["玩家纠偏"] = player_correction
                    if screen_note and not used_screen:
                        context_payload["画面状态"] = screen_note
                    chunks: list[str] = []
                    for chunk in self._answer_streamer(prompt, context_payload, screenshot_b64, cancel_event=cancel_ev):
                        if cancel_ev.is_set():
                            return
                        chunks.append(chunk)
                        self.events.put(AsyncEvent("answer_chunk", req_epoch, req_id, message=chunk, question=player_question))
                    if cancel_ev.is_set():
                        return
                    answer = "".join(chunks)
                    if not answer.strip():
                        raise RuntimeError("模型未返回回复")
                    guide = context_payload.get("mission_guide") or {}
                    guide_note = None
                    if guide.get("mission_name") and (guide.get("walkthrough") or guide.get("steps")):
                        if guide.get("selected_by") == "last_telemetry":
                            guide_note = f"已加载候选攻略：{guide['mission_name']}（上次遥测，需结合当前画面确认）"
                        else:
                            guide_note = f"已加载攻略：{guide['mission_name']}"
                    self.events.put(AsyncEvent(
                        "answer_done", req_epoch, req_id, message=answer, question=player_question,
                        requested_tier=requested_tier, used_screen=used_screen, screen_note=screen_note, guide_note=guide_note,
                    ))
                    return

                raw_ai = self._bundle_fetcher(
                    context_payload,
                    screenshot_b64,
                    player_question=player_question,
                    player_correction=player_correction,
                    cancel_event=cancel_ev,
                )
                if cancel_ev.is_set():
                    return

                merged = merge_ai_bundle_payload(
                    raw_ai,
                    local_bundle,
                    used_screen=used_screen,
                    screen_note=screen_note,
                    now_mono=self._clock(),
                    ttl_sec=self.cache_ttl_sec,
                )
                self.events.put(
                    AsyncEvent(
                        kind="bundle_ready",
                        epoch=req_epoch,
                        request_id=req_id,
                        bundle=merged,
                        question=player_question,
                        requested_tier=requested_tier,
                    )
                )
            except InterruptedError:
                return
            except Exception as exc:
                if cancel_ev.is_set():
                    return
                self.events.put(
                    AsyncEvent(
                        kind="answer_error" if local_bundle is None else "bundle_error",
                        epoch=req_epoch,
                        request_id=req_id,
                        message=describe_api_error(exc),
                        question=player_question,
                        requested_tier=requested_tier,
                        screen_note=screen_note,
                    )
                )

        if spawn_thread:
            threading.Thread(target=_worker, daemon=True).start()
        else:
            _worker()

    def process_pending_events(self) -> list[AsyncEvent]:
        """Drain queued background events on UI thread, discarding stale epochs and protecting active L1 reading."""
        processed: list[AsyncEvent] = []
        while True:
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                break

            if ev.epoch != self.epoch or ev.request_id != self._req_seq:
                continue

            if ev.kind != "answer_chunk" and ev.request_id == self._in_flight_req_id:
                self._in_flight_req_id = None
                self._in_flight_cancel = None

            if ev.kind == "answer_done":
                self.last_offline_note = None
            elif ev.kind == "bundle_ready" and ev.bundle is not None:
                self.last_offline_note = None
                self._cache[ev.bundle.context_key] = ev.bundle
                if ev.kind == "bundle_ready" and self.visible_l1_reading and self.active_tier_idx == 0:
                    # Player is currently reading L1: silently cache without jumping L1 body!
                    self.pending_ai_ready_note = "AI L2/L3 补充已就绪（防跳屏已静默缓存，再按 Alt+G 查看）"
                    ev.kind = "bundle_silent_cached"
                else:
                    self.active_bundle = ev.bundle
                    self.active_tier_idx = TIER_ORDER.index(ev.requested_tier)
                    self.visible_l1_reading = (ev.requested_tier == "direction")
                    self.pending_ai_ready_note = None
            elif ev.kind in ("bundle_error", "answer_error"):
                self.last_offline_note = f"离线本地指导（模型请求异常：{ev.message[:60]}）"

            processed.append(ev)
        return processed
