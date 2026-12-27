# 유티정보 AI Vector 등록 프로그램

(4.2.0부터 이 이름을 씀. 예전 이름: Qdrant 문서 등록 프로그램 / 유티정보 벡터 등록 프로그램. 실행 파일·설치 폴더·설정 위치 같은 내부 이름 `utinfo_vdr`는 그대로)

로컬 문서(PDF/오피스 파일/이미지)를 분석해서 Qdrant 벡터 DB에 등록하고, 같은 문서를 사내 MediaWiki에도
자동 업로드하는 통합 프로그램. 텍스트뿐 아니라 문서 안에 포함된 이미지도 의미를 해석(캡션)해서 함께
검색되게 만드는 것이 목표.

## 구성 파일

| 파일 | 역할 |
|---|---|
| `register.py` | Qdrant 등록 핵심 로직 — 파일을 읽어서 텍스트/이미지를 추출하고 Qdrant에 등록. CLI로도 직접 실행 가능 |
| `wiki_upload.py` | 위키 등록 핵심 로직 — `register.py`의 텍스트 추출기를 재사용해 MediaWiki 페이지로 업로드 |
| `gui.py` | 데스크톱 GUI(tkinter) — Qdrant 등록과 위키 등록을 한 창에서 함께 사용 (현재 주력 사용 방식) |
| `connect_help.py` | 4.2.0 - "VS Code의 Claude에 RAG 저장소 연결하기" 안내용 주소/명령 만들기(설정값에서만, 특수문자 인코딩·셸 삽입 방지, 화면용 키 가림), 그림·로고 자원 경로(PyInstaller 포함) |
| `transfer_status.py` | 4.2.0 - 송수신 시각화용 진행 상태 추적(실제 진행 값만 사용, 파일별 상태·완료 요약·실패 원인·업로드 중지 결과) |
| `ui_theme.py` | 4.2.0 - 밝은 카드형 화면 공통 모양(회사 색상, 그라데이션 머리말, 둥근 카드, 단추, 흐름 그림 `TransferView`, 화면 배율 환산) |
| `connection_checks.py` | 4.3.0 - 설정 창·메인 위키 카드의 연결 확인(Redmine `/users/current.json`, MediaWiki 로그인, 실행 파일 확인 - 읽기 전용, 같은 호스트 리디렉션만, 6초 제한) |
| `window_layout.py` | 4.3.0 - 메인 창 기본 크기(작업 영역 높이 최대), 저장된 창 크기·위치·경계 검사(화면 밖·잘못된 값이면 기본값) |
| `source_trash.py` | 4.5.0 - 등록 후 원본 휴지통 이동(보호 위치·링크·새 파일·영구 삭제 위험 미리 거르기, Windows `SHFileOperationW` / macOS `NSFileManager` ctypes 호출, 파일별 등록 결과로 옮길 것·남길 것 결정, 결과 로그) |
| `mcp_config_helper.py` | Claude 데스크톱 `claude_desktop_config.json` MCP 블록 저장(4.5.0: 새 앱의 `%LOCALAPPDATA%\Claude-Data\claude_*` 우선 + 예전 위치 함께) |
| `my_storage.py` | 4.4.0 - "내 개인 저장소" 검색 화면의 결과 표시 형식, 원본 파일 위치 확인·보기 |
| `vision_models.py` | 4.3.0 - 이미지 처리 모델 연결(Tesseract/Ollama/LM Studio/Jan/llama.cpp): 주소 형식 검사·외부 전송 표시/확인 문구, 모델 목록·연결 상태 확인, 이미지 → 글 요청(리디렉션·프록시 미사용, 크기·시간 제한) |
| `concept_status.py` | 4.8.4 - 메인 화면 "서버 개념 기능(온톨로지)" 줄용 저장소별 서버 개념 기능(온톨로지) 적용 여부 조회(`qdrant_concept_vocabulary`의 `enabled`만 사용, 30분 보관·`concept_sync` 캐시 공유, 표준 라이브러리만 - 온톨로지 사용을 꺼도 `concept_sync`·`concept_extract`를 불러오지 않음) |
| `concept_optin.py` | 4.9.0 - 메인 화면 "내 개인 저장소에 개념 기능 사용" 체크용 서버 도구 `qdrant_concept_optin`(get/set) 호출·응답 검증·상태 보관(개인 저장소 키만, 구버전 서버 숨김, 폴링·자동 재시도 없음, 표준 라이브러리만) |
| `ingest_status.py` | 4.10.0 - 등록 진행 상태: 등록 중 서버 반영 수 조회(`qdrant_ingest_status`)와 분류 진행 보고(`qdrant_ingest_report`). 저장소마다 세션 하나 재사용, 구버전 서버 숨김, 표준 라이브러리만 |
| `search_quality.py` | 4.10.0 - 검색 품질 점검: 질문 만들기·불러오기·저장(이 PC), 순위 판정, recall@k·MRR·지연, 숫자만 CSV. 화면 없음, 표준 라이브러리만 |
| `assets/` | 회사 CI 로고(원본 SVG 사본 + 흰색·남보라 PNG 2x/3x). 실행 중에는 PNG만 사용 |
| `help_images/` | 도움말 안내 창 그림(PNG) - 아래 두 스크립트로 다시 만들 수 있음 |
| `tools/make_help_images.py` | VS Code 연결 안내용 설명 그림 생성(Pillow, 키는 가짜/가림) |
| `tools/make_usage_images.py` | "프로그램 사용 방법" 그림 생성(가짜 설정으로 실제 창을 띄워 캡처 + 번호 표시, 통신 없음) |
| `tools/make_logo_png.py` | 로고 SVG -> 투명 PNG(흰색·남보라 2x/3x) 변환(Edge/Chrome headless) |
| `config.json` | 실행 설정 (없으면 최초 실행 시 기본값으로 자동 생성) |
| `self_update.py` | 자기업데이트(4.0.0~ 설치 프로그램 방식만 사용, zip 교체 코드는 구버전 동작 설명용으로만 남음) |
| `installer/utinfo_vdr.iss` | Inno Setup 6 설치 프로그램 스크립트 |
| `tools/build_release.ps1` | 배포 빌드(Python 3.13 venv -> PyInstaller -> 설치 파일 + 브리지 zip) |
| `tools/sign_manifest.py` | manifest 설치 파일 항목 ed25519 서명(키쌍 생성/서명/확인) |
| `dist/installer/utinfo_vdr-X.Y.Z-setup.exe` | Windows 설치 파일(PyInstaller onedir 결과를 Inno Setup으로 묶음) |

CLI(`register.exe`)는 더 이상 빌드하지 않음 — GUI만 사용.

GUI 화면 상단에 버전(`v1.0.0` 형식)이 표시됨. 버전 규칙과 변경 이력은 [CHANGELOG.md](CHANGELOG.md) 참고.

## 등록 진행 상태 (4.10.0, 서버 4.28.4 이상)

등록하는 동안 '진행 · 결과' 카드에 `개인: 서버 반영 N건, 개념 연결 N건, 분류 거절 N건` 한 줄을 보인다. **같은 키를 쓰는 모든 PC의 최근
24시간 합계**이며 이 PC·이번 등록만의 수가 아니다(문구에 항상 함께 표시). 개념 연결은 조각 수가 아니라
연결 건수, 분류 거절은 서버가 받아들이지 않은 분류 결과 수다.

- 조회는 등록 중에만 5초 간격. 분류 진행 보고(남은·분류·실패 조각 수, LLM 정상 여부)는 온톨로지 사용을 켠 경우에만, 값이 바뀌었을
  때 최소 15초 간격으로 보낸다. 분류는 등록이 끝난 뒤 돌므로 남은 조각이 있는 동안은 등록 뒤에도 보고만 이어 간다.
- 저장소마다 MCP 세션 하나를 계속 쓰고, 끊기면 등록 한 번에 최대 3번까지만 연다. `retry_after`는 최소 1초, 다음
  등록에서도 지킨다. 조회·보고를 따로 세어 5번 이어서 거절되면 그 등록에서는 그 도구를 더 부르지 않는다.
- 구버전 서버·권한 없음·계속 실패는 조용히 숨긴다. 등록 결과에는 영향이 없다.

## 검색 품질 점검 (4.10.0)

'검색 품질 점검' 카드에서 저장소(개인·공용·전략기획실)를 고르고 [점검 시작]을 누를 때만 실행한다. 기존 검색 도구로 질문을 하나씩 검색해
정답 문서의 순위를 잰다.

