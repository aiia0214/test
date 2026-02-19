# ALL_IN_ONE_LLM_IMAGE_FILTER.md
# 이 파일은 "터미널에 통째로 복붙"해도 동작하도록 셸 안전 형식으로 작성됨
# 목표: 1회 복붙으로 파일 생성 + 의존성 설치 + Ollama(5000) + 웹UI(5001) 실행
set -euo pipefail

export GALLERY_ID="${GALLERY_ID:-baseball_new13}"
export OLLAMA_HOST="${OLLAMA_HOST:-0.0.0.0:5000}"
export OLLAMA_MODEL="${OLLAMA_MODEL:-huihui-qwen3-vl-4b-i1:q4_k_m}"
export GGUF_DIR="${GGUF_DIR:-models}"
export GGUF_FILE="${GGUF_FILE:-Huihui-Qwen3-VL-4B-Instruct-abliterated.i1-Q4_K_M.gguf}"
export GGUF_URL="${GGUF_URL:-https://huggingface.co/mradermacher/Huihui-Qwen3-VL-4B-Instruct-abliterated-i1-GGUF/resolve/main/Huihui-Qwen3-VL-4B-Instruct-abliterated.i1-Q4_K_M.gguf}"
export SKIP_OLLAMA_SETUP="${SKIP_OLLAMA_SETUP:-0}"
export SKIP_APP_RUN="${SKIP_APP_RUN:-0}"

# 저부하 기본값 (Ryzen 7530U 권장 시작점)
export AUTO_INTERVAL="${AUTO_INTERVAL:-12}"
export MAX_POSTS_PER_RUN="${MAX_POSTS_PER_RUN:-5}"
export CRAWL_PAGES="${CRAWL_PAGES:-1}"
export CRAWL_DELAY="${CRAWL_DELAY:-0.8}"
export HTTP_TIMEOUT="${HTTP_TIMEOUT:-15}"
export CLASSIFIER_NUM_THREAD="${CLASSIFIER_NUM_THREAD:-4}"
export CLASSIFIER_CPUSET="${CLASSIFIER_CPUSET:-0-5}"
export CLASSIFIER_SLEEP_SECONDS="${CLASSIFIER_SLEEP_SECONDS:-0.35}"
export CLASSIFIER_RENICE="${CLASSIFIER_RENICE:-10}"
export RESIZE_MAX="${RESIZE_MAX:-640}"
export RESIZE_QUALITY="${RESIZE_QUALITY:-82}"
export RESIZE_DISABLE="${RESIZE_DISABLE:-0}"
export MIN_IMAGE_BYTES="${MIN_IMAGE_BYTES:-8192}"
export MIN_IMAGE_MAXDIM="${MIN_IMAGE_MAXDIM:-256}"
export OLLAMA_CPUSET="${OLLAMA_CPUSET:-}"
export DEBUG_PORT="${DEBUG_PORT:-5003}"
export EVENTS_LOG="${EVENTS_LOG:-/workspace/crawl/classifier_events.jsonl}"
export EVENTS_MAX="${EVENTS_MAX:-2000}"

if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y >/dev/null 2>&1 || true
  apt-get install -y python3-venv wget curl zstd util-linux >/dev/null 2>&1 || true
fi

cat > requirements.txt <<'EOF_REQUIREMENTS_TXT'
requests>=2.31.0
beautifulsoup4>=4.12.0
flask>=3.0.0
pillow>=10.0.0
EOF_REQUIREMENTS_TXT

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
from io import BytesIO
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

try:
    from PIL import Image, ImageOps
except Exception:  # pragma: no cover
    Image = None
    ImageOps = None

BASE_LIST_URL = "https://gall.dcinside.com/board/lists"
DEFAULT_GALLERY_ID = "baseball_new13"
DEFAULT_CRAWL_DIR = Path("/workspace/crawl")


@dataclass
class PostLink:
    no: str
    url: str


