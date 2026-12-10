# 📈 해외주식 장기투자 알림 시스템 (NVDA)

GitHub이 15분마다 자동으로 실행되어 **SEC 공시·내부자 거래·주가 급변·핵심 뉴스**를 ntfy로 보내드립니다.
비용은 0원입니다 (GitHub Actions 공개 저장소 무료 + ntfy 무료 + GitHub Models 무료 AI 요약).

| 알림 | 시점 | 내용 |
|---|---|---|
| 🔴 즉시 알림 | 15분마다 확인 | SEC 공시(8-K·10-Q·10-K·13D/G) · ±7% 급변 · 목표가 도달 · 핵심 키워드 뉴스(하루 최대 5건) |
| ☀️ 아침 브리핑 | 매일 07:30 KST | 종가·52주 위치 · 경쟁사 등락 · 뉴스 5건 + AI 한국어 요약 · 내부자 **매수·매도** 내역 |
| 📊 주간 리포트 | 매주 토요일 09시 | PER·PBR·FCF 수익률 · 애널리스트 목표가 · 실적 발표일 · 투자 논리 점검 |

---

## 설치 (약 15분)

### 1단계. 저장소 만들기
1. GitHub 우측 상단 **+ → New repository**
2. 이름: `stock-alert` / **Public** 선택 (무료 실행 시간 무제한) → **Create repository**

### 2단계. 파일 올리기
1. 새 저장소 화면에서 **uploading an existing file** 클릭
2. 압축을 푼 폴더 안의 `src`, `state`, `watchlist.yml`, `requirements.txt`, `README.md`를 끌어다 놓고 **Commit changes**
3. ⚠️ `.github` 폴더는 숨김 폴더라 끌어다 놓기가 잘 안 됩니다. 이렇게 만드세요:
   - **Add file → Create new file**
   - 파일 이름 칸에 정확히 `.github/workflows/stock-alert.yml` 입력
   - 압축 파일 안 `.github/workflows/stock-alert.yml` 내용을 복사해 붙여넣기 → **Commit changes**
   - (Mac에서 숨김 폴더 보기: Finder에서 `Cmd + Shift + .`)

### 3단계. 비밀값(Secrets) 등록
저장소 **Settings → Secrets and variables → Actions → New repository secret**

| Name | Secret 값 | 비고 |
|---|---|---|
| `NTFY_TOPIC` | 예: `sarah-nvda-k7x92q` | **남이 추측 못 하는 이름**으로. 토픽 이름을 알면 누구나 알림을 볼 수 있습니다 |
| `SEC_USER_AGENT` | 예: `Sarah your@email.com` | SEC가 요청자 이름+이메일을 요구합니다 |

### 4단계. ntfy 앱에서 구독
ntfy 앱 → **+** → 위에서 정한 토픽 이름 입력 → Subscribe

### 5단계. 테스트
1. 저장소 **Actions** 탭 → (처음이면 "I understand… enable" 클릭)
2. 왼쪽 **Stock Alert** → **Run workflow** → mode `test` → 실행
3. 휴대폰에 🔔 "알림 테스트"가 오면 성공
4. 같은 방식으로 `realtime` 1회 실행 → ✅ "NVDA 감시 시작" 알림 확인
5. `daily`, `weekly`도 한 번씩 실행해 형식을 확인해 보세요

이후에는 자동으로 돌아갑니다.

---

## 자주 바꾸실 설정 — `watchlist.yml`만 수정
GitHub에서 파일 클릭 → 연필(✏️) 아이콘 → 수정 → Commit

- **적정가치 정하면:** `fair_value: 150` 처럼 숫자 입력 → 안전마진 25% 적용해 $112.5 이하에서 🎯 알림
- **투자 논리:** `thesis: ["데이터센터 매출 성장", "CUDA 생태계 해자", "마진 60% 이상 유지"]`
- **종목 추가:** `stocks:` 아래 NVDA 블록을 통째로 복사해 붙여넣고 티커·이름·cik 수정
  (cik는 https://www.sec.gov/cgi-bin/browse-edgar?company= 에서 기업명 검색 → CIK 번호)
- **알림이 너무 많으면:** `price_move_alert_pct`를 10으로, `realtime_news_daily_cap`을 3으로

---

## 문제 해결
| 증상 | 해결 |
|---|---|
| Actions 실행은 되는데 알림이 안 옴 | `NTFY_TOPIC` 철자와 앱 구독 토픽이 같은지 확인 |
| "Save state"에서 권한 오류 | Settings → Actions → General → Workflow permissions → **Read and write** 선택 |
| AI 요약이 안 나옴 | 무료 한도 초과일 수 있음. 원문 제목은 그대로 옵니다 (`ai_summary: false`로 끌 수 있음) |
| 알림이 정시보다 늦음 | GitHub 예약 실행은 서버 부하에 따라 수 분~수십 분 지연될 수 있습니다 (정상) |
| 60일 후 멈춤 | 공개 저장소는 60일간 커밋이 없으면 예약이 꺼집니다. 이 시스템은 매일 기록을 커밋해 자동 방지합니다. 혹시 꺼지면 Actions 탭에서 Enable |

## 데이터 출처
- SEC EDGAR (공식 공시, 무료) · Google News RSS · Yahoo Finance RSS · yfinance (주가·밸류에이션)
- AI 요약: GitHub Models (`openai/gpt-4o-mini`, GitHub 계정 무료 한도 내)

※ 이 시스템은 정보 수집 도구이며 투자 판단은 본인 책임입니다.
