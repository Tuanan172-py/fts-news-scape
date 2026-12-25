# FPTS Market Intel — Event-Aware Lakehouse Plugin (v1.2)

Plugin khai phá dữ liệu tin tức tài chính đã qua xử lý LLM cho chuyên viên phân tích FPTS trên nền tảng **Antigravity (AGY)** và **Gemini IDE**.

---

## 1. Tính Năng Cốt Lõi

- **Zero-Token Local Execution + Manifest-Keyed DuckDB Cache**: DuckDB nhúng đọc Parquet (OBT) kết hợp cache cục bộ `%LOCALAPPDATA%\fpts-market-intel\cache` định danh bằng chữ ký SHA-256 của `_manifest/latest.json` (không cần `stat()` hàng trăm tệp trên OneDrive ở các lượt truy vấn ấm; truy vấn `--cutoff` mới cũng tái sử dụng ngay cache phiên `live`).
- **Tổng hợp Story chuẩn `Bậc 2A` (Richest + Latest + Parallel Framing)**: Mỗi `story` tự động chọn `summary`, `key_points`, `implication` từ bài phân tích giàu nhất (bỏ qua bản `copy` ngắn và bài `date-only` 00:00), đồng thời trả kèm `latest_title` / `latest_summary` (*có gì mới*), `n_independent_sources` (*số nguồn độc lập*) và mảng `headlines` (*tiêu đề song song từng báo*).
- **Đo lường sạch (`PRP-20261022`)**: Tự động lọc `is_enriched = true`, tách `is_urgent` khỏi `is_hot`, chuẩn hoá tỷ trọng tiếng nói (`share_today`, `share_m7_30`), chuẩn hoá mẫu số `lift` trên tập bài có thực thể và căn phiên giao dịch HOSE (`14:45 ICT` + `config/trading_calendar.json`).

## 2. Bản Đồ 6 Kỹ Năng Cốt Lõi

Mọi kỹ năng tuân theo khuôn thống nhất: **Đối tượng** + **Cửa sổ thời gian / Phiên** + **Câu hỏi phân tích**.

| Kỹ năng | Phục vụ Team | Tình huống sử dụng | Lệnh Lens chính |
|---|---|---|---|
| `news-timeline` | Cơ bản, Vĩ mô, Tư vấn | Dòng sự kiện 1 hoặc nhiều mã (`HPG,HSG,NKG`), sổ mốc tiến độ cam kết (`--keywords`), soi tin mới nhất, biên niên vĩ mô | `timeline`, `ticker` |
| `news-explain-session` | Thị trường, Kỹ thuật, Cơ bản | Đối chiếu tin doanh nghiệp, ngành và vĩ mô đồng thời điểm quanh một phiên biến động giá (`14:45 ICT` + lịch lễ HOSE) | `window` |
| `news-what-is-hot` | Thị trường, Chiến lược | Radar mã/ngành đột biến tin trong phiên (`z` + `share_today`) và đà câu chuyện đầu tư 7/30/90 ngày (`m7_30` + `share_m7_30`) | `buzz`, `themes` |
| `news-sentiment` | Thị trường, Vĩ mô | Nhịp tâm lý tin tức theo phiên, phân kỳ `effect_net_sent` / `urgent_net_sent` so với `net_sent` và phân vị 1 năm | `pulse` |
| `news-who-is-affected` | Cơ bản, Vĩ mô | Bản đồ ngành và mã cổ phiếu liên đới từ biến số đầu vào, chính sách hoặc sự kiện địa chính trị (`lift` chuẩn hoá) | `cooccur`, `timeline` |
| `news-morning-brief` | Morning, Tư vấn | Bản tin sáng trước giờ mở cửa (hỗ trợ `--cutoff 08:30`): danh mục, vĩ mô qua đêm, khối ngoại/ETF, tin đa nguồn, mã nóng | `status`, `brief` |

## 3. Kiểm Tra Môi Trường & Lệnh Lens (`tools/lakehouse_client.py`)

```powershell
$LH = "$env:USERPROFILE\.gemini\config\plugins\fpts-market-intel\tools\lakehouse_client.py"
if (-not (Test-Path $LH)) { $LH = "plugins\fpts-market-intel\tools\lakehouse_client.py" }
python $LH check-env
python $LH status
python $LH lookup --text "ngân hàng"
python $LH timeline --target HPG,HSG,NKG --days 60 --grain week
python $LH window   --target HPG --date 2026-10-06 --basis trade_date
python $LH buzz     --universe vn30 --top 10 --basis trade_date
python $LH pulse    --days 30 --basis trade_date
python $LH themes   --themes nang_hang,krx,thue_quan_my
python $LH cooccur  --target MACRO_GEO:MY --keywords "thuế" --kinds IND_GICS3,TICKER --min-support 3
python $LH brief    --watchlist HPG,VCB,FPT,MWG
```

