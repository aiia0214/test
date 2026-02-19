#!/usr/bin/env python3
"""Simple web viewer + crawl trigger for DCInside baseball crawler."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from flask import Flask, redirect, render_template_string, request, send_from_directory, url_for

from crawler import DCBaseballCrawler, DEFAULT_GALLERY_ID, save_jsonl, save_text_posts

DEFAULT_CRAWL_DIR = Path("/workspace/crawl")


HTML = """
<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>국내야구 크롤링 결과 뷰어</title>
  <style>
    body { font-family: sans-serif; margin: 24px; line-height: 1.5; background:#fafafa; }
    .wrap { max-width: 1100px; margin: auto; }
    .box { background:#fff; border: 1px solid #ddd; border-radius: 10px; padding: 12px 16px; margin-bottom: 16px; }
    .post { border-top: 1px solid #eee; padding: 12px 0; }
    .post:first-child { border-top:0; }
    .meta { color: #666; font-size: 13px; }
    .controls { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
    .controls input, .controls select { width: 150px; padding:4px; }
    .controls .wide { width: 260px; }
    img { max-width: 220px; border-radius: 6px; margin: 6px 6px 0 0; border:1px solid #eee; }
    button { padding: 6px 12px; cursor:pointer; }
    .stats { display:flex; gap:16px; flex-wrap:wrap; }
  </style>
</head>
<body>
<div class="wrap">
  <h1>디시 국내야구 크롤링 결과</h1>

  <div class="box">
    <form method="post" action="{{ url_for('crawl') }}" class="controls">
      <strong>새로 크롤링</strong>
      <label>start_page <input name="start_page" type="number" value="1" min="1" /></label>
      <label>end_page <input name="end_page" type="number" value="1" min="1" /></label>
      <label>max_posts <input name="max_posts" type="number" value="10" min="1" /></label>
      <button type="submit">수집 실행</button>
    </form>
    {% if message %}<p><b>{{ message }}</b></p>{% endif %}
    <p class="meta">※ 수집 후 페이지가 자동으로 갱신됩니다.</p>
  </div>

  <div class="box">
    <form method="get" action="{{ url_for('index') }}" class="controls">
      <strong>검색/필터</strong>
      <input class="wide" name="q" type="text" value="{{ q }}" placeholder="제목/본문/작성자/번호 검색" />
      <select name="sort">
        <option value="latest" {% if sort=='latest' %}selected{% endif %}>최신순(기본)</option>
        <option value="views" {% if sort=='views' %}selected{% endif %}>조회수순</option>
        <option value="recommends" {% if sort=='recommends' %}selected{% endif %}>추천수순</option>
      </select>
      <label><input type="checkbox" name="only_images" value="1" {% if only_images %}checked{% endif %}/> 이미지 포함 글만</label>
      <button type="submit">적용</button>
      <a href="{{ url_for('index') }}">초기화</a>
    </form>
    <div class="stats meta">
      <div>전체 게시글: <b>{{ total_posts }}</b></div>
      <div>필터 결과: <b>{{ posts|length }}</b></div>
      <div>전체 이미지: <b>{{ total_images }}</b></div>
    </div>
  </div>

  <div class="box">
    {% for post in posts %}
      <article class="post">
        <h3>{{ post.title or '(제목 없음)' }}</h3>
        <div class="meta">번호 {{ post.post_no }} | 작성자 {{ post.nickname }} | 조회 {{ post.views }} | 추천 {{ post.recommends }} | 작성일 {{ post.date }}</div>
        <div><a href="{{ post.url }}" target="_blank">원문 보기</a></div>
        <p>{{ post.content_text }}</p>
        {% if post.images %}
          <div>
          {% for image in post.images %}
            <a href="{{ image.url }}" target="_blank"><img src="{{ image.local }}" alt="image"/></a>
          {% endfor %}
          </div>
        {% endif %}
      </article>
    {% else %}
      <p>조건에 맞는 게시글이 없습니다.</p>
    {% endfor %}
  </div>
</div>
</body>
</html>
"""


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def to_int(value: object) -> int:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return int(digits) if digits else 0


def apply_filters(posts: list[dict], q: str, only_images: bool, sort: str) -> list[dict]:
    query = q.strip().lower()
    filtered = posts

    if query:
        def matches(post: dict) -> bool:
            fields = [
                str(post.get("title", "")),
                str(post.get("content_text", "")),
                str(post.get("nickname", "")),
                str(post.get("post_no", "")),
            ]
            joined = " ".join(fields).lower()
            return query in joined

        filtered = [post for post in filtered if matches(post)]

    if only_images:
        filtered = [post for post in filtered if post.get("images")]

    if sort == "views":
        filtered.sort(key=lambda p: to_int(p.get("views")), reverse=True)
    elif sort == "recommends":
        filtered.sort(key=lambda p: to_int(p.get("recommends")), reverse=True)
    else:
        filtered.reverse()

    return filtered


def build_app(
    output_text: Path,
    output_images: Path,
    image_manifest: Path,
    delay: float,
    timeout: float,
    gallery_id: str,
) -> Flask:
    app = Flask(__name__)
    app.config.update(
        OUTPUT_TEXT=output_text,
        OUTPUT_IMAGES=output_images,
        IMAGE_MANIFEST=image_manifest,
        DELAY=delay,
        TIMEOUT=timeout,
        GALLERY_ID=gallery_id,
    )

    @app.route("/")
    def index():
        posts = read_jsonl(app.config["OUTPUT_TEXT"])
        manifest = read_jsonl(app.config["IMAGE_MANIFEST"])

        images_by_post: dict[str, list[dict]] = {}
        for row in manifest:
            post_no = str(row.get("post_no", ""))
            if not post_no:
                continue
            saved = Path(row.get("saved_path", ""))
            local = url_for("image_file", filename=saved.name)
            images_by_post.setdefault(post_no, []).append(
                {"url": row.get("image_url", ""), "local": local}
            )

        for post in posts:
            post["images"] = images_by_post.get(str(post.get("post_no", "")), [])

        q = request.args.get("q", "")
        sort = request.args.get("sort", "latest")
        only_images = request.args.get("only_images") == "1"
        filtered_posts = apply_filters(posts, q=q, only_images=only_images, sort=sort)

        message = request.args.get("message", "")
        return render_template_string(
            HTML,
            posts=filtered_posts,
            message=message,
            q=q,
            sort=sort,
            only_images=only_images,
            total_posts=len(posts),
            total_images=len(manifest),
        )

    @app.route("/crawl", methods=["POST"])
    def crawl():
        start_page = int(request.form.get("start_page", "1"))
        end_page = int(request.form.get("end_page", "1"))
        max_posts = int(request.form.get("max_posts", "10"))

        crawler = DCBaseballCrawler(
            delay=app.config["DELAY"],
            timeout=app.config["TIMEOUT"],
            gallery_id=app.config["GALLERY_ID"],
        )
        posts = crawler.crawl(start_page=start_page, end_page=end_page, max_posts=max_posts)
        save_text_posts(posts, app.config["OUTPUT_TEXT"])
        manifest = crawler.download_images(posts, app.config["OUTPUT_IMAGES"])
        save_jsonl(manifest, app.config["IMAGE_MANIFEST"])

        return redirect(url_for("index", message=f"크롤링 완료: 게시글 {len(posts)}개"))

    @app.route("/images/<path:filename>")
    def image_file(filename: str):
        return send_from_directory(app.config["OUTPUT_IMAGES"], filename)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="크롤링 결과 웹 뷰어")
    parser.add_argument("--host", default="0.0.0.0", help="바인드 호스트")
    parser.add_argument("--port", type=int, default=5001, help="웹 포트")
    parser.add_argument("--output-text", type=Path, default=DEFAULT_CRAWL_DIR / "posts.jsonl")
    parser.add_argument("--output-images", type=Path, default=DEFAULT_CRAWL_DIR / "images")
    parser.add_argument("--image-manifest", type=Path, default=DEFAULT_CRAWL_DIR / "image_manifest.jsonl")
    parser.add_argument("--delay", type=float, default=0.5)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--gallery-id", default=DEFAULT_GALLERY_ID, help="갤러리 ID (기본: baseball_new13)")
    args = parser.parse_args()

    args.output_images.mkdir(parents=True, exist_ok=True)
    app = build_app(
        output_text=args.output_text,
        output_images=args.output_images,
        image_manifest=args.image_manifest,
        delay=args.delay,
        timeout=args.timeout,
        gallery_id=args.gallery_id,
    )
    app.run(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
