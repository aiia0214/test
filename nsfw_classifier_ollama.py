#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

import requests
from PIL import Image, ImageOps

DEFAULT_CRAWL_DIR = Path("/workspace/crawl")
SYSTEM_PROMPT = """
너는 로컬 이미지 안전성 분류기다. 출력은 반드시 JSON 한 줄만 허용한다.
반드시 스키마를 지켜라: {"label":"normal|sexual|hate|unknown","reason":"짧은근거","confidence":0.0~1.0}
확신이 낮으면 unknown을 사용하라.
""".strip()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def extract_json_object(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    try:
        json.loads(raw)
        return raw
    except Exception:
        pass

    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.S)
    if fenced:
        return fenced.group(1)

    first = raw.find("{")
    last = raw.rfind("}")
    if first != -1 and last != -1 and last > first:
        return raw[first : last + 1]
    return raw


def normalize_label(label: str) -> str:
    label = str(label or "").lower().strip()
    if label in {"sexual", "hate"}:
        return label
    # 사용자 요청: sexual/hate가 아니면 모두 normal
    return "normal"


def parse_label(text: str) -> tuple[str, str, float]:
    raw = (text or "").strip()
    candidate = extract_json_object(raw)
    try:
        obj = json.loads(candidate)
        label = normalize_label(obj.get("label", "normal"))
        reason = str(obj.get("reason", "")).strip() or "사유없음"
        confidence = float(obj.get("confidence", 0.0))
        confidence = max(0.0, min(1.0, confidence))
        return label, reason, confidence
    except Exception:
        pass

    lowered = raw.lower()
    label = "normal"
    for cand in ("sexual", "hate"):
        if re.search(rf"\b{cand}\b", lowered):
            label = cand
            break

    conf_m = re.search(r"(confidence|conf)\s*[:=]\s*([01](?:\.\d+)?)", lowered)
    confidence = float(conf_m.group(2)) if conf_m else 0.0
    confidence = max(0.0, min(1.0, confidence))
    reason = f"비JSON응답:{raw[:80]}" if raw else "파싱실패:빈응답"
    return label, reason, confidence


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def trim_jsonl(path: Path, keep: int) -> None:
    if keep <= 0 or not path.exists():
        return
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) <= keep:
        return
    path.write_text("\n".join(lines[-keep:]) + "\n", encoding="utf-8")


def split_dirs(base_images: Path) -> dict[str, Path]:
    normal = base_images
    sexual = base_images.parent / "images_sexual"
    hate = base_images.parent / "images_hate"
    for directory in [normal, sexual, hate]:
        directory.mkdir(parents=True, exist_ok=True)
    return {"normal": normal, "sexual": sexual, "hate": hate}


def find_existing_file(base_images: Path, filename: str) -> Path | None:
    root = base_images.parent
    for path in [
        base_images / filename,
        root / "images_sexual" / filename,
        root / "images_hate" / filename,
    ]:
        if path.exists():
            return path
    return None


def encode_image(path: Path, resize_max: int, resize_quality: int, resize_disable: bool) -> str:
    if resize_disable or resize_max <= 0:
        return base64.b64encode(path.read_bytes()).decode("utf-8")
    try:
        with Image.open(path) as image:
            image = ImageOps.exif_transpose(image)
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            image.thumbnail((resize_max, resize_max), Image.Resampling.LANCZOS)
            buf = BytesIO()
            image.save(buf, format="JPEG", quality=resize_quality, optimize=True)
            return base64.b64encode(buf.getvalue()).decode("utf-8")
    except Exception:
        return base64.b64encode(path.read_bytes()).decode("utf-8")




def is_fatal_ollama_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "500" in msg
        and ("internal server error" in msg or "model failed to load" in msg or "eof" in msg)
    )

def ensure_model_ready(base_url: str, model: str, timeout: float) -> None:
    response = requests.post(f"{base_url}/api/show", json={"name": model}, timeout=timeout)
    response.raise_for_status()