- **자동 점검**: 등록한 문서의 제목을 질문으로 쓰는 쉬운 점검(정확도가 높게 나옴). 개인은 서버의 내 문서 목록
  (`qdrant_list_mine`), 공용·전략기획실은 이 PC의 등록 기록(`extracted_text/`)을 쓴다. 등록 기록에는 저장소 구분이 없어 다른 저장소에만
  등록한 문서는 '못 찾음'이 될 수 있고, 개인 저장소에만 등록한 문서 제목도 검색어로 그 저장소에 전송될 수 있어 시작 전에 확인을 받는다.
- **내 질문으로 점검**: `질문 | 정답 문서`를 한 줄에 하나씩, 또는 CSV(질문, 정답 문서 2열)·텍스트 파일. 정답 문서는 파일 이름(확장자
  생략 가능)이나 파일 이름에 든 문서 번호. 목록은 `%LOCALAPPDATA%\utinfo_vdr\quality_questions.json`(macOS
  `~/Library/Application Support/utinfo_vdr/`)에만 저장하고 서버로 보내지 않는다(질문은 검색어로 하나씩 나감).
  손상된 목록 파일은 `.bak`으로 남긴다. `#`으로 시작하는 줄은 주석이며, 그런 질문은 앞에 `\`를 붙인다(CSV는 자동).
- **결과**: recall@k(기본 10), MRR, 결과 없음 수, 평균·p95 지연(연결 시간 포함). 오류가 난 문항은 지표와 CSV에서 뺀다.
- **CSV**: `question_no,rank_found,results,latency_ms` 숫자만(못 찾으면 `rank_found` 빈칸).

## 플랫폼 지원

`register.py`/`gui.py` 코드 자체는 Windows/macOS/Linux 어디서나 `python gui.py`로 바로 실행 가능 (tkinter, Tesseract, LibreOffice 탐색 로직이 전부 OS별 자동 감지). 다만 **빌드된 exe는 Windows 전용**이며, PyInstaller는 크로스 컴파일이 안 되므로 macOS용 배포 파일이 필요하면 반드시 macOS에서 아래 명령으로 직접 빌드해야 함:
```bash
pip install pyinstaller tkinterdnd2 pymupdf python-docx pyhwp mcp pytesseract pillow requests openpyxl python-pptx certifi
pyinstaller --onefile --windowed --name qdrant_register_gui gui.py
```
macOS에서는 Tesseract/LibreOffice를 각각 `brew install tesseract tesseract-lang`, `brew install --cask libreoffice`로 설치하면 자동 인식됨.

## 지원 파일 형식

| 형식 | 텍스트 추출 | 내부 이미지 추출(OCR+캡션) |
|---|---|---|
| PDF (`.pdf`) | PyMuPDF | O — 페이지당 가장 큰 이미지 3장 |
| 파워포인트 (`.pptx`) | python-pptx | O — 슬라이드당 가장 큰 이미지 3장 (그룹 안 중첩 이미지 포함) |
| 파워포인트 구버전 (`.ppt`) | LibreOffice로 `.pptx` 변환 후 동일 처리 | O (LibreOffice 설치 시) |
| 엑셀 (`.xlsx`) | openpyxl | O — 시트당 가장 큰 이미지 3장 |
| 한글 (`.hwpx`) | zip 내부 XML 직접 파싱 | O — 문서 전체에서 최대 10장 (페이지 개념이 없어 `page=None`) |
| 한글 구버전 (`.hwp`) | pyhwp 라이브러리 직접 호출 | X |
| 워드 (`.docx`) | python-docx | X |
| 워드 구버전 (`.doc`) | antiword, 없으면 LibreOffice로 `.docx` 변환 | X |
| 텍스트 (`.txt`, `.md`) | 그대로 읽기 | X |
| 이미지 (`.jpg/.jpeg/.png`) | — | O — 파일 자체를 OCR+캡션 (크기 기준 없음) |

**크기 기준(4.4.0)**: PDF·PPTX·PPT·XLSX·HWPX 안의 그림은 문서에 **배치된 넓이가 페이지(A4) 넓이의 1/3 이상**인 것만
처리한다(정확히 1/3 포함, 픽셀 수가 아니라 배치 크기). 위 표의 장수 제한은 기준을 통과한 그림에 적용된다. 배치 크기를 알 수
없으면 처리하고 로그에 남긴다. 기준은 [설정...] > "이미지 처리 모델" > "추출할 이미지 크기"에서 바꾼다(4.4.1,
`config.json`의 `image_min_page_percent`, 0이면 제한 없음). 진행 중인 업로드에는 시작할 때 값이 적용된다.

`.doc`/`.ppt`는 antiword 또는 LibreOffice가 없으면 안내 메시지만 찍고 건너뜀 (프로그램은 죽지 않음).

## 이미지 처리 파이프라인

문서에서 추출된 이미지마다:
1. **OCR** (Tesseract, 한국어+영어) — 이미지 안에 있는 글자를 텍스트로
2. **캡션** (로컬 Ollama `moondream` 모델) — 이미지가 "무엇을 의미하는지" 영어로 설명 생성 (moondream이 한국어 출력 품질이 낮아 캡션은 영어, 원문 한글은 OCR이 담당)
3. 위 둘을 합쳐서 하나의 검색 가능한 텍스트로 Qdrant에 등록

Qdrant에 저장되는 이미지 항목의 metadata:
```json
{
  "source": "원본 파일 경로",
  "title": "파일명",
  "type": "image",
  "page": "페이지/슬라이드/시트 번호 (없으면 null)",
  "image_index": "같은 page 안에서의 순서 (1부터)",
  "image_path": "로컬에 저장된 추출 이미지 파일 경로",
  "caption": "생성된 캡션",
  "image_base64": "이미지 파일 자체 (5MB 이하일 때만, base64)"
}
```
이미지 항목에는 아래 "문서 메타정보"의 키도 함께 저장됨.
`image_base64`가 있으면 로컬 파일이 사라져도 Qdrant만으로 이미지를 복원할 수 있음. `source`+`page`(+`image_index`)로 정확히 특정 이미지를 filter 조회할 수 있게 설계됨 — 별도로 구현 중인 `qdrant_view_image(source, page)` 같은 "이미지를 실제로 보여주는" MCP 도구와 연동 가능.

Tesseract나 Ollama가 설치/실행되어 있지 않으면 해당 기능만 조용히 빠지고 나머지는 정상 동작.

### 이미지 처리 모델 선택 (4.3.0, `vision_models.py`)

글자 읽기(OCR)와 그림 설명(캡션)에 쓸 프로그램을 각각 고른다. GUI [설정...] > "이미지 처리 모델" 탭(프로그램·서버
주소·모델·API 키(선택), [설치 목록 불러오기]·[연결 시험]·[저장], 매뉴얼 열기), 안내는 [도움말] > "이미지 처리 모델 연결 방법".

| 프로그램 | 글자 읽기 | 그림 설명 | 기본 주소 | API (2026-12-12 공식 문서 확인) |
|---|---|---|---|---|
| Tesseract | O (기본) | X | (실행 파일) | pytesseract `kor+eng` |
| Ollama | O | O (기본) | `http://localhost:11434` | `GET /api/tags`, `POST /api/generate` (`images`) |
| LM Studio | O | O | `http://localhost:1234/v1` | OpenAI 호환 `GET /models`, `POST /chat/completions` (`image_url` data URI) |
| Jan | O | O | `http://127.0.0.1:1337/v1` | 위와 같음 (API Key 설정 시 `Authorization: Bearer`) |
| llama.cpp `llama-server` | O | O | `http://127.0.0.1:8080/v1` | 위와 같음. 안내 명령에 `--port 8080`을 지정해 실행. 모델 칸을 비우면 켤 때 불러온 모델 사용 |

- 기본값은 4.2.0과 같다(글자 읽기 Tesseract, 그림 설명 Ollama + `ollama_url`/`vision_model`). 새 키가 없는 예전
  `config.json`도 그대로 같은 결과. 그림 설명이 Ollama면 번역은 예전처럼 `translate_model`, 다른 프로그램이면 그림 설명
  모델에 번역을 맡긴다.
- 글자 읽기에 비전 모델을 골랐는데 실패하면 그 그림은 Tesseract로 읽고 로그에 `→ Tesseract로 대체`(사유별 1회)와 그림별
  `(Tesseract 대체)`를 남긴다. 업로드 시작 때 진행 상태 로그에 `글자 읽기: …` / `그림 설명: 프로그램 (모델) - 실행 중/꺼짐,
  모델 설치됨/없음/확인 불가`를 찍는다.