class DCBaseballCrawler:
    def __init__(
        self,
        delay: float = 0.8,
        timeout: float = 15.0,
        gallery_id: str = DEFAULT_GALLERY_ID,
        min_image_bytes: int = 8192,
        min_image_maxdim: int = 256,
    ) -> None:
        self.delay = delay
        self.timeout = timeout
        self.gallery_id = gallery_id
        self.min_image_bytes = max(0, int(min_image_bytes))
        self.min_image_maxdim = max(0, int(min_image_maxdim))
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
            links.append(PostLink(no=no, url=urljoin("https://gall.dcinside.com", href)))
        return links

    def fetch_post(self, url: str) -> str:
        resp = self.session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        return resp.text

    def _img_candidate_urls(self, soup: BeautifulSoup, base_url: str) -> list[str]:
        def pick_src(tag) -> str:
            for key in ("data-original", "data-src", "data-lazy", "data-url", "src"):
                value = tag.get(key)
                if value:
                    return str(value)
            return ""

        urls: list[str] = []
        content_div = soup.select_one("div.write_div")
        if content_div:
            for img in content_div.select("img"):
                raw = pick_src(img).strip()
                if not raw or raw.startswith("data:"):
                    continue
                full = urljoin(base_url, raw)
                if is_likely_emoticon_url(full):
                    continue
                urls.append(full)

        for a in soup.select("a"):
            href = (a.get("href") or "").strip()
            if not href or href.startswith("data:"):
                continue
            full = urljoin(base_url, href)
            if is_probably_image_link(full) and not is_likely_emoticon_url(full):
                urls.append(full)
        return unique_preserve_order(urls)

    def parse_post(self, html: str, url: str) -> dict:
        soup = BeautifulSoup(html, "html.parser")
        title = text_or_empty(soup.select_one("span.title_subject"))
        nickname = text_or_empty(soup.select_one("span.nickname"))
        date = text_or_empty(soup.select_one("span.gall_date"))
        views = text_or_empty(soup.select_one("span.gall_count"))
        recommends = text_or_empty(soup.select_one("span.gall_recommend"))

        content_div = soup.select_one("div.write_div")
        content_text = clean_text(content_div.get_text("\n", strip=True)) if content_div else ""

        return {
            "url": url,
            "title": title,
            "nickname": nickname,
            "date": date,
            "views": views,
            "recommends": recommends,
            "content_text": content_text,
            "image_urls": self._img_candidate_urls(soup, url),
        }

    def crawl(self, start_page: int, end_page: int, max_posts: int | None = None) -> list[dict]:
        posts: list[dict] = []
        seen_post_nos: set[str] = set()
        for page in range(start_page, end_page + 1):
            html = self.fetch_list_page(page)
            links = self.parse_post_links(html)
            for link in links:
                if link.no in seen_post_nos:
                    continue
                try:
                    post_html = self.fetch_post(link.url)
                    parsed = self.parse_post(post_html, link.url)
                    parsed["post_no"] = link.no
                    posts.append(parsed)
                    seen_post_nos.add(link.no)
                    if max_posts is not None and len(posts) >= max_posts:
                        return posts
                except requests.RequestException as exc:
                    print(f"[WARN] 게시글 요청 실패: {link.url} ({exc})", file=sys.stderr)
                time.sleep(self.delay)
            print(f"[INFO] {page}페이지 완료, 누적 {len(posts)}개")
            time.sleep(self.delay)
        return posts

    def _is_too_small_image(self, content: bytes) -> bool:
        if self.min_image_bytes and len(content) < self.min_image_bytes:
            return True
        if self.min_image_maxdim and Image is not None:
            try:
                with Image.open(BytesIO(content)) as image:
                    if ImageOps is not None:
                        image = ImageOps.exif_transpose(image)
                    width, height = image.size
                    return max(width, height) < self.min_image_maxdim
            except Exception:
                return False
        return False

    def download_images(self, posts: Iterable[dict], image_dir: Path) -> list[dict]:
        image_dir.mkdir(parents=True, exist_ok=True)
        manifest: list[dict] = []
        for post in posts:
            post_no = str(post.get("post_no", "unknown"))
            for idx, img_url in enumerate(post.get("image_urls", []), start=1):
                ext = guess_extension(img_url)
                filepath = image_dir / f"{post_no}_{idx:02d}.{ext}"
                try:
                    resp = self.session.get(
                        img_url,
                        timeout=self.timeout,
                        headers={"Referer": "https://gall.dcinside.com/"},
                    )
                    resp.raise_for_status()
                    content_type = (resp.headers.get("Content-Type") or "").lower()
                    if content_type and not content_type.startswith("image/"):
                        obvious_non_image = (
                            content_type.startswith("text/")
                            or "json" in content_type
                            or "xml" in content_type
                            or "javascript" in content_type
                            or "html" in content_type
                        )
                        if obvious_non_image:
                            print(
                                f"[WARN] 이미지가 아닌 응답 스킵: {img_url} (Content-Type={content_type})",
                                file=sys.stderr,
                            )
                            continue
                    if self._is_too_small_image(resp.content):
                        continue
                    filepath.write_bytes(resp.content)
                    manifest.append({"post_no": post_no, "image_url": img_url, "saved_path": str(filepath)})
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


