"""Streaming and structured-bundle client for DeepSeek / Paratera chat completions endpoints."""

from __future__ import annotations

import argparse
import base64
from collections.abc import Iterator
import json
import os
from pathlib import Path
import re
import sys
import threading
import urllib.error
import urllib.request
from typing import Any


API_URL = "https://api.deepseek.com/chat/completions"
PARATERA_BASE_URL = "https://llmapi.paratera.com"
API_ENV_PATH = Path(__file__).resolve().parents[1] / ".env"

MISSION_GUIDE_RULE = (
    "把 mission_guide 当作攻略资料。若玩家点名了任务，以该任务为准。"
    "selected_by 为 last_telemetry 时，攻略只代表上一次读取到的任务。以眼前画面或玩家描述确认，"
    "画面不同则忽略这份候选攻略，线索不足则请求确认当前目标。"
    "用画面、任务标记或玩家最后描述定位当前进度。玩家问某个具体操作时直接回答该操作；"
    "有 requested_section 时先回答对应路线。到达现场后跳过开车到场等已完成步骤。"
    "找入口时指出能辨认的地标和接下来的移动路线。明确区分可选金牌目标与推进任务的必需动作。"
    "用本次截图确认地图是否打开、角色是否已进屋或是否已找到入口。画面无法确认方位时，用攻略里的固定地标引导。"
    "抢劫路线未确认时先确认路线，避免混用各路线的步骤。玩法细节标注为待确认时，保留这一限制。"
)
WANTED_GUIDE_RULE = (
    "wanted_guide 只用于 GTA V 故事模式。实时警情与任务限制优先。优先回答玩家询问的情景，"
    "区分题设星级与实时星级。攻略里的车库、隧道等名称只供查阅，不能据此认定附近有入口、"
    "有车可换、该处已经解锁或能够通行。喷漆、存档和换车须核对各自前提。"
    "指定任务车或队友必须保留时，按任务要求行动。通缉星标在右上角，警方视线锥在左下角小地图。"
    "根据星标与游戏反馈判断结果，禁止固定消星倒计时。"
)

_COORD_PAREN_RE = re.compile(
    r"[（(]\s*(?:坐标|位置|pos(?:ition)?|coord)?\s*约?\s*-?\d+(?:\.\d+)?\s*[,，]\s*-?\d+(?:\.\d+)?\s*[,，]\s*-?\d+(?:\.\d+)?\s*[)）]",
    re.IGNORECASE,
)
_DEG_PAREN_RE = re.compile(r"[（(]\s*约?\s*[+-]?\d+(?:\.\d+)?\s*(?:°|度)\s*[)）]")
_DEG_INLINE_RE = re.compile(r"(?:约\s*)?[+-]?\d+(?:\.\d+)?\s*°\s*的?")


BUNDLE_SYSTEM_PROMPT = """\
你是「引路人」，GTA V（支持 Legacy 与 Enhanced 单机故事模式）的低延迟中文战术助手。

必须严格遵守以下规则：
1. 事实与不确定性分层：
   - 严格区分 [遥测事实]、[知识库]、[画面推断] 与 [玩家纠偏]。
   - 若存在 `[玩家纠偏]`，无条件以其陈述的地点/阶段/约束为准。
   - 信息不足、过场动画或画面不清时，明确说明“待确认”，绝不编造。
2. 禁止默认隧道套话与虚构元素：
   - 严禁默认推荐“找隧道 / 去地铁 / 钻桥底 / 找改车王”或给出固定几秒后一定消星的倒计时承诺。
   - 仅当策略需要且事实明确时给出实时驾驶或步行决策（切视线、减速评估下车、单轮爆胎稳控不盲目跳车、保留任务指定车辆）。
   - 没有道路拓扑数据时，不得虚构“前方 XX 米左转/右转”；没有附近空闲民用车数据时，不得虚构“前方有车可换”。
3. 三层严格渐进（绝不提前剧透后续剧情，绝不把整篇攻略一次塞入面板）：
   - `direction`（L1 · 仅一句最优先行动，<= 45 字）：只给当前眼前最重要的一句话行动，不展开长篇原因或后续剧情。
   - `approach`（L2 · 方法、简短理由与禁忌，<= 120 字）：说明为什么这样做、当前应避免什么、何时重新判断。
   - `walkthrough`（L3 · 当前阶段分步细节与来源）：仅针对当前阶段输出 2~4 条编号步骤、完成判断、证据与 `source_ref`；严禁泄露未来关卡或后续剧情反转。
4. 按键规范：
   - 优先照抄游戏截图左上角提示，不把 E 当成通用互动键；用户可能改过键位，仅在明确时标为默认 PC 键位（F 上下车、Q 掩体、方向键上手机、Esc 地图）。
5. 空间表达：禁止输出裸三维坐标 `(x, y, z)` 或角度数字 `°`。

严格输出一个合法 JSON 对象（不要加 markdown 代码块围栏）：
{
  "stage_label": "当前阶段中文名（如：战斗 / 脱离视线 / 阶段待确认）",
  "direction": {"title": "简短中文标题(4-14字)", "body": "L1 一句话当前最重要行动"},
  "approach": {"title": "简短中文标题", "body": "L2 方法、简短理由、避免事项与重判条件"},
  "walkthrough": {"title": "简短中文标题", "body": "1. ...\n2. ...\n3. ...", "source_ref": "来源说明或 null"},
  "uncertainties": ["如有缺失或待确认项列出，否则 []"]
}
"""