- 그림마다 `이미지 추출: … (OCR N자, 캡션 성공, 번역 성공)` 아래에 만들어진 설명 전체를 `설명(원문): …`(영문)과
  `설명(한글): …`(번역을 켰을 때)로 찍는다(4.7.2). 자르지 않고 화면 76칸(한글 2칸) 단위로 나눠 여러 줄로 보이며 이어지는
  줄은 `        | `로 시작한다. 2000자를 넘는 설명만 `…`로 줄인다. 화면 목록에만 보이고 app.log에는 남지 않는다.
- **서버 주소·외부 전송**(2026-12-12 사용자 결정 "외부 망도 허용"): http/https면 이 PC·사내·인터넷 주소 모두 허용.
  계정정보(`user:pw@`)·쿼리·잘못된 형식은 거부. 이 PC가 아닌 주소를 설정 화면에서 저장하면 확인창(기본 '아니요' - 전송
  대상 호스트, 이미지가 그 서버로 간다는 안내, http면 "암호화되지 않음(API 키 포함)", 인터넷 주소면 https 권장)을 띄우고,
  설정 화면 연결 시험 결과와 업로드 시작 로그에 `호스트:포트 (외부 전송)`을 표시한다. 예전 config.json의 원격
  `ollama_url`은 4.2.0처럼 확인창 없이 그대로 쓰고 로그에만 표시. 연결 시험·목록 불러오기는 이미지 없이 GET만.
  리디렉션 미추적, 환경 프록시 미사용(`trust_env=False` - 프록시를 거쳐야 하는 망에서는 인터넷 주소가 안 될 수 있음,
  매뉴얼 '자주 나는 문제'에 안내), 응답 8MB·시간 제한, 오류 문구에 이미지·키를 넣지 않음.
- 업로드 중지는 모델 호출 사이(글자 읽기 → 그림 설명 → 번역)마다 확인한다. 호출 하나가 진행 중이면 그 응답(또는 시간 초과)
  뒤에 멈춘다.
- 설명 그림: `py -3.13 tools\make_model_images.py` → `help_images/model_*.png`.

### 온톨로지 사용 (4.7.0, 4.8.0에서 화면 이름 '개념 추출' → '온톨로지 사용', 기본 사용 안 함, `concept_extract.py`·`concept_sync.py`)

등록이 끝난 문서 조각을 LLM이 읽고 서버가 정한 회사 개념 목록(통제 어휘) 안에서 골라 게이트웨이에 표시하는 기능.
**기본은 사용 안 함** - `concept_enabled`가 JSON `true`일 때만 켜지며, 꺼져 있으면 점검·LLM 호출·서버 요청(어휘 조회·태그
전송)·대기열 파일 읽기를 전혀 하지 않고 연동 모듈(`concept_extract`·`concept_sync`)도 import하지 않는다. (4.8.4의 메인 화면 '서버 개념 기능(온톨로지)' 상태 조회는 이와 별개의 읽기 전용 조회 - 아래 참고.) 화면 이름만 바뀌었고
설정 키(`concept_*`)·코드 식별자는 그대로다.
GUI [설정...] > "온톨로지 사용" 탭("이미지 처리 모델" 탭 바로 뒤)에서 엔진(Ollama 기본, LM Studio/Jan/llama.cpp/사용자 지정
OpenAI 호환)·주소·모델·API 키를 고르고 [저장] → [점검] → [시험 추출](내장 시험 문장 1개만 전송) 통과 → [켜기]. 저장한 설정과
켜기/끄기 상태는 `config.json`에 저장돼 프로그램을 다시 실행해도 유지된다(켜 둔 경우 시작 10초 뒤 자동 점검). 안내는
[도움말] > "이미지 처리 모델 연결 방법"의 "온톨로지 사용" 절.

- **LLM 서버 필요·등록 시작 연결 확인(4.8.5)**: 온톨로지 사용에는 LLM 서버가 필요하다(이 PC의 Ollama·LM Studio 등 권장,
  사내 LLM 서버도 가능 - 설정 탭 [켜기] 바로 위에 안내). 켜 둔 동안 파일 등록을 시작할 때마다 `vision_models.concept_check`
  (설정 형식 검사 + GET 모델 목록, 시간 제한 연결 3초·읽기 8초 - 문서 본문·시험 문장 없음, 모델 실행 없음)를 작업 스레드에서
  한 번 부른다(등록은 기다리지 않음, `concept_sync`·`concept_extract` import 없음, 텍스트 붙여넣기 등록은 분류 대상이 아니라
  확인 안 함). 결과는 시작 점검·[점검]과 같은 점검 결과 자리에 넣으므로, 실패하면 그 등록의 파일은 기존 판단
  (`concept_extract.skip_reason` → '점검 실패: …')대로 LLM을 부르지 않고 '건너뜀' 목록에 남는다(등록 뒤 판단 전에 진행 중인
  확인을 최대 15초 기다림 - 등록 작업 스레드에서만). 실패 시 메인 화면 '온톨로지 사용' 줄 아래 노랑 `⚠ LLM 연결 안 됨 – 이번
  등록은 개념 분류를 건너뜁니다` + 진행 로그 한 줄(상태 문구만 - 키·주소·모델 이름 없음). **설정은 자동으로 끄지 않는다**(일시적
  문제로 꺼지면 시험 추출부터 다시 해야 하고, 조용히 꺼진 걸 모를 수 있어서). 다음 등록 시작·[점검]·시작 점검이 성공하거나
  설정을 [저장]·[끄기]하면 경고가 사라진다.

- **메인 화면 상태 줄(4.7.1)**: 키 상태 줄 바로 아래 `온톨로지 사용: – 사용 안 함`(회색, 기본). 켜면 설정 탭 상태 박스와 같은
  판정(`concept_status_view`)으로 색·기호·상태 글자와 엔진·범위·모델, 4.8.0부터 서버 연동 요약(서버 구버전·대기 N건·재분류
  가능 N)을 보인다. 마우스를 올리면 설명 툴팁(뜻·사유·마지막 점검·서버 상태·해결 방법), 누르면 설정 탭이 열린다.
- **서버 개념 기능(온톨로지) 줄(4.8.4, `concept_status.py`)**: 위 표시 바로 다음에 `서버 개념 기능(온톨로지): ✓ 사용 중(개인)`처럼 체크한 저장소마다
  서버(관리자)가 그 저장소에 개념 기능을 적용했는지 보인다. 근거는 `qdrant_concept_vocabulary(store)` 응답의 `enabled`(개인 저장소
  store는 `mine`): true → 사용 중(초록), false → 사용 안 함(회색, "분류 결과를 보내도 사용되지 않음 - 관리자에게 적용 요청" 안내
  줄), 도구 없음(구버전)·api 불일치·호출 실패·연결 불가 → 확인 불가(노랑), 저장소 주소 없음 → 호출 없이 '서버 설정 필요'(회색).
  로컬 분류 설정(`concept_enabled`)과 무관한 읽기 전용 조회라 꺼 둬도 표시하되, 4.8.0의 "꺼져 있으면 `concept_sync`를 import하지
  않음" 원칙은 유지한다(표준 라이브러리만 쓰는 별도 모듈). 조회 시점은 프로그램 시작·저장소 체크 변경·등록 시작뿐(폴링 없음),
  작업 스레드 하나에서 10초 시간 제한. 결과는 30분(확인 실패 5분) 보관하고, 켜서 `concept_sync` 관리자가 있으면 그 어휘 캐시를
  먼저 보고 조회 결과도 그 캐시에 넣으며 호출 한도(분당 20회)에 한 번으로 센다 - 어휘 조회 수가 늘지 않는다. 확인 불가여도
  등록·분류 동작은 그대로. 줄·툴팁에는 상태만(키·주소·개념 이름·파일 이름 없음), 툴팁에 '온톨로지 사용'과의 차이를 설명한다.
