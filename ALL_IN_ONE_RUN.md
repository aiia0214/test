# 원클릭(복붙 1회) 통합 실행 가이드

아래 **명령어 블록 전체를 한 번에 복사/붙여넣기**하면, 현재 폴더에 필요한 파일들을 `cat <<'EOF'`로 생성하고 바로 서버(5001)를 실행합니다.

> GitHub/`git clone` 없이 동작하도록 구성했습니다.

```bash
bash <<'SCRIPT'
set -euo pipefail
cat > crawler.py <<'EOF_CRAWLER_PY'
#!/usr/bin/env python3
"""Crawl DCInside domestic baseball gallery posts and images separately."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_LIST_URL = "https://gall.dcinside.com/board/lists"
BASE_VIEW_URL = "https://gall.dcinside.com/board/view"
DEFAULT_GALLERY_ID = "baseball_new13"


@dataclass
class PostLink:
    no: str
    url: str


class DCBaseballCrawler:
    def __init__(
        self,
        delay: float = 0.5,
        timeout: float = 10.0,
        gallery_id: str = DEFAULT_GALLERY_ID,
    ) -> None:
        self.delay = delay
        self.timeout = timeout
        self.gallery_id = gallery_id
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                "Referer": "https://gall.dcinside.com/",
            }
        )

    def fetch_list_page(self, page: int) -> str:
        params = {"id": self.gallery_id, "page": page}
        resp = self.session.get(BASE_LIST_URL, params=params, timeout=self.timeout)
        resp.raise_for_status()
        return resp.text

    def parse_post_links(self, html: str) -> list[PostLink]:
        soup = BeautifulSoup(html, "html.parser")
        rows = soup.select("tr.ub-content")
        links: list[PostLink] = []
        for row in rows:
            number_cell = row.select_one("td.gall_num")
            if not number_cell:
                continue
            no = number_cell.get_text(strip=True)
            if not no.isdigit():
                continue
            title_link = row.select_one("td.gall_tit a")
            if not title_link:
                continue
            href = title_link.get("href", "")
            full_url = urljoin("https://gall.dcinside.com", href)
            links.append(PostLink(no=no, url=full_url))
        return links

    def fetch_post(self, url: str) -> str:
        resp = self.session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        return resp.text

    def parse_post(self, html: str, url: str) -> dict:
        soup = BeautifulSoup(html, "html.parser")
        title = text_or_empty(soup.select_one("span.title_subject"))
        nickname = text_or_empty(soup.select_one("span.nickname"))
        date = text_or_empty(soup.select_one("span.gall_date"))
        views = text_or_empty(soup.select_one("span.gall_count"))
        recommends = text_or_empty(soup.select_one("span.gall_recommend"))

        content_div = soup.select_one("div.write_div")
        content_text = ""
        image_urls: list[str] = []

        if content_div:
            content_text = clean_text(content_div.get_text("\n", strip=True))
            for img in content_div.select("img"):
                src = img.get("src") or img.get("data-src")
                if not src:
                    continue
                image_urls.append(urljoin(url, src))

        return {
            "url": url,
            "title": title,
            "nickname": nickname,
            "date": date,
            "views": views,
            "recommends": recommends,
            "content_text": content_text,
            "image_urls": unique_preserve_order(image_urls),
        }

    def crawl(self, start_page: int, end_page: int, max_posts: int | None = None) -> list[dict]:
        posts: list[dict] = []
        for page in range(start_page, end_page + 1):
            html = self.fetch_list_page(page)
            links = self.parse_post_links(html)
            for link in links:
                try:
                    post_html = self.fetch_post(link.url)
                    parsed = self.parse_post(post_html, link.url)
                    parsed["post_no"] = link.no
                    posts.append(parsed)
                    if max_posts is not None and len(posts) >= max_posts:
                        return posts
                except requests.RequestException as exc:
                    print(f"[WARN] 게시글 요청 실패: {link.url} ({exc})", file=sys.stderr)
                time.sleep(self.delay)
            print(f"[INFO] {page}페이지 완료, 누적 {len(posts)}개")
            time.sleep(self.delay)
        return posts

    def download_images(self, posts: Iterable[dict], image_dir: Path) -> list[dict]:
        image_dir.mkdir(parents=True, exist_ok=True)
        manifest: list[dict] = []

        for post in posts:
            post_no = str(post.get("post_no", "unknown"))
            for idx, img_url in enumerate(post.get("image_urls", []), start=1):
                ext = guess_extension(img_url)
                filename = f"{post_no}_{idx:02d}.{ext}"
                filepath = image_dir / filename
                try:
                    resp = self.session.get(img_url, timeout=self.timeout)
                    resp.raise_for_status()
                    filepath.write_bytes(resp.content)
                    manifest.append(
                        {
                            "post_no": post_no,
                            "image_url": img_url,
                            "saved_path": str(filepath),
                        }
                    )
                except requests.RequestException as exc:
                    print(f"[WARN] 이미지 다운로드 실패: {img_url} ({exc})", file=sys.stderr)
                time.sleep(self.delay)

        return manifest


def text_or_empty(node) -> str:
    if not node:
        return ""
    return clean_text(node.get_text(" ", strip=True))


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def unique_preserve_order(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        output.append(item)
    return output


def guess_extension(url: str) -> str:
    path = urlparse(url).path.lower()
    if path.endswith(".png"):
        return "png"
    if path.endswith(".gif"):
        return "gif"
    if path.endswith(".webp"):
        return "webp"
    return "jpg"


def extract_post_no_from_url(url: str) -> str:
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    return query.get("no", [""])[0]


def save_text_posts(posts: Iterable[dict], output_jsonl: Path) -> None:
    output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with output_jsonl.open("w", encoding="utf-8") as f:
        for post in posts:
            row = {
                "post_no": post.get("post_no") or extract_post_no_from_url(post["url"]),
                "url": post["url"],
                "title": post["title"],
                "nickname": post["nickname"],
                "date": post["date"],
                "views": post["views"],
                "recommends": post["recommends"],
                "content_text": post["content_text"],
            }
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def save_jsonl(rows: Iterable[dict], output_jsonl: Path) -> None:
    output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with output_jsonl.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="디시인사이드 국내야구 갤러리의 글(텍스트)과 사진을 분리해서 수집합니다."
    )
    parser.add_argument("--gallery-id", default=DEFAULT_GALLERY_ID, help="갤러리 ID (기본: baseball_new13)")
    parser.add_argument("--start-page", type=int, default=1, help="시작 페이지")
    parser.add_argument("--end-page", type=int, default=1, help="종료 페이지")
    parser.add_argument(
        "--output-text",
        type=Path,
        default=Path("output/posts.jsonl"),
        help="텍스트 게시글 출력 파일(JSONL)",
    )
    parser.add_argument(
        "--output-images",
        type=Path,
        default=Path("output/images"),
        help="이미지 저장 디렉터리",
    )
    parser.add_argument(
        "--image-manifest",
        type=Path,
        default=Path("output/image_manifest.jsonl"),
        help="이미지 메타데이터 출력 파일(JSONL)",
    )
    parser.add_argument("--delay", type=float, default=0.5, help="요청 사이 지연(초)")
    parser.add_argument("--timeout", type=float, default=10.0, help="요청 타임아웃(초)")
    parser.add_argument("--max-posts", type=int, default=None, help="최대 수집 게시글 수")
    args = parser.parse_args()

    if args.start_page <= 0 or args.end_page <= 0:
        raise ValueError("페이지 번호는 1 이상이어야 합니다.")
    if args.start_page > args.end_page:
        raise ValueError("start-page는 end-page보다 작거나 같아야 합니다.")

    crawler = DCBaseballCrawler(
        delay=args.delay,
        timeout=args.timeout,
        gallery_id=args.gallery_id,
    )
    posts = crawler.crawl(args.start_page, args.end_page, args.max_posts)

    save_text_posts(posts, args.output_text)
    print(f"[INFO] 텍스트 저장 완료: {args.output_text}")

    manifest = crawler.download_images(posts, args.output_images)
    save_jsonl(manifest, args.image_manifest)
    print(f"[INFO] 이미지 저장 완료: {args.output_images}")
    print(f"[INFO] 이미지 매니페스트 저장 완료: {args.image_manifest}")


if __name__ == "__main__":
    main()
EOF_CRAWLER_PY

cat > app.py <<'EOF_APP_PY'
#!/usr/bin/env python3
"""Simple web viewer + crawl trigger for DCInside baseball crawler."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from flask import Flask, redirect, render_template_string, request, send_from_directory, url_for

from crawler import DCBaseballCrawler, DEFAULT_GALLERY_ID, save_jsonl, save_text_posts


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
    parser.add_argument("--output-text", type=Path, default=Path("output/posts.jsonl"))
    parser.add_argument("--output-images", type=Path, default=Path("output/images"))
    parser.add_argument("--image-manifest", type=Path, default=Path("output/image_manifest.jsonl"))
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
EOF_APP_PY

cat > requirements.txt <<'EOF_REQUIREMENTS_TXT'
requests>=2.31.0
beautifulsoup4>=4.12.0
flask
EOF_REQUIREMENTS_TXT

python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
python app.py --host 0.0.0.0 --port 5001
SCRIPT
```

실행 후 브라우저에서 `http://<서버IP>:5001` 로 접속하세요.