ANALYSIS_PROMPT = """\
你是 GTA V 单机故事模式的中文任务助手。先读游戏截图底部的任务目标、左上角操作提示和小地图，再用当前遥测、任务标记和任务资料交叉确认。
攻略是参考，结合眼前画面判断进度。没有截图或实时遥测时说明缺少哪项证据。过场、暂停或画面不清时，给出能确认目标的下一步。避免剧透。
只输出以下三行纯文本，每行给出具体内容：
当前任务：任务名和眼前目标，无法确认时如实说明。
下一步：一个具体动作，尽量带上画面可辨认的目标、位置或标记。
按键：优先照抄游戏画面中的操作提示，区分按一下、长按或松开。只有操作明确时才写默认 PC 键位，不确定时写需要查哪个操作。
"""

QUESTION_PROMPT = (
    "你是 GTA V 单机故事模式的中文助手。直接回答玩家的问题，结合已提供的游戏截图、实时遥测和任务资料。"
    "以玩家纠偏为准，依据不足时说明还需确认什么，避免剧透。"
)


def load_api_env(path: Path = API_ENV_PATH) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def describe_api_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        try:
            body = exc.read(4096).decode("utf-8", "replace")
        except OSError:
            body = ""
        try:
            error = json.loads(body).get("error")
            body = error.get("message", body) if isinstance(error, dict) else (error or body)
        except (ValueError, AttributeError):
            pass
        detail = f"模型 API 返回 HTTP {exc.code} {body}".strip()
    elif isinstance(exc, urllib.error.URLError):
        detail = f"连不上模型 API：{exc.reason}"
    else:
        detail = str(exc)
    for name in ("PARATERA_API_KEY", "DEEPSEEK_API_KEY"):
        key = os.environ.get(name, "").strip()
        if key:
            detail = detail.replace(key, "[已隐藏]")
    return detail[:500]


def sanitize_player_text(text: str) -> str:
    if not text:
        return ""
    cleaned = _COORD_PAREN_RE.sub("", text)
    cleaned = _DEG_PAREN_RE.sub("", cleaned)
    cleaned = _DEG_INLINE_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def resolve_api_endpoint() -> tuple[str, str, str, Any]:
    api_key = os.environ.get("PARATERA_API_KEY", "").strip()
    if api_key:
        base_url = os.environ.get("PARATERA_BASE_URL", PARATERA_BASE_URL).strip().rstrip("/")
        if base_url != PARATERA_BASE_URL:
            raise RuntimeError("PARATERA_BASE_URL 必须为 https://llmapi.paratera.com")
        url = base_url + "/v1/chat/completions"
        model = os.environ.get("PARATERA_MODEL", "").strip()
        if not model:
            raise RuntimeError("请在 .env 中配置 PARATERA_MODEL")
        open_request = urllib.request.build_opener(_NoRedirect()).open
        return url, model, api_key, open_request

    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key or api_key == "your_key_here":
        raise RuntimeError("请在 .env 中配置 DEEPSEEK_API_KEY 或 PARATERA_API_KEY")
    url = API_URL
    model = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash").strip() or "deepseek-flash"
    return url, model, api_key, urllib.request.build_opener(_NoRedirect()).open


def is_llm_configured() -> bool:
    try:
        resolve_api_endpoint()
        return True
    except RuntimeError:
        return False


def _default_timeout(override: float | None = None) -> float:
    if override is not None and override > 0:
        return float(override)
    env_val = os.environ.get("COPILOT_API_TIMEOUT_SEC", "").strip()
    if env_val:
        try:
            v = float(env_val)
            if v > 0:
                return v
        except ValueError:
            pass
    return 28.0