- **내 개인 저장소에 개념 기능 사용(4.9.0, `concept_optin.py`, 서버 4.28.3 이상)**: 서버 개념 기능(온톨로지) 바로 다음의 체크. 서버 도구
  `qdrant_concept_optin(action, enabled)`로 본인 개인 저장소에 한해 서버의 개념 기능을 켜고 끈다(개인 저장소 키 URL로만 호출,
  `enabled`는 정확히 bool). 상태 `사용 중(내 선택)`/`사용 중(관리자 지정)`(admin_list - 켠 채 비활성)/`사용 중(관리자 전체 적용)`
  (admin_all - 끌 수 있음)/`사용 안 함`, 안내 "켜면 이후 새로 등록하는 문서부터 적용됩니다. 이미 등록한 문서에는 적용되지
  않습니다."(`feature_available=false`면 효과 없음 안내 추가). 개인 저장소 미체크·주소 없음·구버전 서버(tools/list에 없거나 오류
  종류가 `unknown_tool`)·forbidden이면 숨김, 그 밖의 실패는 '확인 불가'. get은 시작·개인 저장소 새로 체크 때 한 번(1분 안
  재확인 안 함), set은 체크를 바꿀 때만(진행 중 비활성), 폴링·자동 재시도 없음. 실패하면 사유만 보이고 체크는 서버의 마지막
  `enabled`로 되돌림(rate_limited는 "N초 후 다시 시도", 최소 1초). set 성공 후 서버 개념 기능(온톨로지) 줄의 개인 저장소 값도 다시 확인.
  '온톨로지 사용'(이 PC의 LLM 분류)과는 별개다. 서버가 보낸 글자는 표시하지 않고 정해진 값만 고정 문구로 바꾼다.
- **상단 배치(4.10.0)**: 위 상태들은 한 줄에 하나씩이 아니라 `ui_theme.FlowFrame` 안에 가로로 놓이고, 창이 좁으면 다음 줄로
  넘어간다. 긴 안내문은 툴팁으로 옮기고 화면에는 짧은 문구만 둔다. 새 상태 표시는 줄을 추가하지 말고 이 틀에 `add()`한다.
- **개념 기능 선택 보완(4.10.0)**: 구버전 서버 판단은 `ConceptToolError.kind == "unknown_tool"`만 본다(오류 본문 글자로 판단하지
  않음). `rate_limited`를 받으면 `retry_after`가 지날 때까지 체크를 누를 수 없다.
- 켜면 문서 조각 본문이 설정한 LLM 서버로 전송된다. 외부(인터넷·호스트 이름) 주소는 `concept_allow_external`(기본 false)을
  켠 경우에만 https로. 링크 로컬·클라우드 메타데이터·0.0.0.0/8·멀티캐스트·브로드캐스트·비표준 IP 표기·비ASCII 호스트는 거부.
- 응답은 어휘 안의 이름만 채택, 신뢰도 `concept_threshold`(기본 0.5) 미만은 버림, 근거 구절(30자 이내)이 원문에 없으면
  `evidence_ok=false`. 동시 호출 1건.
- API 키는 `config.json`에 평문 저장(화면에 안내). 로그·화면에 키·문서 본문·개념 이름을 남기지 않는다.
- **서버 연동(4.8.0, 게이트웨이 4.28.0)**: 등록이 끝난 뒤 백그라운드(등록 중에는 멈춤, 동시 1개)에서 저장소별
  `qdrant_concept_vocabulary(store)`로 어휘를 받고(저장소별 30분 캐시, 조회 실패는 5분) 청크를 분류해
  `qdrant_concept_tag(store, source, tags, model, vrev)`로 보낸다. store는 등록 도구 기준 개인=`mine`·공용=`shared`·
  전략기획실(제안서)=`proposal`, 호출은 그 저장소 키 URL(기존 `qdrant_list_projects` 등과 같은 MCP 호출 방식).
  한 호출 200개·인자 JSON 240KB 이하로 나누고 저장소 키별 분당 20회를 넘지 않는다. 파일당 앞 300청크, 그림 청크는 분류 안 함.
  - 서버가 구버전("Unknown tool")·`enabled=false`·`api != 1`·조회 실패면 분류만 건너뛰고 등록은 그대로(건너뛴 파일은 탭에 목록).
  - 태그 실패: `rate_limited`(retry_after 준수)·`graph_unavailable`·`busy`·`timeout`·네트워크 끊김은 재전송 대기열
    (`concept_queue.json`, `config.json`과 같은 폴더 - source·chunk_index·개념 이름, 본문 없음, 최대 200묶음·5,000청크·7일·
    8회, 지수 백오프, 재시작 뒤 이어서), `invalid_args`·`too_large`·`forbidden`·`disabled`·`error`는 버리고 사유만 표시.
  - 응답 rev가 보낸 vrev와 다르면 어휘 캐시를 지우고, 파일별로 쓴 판을 기억해 "재분류 가능 N개 파일"을 표시(자동 재분류 없음).
  - 개인 저장소는 새 개념 후보(new)를 묻지도 보내지도 않고, 외부 LLM 주소로는 개인 저장소 본문을 보내지 않는다.
  - 조각마다 저장된 설정을 새로 읽어, 분류 도중 [저장]으로 주소·키·외부 전송 허용이 바뀌면 남은 조각을 보내지 않고
    '재점검 필요'로 남긴다([저장]·[끄기]는 진행 중인 분류를 바로 멈춤).
  - 대기열 파일은 깨지거나 변조돼도 빈 대기열로 시작하고 어긋난 항목만 버린다. 대기 항목에는 저장소 키 URL 지문(키 값 아님)을
    넣어 저장소 키가 바뀌면 버린다. 같은 파일에 분류한 파일 경로와 사용한 어휘 판이 최대 90일 남는다(본문 없음). `.gitignore`
    대상이며, 설치 제거 때 '설정과 데이터도 함께 삭제'를 고르면 함께 지워진다.
  - 파일 등록만 대상이다(텍스트 붙여넣기 등록은 온톨로지 사용 대상이 아님).
  - 점검 결과 서명에 API 키 지문(SHA-256 앞 12자리, 메모리만)을 넣어, 저장하지 않은 다른 키로 [점검]한 결과를 저장된
    설정의 결과로 쓰지 않는다. 분류 직전 점검이 30분보다 오래됐거나 설정이 다르면 다시 점검한다.

## 문서 메타정보

GUI "벡터저장소 파일등록" 상자의 "메타정보" 영역 값이 모든 등록 방식(파일/폴더/드래그 앤 드롭/텍스트 붙여넣기)의 텍스트·이미지 청크 metadata에 저장됨. 텍스트 청크의 기본 키(`source`, `title`, `type`, `chunk_index`)는 그대로임.

| 키 | 값 | 비고 |
|---|---|---|
| `project_name` | 사업명 | 입력했을 때만. 값 안의 줄바꿈·탭은 단일 공백으로 바꿔 저장 (4.1.0) |
| `project_code` | 프로젝트 코드 | 입력했을 때만, 형식 자유(예: `26-PRJ-0045`). NFKC 변환(전각 → 반각) 후 대문자로 통일, 줄바꿈·탭은 단일 공백으로 (예: `２６-prj-００４５` → `26-PRJ-0045`) (4.1.0) |
| `doc_type` | 문서유형 | 입력했을 때만 |
| `biz_type` | 사업유형 | 입력했을 때만 |
| `doc_version` | 버전 | 입력했을 때만 |
| `tags` | 태그 문자열 목록 | 쉼표로 구분해 입력, 입력했을 때만 |
| `doc_date` | `YYYY-MM-DD` | 비우면 파일 마지막 수정일(붙여넣은 텍스트는 등록일) |
| `file_hash` | SHA-256 | 원본 파일(붙여넣은 텍스트는 본문) |
| `registered_at` | ISO 8601 시각 | |

위 7개 입력 항목 중 하나라도 입력하면 각 청크 본문 맨 앞에 머리말 한 줄이 붙음(사업명·프로젝트 코드만 입력해도 붙음). 사업유형(`사업:`)과 구분되도록 사업명은 `사업명:`, 프로젝트 코드는 `코드:`로 표시하고 맨 앞에 둠:

```
[사업명: 경영분야 AI Agent 구축 | 코드: 26-PRJ-0045 | 유형: 요구사항 | 사업: SI 구축 | 날짜: 2026-11-20 | 버전: 1.2 | 태그: 보안, 인증 | 문서: xxx.pdf]
```

이때 텍스트 청크는 머리말 포함 900자 이내로 자름(임베딩 모델 512토큰 제한). 입력이 없으면 머리말 없이 기존 1100자 청크. 이미지 설명 항목에는 머리말만 붙이고 자르지 않음. 머리말의 긴 값은 잘라서 표시(사업명 40자, 다른 단일 값 30자, 태그 100자, 문서명 80자, 머리말 전체 300자 - metadata에는 전체 저장).