def is_probably_image_link(url: str) -> bool:
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".gif", ".webp"))


def is_likely_emoticon_url(url: str) -> bool:
    u = url.lower()
    return any(x in u for x in ("dccon", "emoticon", "sticker", "smiley", "icon"))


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
    with output_jsonl.open("w", encoding="utf-8") as file:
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
            file.write(json.dumps(row, ensure_ascii=False) + "\n")


def save_jsonl(rows: Iterable[dict], output_jsonl: Path) -> None:
    output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with output_jsonl.open("w", encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="디시인사이드 국내야구 갤러리의 글(텍스트)과 사진을 분리해서 수집합니다.")
    parser.add_argument("--gallery-id", default=DEFAULT_GALLERY_ID, help="갤러리 ID (기본: baseball_new13)")
    parser.add_argument("--start-page", type=int, default=1, help="시작 페이지")
    parser.add_argument("--end-page", type=int, default=1, help="종료 페이지")
    parser.add_argument("--output-text", type=Path, default=DEFAULT_CRAWL_DIR / "posts.jsonl")
    parser.add_argument("--output-images", type=Path, default=DEFAULT_CRAWL_DIR / "images")
    parser.add_argument("--image-manifest", type=Path, default=DEFAULT_CRAWL_DIR / "image_manifest.jsonl")
    parser.add_argument("--delay", type=float, default=0.8)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--max-posts", type=int, default=None)
    parser.add_argument("--min-image-bytes", type=int, default=8192)
    parser.add_argument("--min-image-maxdim", type=int, default=256)
    args = parser.parse_args()

    if args.start_page <= 0 or args.end_page <= 0:
        raise ValueError("페이지 번호는 1 이상이어야 합니다.")
    if args.start_page > args.end_page:
        raise ValueError("start-page는 end-page보다 작거나 같아야 합니다.")

    crawler = DCBaseballCrawler(
        delay=args.delay,
        timeout=args.timeout,
        gallery_id=args.gallery_id,
        min_image_bytes=args.min_image_bytes,
        min_image_maxdim=args.min_image_maxdim,
    )
    posts = crawler.crawl(args.start_page, args.end_page, args.max_posts)
    save_text_posts(posts, args.output_text)
    manifest = crawler.download_images(posts, args.output_images)
    save_jsonl(manifest, args.image_manifest)


if __name__ == "__main__":
    main()
