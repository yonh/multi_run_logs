"""Local LM Studio VLM client and MAI mobile-use protocol parser."""

from __future__ import annotations

import base64
import io
import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Optional

from PIL import Image

MAI_MOBILE_SYSTEM_PROMPT = """You are a mobile GUI agent. You receive a task instruction, a screenshot, and optional action history.
You must decide the next single GUI action.
The screenshot coordinate system is normalized to 999×999: x and y are integers from 0 to 999, where [0,0] is top-left and [999,999] is bottom-right.
Output exactly one action in this format:
<thinking>brief visual reasoning</thinking><tool_call>{"name":"mobile_use","arguments":{"action":"click","coordinate":[x,y]}}</tool_call>
Supported mobile_use actions:
- click: arguments {"action":"click","coordinate":[x,y]}
- long_press: arguments {"action":"long_press","coordinate":[x,y]}
- swipe: arguments {"action":"swipe","coordinate":[x1,y1],"coordinate2":[x2,y2]}
- type: arguments {"action":"type","text":"..."}
- system_button: arguments {"action":"system_button","button":"back|home|menu|enter"}
- wait: arguments {"action":"wait"}
- terminate: arguments {"action":"terminate","status":"success|failure"}
- answer: arguments {"action":"answer","text":"..."}
Rules:
- Output exactly one tool_call.
- Do not output pixel coordinates; use only normalized 0..999 coordinates.
- Choose the safest action. Never click withdrawal, install, payment, finance, video-reward, or reward-claim buttons.
- If the requested target is not visible, use terminate with status failure instead of guessing.
"""


class LMStudioError(RuntimeError):
    pass


@dataclass
class MobileUseAction:
    action: str
    arguments: dict[str, Any]
    raw_tool_call: dict[str, Any]
    thinking: str = ""

    @property
    def coordinate(self) -> Optional[tuple[float, float]]:
        raw = self.arguments.get("coordinate")
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            return None
        try:
            return float(raw[0]), float(raw[1])
        except (TypeError, ValueError):
            return None

    @property
    def coordinate2(self) -> Optional[tuple[float, float]]:
        raw = self.arguments.get("coordinate2")
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            return None
        try:
            return float(raw[0]), float(raw[1])
        except (TypeError, ValueError):
            return None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "action": self.action,
            "arguments": self.arguments,
            "thinking": self.thinking,
        }
        if self.coordinate is not None:
            out["coordinate"] = [self.coordinate[0], self.coordinate[1]]
        if self.coordinate2 is not None:
            out["coordinate2"] = [self.coordinate2[0], self.coordinate2[1]]
        return out


@dataclass
class VLMInference:
    model: str
    latency_ms: float
    content: str
    action: Optional[MobileUseAction] = None
    parse_error: Optional[str] = None
    finish_reason: Optional[str] = None
    usage: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.action is not None and self.parse_error is None

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "latency_ms": round(self.latency_ms, 1),
            "ok": self.ok,
            "parse_error": self.parse_error,
            "finish_reason": self.finish_reason,
            "usage": self.usage,
            "content": self.content,
            "action": self.action.to_dict() if self.action else None,
        }


def _extract_tag(text: str, tag: str) -> Optional[str]:
    match = re.search(rf"<{tag}>\s*(.*?)\s*</{tag}>", text, flags=re.DOTALL | re.IGNORECASE)
    return match.group(1) if match else None