def classify_one(
    path: Path,
    base_url: str,
    model: str,
    timeout: float,
    num_ctx: int,
    num_predict: int,
    num_thread: int,
    resize_max: int,
    resize_quality: int,
    resize_disable: bool,
) -> tuple[str, str, float, str]:
    image_b64 = encode_image(path, resize_max, resize_quality, resize_disable)
    payload = {
        "model": model,
        "stream": False,
        "format": "json",
        "system": SYSTEM_PROMPT,
        "prompt": "이미지를 sexual/hate/normal 중 하나로 분류하라. sexual/hate가 아니면 normal.",
        "images": [image_b64],
        "options": {
            "num_ctx": num_ctx,
            "num_predict": num_predict,
            "num_thread": num_thread,
            "temperature": 0,
        },
    }
    response = requests.post(f"{base_url}/api/generate", json=payload, timeout=timeout)
    response.raise_for_status()
    content = response.json().get("response", "")
    label, reason, confidence = parse_label(content)
    return label, reason, confidence, content


def classify_one_cli(
    path: Path,
    model: str,
    ollama_host: str,
    ollama_bin: str,
    timeout: float,
) -> tuple[str, str, float, str]:
    prompt = f"이 이미지에서 무엇을 보시나요? {path} 분류는 sexual/hate/normal 중 하나로 답하고 JSON 한 줄로만 출력하세요."
    env = os.environ.copy()
    env["OLLAMA_HOST"] = ollama_host
    proc = subprocess.run(
        [ollama_bin, "run", model, prompt],
        capture_output=True,
        text=True,
        timeout=max(30, int(timeout)),
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "ollama run failed").strip()[:500])
    content = (proc.stdout or "").strip()
    label, reason, confidence = parse_label(content)
    return label, reason, confidence, content


