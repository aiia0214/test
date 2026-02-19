#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests
from flask import Flask, jsonify, redirect, render_template_string, request, send_from_directory, url_for

from crawler import DCBaseballCrawler, DEFAULT_CRAWL_DIR, save_jsonl, save_text_posts

HTML = """
<!doctype html><html lang='ko'><head><meta charset='utf-8'><title>normal image viewer</title>
<style>
body{font-family:sans-serif;max-width:1080px;margin:20px auto;padding:0 12px}
img{max-width:220px;margin:4px;border:1px solid #ddd}
.meta{color:#666;font-size:13px}
.pager a{margin-right:8px}
code{background:#f2f2f2;padding:2px 4px;border-radius:4px}
</style>
</head><body>
<h2>포트 5001 - 일반(normal) 이미지 전용</h2>
<p class='meta'>자동 수집: {{ auto_status }}</p>
<p class='meta'>Ollama API: {{ ollama_base_url }}, Model: {{ ollama_model }}</p>
<p class='meta'>분류 모드: <code>{{ api_mode }}</code> (generate 실패 시 run fallback: {{ cli_fallback }})</p>
<p class='meta'>Ollama 상태: <b>{{ ollama_status }}</b></p>
<p class='meta'>분류 현황: normal {{ label_counts.normal }} / sexual {{ label_counts.sexual }} / hate {{ label_counts.hate }} / pending {{ pending_count }}</p>
<p class='meta'>실시간 분류 로그: <a href='http://{{ request.host.split(":")[0] }}:{{ debug_port }}' target='_blank'>포트 {{ debug_port }}</a></p>
{% if last_event %}<p class='meta'>최근 분류: <code>{{ last_event }}</code></p>{% endif %}
{% if message %}<p><b>{{ message }}</b></p>{% endif %}

<form method='post' action='{{ url_for("crawl_once") }}'>
  <button type='submit'>수동 1회 수집 실행</button>
</form>
<hr>

<div class='pager'>
  <b>페이지:</b>
  {% if page > 1 %}
    <a href='{{ url_for("index", page=page-1) }}'>이전</a>
  {% endif %}
  <span>{{ page }} / {{ total_pages }}</span>
  {% if page < total_pages %}
    <a href='{{ url_for("index", page=page+1) }}'>다음</a>
  {% endif %}
</div>
<p class='meta'>총 {{ total_posts }}개 글 중 현재 {{ posts|length }}개 표시 (페이지당 {{ per_page }}개)</p>

{% for post in posts %}
<article>
<h3>{{ post.title }}</h3>
<div class='meta'>번호 {{ post.post_no }} | 작성자 {{ post.nickname }}</div>
<p>{{ post.content_text }}</p>
{% for image in post["images"] %}
<a href='{{ image.url }}' target='_blank'><img src='{{ image.local }}' loading='lazy'></a>
{% endfor %}
</article><hr>
{% else %}<p>게시글이 없습니다.</p>{% endfor %}
</body></html>
"""

DEBUG_HTML = """
<!doctype html><html lang='ko'><head><meta charset='utf-8'><title>classifier debug</title>
<meta http-equiv='refresh' content='3'>
<style>
body{font-family:monospace;max-width:1200px;margin:20px auto;padding:0 12px}
pre{white-space:pre-wrap;word-break:break-word;background:#111;color:#eee;padding:10px}
</style>
</head><body>
<h3>포트 {{ debug_port }} - 분류 실시간 로그</h3>
<p>events: {{ count }} / showing latest {{ shown }}</p>
<h4>classifier events</h4>
<pre>{{ content }}</pre>
<h4>ollama server log tail</h4>
<pre>{{ ollama_tail }}</pre>
<h4>troubleshooting</h4>
<pre>{{ tips }}</pre>
</body></html>
"""


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def tail_text(path: Path, keep_lines: int = 200) -> str:
    if not path.exists():
        return "(ollama log not found)"
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    if not lines:
        return "(ollama log empty)"
    return "\n".join(lines[-keep_lines:])


def normalize_label(label: str) -> str:
    if str(label).lower().strip() in {"sexual", "hate"}:
        return str(label).lower().strip()
    return "normal"


def merge_posts(existing: list[dict], new_rows: list[dict], keep: int) -> list[dict]:
    merged = new_rows + existing
    out: list[dict] = []
    seen: set[str] = set()
    for row in merged:
        key = str(row.get("post_no", ""))
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= keep:
            break
    return out


