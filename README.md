# DCInside 국내야구 갤러리 크롤러 + 웹 뷰어

디시인사이드 `국내야구` 갤러리(`baseball_new13`)의 게시글을 수집하고,
텍스트(글)와 이미지(사진)를 분리 저장한 뒤 **웹(포트 5001)** 에서 바로 확인할 수 있습니다.

## Vast.ai 원커맨드(복붙 1번, git clone 없이)

프로젝트 폴더 안에서 아래 **한 줄만** 복붙하세요.

```bash
python3 -m venv .venv && . .venv/bin/activate && python -m pip install --upgrade pip && pip install -r requirements.txt && python app.py --host 0.0.0.0 --port 5001
```

실행 후 브라우저에서 `http://<서버IP>:5001` 접속.

## 웹 UI 기능

- 상단 폼으로 페이지 범위/최대 게시글 지정 후 즉시 크롤링
- 키워드 검색 (`제목/본문/작성자/글번호` 통합 검색)
- 정렬 (최신순 / 조회수순 / 추천수순)
- 이미지 포함 글만 보기 필터
- 전체 게시글 수 / 필터 결과 수 / 전체 이미지 수 통계 표시
- 게시글별 다운로드 이미지 미리보기 + 원문 링크

## CLI 크롤러만 사용

```bash
python crawler.py --start-page 1 --end-page 2 --max-posts 20
```

출력(기본):

- `/workspace/crawl/posts.jsonl`: 게시글 텍스트 메타데이터 + 본문 텍스트
- `/workspace/crawl/images/`: 다운로드된 이미지 파일
- `/workspace/crawl/image_manifest.jsonl`: 이미지 원본 URL과 저장 경로

## 옵션

### crawler.py

- `--start-page`: 시작 페이지 (기본 1)
- `--end-page`: 종료 페이지 (기본 1)
- `--output-text`: 텍스트 JSONL 경로
- `--output-images`: 이미지 폴더 경로
- `--image-manifest`: 이미지 매니페스트 JSONL 경로
- `--delay`: 요청 간 지연(초)
- `--timeout`: HTTP 타임아웃(초)
- `--max-posts`: 최대 수집 게시글 수

### app.py

- `--host`: 웹 바인드 주소 (기본 `0.0.0.0`)
- `--port`: 웹 포트 (기본 `5001`)
- `--output-text`, `--output-images`, `--image-manifest`: 데이터 경로
- `--delay`, `--timeout`: 크롤링 요청 옵션

## 주의사항

- 사이트 이용약관/robots 정책을 확인한 뒤 사용하세요.
- 너무 빠른 요청은 차단 원인이 될 수 있으므로 `--delay`를 충분히 주세요.

## 저사양/CPU 렉 줄이기 팁 (6코어 CPU 권장값)

- 분류기 쓰레드 수를 낮춰서 사용: `--num-thread 2`
- 추론 사이에 짧게 쉬기: `--sleep-seconds 0.25`
- 분류 프로세스 우선순위 낮추기: `--renice 10`

예시:

```bash
python app_filtered.py --host 0.0.0.0 --port 5001 --num-thread 2 --sleep-seconds 0.25 --renice 10
```

## Ollama Qwen3-VL 모델/호출 방식

- 기본 모델: `hf.co/mradermacher/Qwen3-VL-4B-Instruct-c_abliterated-v2-GGUF:Q4_K_M`
- one-paste 스크립트는 모델을 `ollama run <model> "ready"`로 자동 pull 하도록 되어 있습니다.
- 이미지 분류 호출은 `POST /api/chat`이 아니라 `POST /api/generate` + `images` 배열(base64) 방식으로 사용합니다.

CPU 전용으로 강제 실행하려면 Ollama 기동 전에 아래를 지정하세요.

```bash
export OLLAMA_LLM_LIBRARY=cpu
export CUDA_VISIBLE_DEVICES=''
```

`app_filtered.py` 실행 후 첫 화면에서 게시글이 비어있다면 정상입니다. 상단의 `크롤링+분류 실행` 버튼을 눌러야 데이터가 채워집니다.
또한 Ollama 연결 실패 시 화면 메시지에 실패 원인이 함께 표시되도록 되어 있습니다.

## 자동 수집 모드 (웹에서 버튼 안 눌러도 갱신)

아래처럼 실행하면 백그라운드에서 **10초마다 최신 글 10개**를 자동으로 수집/분류하고,
웹(5001)은 결과만 보여줍니다. 페이지는 50개 글 단위로 넘어갑니다.

```bash
python app_filtered.py --host 0.0.0.0 --port 5001 --auto-interval 10 --max-posts-per-run 10 --page-size 50
```

참고: 간혹 원본 사이트가 이미지 URL 대신 이모지/텍스트성 응답을 주는 경우가 있어,
이제 크롤러는 `Content-Type`이 `image/*`가 아닌 파일은 자동으로 스킵합니다.

추가로 Ollama/VLM이 오프라인이거나 분류 오류가 나도 이미지가 전부 사라지지 않도록,
기본값으로 분류 실패 이미지는 `normal`로 유지해서 웹에서 계속 보이게 했습니다.