def parse_mai_mobile_action(text: str) -> MobileUseAction:
    thinking = _extract_tag(text, "thinking") or ""
    tool_text = _extract_tag(text, "tool_call")
    if tool_text is None:
        match = re.search(r"\{\s*\"name\"\s*:\s*\"mobile_use\".*\}", text, flags=re.DOTALL)
        if not match:
            raise ValueError("missing <tool_call> mobile_use JSON")
        tool_text = match.group(0)
    try:
        payload = json.loads(tool_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid mobile_use JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("tool_call payload must be an object")
    if payload.get("name") == "mobile_use":
        args = payload.get("arguments")
    elif isinstance(payload.get("mobile_use"), dict):
        args = payload.get("mobile_use")
    else:
        raise ValueError("tool_call is not a mobile_use call")
    if not isinstance(args, dict):
        raise ValueError("mobile_use arguments must be an object")
    action = str(args.get("action") or "").strip()
    if not action:
        raise ValueError("mobile_use action missing")
    if action in {"click", "long_press", "swipe", "drag"}:
        parsed = MobileUseAction(action, args, payload, thinking=thinking)
        if parsed.coordinate is None:
            raise ValueError(f"{action} missing valid coordinate")
    return MobileUseAction(action, args, payload, thinking=thinking)


def normalized_point_to_frame(
    point: tuple[float, float],
    frame_w: int,
    frame_h: int,
    coordinate_scale: int = 999,
) -> tuple[int, int]:
    if coordinate_scale <= 0:
        raise ValueError("coordinate_scale must be positive")
    x, y = point
    x = max(0.0, min(float(coordinate_scale), float(x)))
    y = max(0.0, min(float(coordinate_scale), float(y)))
    fx = round((x / coordinate_scale) * max(0, frame_w - 1))
    fy = round((y / coordinate_scale) * max(0, frame_h - 1))
    return int(fx), int(fy)


def encode_image_jpeg_b64(img: Image.Image, quality: int = 90) -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class LMStudioVLMClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:1234/v1",
        model: str = "mai-ui-2b-v2",
        timeout_s: float = 45.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s

    def chat_with_image(
        self,
        img: Image.Image,
        instruction: str,
        history: str = "",
        system_prompt: str = MAI_MOBILE_SYSTEM_PROMPT,
        max_tokens: int = 384,
        temperature: float = 0.0,
    ) -> dict[str, Any]:
        user_text = instruction.strip()
        if history.strip():
            user_text += "\n\nAction history:\n" + history.strip()
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": "data:image/jpeg;base64," + encode_image_jpeg_b64(img)
                            },
                        },
                        {"type": "text", "text": user_text},
                    ],
                },
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        raw = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=raw,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            raise LMStudioError(f"LM Studio HTTP {exc.code}: {detail[:500]}") from exc
        except urllib.error.URLError as exc:
            raise LMStudioError(f"LM Studio connection failed: {exc}") from exc
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            raise LMStudioError(f"LM Studio returned invalid JSON: {body[:300]}") from exc
        if not isinstance(parsed, dict):
            raise LMStudioError("LM Studio returned non-object JSON")
        return parsed

    def infer_mobile_action(
        self,
        img: Image.Image,
        instruction: str,
        history: str = "",
        system_prompt: str = MAI_MOBILE_SYSTEM_PROMPT,
        max_tokens: int = 384,
        temperature: float = 0.0,
    ) -> VLMInference:
        t0 = time.monotonic()
        resp = self.chat_with_image(
            img,
            instruction,
            history=history,
            system_prompt=system_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        latency_ms = (time.monotonic() - t0) * 1000.0
        choices = resp.get("choices") or []
        content = ""
        finish_reason = None
        if choices and isinstance(choices[0], dict):
            message = choices[0].get("message") or {}
            raw_content = message.get("content", "")
            if isinstance(raw_content, str):
                content = raw_content
            elif isinstance(raw_content, list):
                parts = []
                for item in raw_content:
                    if isinstance(item, dict) and isinstance(item.get("text"), str):
                        parts.append(item["text"])
                content = "".join(parts)
            finish_reason = choices[0].get("finish_reason")
        action = None
        parse_error = None
        try:
            action = parse_mai_mobile_action(content)
        except ValueError as exc:
            parse_error = str(exc)
        return VLMInference(
            model=self.model,
            latency_ms=latency_ms,
            content=content,
            action=action,
            parse_error=parse_error,
            finish_reason=finish_reason,
            usage=resp.get("usage") or {},
        )