작성날짜는 직접 입력하거나 옆의 달력 버튼으로 고름. 문서유형/사업유형/태그/사업명/프로젝트 코드는 실제 등록에 쓴 값이 `config.json`의 `doc_type_history`/`biz_type_history`/`tags_history`/`project_name_history`/`project_code_history`(최근 20개)에 남아 드롭다운에 표시되며, "입력 이력 지우기"로 삭제함. 사업명/프로젝트 코드는 기본 목록 없이 이력만 표시하며, 이력과 마지막 값도 위 정규화(공백 평탄화, 코드는 NFKC+대문자)를 거친 값으로 저장됨. 문서유형/사업유형/사업명/프로젝트 코드의 마지막 값은 `last_doc_type`/`last_biz_type`/`last_project_name`/`last_project_code`에 기억되어 다음 실행 때 미리 채워짐(같은 사업 문서를 연속 등록할 때 편하도록). 사업명/프로젝트 코드는 선택 항목이라 비어 있어도 "메타정보 없음" 확인을 띄우지 않음.

CLI(`python register.py`)는 입력 항목 없이 등록하며 자동 항목만 저장됨. 함수 호출 시에는 `register.main(..., doc_meta={...})`.

## 설정 (`config.json`)

```json
{
  "mcp_url": "개인 저장소 MCP 서버 주소 (인증서+API 키 적용된 고정 도메인 사용 중, cloudflared 미사용)",
  "mcp_url_shared": "공용(팀 공유) 저장소 MCP 서버 주소 - 개인과 별도 서버/키. 비워두면 공용 등록은 건너뜀",
  "ollama_url": "http://localhost:11434/api/generate",
  "vision_model": "moondream",
  "caption_provider": "ollama (4.3.0: ollama / lmstudio / jan / llamacpp)",
  "caption_url": "그림 설명 서버 주소(.../v1, Ollama가 아닐 때) - 비우면 프로그램별 기본값",
  "caption_api_key": "LM Studio/Jan/llama-server에 인증을 켠 경우만",
  "ocr_provider": "tesseract (4.3.0: tesseract / ollama / lmstudio / jan / llamacpp)",
  "ocr_url": "", "ocr_model": "", "ocr_api_key": "",
  "tesseract_cmd": "Tesseract 실행 파일 경로",
  "concept_enabled": "4.7.0: 온톨로지 사용(옛 이름 개념 추출) 여부 - JSON true일 때만 켬(없으면 꺼짐)",
  "concept_provider": "ollama (ollama / lmstudio / jan / llamacpp / custom)", "concept_url": "", "concept_model": "",
  "concept_api_key": "평문 저장", "concept_allow_external": false, "concept_threshold": 0.5,
  "process_images": "y",
  "image_min_page_percent": "33.33 (4.4.0: 배치 넓이가 페이지의 이 % 이상인 그림만 처리, 0이면 제한 없음)",
  "store_image_base64": "y",
  "doc_type_options": ["제안서", "제안요청서", "과업지시서", "요구사항", "설계서", "시험", "매뉴얼", "회의록", "보고서", "기타"],
  "biz_type_options": ["SI 구축", "유지보수(운영)", "컨설팅", "연구개발(R&D)", "사내업무", "기타"],
  "wiki_site_url": "사내 MediaWiki 호스트 (예: pms.utinfo.co.kr - 4.3.0부터 화면에는 https://pms.utinfo.co.kr로 표시, https:// 붙인 값이 저장돼 있어도 동작, http://는 거부)",
  "wiki_path": "위키 경로 (예: /mediawiki/)",
  "wiki_username": "위키 로그인 계정 (봇 패스워드 형식이면 User@BotName)",
  "wiki_password": "위키 로그인 비밀번호(봇 패스워드 토큰)",
  "wiki_category": "업로드 시 기본으로 적용할 분류명"
}
```
- `process_images`: `n`으로 바꾸면 이미지 추출/OCR/캡션을 전부 건너뛰고 텍스트만 등록 (GUI에서는 체크박스로 매 실행마다 덮어쓸 수 있음)
- `store_image_base64`: `n`으로 바꾸면 이미지 자체는 저장 안 하고 캡션/OCR 텍스트만 등록
- `wiki_*`: 예전 `key.txt`를 대체. 처음 실행 시 없으면 플레이스홀더로 자동 채워지므로, 실제 값으로 수정 필요 (`wiki_upload.get_wiki_config()`)

**주의**: `config.json`의 `mcp_url`/`wiki_password`에는 실제 API 키·비밀번호가 포함됨. `.gitignore`에 이미 등록되어 있어 git에는 올라가지 않지만, 실수로 커밋하지 않도록 주의. `register.py`의 `DEFAULT_CONFIG`, `wiki_upload.py`의 `WIKI_DEFAULT_CONFIG`에는 절대 실제 키를 넣지 않음(플레이스홀더만 유지). 예전 `key.txt`도 같은 이유로 `.gitignore`에 추가되어 있음.

## 사용 방법 (4.2.0 화면 기준)

프로그램 안에서도 [도움말] > "프로그램 사용 방법"에서 그림과 함께 볼 수 있다.

0. **AI 연결 안내 줄(4.6.0)**: 머리말 바로 아래 "AI(Claude)에서 이 저장소를 쓰는 연결 방법은 [도움말]을 참고하세요." 줄의
   [VS Code 연결 방법]은 'VS Code의 Claude에 RAG 저장소 연결하기', [Claude 데스크톱 연결]은 'Claude 데스크톱에 RAG 저장소
   연결하기', [매뉴얼]은 '프로그램 사용 방법' 창을 연다(도움말 메뉴와 같은 창, 여는 곳은 `gui.App.AI_HELP_LINKS` -
   `http(s)://` 주소로 바꾸면 브라우저로 열림).
1. **처음 한 번**: 머리말의 [개인인증키 발급/재발급...]으로 키를 받는다. 위쪽 줄에 `개인키: ✓ 정상`이 보이면 준비 끝.
2. **카드 1 '등록 대상 · 문서 정보'**: 저장할 곳(개인/공용/전략기획실)을 체크하고, 메타정보(사업명·프로젝트 코드·문서유형·
   사업유형·작성날짜·버전·태그)를 입력한다. 파일을 놓는 즉시 등록이 시작되므로 이 단계를 먼저 한다.
3. **카드 2 '벡터저장소 파일등록'**: 파일·폴더를 상자에 끌어다 놓거나 [파일 선택...]/[폴더 선택...]을 누른다. 그림 속
   글자까지 등록하려면 먼저 '이미지 처리(추출/OCR/캡션)'를 켠다. 위쪽 줄 키가 미설정·실패(✗)인 저장소를 체크하면 알림 후
   체크가 풀리고(실패는 한 번 다시 확인), 그 상태로는 등록이 시작되지 않는다(4.5.0).
   - **'등록 후 원본 삭제(휴지통으로 이동)'(4.5.0)**: 켜면 시작 전 확인 한 번 후, 등록이 끝나면 놓은 파일·폴더를 휴지통으로
     옮긴다(아래 "등록 후 원본 휴지통 이동" 참고). 기본 꺼짐, 저장 안 함, 한 번 쓰면 다시 꺼짐.
4. **아래 '진행 · 결과'**: 단계(파일 읽기 → 변환/분할 → 전송 → 완료), 내 PC → 저장소 흐름 그림, 진행 막대(실제 처리한
   파일·페이지·청크 수로 계산, 개수를 모르는 구간은 좌우로 오가는 표시), 파일별 상태 색, 완료 요약(파일 수·청크 수·
   소요 시간)과 실패 시 원인·다음 행동이 나온다. 위아래 경계를 끌어 두 영역 크기를 바꿀 수 있다.
5. **[업로드 중지]**: 진행 막대 옆. 확인 후 "중지하는 중…"으로 바뀌고, 이미 보낸 요청의 응답을 받은 뒤 멈춘다. 결과에
   파일별로 완료 / 일부만 저장 / 시작 안 함이 표시된다. 일부만 저장된 파일은 다시 등록하면 앞부분이 중복되므로
   '벡터저장소 파일 단위삭제'로 지운 뒤 다시 등록한다(아래 "업로드 중지" 참고).
   - **[실패 파일 다시 시도](4.5.0)**: 파일등록이 끝난 뒤 실패한 파일이 있으면 켜진다. 실패 파일과 중지·중단으로 시작하지
     않은 파일만 처음과 같은 저장소·메타정보로 다시 등록한다(완료·건너뜀·일부만 저장 제외, 새 등록을 시작하면 초기화).
   - **내 개인 저장소 창(4.4.0)**: [검색] 탭은 검색어·사업 코드로 찾아 본문을 미리 보고 [복사]/[파일 위치]를 쓴다
     (의미 기반 검색이라 검색어가 그대로 없는 결과도 나온다). [파일 목록] 탭은 기존 파일 목록.