def merge_manifest(existing: list[dict], new_rows: list[dict], keep: int) -> list[dict]:
    merged = new_rows + existing
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for row in merged:
        key = (str(row.get("post_no", "")), str(row.get("image_url", "")))
        if not key[0] or not key[1] or key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= keep:
            break
    return out


def ollama_health(base_url: str) -> str:
    try:
        r = requests.get(f"{base_url}/api/version", timeout=2)
        r.raise_for_status()
        return f"정상(version={r.json().get('version','unknown')})"
    except Exception:
        return "오프라인/연결실패"


def have_taskset() -> bool:
    return shutil.which("taskset") is not None


def run_crawl_and_classify(app: Flask) -> tuple[int, int, str]:
    crawler = DCBaseballCrawler(
        delay=app.config["delay"],
        timeout=app.config["timeout"],
        gallery_id=app.config["gallery_id"],
        min_image_bytes=app.config["min_image_bytes"],
        min_image_maxdim=app.config["min_image_maxdim"],
    )
    posts = crawler.crawl(1, app.config["crawl_pages"], app.config["max_posts_per_run"])

    output_text = Path(app.config["output_text"])
    image_manifest = Path(app.config["image_manifest"])
    output_images = Path(app.config["output_images"])

    save_text_posts(merge_posts(read_jsonl(output_text), posts, app.config["keep_posts"]), output_text)

    new_manifest = crawler.download_images(posts, output_images)
    save_jsonl(
        merge_manifest(read_jsonl(image_manifest), new_manifest, app.config["keep_manifest"]),
        image_manifest,
    )

    cmd = [
        sys.executable,
        "nsfw_classifier_ollama.py",
        "--manifest",
        app.config["image_manifest"],
        "--report",
        app.config["image_labels"],
        "--base-images",
        app.config["output_images"],
        "--events-log",
        app.config["events_log"],
        "--events-max",
        str(app.config["events_max"]),
        "--ollama-base-url",
        app.config["ollama_base_url"],
        "--model",
        app.config["ollama_model"],
        "--timeout",
        str(app.config["timeout_classifier"]),
        "--num-ctx",
        str(app.config["num_ctx"]),
        "--num-predict",
        str(app.config["num_predict"]),
        "--num-thread",
        str(app.config["num_thread"]),
        "--sleep-seconds",
        str(app.config["sleep_seconds"]),
        "--renice",
        str(app.config["renice"]),
        "--on-error-label",
        app.config["on_error_label"],
        "--api-mode",
        app.config["api_mode"],
        "--ollama-bin",
        app.config["ollama_bin"],
        "--resize-max",
        str(app.config["resize_max"]),
        "--resize-quality",
        str(app.config["resize_quality"]),
    ]
    if app.config.get("enable_cli_fallback"):
        cmd.append("--enable-cli-fallback")
    if app.config["resize_disable"]:
        cmd.append("--resize-disable")

    cpuset = str(app.config.get("classifier_cpuset") or "").strip()
    if cpuset and have_taskset():
        cmd = ["taskset", "-c", cpuset] + cmd

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        return len(posts), len(new_manifest), ""

    lines = (proc.stderr or proc.stdout or "").strip().splitlines()
    return len(posts), len(new_manifest), (lines[-1] if lines else "원인 미상")


def background_worker(app: Flask) -> None:
    while True:
        with app.app_context():
            lock: threading.Lock = app.config["crawl_lock"]
            if lock.acquire(blocking=False):
                try:
                    count_posts, count_images, detail = run_crawl_and_classify(app)
                    app.config["last_run_message"] = (
                        f"자동수집 완료: 글 {count_posts}건 / 새 이미지 {count_images}건"
                        + (f" / 분류실패: {detail[:160]}" if detail else "")
                    )
                finally:
                    lock.release()
        time.sleep(app.config["auto_interval"])