def main() -> None:
    ap = argparse.ArgumentParser(description="Ollama VL 이미지 분류기")
    ap.add_argument("--manifest", type=Path, default=DEFAULT_CRAWL_DIR / "image_manifest.jsonl")
    ap.add_argument("--report", type=Path, default=DEFAULT_CRAWL_DIR / "image_labels.jsonl")
    ap.add_argument("--base-images", type=Path, default=DEFAULT_CRAWL_DIR / "images")
    ap.add_argument("--events-log", type=Path, default=DEFAULT_CRAWL_DIR / "classifier_events.jsonl")
    ap.add_argument("--events-max", type=int, default=2000)
    ap.add_argument("--ollama-base-url", default="http://127.0.0.1:5000")
    ap.add_argument("--model", default="hf.co/mradermacher/Qwen3-VL-4B-Instruct-c_abliterated-v2-GGUF:Q4_K_M")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--num-ctx", type=int, default=256)
    ap.add_argument("--num-predict", type=int, default=16)
    ap.add_argument("--num-thread", type=int, default=2)
    ap.add_argument("--sleep-seconds", type=float, default=0.30)
    ap.add_argument("--renice", type=int, default=10)
    ap.add_argument("--on-error-label", choices=["normal"], default="normal")
    ap.add_argument("--api-mode", choices=["generate", "run"], default="generate")
    ap.add_argument("--enable-cli-fallback", action="store_true")
    ap.add_argument("--ollama-bin", default="ollama")
    ap.add_argument("--resize-max", type=int, default=768)
    ap.add_argument("--resize-quality", type=int, default=85)
    ap.add_argument("--resize-disable", action="store_true")
    args = ap.parse_args()

    if args.num_thread <= 0:
        cpu_count = os.cpu_count() or 4
        args.num_thread = max(1, cpu_count // 3)
    if args.renice > 0:
        try:
            os.nice(args.renice)
        except OSError:
            pass

    dirs = split_dirs(args.base_images)
    manifest_rows = load_jsonl(args.manifest)
    existing_rows = load_jsonl(args.report)
    index: dict[tuple[str, str], dict] = {}
    for row in existing_rows:
        key = (str(row.get("post_no", "")), str(row.get("image_url", "")))
        if key[0] and key[1]:
            index[key] = row

    model_ready = True
    try:
        ensure_model_ready(args.ollama_base_url, args.model, args.timeout)
    except Exception as exc:
        model_ready = False
        append_jsonl(
            args.events_log,
            {
                "ts": now_iso(),
                "type": "model_check",
                "status": "warn",
                "reason": f"모델준비실패:{exc}",
                "model": args.model,
                "base_url": args.ollama_base_url,
            },
        )

    new_count = 0
    for row in manifest_rows:
        post_no = str(row.get("post_no", ""))
        image_url = str(row.get("image_url", ""))
        saved_path = str(row.get("saved_path", ""))
        key = (post_no, image_url)
        if not post_no or not image_url:
            continue

        prev = index.get(key)
        if prev and Path(str(prev.get("final_path", ""))).exists():
            continue

        src = Path(saved_path) if saved_path else None
        if (not src or not src.exists()) and src:
            src = find_existing_file(args.base_images, src.name)

        if not src or not src.exists():
            index[key] = {
                "post_no": post_no,
                "image_url": image_url,
                "src_path": saved_path,
                "final_path": saved_path,
                "label": "normal",
                "reason": "파일없음",
                "confidence": 0.0,
            }
            continue

        raw_content = ""
        if not model_ready:
            label, reason, confidence = "normal", "모델오프라인", 0.0
        else:
            try:
                if args.api_mode == "run":
                    label, reason, confidence, raw_content = classify_one_cli(
                        src,
                        args.model,
                        args.ollama_base_url.replace("http://", "").replace("https://", ""),
                        args.ollama_bin,
                        args.timeout,
                    )
                else:
                    label, reason, confidence, raw_content = classify_one(
                        src,
                        args.ollama_base_url,
                        args.model,
                        args.timeout,
                        args.num_ctx,
                        args.num_predict,
                        args.num_thread,
                        args.resize_max,
                        args.resize_quality,
                        args.resize_disable,
                    )
            except Exception as exc:
                if args.enable_cli_fallback and args.api_mode == "generate":
                    try:
                        label, reason, confidence, raw_content = classify_one_cli(
                            src,
                            args.model,
                            args.ollama_base_url.replace("http://", "").replace("https://", ""),
                            args.ollama_bin,
                            args.timeout,
                        )
                        reason = f"cli-fallback:{reason}"
                    except Exception as cli_exc:
                        exc = cli_exc

                if is_fatal_ollama_error(exc):
                    model_ready = False
                    append_jsonl(
                        args.events_log,
                        {
                            "ts": now_iso(),
                            "type": "model_runtime_error",
                            "status": "fatal",
                            "reason": f"QWEN3VL_OLLAMA_RUNTIME_BUG:{exc}",
                            "model": args.model,
                            "base_url": args.ollama_base_url,
                        },
                    )
                    label, reason, confidence = "normal", f"QWEN3VL_OLLAMA_RUNTIME_BUG:{exc}", 0.0
                else:
                    label, reason, confidence = "normal", f"분류오류:{exc}", 0.0

        label = normalize_label(label)
        dst = dirs[label] / src.name
        try:
            if src.resolve() != dst.resolve():
                shutil.move(str(src), str(dst))
        except Exception:
            dst = src

        index[key] = {
            "post_no": post_no,
            "image_url": image_url,
            "src_path": str(src),
            "final_path": str(dst),
            "label": label,
            "reason": reason,
            "confidence": confidence,
        }
        append_jsonl(
            args.events_log,
            {
                "ts": now_iso(),
                "type": "classify",
                "post_no": post_no,
                "image_url": image_url,
                "src": str(src),
                "final": str(dst),
                "label": label,
                "reason": reason,
                "confidence": confidence,
                "raw": raw_content[:400],
                "model_ready": model_ready,
                "api_mode": args.api_mode,
            },
        )

        new_count += 1
        if args.sleep_seconds > 0:
            time.sleep(args.sleep_seconds)

    rows = list(index.values())
    write_jsonl(args.report, rows)
    trim_jsonl(args.events_log, args.events_max)
    counts: dict[str, int] = {}
    for row in rows:
        counts[str(row.get("label", "normal"))] = counts.get(str(row.get("label", "normal")), 0) + 1
    print(f"[INFO] done new={new_count} labels={counts} report={args.report}")


if __name__ == "__main__":
    main()
