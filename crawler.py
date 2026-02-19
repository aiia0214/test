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