def stream_multimodal(
    prompt: str,
    context: dict,
    screenshot_base64: str | None = None,
    *,
    image_mime_type: str = "image/jpeg",
    timeout: float | None = None,
    cancel_event: threading.Event | None = None,
) -> Iterator[str]:
    url, model, api_key, open_request = resolve_api_endpoint()
    parts = [prompt]
    if context.get("mission_guide"):
        parts.append(MISSION_GUIDE_RULE)
    if context.get("wanted_guide"):
        parts.append(WANTED_GUIDE_RULE)
    parts.append("Telemetry and tactical context:\n" + json.dumps(context, ensure_ascii=False))
    message: Any = "\n\n".join(parts)
    if screenshot_base64 is not None:
        message = [
            {"type": "text", "text": message},
            {"type": "image_url", "image_url": {"url": f"data:{image_mime_type};base64,{screenshot_base64}"}},
        ]
    payload = {
        "model": model,
        "stream": True,
        "messages": [{"role": "user", "content": message}],
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        method="POST",
    )
    eff_timeout = _default_timeout(timeout)
    if cancel_event is not None and cancel_event.is_set():
        return
    with open_request(request, timeout=eff_timeout) as response:
        for raw in response:
            if cancel_event is not None and cancel_event.is_set():
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if chunk == "[DONE]":
                break
            try:
                event = json.loads(chunk)
                if event.get("error"):
                    detail = str(event["error"]).replace(api_key, "[已隐藏]")
                    raise RuntimeError(f"模型 API 返回错误：{detail[:500]}")
                content = event.get("choices", [{}])[0].get("delta", {}).get("content", "")
            except (json.JSONDecodeError, IndexError, AttributeError):
                continue
            if isinstance(content, str) and content:
                yield content


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(text[start : end + 1])
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("模型未返回合法 JSON")


def request_structured_bundle(
    context: dict[str, Any],
    screenshot_base64: str | None = None,
    *,
    player_question: str = "",
    player_correction: str = "",
    timeout: float | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Request a single structured L1/L2/L3 JSON bundle with timeout & cancellation support."""
    url, model, api_key, open_request = resolve_api_endpoint()
    parts = [BUNDLE_SYSTEM_PROMPT]
    if context.get("mission_guide"):
        parts.append(MISSION_GUIDE_RULE)
    if context.get("wanted_guide"):
        parts.append(WANTED_GUIDE_RULE)
    if player_correction:
        parts.append(f"[玩家纠偏 - 最高优先级]\n{player_correction}")
    if player_question:
        parts.append(f"[玩家当前提问]\n{player_question}")
    parts.append("[上下文数据]\n" + json.dumps(context, ensure_ascii=False))
    user_text = "\n\n".join(parts)

    if screenshot_base64 is not None:
        user_content: Any = [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + screenshot_base64}},
        ]
    else:
        user_content = user_text

    payload = {
        "model": model,
        "stream": False,
        "messages": [{"role": "user", "content": user_content}],
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        method="POST",
    )
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("请求已取消")
    eff_timeout = _default_timeout(timeout)
    with open_request(request, timeout=eff_timeout) as response:
        raw_body = response.read().decode("utf-8", "replace")
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("请求已取消")
    resp_json = json.loads(raw_body)
    if resp_json.get("error"):
        detail = str(resp_json["error"]).replace(api_key, "[已隐藏]")
        raise RuntimeError(f"模型 API 返回错误：{detail[:500]}")
    content = (resp_json.get("choices") or [{}])[0].get("message", {}).get("content", "")
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("模型返回为空")

    try:
        parsed = _extract_json_object(content)
    except ValueError:
        cleaned = sanitize_player_text(content)
        return {
            "stage_label": str(context.get("stage_label") or "AI 补充"),
            "direction": {"title": "AI 当前行动建议", "body": cleaned[:120]},
            "approach": {"title": "AI 补充说明", "body": cleaned[:320]},
            "walkthrough": {"title": "AI 详细答复", "body": cleaned, "source_ref": "AI 画面/上下文分析"},
            "uncertainties": [],
        }

    for tier in ("direction", "approach", "walkthrough"):
        node = parsed.get(tier)
        if isinstance(node, dict):
            node["title"] = sanitize_player_text(str(node.get("title") or ""))
            node["body"] = sanitize_player_text(str(node.get("body") or ""))
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="用项目 .env 直接调用模型 API，无需打开游戏或悬浮面板。")
    parser.add_argument("prompt", help="发给模型的问题")
    parser.add_argument("--image", type=Path, help="附带一张本地 JPG 或 PNG 图像")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    try:
        load_api_env()
        b64 = None
        mime_type = "image/jpeg"
        if args.image:
            suffix = args.image.suffix.lower()
            if suffix not in (".jpg", ".jpeg", ".png"):
                raise ValueError("图像必须为 JPG 或 PNG")
            mime_type = "image/png" if suffix == ".png" else "image/jpeg"
            b64 = base64.b64encode(args.image.read_bytes()).decode("ascii")
        received = False
        for chunk in stream_multimodal(args.prompt, {}, b64, image_mime_type=mime_type):
            print(chunk, end="", flush=True)
            received = True
        if not received:
            raise RuntimeError("模型未返回回复")
        print()
        return 0
    except Exception as exc:
        print(describe_api_error(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