6. **그 밖의 카드**(위쪽 영역 스크롤): 벡터저장소 텍스트 등록, 파일 단위삭제, 키워드로 검색해서 삭제, 내 개인 저장소
   보기, 위키 문서 등록, URL 목록으로 위키 등록. [설정...]에서 저장소 주소·위키 계정·MCP 연동·이미지 처리 모델·온톨로지
   사용을 탭별로(탭 순서: Qdrant 저장소 · 위키(문서등록) · MCP 연동 · 이미지 처리 모델 · 온톨로지 사용), [도움말] > '업데이트
   확인/설치'에서 업데이트를 한다. '온톨로지 사용' 탭(4.7.1부터 별도 탭)은 기본 꺼짐이며 [저장] → [시험 추출] 통과 → [켜기]
   순서로 켠다. 한 번 저장·켜면 `config.json`에 남아 재실행해도 유지된다.
7. **VS Code에서 쓰기**: [도움말] > "VS Code의 Claude에 RAG 저장소 연결하기" - 터미널 명령
   `claude mcp add --transport http --scope user utinfo-rag-personal "<주소>"`(방법 A, 기본) 또는 claude.ai 커넥터 등록(방법 B,
   확인 필요: 사내 서버가 외부에서 접속 가능해야 하고, 키가 든 주소가 claude.ai 계정에 저장되며, VS Code 확장이 claude.ai
   구독 계정으로 로그인되어 있어야 함). 주소·명령은 창의 복사 단추로
   클립보드에만 넣고 화면에는 `?key=****`로 가려 보인다. 본인 키가 든 주소이니 메신저·메일로 보내지 않는다.
8. **Claude 데스크톱에서 쓰기(4.6.0)**: [도움말] > "Claude 데스크톱에 RAG 저장소 연결하기". [설정...] > 'MCP 연동' 탭은
   PMS(Redmine)·그룹웨어·MediaWiki만 `claude_desktop_config.json`에 넣으며 RAG 저장소 주소 칸은 없다. RAG 저장소는 claude.ai
   커넥터 등록(확인 필요 - 조건은 7번 방법 B와 같고, 데스크톱 앱이 같은 claude.ai 계정으로 로그인되어 있어야 함)만
   안내한다. 'MCP 연동' 저장 후에는 Claude 데스크톱을 트레이까지 완전히 종료한 뒤 다시 실행해야 적용된다.

### 업로드 중지 (4.2.0)

- 협조적 취소: 작업 스레드를 강제로 죽이지 않고 `threading.Event`로 신호만 보낸다. 확인 지점 - 파일 읽기/변환/OCR의
  페이지·이미지 진행 보고, 묶음(텍스트 25청크 / 이미지 3개) 전송 사이, 재시도 대기(2초 대기는 `event.wait`로 즉시
  깨어남), 다음 파일 시작 전. 이미 보낸 요청은 끊지 않고 응답(또는 시간 초과)까지 기다린다(그동안 화면은 멈추지 않고
  "중지하는 중…" 표시).
- 부분 저장: 서버(게이트웨이 `qdrant_store*_batch`)는 항목마다 새 id(uuid4)로 저장하고 같은 source를 덮어쓰지 않는다.
  그래서 중지 시점까지 저장된 묶음은 남고, 같은 파일을 다시 등록하면 그만큼 중복된다(중지와 무관하게 원래도 재등록은
  중복). 결과 화면과 진행 로그에 파일별 `중지됨(일부만 저장): <파일> (저장된 항목 N개)` / `중지됨(저장 안 됨)` /
  `시작 안 함(중지)`이 남는다.
- **"일부 저장분만 자동 삭제"는 넣지 않았다**: 서버 삭제 툴(`qdrant_delete`/`qdrant_delete_mine`/`qdrant_delete_proposal`)은
  `source`(+`chunk_index` 또는 `page`+`image_index`)로만 고를 수 있고, 저장 응답은 개수만 돌려줘 point id를 알 수 없다.
  같은 파일을 예전에 정상 등록해 둔 청크도 같은 `source`·`chunk_index`를 가지므로 이번 일부 저장분만 골라 지울 방법이
  없다(`file_hash`/`registered_at`은 저장되지만 삭제 필터로 쓸 수 없음). 대신 "파일 단위삭제 후 다시 등록"을 안내한다
  (이때 예전 등록분도 함께 지워진다는 점을 명시).
- 업로드 중 창을 닫으면 같은 확인을 거쳐 중지하고, 멈춘 뒤 창이 닫힌다(응답을 기다리는 중 한 번 더 닫으면 강제 종료 확인).

### 등록 후 원본 휴지통 이동 (4.5.0, `source_trash.py`)

- 대상: 이번 파일등록에서 끌어다 놓거나 고른 파일·폴더만. 위키·텍스트 등록 등에는 없음.
- **허용 목록 방식(사용자 결정)**: 등록에 성공했고(실패·시작 안 함·일부만 저장·글자를 뽑지 못함·인코딩 손실·등록되지 않은
  내용 표시가 없음) 아래 허용 목록(`source_trash.trash_whitelist_reason`, 판단 중 오류가 나면 남김)에 드는 파일만 옮긴다.
  - 빈 파일(0바이트, 형식 무관)
  - 엄격하게 디코딩되는 일반 텍스트 `.txt`·마크다운 `.md`
  - `.docx` - 이 프로그램이 글자를 뽑는 표준 부분(본문·머리글·바닥글·각주·미주·메모·서식·설정·테마, 글자 없는 customXml)만
    있고, 그림(word/media)·차트·포함된 개체·SmartArt·glossary·altChunk·수식·컨트롤 등이 없는 것
  - `.pdf` - **모든 쪽**에 진짜 글자층이 있고(글자 없는 쪽·깨진 글자층 - 사용자 정의 영역·대체·제어 문자 1% 초과 또는 글자·숫자
    30% 미만 - 이면 남김) 그림(인라인 그림 포함)·주석·입력란(양식)·링크·첨부 파일·암호가 없는 것(PyMuPDF로 계획 때 확인)
  - **그 밖의 형식(.pptx·.xlsx·.hwp·.hwpx·.doc·.ppt·.html·그림 파일·지원하지 않는 형식 등)은 등록만 하고 원본은 항상 남긴다**
    (로그: "이 형식은 원본 삭제 대상이 아니라 남김"). 형식별로 등록되지 않는 내용(pptx 그룹 도형 안 글자, xlsx 수식·글상자 등)이
    있을 수 있어서다.
  - .docx 부분 이름은 정확한 규칙(`word/header숫자.xml`, `word/footer숫자.xml`, `word/theme/theme숫자.xml`, 해당 `_rels`)만
    허용하고, 하이퍼링크·필드 코드(`w:instrText`, `w:fldSimple`)·변경 추적 삭제 글(`w:delText`)이 있으면 남긴다.
    .txt/.md가 CP949로 풀렸는데 한자·자모 등 한글 음절이 아닌 글자가 15%를 넘으면(중국어·일본어 파일이 CP949로 잘못 풀린 경우)
    인코딩 손실로 보고 남긴다(한자가 아주 많은 한국어 문서도 남을 수 있음 - 등록은 됨).
  - 한계: 링크 주소·변경 추적 삭제 글·문서 속성(사용자 지정 속성) 등 일부 부가 정보는 등록되지 않으며 원본에만 남을 수 있다
    (위 경우 대부분은 남기는 쪽으로 처리하지만, 모든 부가 정보를 검사하지는 않는다). 글자가 있는 쪽 안의 벡터 도형(선·표
    테두리)은 검사하지 않는다.
- 남기는 것(허용 목록 형식이라도): 등록 실패·읽기/변환 실패·중지로 시작 안 함(→ [실패 파일 다시 시도]로 다시 등록, 성공하면
  그때 같은 기준으로 옮김), 일부만 저장, 글자를 뽑지 못함, 문자 인코딩 손실, 이름 끝이 공백·마침표인 파일, 계획 뒤 바뀐 파일.
  폴더는 모든 파일을 옮길 수 있을 때만 통째로, 아니면 옮겨도 되는 파일만 하나씩 옮기고 폴더는 둔다. 휴지통으로 옮긴 원본은
  '내 개인 저장소'의 [파일 위치]로 열 수 없다. 등록 단계의 형식별 "등록되지 않은 내용" 표시(그림·노트·메모 등)도 추가 보호로
  그대로 쓴다. .docx는 머리글·바닥글·각주·미주·메모 글자도 구분 표시와 함께 등록하고, 텍스트는 BOM·meta charset·UTF-8·CP949·
  UTF-16 순으로 정확히 읽는다.