def last_event_summary(events_log: Path) -> str:
    if not events_log.exists():
        return ""
    lines = [line for line in events_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        return ""
    try:
        obj = json.loads(lines[-1])
    except Exception:
        return lines[-1][:200]
    return (
        f"{obj.get('ts','')} label={obj.get('label','')} post={obj.get('post_no','')} "
        f"reason={str(obj.get('reason',''))[:80]}"
    )


def build_debug_app(args) -> Flask:
    app = Flask("classifier_debug")
    events_log = Path(args.events_log)
    ollama_log = Path(args.ollama_log)

    @app.get("/")
    def debug_index():
        lines = [line for line in events_log.read_text(encoding="utf-8").splitlines() if line.strip()] if events_log.exists() else []
        shown = lines[-200:]
        tail = tail_text(ollama_log, keep_lines=150)
        tips = ""
        if "qwen3vl" in tail.lower() and ("panic" in tail.lower() or "model failed to load" in tail.lower()):
            tips = (
                "Qwen3-VL Ollama runtime crash detected.\n"
                "권장 조치:\n"
                "1) Ollama 최신/안정 버전 교차 테스트 (upgrade/downgrade).\n"
                "2) CPU 전용 강제: OLLAMA_LLM_LIBRARY=cpu CUDA_VISIBLE_DEVICES='' 로 재기동.\n"
                "3) ollama run hf.co/mradermacher/Qwen3-VL-4B-Instruct-c_abliterated-v2-GGUF:Q4_K_M 로 모델 재설치.\n"
                "4) 동일 모델을 llama.cpp server로 교차 검증해 모델 파일/런타임 문제 분리.\n"
            )
        return render_template_string(
            DEBUG_HTML,
            debug_port=args.debug_port,
            count=len(lines),
            shown=len(shown),
            content="\n".join(shown),
            ollama_tail=tail,
            tips=tips,
        )

    @app.get("/api/events")
    def debug_events():
        limit = max(1, min(1000, int(request.args.get("limit", "100"))))
        lines = [line for line in events_log.read_text(encoding="utf-8").splitlines() if line.strip()] if events_log.exists() else []
        rows = []
        for line in lines[-limit:]:
            try:
                rows.append(json.loads(line))
            except Exception:
                rows.append({"raw": line})
        return jsonify({"count": len(lines), "rows": rows, "ollama_log": str(ollama_log)})

    @app.get("/api/ollama-log")
    def debug_ollama_log():
        return jsonify({"path": str(ollama_log), "tail": tail_text(ollama_log, keep_lines=200)})

    return app


def build_app(args) -> Flask:
    app = Flask(__name__)
    app.config.update(vars(args))
    app.config["crawl_lock"] = threading.Lock()
    app.config["last_run_message"] = ""

    @app.route("/")
    def index():
        posts = read_jsonl(Path(app.config["output_text"]))
        labels = read_jsonl(Path(app.config["image_labels"]))
        manifest_rows = read_jsonl(Path(app.config["image_manifest"]))
        normal_dir = Path(app.config["output_images"]).resolve()

        images_by_post: dict[str, list[dict]] = {}
        label_counts = {"normal": 0, "sexual": 0, "hate": 0}
        labeled_keys: set[tuple[str, str]] = set()
        for row in labels:
            label = normalize_label(str(row.get("label", "normal")))
            label_counts[label] += 1

            post_no = str(row.get("post_no", ""))
            image_url = str(row.get("image_url", ""))
            if post_no and image_url:
                labeled_keys.add((post_no, image_url))

            if label != "normal":
                continue
            image_path = Path(str(row.get("final_path", "")))
            if not image_path.exists() or image_path.parent.resolve() != normal_dir:
                continue
            images_by_post.setdefault(post_no, []).append(
                {"url": image_url, "local": url_for("image_file", filename=image_path.name)}
            )

        for post in posts:
            post["images"] = images_by_post.get(str(post.get("post_no", "")), [])

        per_page = app.config["page_size"]
        page = max(1, int(request.args.get("page", "1")))
        total_posts = len(posts)
        total_pages = max(1, (total_posts + per_page - 1) // per_page)
        page = min(page, total_pages)
        start = (page - 1) * per_page
        paged_posts = posts[start : start + per_page]

        return render_template_string(
            HTML,
            posts=paged_posts,
            message=request.args.get("message", "") or app.config.get("last_run_message", ""),
            ollama_base_url=app.config["ollama_base_url"],
            ollama_model=app.config["ollama_model"],
            ollama_status=ollama_health(app.config["ollama_base_url"]),
            api_mode=app.config["api_mode"],
            cli_fallback=("on" if app.config.get("enable_cli_fallback") else "off"),
            auto_status=(
                f"완료 후 {app.config['auto_interval']}초 휴식 / "
                f"매회 최대 {app.config['max_posts_per_run']}개 / 딜레이 {app.config['delay']}초 / "
                f"small-skip <{app.config['min_image_bytes']}B 또는 maxdim<{app.config['min_image_maxdim']}"
            ),
            page=page,
            total_pages=total_pages,
            total_posts=total_posts,
            per_page=per_page,
            label_counts=label_counts,
            pending_count=sum(
                1
                for row in manifest_rows
                if (str(row.get("post_no", "")), str(row.get("image_url", ""))) not in labeled_keys
            ),
            debug_port=app.config["debug_port"],
            last_event=last_event_summary(Path(app.config["events_log"])),
            request=request,
        )

    @app.route("/crawl", methods=["POST"])
    def crawl_once():
        lock: threading.Lock = app.config["crawl_lock"]
        if not lock.acquire(blocking=False):
            return redirect(url_for("index", message="이미 수집/분류가 실행 중입니다."))
        try:
            count_posts, count_images, detail = run_crawl_and_classify(app)
        finally:
            lock.release()
        msg = f"수동수집 완료: 글 {count_posts}건 / 새 이미지 {count_images}건"
        if detail:
            msg += f" / 분류실패: {detail[:160]}"
        return redirect(url_for("index", message=msg))

    @app.route("/images/<path:filename>")
    def image_file(filename: str):
        return send_from_directory(app.config["output_images"], filename)

    return app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=5001)
    ap.add_argument("--debug-port", type=int, default=5003)
    ap.add_argument("--gallery-id", default="baseball_new13")
    ap.add_argument("--output-text", default=str(DEFAULT_CRAWL_DIR / "posts.jsonl"))
    ap.add_argument("--output-images", default=str(DEFAULT_CRAWL_DIR / "images"))
    ap.add_argument("--image-manifest", default=str(DEFAULT_CRAWL_DIR / "image_manifest.jsonl"))
    ap.add_argument("--image-labels", default=str(DEFAULT_CRAWL_DIR / "image_labels.jsonl"))
    ap.add_argument("--events-log", default=str(DEFAULT_CRAWL_DIR / "classifier_events.jsonl"))
    ap.add_argument("--events-max", type=int, default=2000)
    ap.add_argument("--ollama-log", default="/tmp/ollama_5000.log")
    ap.add_argument("--ollama-base-url", default="http://127.0.0.1:5000")
    ap.add_argument("--ollama-model", default="hf.co/mradermacher/Qwen3-VL-4B-Instruct-c_abliterated-v2-GGUF:Q4_K_M")
    ap.add_argument("--delay", type=float, default=0.8)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--timeout-classifier", type=float, default=300.0)
    ap.add_argument("--num-ctx", type=int, default=256)
    ap.add_argument("--num-predict", type=int, default=16)
    ap.add_argument("--num-thread", type=int, default=8)
    ap.add_argument("--sleep-seconds", type=float, default=0.30)
    ap.add_argument("--renice", type=int, default=10)
    ap.add_argument("--on-error-label", choices=["normal"], default="normal")
    ap.add_argument("--api-mode", choices=["generate", "run"], default="generate")
    ap.add_argument("--enable-cli-fallback", action="store_true")
    ap.add_argument("--ollama-bin", default="ollama")
    ap.add_argument("--resize-max", type=int, default=768)
    ap.add_argument("--resize-quality", type=int, default=85)
    ap.add_argument("--resize-disable", action="store_true")
    ap.add_argument("--classifier-cpuset", default="")
    ap.add_argument("--auto-interval", type=float, default=10.0)
    ap.add_argument("--max-posts-per-run", type=int, default=5)
    ap.add_argument("--crawl-pages", type=int, default=1)
    ap.add_argument("--page-size", type=int, default=50)
    ap.add_argument("--keep-posts", type=int, default=500)
    ap.add_argument("--keep-manifest", type=int, default=2000)
    ap.add_argument("--min-image-bytes", type=int, default=8192)
    ap.add_argument("--min-image-maxdim", type=int, default=256)
    args = ap.parse_args()

    Path(args.output_images).mkdir(parents=True, exist_ok=True)
    Path(args.events_log).parent.mkdir(parents=True, exist_ok=True)

    app = build_app(args)
    debug_app = build_debug_app(args)
    threading.Thread(target=background_worker, args=(app,), daemon=True).start()
    threading.Thread(
        target=lambda: debug_app.run(host=args.host, port=args.debug_port, debug=False, use_reloader=False),
        daemon=True,
    ).start()
    app.run(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
