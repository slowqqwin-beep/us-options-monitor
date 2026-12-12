# 层2 SRF 哨兵 C1–C4 历史回放验收报告

区间 2025-09-01 ~ 2026-12-10，营业日 318，srf_scope=NYFED_FULL_TOTAL_ACCEPTED，missing=0。
**本区间无真系统性危机，仅验特异性/误报率，不验危机灵敏度。**
B0 15天比特级核验: PASS；self-test S1-S3: PASS。
两口径差>$0.5B 日期: 无

| rule | red_days | /yr | episodes | non_me_false | tail_drag | windows_hit | A-E |
|---|---|---|---|---|---|---|---|
| B0 | 15 | 11.81 | 5 | 5 | 0 | 4 | - |
| C1 | 18 | 14.17 | 7 | 8 | 0 | 4 | PFFFP |
| C2 | 8 | 6.3 | 7 | 8 | 0 | 0 | PFFPP |
| C3 | 13 | 10.23 | 4 | 5 | 0 | 4 | PFFFP |
| C4 | 1 | 0.79 | 1 | 1 | 0 | 0 | PPPPP |

recommended_rule: **C4**（优先级 C3>C2>C4>C1，仅全绿可选）
q4_hard_trim_approved: false（强制锁定，待人工签字）

## SRF>$10B 逐日明细

| date | SRF | SOFR | IORB | Bid | raw_bp | in_win | C1 | C2 | C3 | C4 |
|---|---|---|---|---|---|---|---|---|---|---|
| 2025-10-29 | 10.311 | 4.27 | 4.15 | 4.25 | 12.0 | False | RED | RED | RED | GREEN |
| 2025-10-31 | 50.35 | 4.22 | 3.9 | 4.0 | 32.0 | True | RED | YELLOW | RED | GREEN |
| 2025-11-03 | 22.0 | 4.13 | 3.9 | 4.0 | 23.0 | True | RED | YELLOW | RED | GREEN |
| 2025-11-25 | 10.6 | 4.01 | 3.9 | 4.0 | 11.0 | False | RED | RED | RED | GREEN |
| 2025-11-26 | 14.0 | 4.05 | 3.9 | 4.0 | 15.0 | True | RED | YELLOW | RED | GREEN |
| 2025-11-28 | 24.4 | 4.12 | 3.9 | 4.0 | 22.0 | True | RED | YELLOW | RED | GREEN |
| 2025-12-01 | 26.0 | 4.12 | 3.9 | 4.0 | 22.0 | True | RED | YELLOW | RED | GREEN |
| 2025-12-02 | 10.257 | 4.01 | 3.9 | 4.0 | 11.0 | False | RED | RED | RED | GREEN |
| 2025-12-15 | 16.801 | 3.75 | 3.65 | 3.75 | 10.0 | False | RED | RED | GREEN | GREEN |
| 2025-12-26 | 17.251 | 3.76 | 3.65 | 3.75 | 11.0 | False | RED | RED | RED | GREEN |
| 2025-12-29 | 25.95 | 3.77 | 3.65 | 3.75 | 12.0 | False | RED | RED | RED | RED |
| 2025-12-31 | 74.6 | 3.87 | 3.65 | 3.75 | 22.0 | True | RED | YELLOW | RED | GREEN |
| 2026-01-02 | 22.8 | 3.75 | 3.65 | 3.75 | 10.0 | True | RED | YELLOW | GREEN | GREEN |
| 2026-02-17 | 30.5 | 3.71 | 3.65 | 3.75 | 6.0 | False | RED | RED | GREEN | GREEN |
| 2026-04-15 | 10.463 | 3.72 | 3.65 | 3.75 | 7.0 | False | RED | RED | GREEN | GREEN |
| 2026-11-27 | 23.15 | 3.98 | 3.9 | 4.0 | 8.0 | True | RED | YELLOW | GREEN | GREEN |
| 2026-11-30 | 41.668 | 4.03 | 3.9 | 4.0 | 13.0 | True | RED | YELLOW | RED | GREEN |
| 2026-12-01 | 34.01 | 4.02 | 3.9 | 4.0 | 12.0 | True | RED | YELLOW | RED | GREEN |

## live_lag_check 差异

[{"date": "2025-11-25", "rule": "C3", "same_day": "RED", "live_lag": "GREEN"}, {"date": "2025-12-15", "rule": "C1", "same_day": "RED", "live_lag": "GREEN"}, {"date": "2025-12-15", "rule": "C2", "same_day": "RED", "live_lag": "GREEN"}, {"date": "2025-12-26", "rule": "C1", "same_day": "RED", "live_lag": "GREEN"}, {"date": "2025-12-26", "rule": "C2", "same_day": "RED", "live_lag": "GREEN"}, {"date": "2025-12-26", "rule": "C3", "same_day": "RED", "live_lag": "GREEN"}, {"date": "2025-12-31", "rule": "C3", "same_day": "RED", "live_lag": "GREEN"}, {"date": "2026-01-02", "rule": "C3", "same_day": "GREEN", "live_lag": "RED"}, {"date": "2026-02-17", "rule": "C1", "same_day": "RED", "live_lag": "GREEN"}, {"date": "2026-02-17", "rule": "C2", "same_day": "RED", "live_lag": "GREEN"}, {"date": "2026-04-15", "rule": "C1", "same_day": "RED", "live_lag": "GREEN"}, {"date": "2026-04-15", "rule": "C2", "same_day": "RED", "live_lag": "GREEN"}, {"date": "2026-11-30", "rule": "C3", "same_day": "RED", "live_lag": "GREEN"}]

## 月末溢出诊断

[]