EOF_CRAWLER_PY'
#!/usr/bin/env python3
"""Crawl DCInside domestic baseball gallery posts and images separately."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

try:
    from PIL import Image, ImageOps
except Exception:  # pragma: no cover
    Image = None
    ImageOps = None

BASE_LIST_URL = "https://gall.dcinside.com/board/lists"
DEFAULT_GALLERY_ID = "baseball_new13"
DEFAULT_CRAWL_DIR = Path("/workspace/crawl")


@dataclass
class PostLink:
    no: str
    url: str


class DCBaseballCrawler:
    def __init__(
        self,
        delay: float = 0.8,
        timeout: float = 15.0,
        gallery_id: str = DEFAULT_GALLERY_ID,
        min_image_bytes: int = 8192,
        min_image_maxdim: int = 256,
    ) -> None:
        self.delay = delay
        self.timeout = timeout
        self.gallery_id = gallery_id
        self.min_image_bytes = max(0, int(min_image_bytes))
        self.min_image_maxdim = max(0, int(min_image_maxdim))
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
            links.append(PostLink(no=no, url=urljoin("https://gall.dcinside.com", href)))
        return links

    def fetch_post(self, url: str) -> str:
        resp = self.session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        return resp.text

    def _img_candidate_urls(self, soup: BeautifulSoup, base_url: str) -> list[str]:
        def pick_src(tag) -> str:
            for key in ("data-original", "data-src", "data-lazy", "data-url", "src"):
                value = tag.get(key)
                if value:
                    return str(value)
            return ""

        urls: list[str] = []
        content_div = soup.select_one("div.write_div")
        if content_div:
            for img in content_div.select("img"):
                raw = pick_src(img).strip()
                if not raw or raw.startswith("data:"):
                    continue
                full = urljoin(base_url, raw)
                if is_likely_emoticon_url(full):
                    continue
                urls.append(full)

        for a in soup.select("a"):
            href = (a.get("href") or "").strip()
            if not href or href.startswith("data:"):
                continue
            full = urljoin(base_url, href)
            if is_probably_image_link(full) and not is_likely_emoticon_url(full):
                urls.append(full)
        return unique_preserve_order(urls)

    def parse_post(self, html: str, url: str) -> dict:
        soup = BeautifulSoup(html, "html.parser")
        title = text_or_empty(soup.select_one("span.title_subject"))
        nickname = text_or_empty(soup.select_one("span.nickname"))
        date = text_or_empty(soup.select_one("span.gall_date"))
        views = text_or_empty(soup.select_one("span.gall_count"))
        recommends = text_or_empty(soup.select_one("span.gall_recommend"))

        content_div = soup.select_one("div.write_div")
        content_text = clean_text(content_div.get_text("\n", strip=True)) if content_div else ""

        return {
            "url": url,
            "title": title,
            "nickname": nickname,
            "date": date,
            "views": views,
            "recommends": recommends,
            "content_text": content_text,
            "image_urls": self._img_candidate_urls(soup, url),
        }

    def crawl(self, start_page: int, end_page: int, max_posts: int | None = None) -> list[dict]:
        posts: list[dict] = []
        seen_post_nos: set[str] = set()
        for page in range(start_page, end_page + 1):
            html = self.fetch_list_page(page)
            links = self.parse_post_links(html)
            for link in links:
                if link.no in seen_post_nos:
                    continue
                try:
                    post_html = self.fetch_post(link.url)
                    parsed = self.parse_post(post_html, link.url)
                    parsed["post_no"] = link.no
                    posts.append(parsed)
                    seen_post_nos.add(link.no)
                    if max_posts is not None and len(posts) >= max_posts:
                        return posts
                except requests.RequestException as exc:
                    print(f"[WARN] 게시글 요청 실패: {link.url} ({exc})", file=sys.stderr)
                time.sleep(self.delay)
            print(f"[INFO] {page}페이지 완료, 누적 {len(posts)}개")
            time.sleep(self.delay)
        return posts

    def _is_too_small_image(self, content: bytes) -> bool:
        if self.min_image_bytes and len(content) < self.min_image_bytes:
            return True
        if self.min_image_maxdim and Image is not None:
            try:
                with Image.open(BytesIO(content)) as image:
                    if ImageOps is not None:
                        image = ImageOps.exif_transpose(image)
                    width, height = image.size
                    return max(width, height) < self.min_image_maxdim
            except Exception:
                return False
        return False

    def download_images(self, posts: Iterable[dict], image_dir: Path) -> list[dict]:
        image_dir.mkdir(parents=True, exist_ok=True)
        manifest: list[dict] = []
        for post in posts:
            post_no = str(post.get("post_no", "unknown"))
            for idx, img_url in enumerate(post.get("image_urls", []), start=1):
                ext = guess_extension(img_url)
                filepath = image_dir / f"{post_no}_{idx:02d}.{ext}"
                try:
                    resp = self.session.get(
                        img_url,
                        timeout=self.timeout,
                        headers={"Referer": "https://gall.dcinside.com/"},
                    )
                    resp.raise_for_status()
                    content_type = (resp.headers.get("Content-Type") or "").lower()
                    if content_type and not content_type.startswith("image/"):
                        obvious_non_image = (
                            content_type.startswith("text/")
                            or "json" in content_type
                            or "xml" in content_type
                            or "javascript" in content_type
                            or "html" in content_type
                        )
                        if obvious_non_image:
                            print(
                                f"[WARN] 이미지가 아닌 응답 스킵: {img_url} (Content-Type={content_type})",
                                file=sys.stderr,
                            )
                            continue
                    if self._is_too_small_image(resp.content):
                        continue
                    filepath.write_bytes(resp.content)
                    manifest.append({"post_no": post_no, "image_url": img_url, "saved_path": str(filepath)})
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


def is_probably_image_link(url: str) -> bool:
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".gif", ".webp"))


def is_likely_emoticon_url(url: str) -> bool:
    u = url.lower()
    return any(x in u for x in ("dccon", "emoticon", "sticker", "smiley", "icon"))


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
    with output_jsonl.open("w", encoding="utf-8") as file:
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
            file.write(json.dumps(row, ensure_ascii=False) + "\n")


def save_jsonl(rows: Iterable[dict], output_jsonl: Path) -> None:
    output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with output_jsonl.open("w", encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="디시인사이드 국내야구 갤러리의 글(텍스트)과 사진을 분리해서 수집합니다.")
    parser.add_argument("--gallery-id", default=DEFAULT_GALLERY_ID, help="갤러리 ID (기본: baseball_new13)")
    parser.add_argument("--start-page", type=int, default=1, help="시작 페이지")
    parser.add_argument("--end-page", type=int, default=1, help="종료 페이지")
    parser.add_argument("--output-text", type=Path, default=DEFAULT_CRAWL_DIR / "posts.jsonl")
    parser.add_argument("--output-images", type=Path, default=DEFAULT_CRAWL_DIR / "images")
    parser.add_argument("--image-manifest", type=Path, default=DEFAULT_CRAWL_DIR / "image_manifest.jsonl")
    parser.add_argument("--delay", type=float, default=0.8)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--max-posts", type=int, default=None)
    parser.add_argument("--min-image-bytes", type=int, default=8192)
    parser.add_argument("--min-image-maxdim", type=int, default=256)
    args = parser.parse_args()

    if args.start_page <= 0 or args.end_page <= 0:
        raise ValueError("페이지 번호는 1 이상이어야 합니다.")
    if args.start_page > args.end_page:
        raise ValueError("start-page는 end-page보다 작거나 같아야 합니다.")

    crawler = DCBaseballCrawler(
        delay=args.delay,
        timeout=args.timeout,
        gallery_id=args.gallery_id,
        min_image_bytes=args.min_image_bytes,
        min_image_maxdim=args.min_image_maxdim,
    )
    posts = crawler.crawl(args.start_page, args.end_page, args.max_posts)
    save_text_posts(posts, args.output_text)
    manifest = crawler.download_images(posts, args.output_images)
    save_jsonl(manifest, args.image_manifest)


if __name__ == "__main__":
    main()
EOF_CRAWLER_PY

cat > nsfw_classifier_ollama.py <<'EOF_NSFW_CLASSIFIER_OLLAMA_PY'
#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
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


def parse_label(text: str) -> tuple[str, str, float]:
    raw = (text or "").strip()
    candidate = extract_json_object(raw)
    try:
        obj = json.loads(candidate)
        label = str(obj.get("label", "unknown")).lower().strip()
        reason = str(obj.get("reason", "")).strip() or "사유없음"
        confidence = float(obj.get("confidence", 0.0))
        if label not in {"normal", "sexual", "hate", "unknown"}:
            return "unknown", f"비정의라벨:{label}", 0.0
        confidence = max(0.0, min(1.0, confidence))
        return label, reason, confidence
    except Exception:
        pass

    # JSON 강제 실패 시에도 라벨 키워드를 최대한 추출해 unknown 과다를 완화
    lowered = raw.lower()
    label = "unknown"
    for cand in ("sexual", "hate", "normal", "unknown"):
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
    unknown = base_images.parent / "images_unknown"
    for directory in [normal, sexual, hate, unknown]:
        directory.mkdir(parents=True, exist_ok=True)
    return {"normal": normal, "sexual": sexual, "hate": hate, "unknown": unknown}


def find_existing_file(base_images: Path, filename: str) -> Path | None:
    root = base_images.parent
    for path in [
        base_images / filename,
        root / "images_sexual" / filename,
        root / "images_hate" / filename,
        root / "images_unknown" / filename,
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
        "options": {
            "num_ctx": num_ctx,
            "num_predict": num_predict,
            "num_thread": num_thread,
            "temperature": 0,
        },
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": "이미지를 normal/sexual/hate/unknown 중 하나로 분류해라.",
                "images": [image_b64],
            },
        ],
    }
    response = requests.post(f"{base_url}/api/chat", json=payload, timeout=timeout)
    response.raise_for_status()
    content = response.json().get("message", {}).get("content", "")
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
    ap.add_argument("--model", default="huihui-qwen3-vl-4b-i1:q4_k_m")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--num-ctx", type=int, default=256)
    ap.add_argument("--num-predict", type=int, default=16)
    ap.add_argument("--num-thread", type=int, default=2)
    ap.add_argument("--sleep-seconds", type=float, default=0.30)
    ap.add_argument("--renice", type=int, default=10)
    ap.add_argument("--on-error-label", choices=["normal", "unknown"], default="unknown")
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
                "label": "unknown",
                "reason": "파일없음",
                "confidence": 0.0,
            }
            continue

        raw_content = ""
        if not model_ready:
            label, reason, confidence = args.on_error_label, "모델오프라인", 0.0
        else:
            try:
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
                label, reason, confidence = args.on_error_label, f"분류오류:{exc}", 0.0

        dst = dirs.get(label, dirs["unknown"]) / src.name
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
        counts[str(row.get("label", "unknown"))] = counts.get(str(row.get("label", "unknown")), 0) + 1
    print(f"[INFO] done new={new_count} labels={counts} report={args.report}")


if __name__ == "__main__":
    main()
EOF_NSFW_CLASSIFIER_OLLAMA_PY'
#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import time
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


def parse_label(text: str) -> tuple[str, str, float]:
    try:
        obj = json.loads((text or "").strip())
        label = str(obj.get("label", "unknown")).lower().strip()
        reason = str(obj.get("reason", "")).strip() or "사유없음"
        confidence = float(obj.get("confidence", 0.0))
    except Exception:
        return "unknown", f"파싱실패:{(text or '')[:120]}", 0.0

    if label not in {"normal", "sexual", "hate", "unknown"}:
        return "unknown", f"비정의라벨:{label}", 0.0
    confidence = max(0.0, min(1.0, confidence))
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


def split_dirs(base_images: Path) -> dict[str, Path]:
    normal = base_images
    sexual = base_images.parent / "images_sexual"
    hate = base_images.parent / "images_hate"
    unknown = base_images.parent / "images_unknown"
    for directory in [normal, sexual, hate, unknown]:
        directory.mkdir(parents=True, exist_ok=True)
    return {"normal": normal, "sexual": sexual, "hate": hate, "unknown": unknown}


def find_existing_file(base_images: Path, filename: str) -> Path | None:
    root = base_images.parent
    for path in [
        base_images / filename,
        root / "images_sexual" / filename,
        root / "images_hate" / filename,
        root / "images_unknown" / filename,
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
) -> tuple[str, str, float]:
    image_b64 = encode_image(path, resize_max, resize_quality, resize_disable)
    payload = {
        "model": model,
        "stream": False,
        "format": "json",
        "options": {
            "num_ctx": num_ctx,
            "num_predict": num_predict,
            "num_thread": num_thread,
            "temperature": 0,
        },
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": "이미지를 normal/sexual/hate/unknown 중 하나로 분류해라.",
                "images": [image_b64],
            },
        ],
    }
    response = requests.post(f"{base_url}/api/chat", json=payload, timeout=timeout)
    response.raise_for_status()
    content = response.json().get("message", {}).get("content", "")
    return parse_label(content)


def main() -> None:
    ap = argparse.ArgumentParser(description="Ollama VL 이미지 분류기")
    ap.add_argument("--manifest", type=Path, default=DEFAULT_CRAWL_DIR / "image_manifest.jsonl")
    ap.add_argument("--report", type=Path, default=DEFAULT_CRAWL_DIR / "image_labels.jsonl")
    ap.add_argument("--base-images", type=Path, default=DEFAULT_CRAWL_DIR / "images")
    ap.add_argument("--ollama-base-url", default="http://127.0.0.1:5000")
    ap.add_argument("--model", default="huihui-qwen3-vl-4b-i1:q4_k_m")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--num-ctx", type=int, default=256)
    ap.add_argument("--num-predict", type=int, default=16)
    ap.add_argument("--num-thread", type=int, default=2)
    ap.add_argument("--sleep-seconds", type=float, default=0.30)
    ap.add_argument("--renice", type=int, default=10)
    ap.add_argument("--on-error-label", choices=["normal", "unknown"], default="unknown")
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
        print(f"[WARN] 모델 준비 실패: {exc}")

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
                "label": "unknown",
                "reason": "파일없음",
                "confidence": 0.0,
            }
            continue

        if not model_ready:
            label, reason, confidence = args.on_error_label, "모델오프라인", 0.0
        else:
            try:
                label, reason, confidence = classify_one(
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
                label, reason, confidence = args.on_error_label, f"분류오류:{exc}", 0.0

        dst = dirs.get(label, dirs["unknown"]) / src.name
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
        new_count += 1
        if args.sleep_seconds > 0:
            time.sleep(args.sleep_seconds)

    rows = list(index.values())
    write_jsonl(args.report, rows)
    counts: dict[str, int] = {}
    for row in rows:
        counts[str(row.get("label", "unknown"))] = counts.get(str(row.get("label", "unknown")), 0) + 1
    print(f"[INFO] done new={new_count} labels={counts} report={args.report}")


if __name__ == "__main__":
    main()
EOF_NSFW_CLASSIFIER_OLLAMA_PY

cat > app_filtered.py <<'EOF_APP_FILTERED_PY'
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
<p class='meta'>Ollama 상태: <b>{{ ollama_status }}</b></p>
<p class='meta'>분류 현황: normal {{ label_counts.normal }} / sexual {{ label_counts.sexual }} / hate {{ label_counts.hate }} / unknown {{ label_counts.unknown }} / pending {{ pending_count }}</p>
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
<style>body{font-family:monospace;max-width:1200px;margin:20px auto;padding:0 12px} pre{white-space:pre-wrap;word-break:break-word;background:#111;color:#eee;padding:10px}</style>
</head><body>
<h3>포트 {{ debug_port }} - 분류 실시간 로그</h3>
<p>events: {{ count }} / showing latest {{ shown }}</p>
<pre>{{ content }}</pre>
</body></html>
"""


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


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
        "--resize-max",
        str(app.config["resize_max"]),
        "--resize-quality",
        str(app.config["resize_quality"]),
    ]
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

    @app.get("/")
    def debug_index():
        lines = [line for line in events_log.read_text(encoding="utf-8").splitlines() if line.strip()] if events_log.exists() else []
        shown = lines[-200:]
        return render_template_string(
            DEBUG_HTML,
            debug_port=args.debug_port,
            count=len(lines),
            shown=len(shown),
            content="\n".join(shown),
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
        return jsonify({"count": len(lines), "rows": rows})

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
        label_counts = {"normal": 0, "sexual": 0, "hate": 0, "unknown": 0}
        labeled_keys: set[tuple[str, str]] = set()
        for row in labels:
            label = str(row.get("label", "unknown"))
            if label not in label_counts:
                label = "unknown"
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
    ap.add_argument("--ollama-base-url", default="http://127.0.0.1:5000")
    ap.add_argument("--ollama-model", default="huihui-qwen3-vl-4b-i1:q4_k_m")
    ap.add_argument("--delay", type=float, default=0.8)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--timeout-classifier", type=float, default=300.0)
    ap.add_argument("--num-ctx", type=int, default=256)
    ap.add_argument("--num-predict", type=int, default=16)
    ap.add_argument("--num-thread", type=int, default=8)
    ap.add_argument("--sleep-seconds", type=float, default=0.30)
    ap.add_argument("--renice", type=int, default=10)
    ap.add_argument("--on-error-label", choices=["normal", "unknown"], default="unknown")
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
EOF_APP_FILTERED_PY'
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
from flask import Flask, redirect, render_template_string, request, send_from_directory, url_for

from crawler import DCBaseballCrawler, DEFAULT_CRAWL_DIR, save_jsonl, save_text_posts

HTML = """
<!doctype html><html lang='ko'><head><meta charset='utf-8'><title>normal image viewer</title>
<style>
body{font-family:sans-serif;max-width:1080px;margin:20px auto;padding:0 12px}
img{max-width:220px;margin:4px;border:1px solid #ddd}
.meta{color:#666;font-size:13px}
.pager a{margin-right:8px}
</style>
</head><body>
<h2>포트 5001 - 일반(normal) 이미지 전용</h2>
<p class='meta'>자동 수집: {{ auto_status }}</p>
<p class='meta'>Ollama API: {{ ollama_base_url }}, Model: {{ ollama_model }}</p>
<p class='meta'>Ollama 상태: <b>{{ ollama_status }}</b></p>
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


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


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
        "--manifest", app.config["image_manifest"],
        "--report", app.config["image_labels"],
        "--base-images", app.config["output_images"],
        "--ollama-base-url", app.config["ollama_base_url"],
        "--model", app.config["ollama_model"],
        "--timeout", str(app.config["timeout_classifier"]),
        "--num-ctx", str(app.config["num_ctx"]),
        "--num-predict", str(app.config["num_predict"]),
        "--num-thread", str(app.config["num_thread"]),
        "--sleep-seconds", str(app.config["sleep_seconds"]),
        "--renice", str(app.config["renice"]),
        "--on-error-label", app.config["on_error_label"],
        "--resize-max", str(app.config["resize_max"]),
        "--resize-quality", str(app.config["resize_quality"]),
    ]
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


def build_app(args) -> Flask:
    app = Flask(__name__)
    app.config.update(vars(args))
    app.config["crawl_lock"] = threading.Lock()
    app.config["last_run_message"] = ""

    @app.route("/")
    def index():
        posts = read_jsonl(Path(app.config["output_text"]))
        labels = read_jsonl(Path(app.config["image_labels"]))
        normal_dir = Path(app.config["output_images"]).resolve()

        images_by_post: dict[str, list[dict]] = {}
        for row in labels:
            if str(row.get("label", "")) != "normal":
                continue
            image_path = Path(str(row.get("final_path", "")))
            if not image_path.exists() or image_path.parent.resolve() != normal_dir:
                continue
            post_no = str(row.get("post_no", ""))
            images_by_post.setdefault(post_no, []).append(
                {"url": str(row.get("image_url", "")), "local": url_for("image_file", filename=image_path.name)}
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
            auto_status=(
                f"완료 후 {app.config['auto_interval']}초 휴식 / "
                f"매회 최대 {app.config['max_posts_per_run']}개 / 딜레이 {app.config['delay']}초 / "
                f"small-skip <{app.config['min_image_bytes']}B 또는 maxdim<{app.config['min_image_maxdim']}"
            ),
            page=page,
            total_pages=total_pages,
            total_posts=total_posts,
            per_page=per_page,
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
    ap.add_argument("--gallery-id", default="baseball_new13")
    ap.add_argument("--output-text", default=str(DEFAULT_CRAWL_DIR / "posts.jsonl"))
    ap.add_argument("--output-images", default=str(DEFAULT_CRAWL_DIR / "images"))
    ap.add_argument("--image-manifest", default=str(DEFAULT_CRAWL_DIR / "image_manifest.jsonl"))
    ap.add_argument("--image-labels", default=str(DEFAULT_CRAWL_DIR / "image_labels.jsonl"))
    ap.add_argument("--ollama-base-url", default="http://127.0.0.1:5000")
    ap.add_argument("--ollama-model", default="huihui-qwen3-vl-4b-i1:q4_k_m")
    ap.add_argument("--delay", type=float, default=0.8)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--timeout-classifier", type=float, default=300.0)
    ap.add_argument("--num-ctx", type=int, default=256)
    ap.add_argument("--num-predict", type=int, default=16)
    ap.add_argument("--num-thread", type=int, default=8)
    ap.add_argument("--sleep-seconds", type=float, default=0.30)
    ap.add_argument("--renice", type=int, default=10)
    ap.add_argument("--on-error-label", choices=["normal", "unknown"], default="unknown")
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
    app = build_app(args)
    threading.Thread(target=background_worker, args=(app,), daemon=True).start()
    app.run(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
EOF_APP_FILTERED_PY

mkdir -p "$GGUF_DIR" /workspace/crawl/images

cat > "$GGUF_DIR/Modelfile" <<EOF_MODELFILE
FROM ./$GGUF_FILE
PARAMETER num_ctx 512
PARAMETER temperature 0
EOF_MODELFILE

python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt

if [ "$SKIP_OLLAMA_SETUP" != "1" ]; then
  if ! command -v ollama >/dev/null 2>&1; then
    curl -fsSL https://ollama.com/install.sh | sh
  fi
  if [ ! -f "$GGUF_DIR/$GGUF_FILE" ]; then
    wget -O "$GGUF_DIR/$GGUF_FILE" "$GGUF_URL"
  fi
  if ! pgrep -f "ollama serve" >/dev/null 2>&1; then
    if [ -n "$OLLAMA_CPUSET" ] && command -v taskset >/dev/null 2>&1; then
      OLLAMA_HOST="$OLLAMA_HOST" nohup taskset -c "$OLLAMA_CPUSET" ollama serve >/tmp/ollama_5000.log 2>&1 &
    else
      OLLAMA_HOST="$OLLAMA_HOST" nohup ollama serve >/tmp/ollama_5000.log 2>&1 &
    fi
  fi
  for _ in $(seq 1 30); do
    if curl -fsS http://127.0.0.1:5000/api/version >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
  OLLAMA_HOST="127.0.0.1:5000" ollama create "$OLLAMA_MODEL" -f "$GGUF_DIR/Modelfile" || true
fi

if [ "$SKIP_APP_RUN" != "1" ]; then
  APP_ARGS=(
    --host 0.0.0.0 --port 5001
    --debug-port "$DEBUG_PORT"
    --gallery-id "$GALLERY_ID"
    --ollama-base-url "http://127.0.0.1:5000"
    --ollama-model "$OLLAMA_MODEL"
    --auto-interval "$AUTO_INTERVAL"
    --max-posts-per-run "$MAX_POSTS_PER_RUN"
    --crawl-pages "$CRAWL_PAGES"
    --delay "$CRAWL_DELAY"
    --timeout "$HTTP_TIMEOUT"
    --num-thread "$CLASSIFIER_NUM_THREAD"
    --sleep-seconds "$CLASSIFIER_SLEEP_SECONDS"
    --renice "$CLASSIFIER_RENICE"
    --resize-max "$RESIZE_MAX"
    --resize-quality "$RESIZE_QUALITY"
    --classifier-cpuset "$CLASSIFIER_CPUSET"
    --min-image-bytes "$MIN_IMAGE_BYTES"
    --min-image-maxdim "$MIN_IMAGE_MAXDIM"
    --events-log "$EVENTS_LOG"
    --events-max "$EVENTS_MAX"
  )
  if [ "$RESIZE_DISABLE" = "1" ]; then
    APP_ARGS+=(--resize-disable)
  fi
  python app_filtered.py "${APP_ARGS[@]}"
fi