- Nếu máy trạm cài Anaconda đứng đầu `PATH` chưa có `duckdb`, lệnh `check-env` sẽ tự dò và in đường dẫn trình thông dịch thay thế có sẵn `duckdb` trong trường `fallback_interpreters` (ví dụ `py -3.13`).

## 4. Cấu Hình Chủ Đề, Lịch Giao Dịch & Rổ Cổ Phiếu

- `config/themes.json`: Từ điển chủ đề đầu tư và vĩ mô (`entities` + `keywords`); analyst có thể bổ sung trực tiếp.
- `config/trading_calendar.json`: Danh sách ngày nghỉ lễ HOSE đã đối chiếu thông báo Sở, dùng để tính `trade_date` sau `14:45 ICT`.
- `config/universes.json`: Các rổ cổ phiếu (`vn30`, `vn100`...) kèm chính sách kiểm tra kỳ cơ cấu định kỳ.

## 5. Công Cụ Kiểm Toán & Truy Vấn SQL Cho Quant (Lakehouse Explorer)

Dành cho kỹ sư dữ liệu và chuyên viên định lượng kiểm tra trạng thái hồ dữ liệu hoặc chạy truy vấn EDA chỉ đọc trên DuckDB:

```powershell
python $LH status
python $LH query --sql "SELECT entity_id, count(*) AS n_articles FROM article_entities WHERE kind = 'TICKER' GROUP BY 1 ORDER BY n_articles DESC LIMIT 10" --json
```

### Bảng / View nội bộ được phép truy vấn
- `{articles}` (`raw_articles`): OBT hợp nhất từ Parquet và Intraday Delta (`news_research_master.db`).
- `articles`: OBT đã gắn các cột dẫn xuất `available_at`, `capture_lag_min`, `pub_date`, `trade_date`, `story_key`, `is_enriched`, `is_urgent`, `is_hot`, `sent_score`, `urgency_w`, `event_kind`.
- `article_entities` (chỉ thực thể `primary` nguồn `BOTH`/`LLM_ONLY`) và `article_entities_all` (gồm cả `mentioned` và `CODE_ONLY`).

### Rào chắn an toàn SQL (`C4`)
`query --sql` áp dụng cơ chế allowlist chỉ đọc: chỉ chấp nhận một câu lệnh `SELECT` hoặc `WITH` đơn lẻ trên các view nội bộ; tự động bóc tách chú thích/nháy kép và chặn tuyệt đối mọi lệnh ghi/xóa (`COPY`, `ATTACH`, `CREATE`, `PRAGMA`, `SET`...), mọi hàm đọc tệp/hệ thống (`read_*`, `parquet_*`, `sqlite_*`, `glob`, `duckdb_*`, `current_setting`) cũng như cú pháp quét đường dẫn tệp trực tiếp trong `FROM '...'` / `JOIN '...'`.

### Mẫu SQL tham khảo cho Quant
1. **Phân bổ bài đã làm giàu và độ phủ thực thể theo tháng:**
   ```sql
   SELECT strftime(pub_date, '%Y-%m') AS ym,
          count(*) AS n_total,
          count(*) FILTER (WHERE is_enriched) AS n_enriched,
          round(avg(sent_score), 3) AS net_sent
   FROM articles
   GROUP BY 1 ORDER BY 1
   ```
2. **Thống kê số story và độ lan toả nguồn của một mã theo phiên giao dịch:**
   ```sql
   SELECT a.trade_date,
          count(*) AS n_articles,
          count(DISTINCT a.story_key) AS n_stories,
          count(DISTINCT a.source_domain) AS n_sources,
          round(avg(a.sent_score), 3) AS net_sent
   FROM articles a JOIN article_entities e USING (article_id)
   WHERE a.is_enriched AND e.entity_id = 'TICKER:HPG'
   GROUP BY 1 ORDER BY 1 DESC LIMIT 20
   ```

## 6. Cấu Trúc Thư Mục

```text
fpts-market-intel/
├── plugin.json                 # Manifest v1.2.0 & suggestedPrompts
├── README.md                   # Hướng dẫn 6 kỹ năng & sổ tay SQL cho Quant
├── config/
│   ├── regimes.json            # Mốc chuyển chế độ gán thực thể
│   ├── themes.json             # Từ điển chủ đề đầu tư & vĩ mô
│   ├── trading_calendar.json   # Lịch nghỉ lễ HOSE đã kiểm chứng
│   └── universes.json          # Rổ mã cổ phiếu & lịch rà soát cơ cấu
├── rules/AGENTS.md             # Guardrails dữ liệu, Bậc 2A story & tuân thủ
├── skills/                     # 6 kỹ năng phân tích cốt lõi
└── tools/
    ├── lakehouse_client.py     # Động cơ DuckDB nhúng & 14 lệnh CLI
    └── lakehouse_pit.py        # Lịch giao dịch HOSE & Manifest-keyed DuckDB Cache
```