- 아무것도 옮기지 않음: 업로드 중지, 오류로 중단, 등록 성공 0개(서버 연결 실패 등), 체크한 저장소 중 주소가 없어 건너뛴 곳이 있음.
- 영구 삭제 안 함: Windows는 UNC·네트워크·이동식 드라이브, SUBST·연결 드라이브처럼 실제 위치가 다른 드라이브, 64비트가
  아닌 실행 환경, 휴지통 끔(정책·드라이브별 '바로 삭제'), 휴지통 최대 크기보다
  큰 항목, 260자 이상 경로를 미리 걸러 남기고, 이동 함수에는 영구 삭제 경고(`FOF_WANTNUKEWARNING`)를 켜 둔다. macOS는
  `NSFileManager trashItemAtURL`(실기기 확인 전).
- 거부 위치: 드라이브 루트·마운트 지점, 홈, 바탕 화면/문서/다운로드 자체와 그 상위, 이 프로그램 폴더·데이터 폴더·설정/로그
  파일, 공용 사용자 폴더(C:\Users\Public)·AppData(Roaming/Local) 자체와 그 상위, 시스템 폴더. 링크·정션은 따라가지 않으며,
  목록을 만든 뒤(또는 계획을 세운 뒤) 새로 생기거나 바뀐 파일은 남긴다.
- 결과는 진행 로그에 `[휴지통] 이동함 / 남김 - 이유` 형식으로 남는다.

### Claude 데스크톱 MCP 설정 파일 위치 (4.5.0)

- 새 Claude 데스크톱 앱(Windows Store 패키지 19.x)은 `%LOCALAPPDATA%\Claude-Data\claude_<id>\claude_desktop_config.json`을
  읽는다. [설정...] > MCP 연동·위키(문서등록) 저장은 이 파일(있으면 읽기 1순위)과 예전 위치(`%APPDATA%\Claude`,
  `Packages\Claude_*\LocalCache\Roaming\Claude`)에 함께 저장한다. 블록 하나만 병합하고 다른 키는 보존, 깨진 파일은 건드리지
  않는다. 저장 뒤에는 Claude를 트레이까지 완전히 종료하고 다시 실행해야 반영된다. macOS 경로는 그대로(새 위치 근거 없음).

## GUI (`gui.py` / `qdrant_register_gui.exe`)

- **상단 "개인 저장소에 등록"/"공용 저장소에 등록" 체크박스** (개인: 기본값 **체크됨**, 공용: 기본값 **꺼짐**): 파일 선택/폴더 선택/드래그 앤 드롭/텍스트 붙여넣기 **전부** 이 두 체크박스로 등록 대상이 결정됨. 서로 독립적이라 **둘 다 체크하면 같은 내용이 두 저장소 모두에 등록**되고, 둘 다 해제하면 등록이 진행되지 않음(안내 메시지 출력). 개인은 `config.json`의 `mcp_url`, 공용은 별도 서버인 `mcp_url_shared`에 접속하며, 내부적으로는 `register.main()`/`register.register_pasted_text()`에 `personal`/`shared` 두 bool을 넘겨 체크된 대상마다 별도 MCP 연결을 열고 동일한 텍스트 청크/이미지를 저장함 (`register.resolve_store_targets()`)
- 탐색기에서 파일/폴더를 **여러 개 드래그 앤 드롭**하면 바로 등록 시작 (`tkinterdnd2`)
- "파일 선택.../폴더 선택..." 버튼으로도 등록 가능
- **"이미지 처리" 체크박스**로 실행마다 이미지 처리 on/off (config.json 편집 불필요, 기본값은 항상 꺼짐)
- **실시간 진행률**: 프로그레스바 %와 함께 "파일 X/Y", "{페이지/슬라이드/시트/이미지} A/B"를 숫자로 따로 표시 (파일 하나짜리 작업도 그 안의 이미지 단위로 갱신됨)
- **텍스트 붙여넣기로 등록**: 파일 없이 일반 텍스트를 바로 Ctrl+V로 붙여넣고 "텍스트 등록" 버튼으로 저장 가능. 제목을 비워두면 붙여넣은 시각으로 자동 생성. 파일 기반 등록과 동일하게 청크 분할 후 `extracted_text/`에 덤프 남김 (`register.register_pasted_text()`)
- **창 레이아웃(4.2.0 밝은 카드형)**: 그라데이션 머리말(로고·제목·[개인인증키 발급/재발급...]·[설정...]·[도움말]) 아래에 AI 연결 안내 줄(4.6.0, [VS Code 연결 방법]·[Claude 데스크톱 연결]·[매뉴얼] 링크)과 키 상태 줄, 그 아래에 위쪽(입력·기능 카드, 스크롤)과 아래쪽('진행 · 결과', 고정)을 `PanedWindow`로 나눠 경계를 끌어 크기를 바꿀 수 있음. 진행 상태 로그는 항상 아래쪽에 보임. 크기는 화면 배율(`ui_theme.px`)로 환산하고 창은 화면보다 커지지 않게 맞춤(1366x768·배율 125~150% 확인). 높이가 모자라면 파일별 상태·로그를 먼저 보장하고 흐름 그림이 간단한 모양으로 줄어듦. 추가 라이브러리 없이 tkinter/ttk+Canvas만 사용(tkinterdnd2·한글 입력·PyInstaller·macOS 호환 유지). macOS의 `tk.Button`은 배경색을 무시하므로 단추 색은 Windows에서만 그대로 보임. 마우스 휠은 포인터가 위쪽 스크롤 영역 위에 있을 때만 그 영역을 스크롤함
- **파일 단위 삭제**: 잘못 등록했거나 민감한 내용이 들어간 파일을 통째로 지울 수 있음. "파일 선택..."으로 등록 때와 같은 파일을 고르거나 경로를 직접 입력 → "삭제" 클릭 → 확인창에서 재확인 → 해당 `source`(파일 경로)로 등록된 텍스트 청크+이미지 전부 삭제 (`register.delete_by_source()`)
- **키워드 검색 후 선택 삭제 (팀 공유 저장소)**: 파일 경로를 몰라도, 검색어로 `qdrant-find`를 돌려 결과를 목록에 띄우고 여러 개 다중 선택해서 그 항목들만 정밀하게 지울 수 있음. 검색 자체는 아무것도 안 지움 — 목록에서 골라 "선택 항목 삭제"를 눌러야 실제 삭제가 일어나고, 확인창에서 대상 목록을 보여준 뒤 재확인함 (`register.search_qdrant()`로 조회 → `register.delete_by_metadata()`로 각 항목의 `source`+`chunk_index`(텍스트) 또는 `source`+`page`+`image_index`(이미지)를 그대로 넘겨 그 항목 하나만 삭제). 파일 통째 삭제와 달리 같은 파일 안의 다른 청크/이미지는 건드리지 않음
- **키워드 검색 후 선택 삭제 (내 개인 저장소)**: 위와 UI/동작 방식은 완전히 동일하지만 대상이 다름 — `config.json`의 `mcp_url`에 박힌 key 본인의 개인 저장소(`personal_<이름>`)만 검색/삭제 대상이 됨 (`register.search_my_qdrant()` → `register.delete_mine_by_metadata()`, 게이트웨이의 `qdrant_find_mine`/`qdrant_delete_mine` 호출). 항상 **본인 키로 인증된 본인 저장소만** 건드릴 수 있고, 다른 사람의 개인 저장소는 그 사람의 point id를 알아도 삭제 요청 자체가 무시됨(`{"deleted": 0}`) — 게이트웨이가 삭제 전에 반드시 "그 point id가 요청자 본인 컬렉션 안에 있는지" 먼저 확인하기 때문
- 삭제는 전부 되돌릴 수 없는 작업이라 반드시 확인창을 거침. 게이트웨이의 `qdrant_delete`/`qdrant_delete_mine` MCP 툴을 호출하며, 반환된 `{"deleted": N}`을 로그에 표시. **게이트웨이가 이 툴들을 지원하는 버전이어야 동작함** — 구버전 게이트웨이에는 없어 "Unknown tool" 오류가 남
- **위키 문서 등록**: 같은 창 하단에 별도 드래그 앤 드롭 영역 — 파일/폴더를 올리면 Qdrant가 아니라 사내
  MediaWiki에 페이지로 자동 업로드됨 (`wiki_upload.upload_paths_to_wiki()`). 페이지 제목은 파일명, 본문은
  `register.py`의 텍스트 추출기로 뽑은 내용 그대로. "분류선택"은 위키에 이미 있는 분류 중 골라서 적용
  (`site.allcategories()`로 실시간 조회), "분류텍스트 입력"은 새 분류명을 직접 타이핑. 진행률바/로그는
  Qdrant 등록과 동일한 영역을 공유하고, `self.busy` 플래그도 공유하므로 Qdrant 등록과 위키 업로드를
  동시에 돌릴 수는 없음(하나 끝나야 다음 시작)
