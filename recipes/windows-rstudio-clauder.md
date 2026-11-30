# 配方：Mac agent → Windows RStudio／ClaudeR → R／MplusAutomation

[English](windows-rstudio-clauder.en.md) · [架構](../docs/architecture.zh-TW.md)

本配方把工作送進已核身分的 Windows RStudio。Windows 本機 agent 可以透過本機 ClaudeR 執行同一份 R 腳本；不必為了沿用科學經驗繞經 Mac。

下列 `fanout-*` 是原始碼候選命令，先核所選 checkout 的 help；本文不代表已安裝、原生 MCP 已載入、四個 Mplus PID 已同時運行或速度對照已通過。

## 前置條件

- Windows 保持登入與喚醒，已安裝 R、RStudio、相容 ClaudeR；需要估計時另有合法 Mplus 與指定 MplusAutomation 版本。
- 按 [clauder-rstudio-workbench](https://github.com/lzhs1995/clauder-rstudio-workbench) 的安裝版本啟動專屬工作階段。不要對未獲准的使用者工作階段提交。
- `xdev health` 顯示服務及新鮮輪詢；不僅看舊 `running` ID。
- 科學腳本、輸入、有限預算、結果匯出規則與共享 Mplus 窗口已準備好。

不要跨版本複製按固定語句編號擷取 `claudeAddin()` 的歷史啟動方式。啟動 RStudio 與等待初始化分開處理，避免把桌面程序綁在短 `run` 的超時程序樹中。

## 與已開啟的專案並行

若獨立模型可以共用已獲准的 RStudio 工作階段，只需綁定一次，再用同一個 `--state` 呼叫 `fanout-submit`。每個獲准成員各自在非同步 R worker 中執行，一個 GUI 即可服務多個 worker。

若另一個專案已開啟，而本次作業需要專屬 RStudio，先記錄既有 GUI 與 R 的 PID、建立時間、專案、設定目錄及各監聽埠的持有程序。在 Windows 啟動命令中，將新專案已存在的 `.Rproj` 絕對路徑作為單一引數傳給 RStudio。對支援 Electron `--user-data-dir` 的 RStudio Desktop 版本，以該引數指定新專案專用的設定目錄。另取 ClaudeR 工作階段名稱，並使用新的本機 `--state` 目錄。

啟動後，以新工作階段的 discovery 記錄和監聽埠核對新 R 的 PID、其 GUI 父程序及兩者的建立時間，再核對原專案的程序身分與監聽埠。資料吻合後才綁定新工作階段。若專案被開進原 GUI，或監聽埠屬於其他 R 程序，保留兩邊現況，先查清原啟動回執，再提交作業。

## 1. 只讀取得真實工作階段身分

先讀 Windows discovery、監聽與程序身分。不要直接輸出可能含 token 的 discovery 原文。

```sh
xdev run -c 'Get-Process rstudio,rsession* -ErrorAction SilentlyContinue | Select-Object ProcessName,Id,StartTime | ConvertTo-Json -Compress'
xdev run -c 'Get-ChildItem (Join-Path $env:USERPROFILE ".claude_r_sessions") -Filter *.json | ForEach-Object { $s = [IO.File]::ReadAllText($_.FullName) | ConvertFrom-Json; [pscustomobject]@{session_name=$s.session_name; port=$s.port; pid=$s.pid; started_at=$s.started_at} } | ConvertTo-Json -Compress'
```

Mac 上本機 MCP 的 `list_sessions` 不等於 Windows 工作階段清單。依現場值設定下列變數；示例不提供假 PID 或假位址。`bind` 會核 discovery、監聽、R 程序出生時間與 RStudio 父程序。

```sh
# SESSION_NAME、CLAUDER_PORT、R_PID、RSTUDIO_PID 必須來自上述現場核對。
xdev rstudio bind --state ./rstudio-state --session-name "$SESSION_NAME" --port "$CLAUDER_PORT" --r-pid "$R_PID" --rstudio-pid "$RSTUDIO_PID"
```

保留 `rstudio-state`。R PID 改變時，先核原 job、輸出及預算，再核新身分並建立新 state，不覆寫舊 state。

## 2. 短檢查與一次非同步提交

短檢查腳本 `inspect.R` 可包含：

```r
cat("R:", R.version.string, "\n")
cat("R PID:", Sys.getpid(), "\n")
cat("MplusAutomation:", as.character(packageVersion("MplusAutomation")), "\n")
```

```sh
xdev rstudio execute --state ./rstudio-state --request-id inspect-01 --code-file inspect.R
```

既有串行／僅前景契約沿原路線與 cap；以下非同步範例不改變它們。單一成員已獲准非同步時，在 Windows 準備其原科學 driver，經 `xdev push` 後核 SHA。成員的 `submit.R` source 已批准腳本；例如使用事先為該 worker 設定的專案路徑：

```r
project_root <- Sys.getenv("XDEV_PROJECT_ROOT")
stopifnot(nzchar(project_root))
source(file.path(project_root, "run_member.R"), local = TRUE)
```

```sh
xdev rstudio submit --state ./rstudio-state --request-id member-01 --job-id member-01 --code-file submit.R
xdev rstudio poll --state ./rstudio-state --request-id member-01-poll-01 --job-id member-01
```

若 Mac 本機等待到時，而原 queue 結果尚未返回，接回同一個輪詢請求：

```sh
xdev rstudio result --state ./rstudio-state --request-id member-01-poll-01
```

`result` 只讀已記錄的 request 回執，不會重新查詢非同步 job。使用 submit request `member-01` 會取回提交回執，其中可能只有啟動確認。若 poll 已保存 `UNKNOWN_HTTP_OUTCOME` 回執，反覆 `result` 仍只會回傳同一份 UNKNOWN。保留原回執，不當作完成；可以用新的 request ID 對同一原 job 做唯讀 poll，仍須通過原 binding 身分核驗：

```sh
xdev rstudio poll --state ./rstudio-state --request-id member-01-poll-02 --job-id member-01
```

poll 回報仍在執行時，也用此方式接續觀察。每次新 poll 使用新的 request ID；省略 `--request-id` 時工具會生成，並在回應回執中顯示。不能重新提交模型或覆寫原 UNKNOWN 回執。若 poll 直接回傳已存終態，就不會建立新 request 回執，也不需要再用 `result` 接回。

新批次中已批准獨立的模型，每個准入成員使用獨立非同步 R worker，先提交可用成員，再聚合觀察。每個 worker 明確載入自己的套件。準備 [fanout 契約與外部主機 grant](../docs/concurrency.md#rstudio-fanout)，使用原始碼候選：

```sh
./scripts/xdev rstudio fanout-submit --state ./rstudio-state --run-id example-run --contract ./fanout.json
./scripts/xdev rstudio fanout-poll --state ./rstudio-state --run-id example-run --contract ./fanout.json --max-polls 8
./scripts/xdev rstudio fanout-merge --state ./rstudio-state --run-id example-run --contract ./fanout.json
```

`fanout-poll` 只查原 job，不啟動 pending 成員。終態釋放批次槽位後，在原 grant 有效期內，沿同一 run／contract 再呼叫 `fanout-submit`，只提交尚未嘗試者。UNKNOWN 或 FAILED 阻止新提交。`fanout-merge` 只記錄生命週期成功，科學合併與驗收另做。Mac 保留一個聚合觀察器，讀各原 job 的 stage、message、updated_at。

fanout 為 `BATCH_ONLY`；可用實體 RAM bytes、commit 餘量、全部程序／執行緒預約及各卷暫存／輸出成長，由共用 `HostReservations` 准入。Stata 單工作階段租約不限制整機 Mplus。保留原 cap、`apim_v2` cap-1／cap-2 及僅前景契約。

各成員獨占可寫輸出與 scratch 目錄。wrapper 設定非同步 worker 的 cwd 與 `TMP`／`TEMP`／`TMPDIR`，但 callr 已建立 R 程序，既有 `tempdir()` 不會因此搬移。共享輸入保持唯讀，不為每個短模型傳輸整份工作目錄。

## 3. 保留原請求，處理未知結果

- 原 queue 結果仍未返回時，沿該原 request ID 用 `result`。已保存 `UNKNOWN_HTTP_OUTCOME` 時，可依上例用新的 request ID 唯讀 poll 同一 job；保留未知原回執，不能重新提交模型。遲到的 bind 回執用 `--request-id bind` 接回。
- 載入已保存終態，不反覆讀可能會消耗記憶體 job 記錄的舊版介面；`not_found` 不代表從未執行。
- HTTP 成功到回執落盤之間仍可能崩潰。這個介面不保證每種故障都恰好執行一次。
- 科學 worker 必須有獨立持久終態、原模型時間上限與累計預算；未知孤兒耗時不能填零。
- token 由 Windows discovery 在本機讀取，使用 `X-Clauder-Token`；不在 Mac 上保存副本。

`xdev rstudio` 的新回執在 Windows 端限制為 64 KiB；超限正文留在 Windows，回傳明確省略內容的狀態及原檔路徑、大小、SHA、行數。這不是結果檔傳輸上限。

## 4. 結果與可見性

在原輸出上做領域核驗，另建立僅含允許結果的 export。`pull-dir` 會取回整個指定目錄，不會排除 `data.dat`。取回前核 manifest，取回後核精確檔案集合與 SHA。

RStudio 能顯示接收的程式碼及主工作階段輸出；非同步 worker 的每行輸出不一定都在 Console。短 Mplus 程序可能在打開工作管理員前已結束；以 R 呼叫、Mplus 起止與保存輸出證明執行位置，不以 Console 截圖代替驗收。

短程序退出後可能已無法讀取 `MainModule`，不能據此推定它仍活著；終態證據另行保留。實際並行須有真實 Mplus PID／出生時間的重疊區間。耗時用各主機 monotonic clock，跨主機 UTC 差需附時鐘偏差，不能據此保證延遲小於兩秒。

HTTP fallback 已通不能寫成 agent 原生 MCP 已通；原生 MCP 證據應依 workbench 的檢查取得。Python 直接啟動 Mplus 也不能冒充指定的 RStudio → MplusAutomation 路線。

## 5. 解析與 Windows I/O 經驗

- `XDEV_JSON` 按位元組 LF 分行；Python `str.splitlines()` 會切開合法 JSON 字串內的 Unicode 分隔字元。先保存原 stdout／stderr，再解析。
- 多行 JSON 應解析完整正文，不能用最後一行代替完整物件；帶進度時優先讀具名持久回執。
- PowerShell 5.1 對無 charset 的 HTTP JSON 可能解碼錯誤。保留原 bytes，依 UTF-8 解碼，不猜測改寫舊回執。
- 讀進度檔時使用允許 ReadWrite 與 Delete 的共享模式並立即關閉，減少阻礙原子替換。
- `[IO.File]::ReadAllText` 或明確 `[string]` 比直接把 `Get-Content -Raw` 的 PSObject 交給 `ConvertTo-Json` 更合適，避免連 provider 屬性一起展開成巨型回執。
- 經包裝器執行時，`$PSCommandPath` 不一定是原科學腳本。分別記錄原腳本 SHA、提交正文 SHA 與傳輸載荷 SHA。
- 純身分檢查保持短小，不把全程序列舉塞進 R 的同步 HTTP 窗口；解析失敗先核原產物，不重跑模型。