- **URL 목록으로 위키 등록**: "위키 문서 등록" 바로 아래 섹션. "제목" 한 줄, "URL" 한 줄을 번갈아
  텍스트박스에 붙여넣고 "URL 위키에 업로드"를 누르면, 각 URL을 스크랩해서(`requests`+`BeautifulSoup`,
  `article`/`main`/`#content` 우선) 개별 위키 페이지로 업로드함 (`wiki_upload.upload_sites_to_wiki()`).
  페이지 제목은 `YYYY-MM-DD 제목`, 본문엔 출처 URL·수집 시각·분류 태그가 자동으로 붙음 (분류 기본값
  `ITS동향`, 직접 입력창에서 수정 가능). 빈 줄과 `#`으로 시작하는 줄은 무시됨
- 등록 진행 상태·오류가 전부 하단 리스트박스에 실시간 표시 (콘솔 창 없음)
- 등록은 백그라운드 스레드에서 실행되어 처리 중에도 창이 멈추지 않음

## 성능 관련 설계 결정

- **페이지당 이미지 3장 제한**: 실제 테스트한 50페이지 PDF에서 페이지당 이미지가 최대 80장까지 나오는 경우가 있어(반복되는 배경 이미지 등), 면적 기준 가장 큰 이미지만 골라 처리 시간을 크게 단축
- **파일별 스레드 병렬화는 채택 안 함**: 진짜 병목인 이미지 캡션(Ollama, CPU 추론)이 결국 하나의 CPU에서 순차 처리되기 때문에 스레드를 늘려도 체감 효과가 작고, MCP `ClientSession`이 asyncio 전용이라 스레드로 건드리면 안전성 문제만 생김. asyncio 동시성으로 개선할 여지는 남아있음(보류 상태)

## 알려진 제약

- `qdrant-store` MCP 툴은 텍스트만 임베딩함 — 이미지 자체로 유사도 검색(예: "이 사진과 비슷한 이미지 찾기")은 안 되고, 캡션/OCR 텍스트를 통한 검색만 가능
- `.docx`/`.doc`/`.hwp` 내부에 포함된 이미지는 아직 추출하지 않음 (필요시 추가 가능)
- LibreOffice 동시 실행 시 프로필 잠금 충돌 가능성 있음 (여러 `.doc`/`.ppt`를 동시에 변환하는 구조는 아직 아님)

## 빌드된 실행 파일 이력

| exe | 상태 |
|---|---|
| `register.exe` (CLI) | 빌드 중단 — 더 이상 사용 안 함 |
| `utinfo_vdr.exe` (GUI, onedir) | 현재 사용 중. 4.0.0부터 설치 프로그램(`utinfo_vdr-X.Y.Z-setup.exe`)으로 배포 |

배포 빌드는 **Python 3.13 + `tools\build_release.ps1`** 로만 한다(새 venv에 `requirements-build.txt` 고정 버전 설치
-> PyInstaller onedir -> 구성 검사 -> Inno Setup 6 컴파일 -> 같은 빌드의 브리지 zip 생성 -> sha256 기록).
Inno Setup 6이 필요하다(`winget install JRSoftware.InnoSetup --scope user`).
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_release.ps1            # 운영 빌드(운영 공개키 필요)
powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_release.ps1 -DevBuild  # 시험용(게시 금지)
```
결과: `dist\installer\utinfo_vdr-<ver>-setup.exe`, `dist\installer\utinfo_vdr-<ver>-win.zip`, `dist\installer\build_release-<ver>.log`.
`-DevBuild`이면 `dist\installer-dev\`에 `-dev` 접미사(`utinfo_vdr-<ver>-dev-setup.exe` 등)로 나온다(운영 파일과 분리, 게시 금지).
`self_update.py`의 `MANIFEST_PUBLIC_KEY_B64`가 자리표시자이면 운영 빌드는 거부된다(`-DevBuild`만 허용).
4.2.0부터 `help_images/*.png`·`assets/*.png`를 spec의 datas로 `_internal\help_images\`·`_internal\assets\`에 넣는다
(없으면 spec이 중단, 빌드 스크립트도 PyInstaller 결과에 모두 들어갔는지 확인). Inno Setup은 `_internal\*`을 통째로
복사하므로 설치 파일에도 자동 포함되고, 실행 중에는 `sys._MEIPASS` 기준으로 찾는다(`connect_help.resource_base_dir()`).
그림을 바꾼 뒤에는 `tools\make_help_images.py`/`tools\make_usage_images.py`로 다시 만든다.
단위 시험: `python -m unittest discover -s tests -v`(cryptography, requests 필요. GUI 시험은 화면이 있는 환경에서 창이 잠깐
떴다 닫힘).

## 배포 / 자기업데이트

- Windows exe는 시작할 때와 실행 중 1분마다 `releases/manifest.json`(저장소 `main`)을 읽어 새 버전이 있으면 상단에 표시하고, 클릭하면 업데이트한다(`self_update.py`).
- **4.0.0부터 설치 프로그램 방식**: manifest의 `windows.installer`(`version`, `url` = GitHub Release asset 전체 URL, `sha256`, `format:"inno"`, `signature`)를 쓴다. 설치 파일을 `<설치폴더>\_update\`에 받아 해시 확인 후 무인 실행(`/SILENT ... /RELAUNCH=1 /DIR="<설치폴더>"`)하고, 설치 프로그램이 `_internal`만 교체한 뒤 앱을 다시 실행한다(`config.json` 등 사용자 파일 보존). 폴더형(zip으로 받은 버전)은 `installer.version`이 현재보다 높을 때 같은 방식으로 현재 폴더가 설치형으로 전환된다(브리지로 받은 폴더형 4.0.0은 4.0.1 이후 버전이 게시된 뒤 전환). manifest에 `installer`가 없으면 4.x는 업데이트하지 않는다(zip 교체 경로는 4.x에서 쓰지 않음).
- `windows.installer`는 ed25519 서명(`version|installer.version|installer.url|installer.sha256`)이 앱에 내장된 공개키로 확인될 때만 쓴다. 서명 생성은 `tools\sign_manifest.py`(비밀키는 저장소 밖).
- 구버전(3.0.0~3.4.2)은 `installer`를 무시하고 `windows.path`의 브리지 zip(4.0.0 폴더형)을 받아 설치 폴더를 통째로 교체한다. `windows.path`는 저장소 상대경로(`releases/windows/...zip`) 또는 Release URL을 지원(3.4.1+)하며 `sha256` 필수. 3.4.0 이하는 상대경로만 이해하므로 브리지 zip은 상대경로로 게시한다.
- 게시 절차(Release asset, 서명, 브리지 zip 보관 예외)는 `CLAUDE.md` 참고.

## 이번 개발 과정에서 고친 주요 버그

- 설치된 `mcp` 2.0.0에서 `streamablehttp_client` 함수명/반환값 개수가 바뀐 것 (구버전 API 기준 코드가 깨져 있었음)
- `hwp5txt`가 PATH에 없어 `.hwp` 읽기가 항상 실패하던 것 → 라이브러리 직접 호출로 전환
- Python 3.14 + `truststore` 조합에서 HTTPS 요청 시 무한 재귀가 나는 환경 버그 → `SSL_CERT_FILE`로 `certifi` 인증서를 쓰도록 우회
- PyInstaller onefile exe에서 `__file__` 기준 경로가 임시 압축 해제 폴더를 가리키던 것 → exe 실제 위치 기준으로 수정
- PyInstaller `--windowed` 빌드에서 `sys.stdout`이 `None`이라 `print()`가 즉시 죽던 것 → 안전한 기본값으로 대체
- 등록이 끝난 뒤 MCP 연결을 정리하는 순간 SSE 스트림 타이밍 이슈로 `ClosedResourceError`가 나며 "Error parsing SSE message"가 로그에 뜨던 것 → mcp 라이브러리 자체 주석에도 명시된 알려진 무해한 동작이라 해당 로그만 필터링 (실제 등록에는 영향 없음)
