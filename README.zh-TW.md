<div align="center">

<img src="assets/logo.svg" alt="cross-device-remote：Mac 開發、Windows 執行、保留證據" width="100%">

# cross-device-remote · xdev

**讓 Mac 上的 agent 經私有網路在 Windows 電腦執行已授權工作，每項工作保留一個請求 ID，並取回經校驗的結果。**

[![checks](https://github.com/lzhs1995/cross-device-remote/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lzhs1995/cross-device-remote/actions/workflows/ci.yml)
[![License MIT](https://img.shields.io/badge/license-MIT-39744b)](LICENSE)
![Mac controller · Windows worker](https://img.shields.io/badge/Mac_controller-Windows_worker-555)
![Python 3.12 in CI](https://img.shields.io/badge/Python-3.12_in_CI-356484)

[English](README.md) · 繁體中文

[觀看示範](#demo) · [安裝](#安裝) · [執行路線](#執行路線) · [更新紀錄](#更新紀錄) · [引用](#引用) · [Star 歷史](#star-歷史) · [檢查](#開發與授權)

</div>

讓 Mac 上的 agent 在 Windows 電腦執行已授權工作，保留持久請求 ID，並取回經校驗的結果。`xdev` 提供統一 CLI，透過 Tailscale 等私有網路執行短 PowerShell、背景工作、檔案傳輸及 Windows RStudio／ClaudeR 工作流。

Mac 負責開發與審查，Windows 執行原本安裝在那裡的軟體並保留資料。Windows 本機 agent 也能使用同一份 RStudio → R → MplusAutomation → Mplus 科學腳本；agent 所在機器改變，不應改變研究設計。

<a id="demo"></a>

## 示範

<a href="https://youtu.be/6u7ZBgJi7BA"><img src="https://i.ytimg.com/vi/6u7ZBgJi7BA/maxresdefault.jpg" alt="30 秒概覽" width="400"></a> <a href="https://youtu.be/6mEuAU9DO8Y"><img src="https://i.ytimg.com/vi/6mEuAU9DO8Y/maxresdefault.jpg" alt="2 分鐘操作示範" width="400"></a>
<br><sub>30 秒看懂 Mac 提交、Windows RStudio 計算（0:30）· 兩分鐘實作：提交、查詢與讀回 Windows RStudio 作業（2:00）· English / 繁體中文字幕 · 合成資料</sub>

觀看 [30 秒概覽](https://youtu.be/6u7ZBgJi7BA) 或跟著 [2 分鐘操作示範](https://youtu.be/6mEuAU9DO8Y)，從 Mac 提交 R 作業到 Windows RStudio，再取回以八筆合成讀數算出的兩組平均數。

## 套件內容

- Python Mac 控制器與使用者層 Windows PowerShell worker。
- 簽章控制訊息、固定請求 ID、遲到結果接回及檔案 SHA-256 校驗。
- 綁定工作階段的 ClaudeR 入口，分開執行 execute、submit、poll 與 result。
- 原始碼候選：具名任務獨立提交、RStudio 非同步 fanout 與聚合觀察，以及獨立 resource-key 控制通道。
- 共用 [SKILL.md](SKILL.md)、[AGENTS.md](AGENTS.md) 入口，以及 Codex、Claude Code、Gemini、Antigravity 安裝連結；其他能執行命令的 agent 也可明確讀取同一 skill 並呼叫 CLI。
- 完整英文／繁體中文安裝、架構、恢復、驗收指南，可重用操作配方及原創 SVG 配圖。

來源部署已經由 Windows RStudio／ClaudeR 與 MplusAutomation 執行真實科研批次。**首個公開套件仍需新機 Windows 驗收。** 安裝連結不代表每個 agent 都已自動載入；本機測試也不等於遠端科學驗收。詳見 [驗收契約](docs/validation.zh-TW.md)。

本文並行功能已於 2026-11-30 經 [#1](https://github.com/lzhs1995/cross-device-remote/pull/1) 合入 `main`，仍是**候選實作**：尚未在已安裝客戶端確認，`v0.1.0` release 也早於這些改動；也不宣稱已通過四個真實 Mplus 程序同時運行或速度對照。命令與准入邊界見 [並行契約](docs/concurrency.md)。

## 功能

![三張影片裁圖依序呈現 Windows 上的 R 腳本、Mac 提交腳本，以及 Mac 取回的結果](assets/features.svg)

1. **使用已綁定的 Windows RStudio 工作階段。** Windows 畫面中的 R 腳本為 A、B 兩組各建立四筆合成讀數。
2. **從 Mac 提交已儲存的 R 腳本。** 控制器把腳本送到已綁定的工作階段。保留作業 ID 供後續查詢，並保留每次請求的 ID 以便取回回執。
3. **等待逾時後取回原結果。** Mac 讀回同一作業已儲存的查詢結果。Windows 處理八筆讀數，兩組平均為 20 與 22，相差 2。

*圖 1。* 已發布的影片分別擷取 Windows 和 Mac 視窗；片尾的 Windows 畫面重新開啟已完成作業的回執摘錄。錄製前後的安裝紀錄均指向 Mac 客戶端 `ce405a94`。截至 `4b97b5f`，ClaudeR 介接模組與核心輔助程式已有改動，CLI 啟動器、命令分派器與佇列服務的內容相同。這次示範涵蓋一條已配對的路線，全新 Windows 機器的驗收仍待完成。[操作示範](https://youtu.be/6mEuAU9DO8Y) · [錄製後的版本差異](https://github.com/lzhs1995/cross-device-remote/compare/ce405a94...4b97b5f)

## 安裝

在 Mac 執行：

```sh
git clone https://github.com/lzhs1995/cross-device-remote.git
cd cross-device-remote
python3 scripts/check.py
python3 scripts/install.py --agents codex claude gemini antigravity
export PATH="$HOME/.agents/skills/cross-device-remote/scripts:$PATH"
```

安裝器建立連結，並只在設定不存在時建立私有範例設定；預設不啟動服務、不替換既有安裝。連結指向此 checkout，請保留其位置。

接著依 [完整配對指南](docs/installation.zh-TW.md) 初始化 Mac 私有 state、設定真實 Tailscale 綁定位址與 Windows 允許清單，私下傳送配對密鑰，再用 `windows/install.ps1` 安裝全新 Windows worker。範例設定在修改前僅監聽 loopback。既有 worker 必須保留原 state 與恢復路徑。

Windows 安裝入口，在 Windows checkout 執行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\windows\install.ps1 -Server 'http://<MAC_TAILSCALE_IP>:18092' -SecretFile 'C:\private\xdev-secret' -AutoStart -Start
```

替換位址與私有檔案路徑。`-AutoStart` 安裝使用者層排程，`-Start` 立即啟動。本套件不提供軟體授權、R 套件或憑據。

## 第一個可核對的命令

完成配對並啟動 Windows worker 後：

```sh
xdev serve
xdev health
xdev run -c '[DateTime]::UtcNow.ToString("o")' --timeout 20
```

保留回傳的請求 ID。等待到期時用 `xdev result ID`，不要再提交一次。宣稱命令通道可用前，必須看到新鮮 Windows 輪詢及新命令回執；舊 `running` 記錄本身不是這項證據。

## 執行路線

| 任務 | 入口 | 邊界 |
| --- | --- | --- |
| 短 PowerShell | `xdev run check.ps1` | 占用共用命令佇列，保持短小 |
| 背景 PowerShell | `xdev detach unique-name job.ps1` | 沿同名工作以 `tail` 或 `wait` 接回 |
| 候選具名任務 | `xdev task-submit`、`task-status`、`task-collect` | 先提交獨立子程序，再沿原名觀察與取回 |
| Windows RStudio／ClaudeR | `xdev rstudio bind`、`execute`、`submit`、`poll`、`result` | 綁定真實工作階段，沿原 request／job ID |
| 候選 RStudio fanout | `xdev rstudio fanout-submit`、`fanout-poll`、`fanout-merge` | 外部主機 grant；只管批次容量及生命週期證據 |
| 獨立 R 腳本 | `xdev rscript analysis.R --out ./results/run` | 與 RStudio 不同路線，會取回整個工作目錄 |
| 直接 Mplus 輸入 | `xdev mplus model.inp --input synthetic.dat --out ./results/run` | 與 MplusAutomation 不同路線，需已安裝 Mplus |
| 檔案 | `xdev push`、`pull`、`pull-dir` | 核位元組；目錄取回不會篩掉私有輸入 |

指定 RStudio／ClaudeR 時，使用 [完整 RStudio 配方](recipes/windows-rstudio-clauder.md)，不能以成功的 Rscript 或直接 Mplus 代替。Windows 本機與 Mac 遠端工作流應使用同一份已批准科學腳本。

`wait`、`rscript` 與 `mplus --max` 限制 Mac 等待，不是 Windows 模型執行時間。科學 worker 必須自行遵守有限引擎預算；`run --timeout` 語義不同，可能終止該命令的程序樹。

## 架構

![執行與證據流程](assets/architecture.svg)

![Mac 請求佇列、主動輪詢的 Windows worker，以及回到 Mac 的簽章結果](assets/request-lifecycle.svg)

*圖 2。* Mac 配發佇列 ID。兩次網路交換均由 Windows worker 發起：先向 Mac 輪詢領取工作，完成後再送回簽章結果。Mac 依原佇列 ID 儲存結果。RStudio 作業另由 ClaudeR 介接模組記錄具名請求與佇列項目的對應關係。[Mac 佇列](scripts/wbagent.py) · [Windows worker](windows/wbagent-agent2.ps1) · [ClaudeR 介接模組](scripts/xdev_clauder.py)

Windows 輪詢 Mac 領取簽章命令。RStudio 工作由 Windows 命令呼叫本機 loopback 上的 ClaudeR；RStudio 工作階段啟動非同步 R，再呼叫 MplusAutomation 與 Mplus。資料可留在 Windows，僅把選定結果帶回 Mac。

傳輸、工作階段管理與科學驗收各有維護範圍：

- **cross-device-remote：** 私有傳輸、請求狀態、檔案傳送與操作層恢復。
- **[clauder-rstudio-workbench](https://github.com/lzhs1995/clauder-rstudio-workbench)：** ClaudeR 安裝、RStudio 工作階段行為與原生 MCP 檢查。
- **該倉庫中的 mplusautomation-guide：** 科學 R driver、模型預算、收斂與獨立結果驗收。

兩種 agent 位置及身分模型詳見 [架構說明](docs/architecture.zh-TW.md)。

## 可靠性與效率

先準備腳本，再申請共用 Windows 窗口。先提交已准入的獨立非同步成員，再聚合觀察原 job，不逐一等待模型完成才提交下一個。控制佇列保序或單一可變 Stata 工作階段租約，不能擴大為整機一次一模型。Stata 支援多個 frame，但同一工作階段仍共用命令執行、巨集、日誌及 cwd。

主機准入分別核可用實體 RAM bytes、commit 餘量、全體已運行／已預約程序與執行緒預算，以及各卷輸出／暫存成長。跨佇列共用主機擁有者的 `HostReservations`。fanout 回執明示 `BATCH_ONLY`，候選未實作主機原子准入。原 cap、`apim_v2` cap-1／cap-2 及僅前景契約沿原批次保留。

網路可達、命令受理、RStudio 身分、引擎執行與科學成功分別判斷。保留 UNKNOWN 與已用預算；超時應接回原請求，不能重放。不要宣稱所有崩潰或斷電後都恰好執行一次。

限制外流資料使用 Windows 僅結果匯出，取回前後核精確檔案集合。`pull-dir`、`rscript`、`mplus` 否則可能帶回輸入副本。取回前查 Mac 空間與專案傳輸上限；估計前另查 Windows 記憶體與磁碟。

HMAC 驗證訊息但不加密。請使用私有 Tailscale 路徑，服務綁定指定介面並只允許指定對端。真實位址、tailnet 名稱、state、密鑰及私有科研證據不進本倉庫。詳見 [安裝](docs/installation.zh-TW.md) 與 [恢復](docs/recovery.zh-TW.md)。

## 文檔索引

| 主題 | English | 繁體中文 |
| --- | --- | --- |
| 安裝與 agent 入口 | [Guide](docs/installation.md) | [指南](docs/installation.zh-TW.md) |
| 架構與責任 | [Guide](docs/architecture.md) | [指南](docs/architecture.zh-TW.md) |
| 恢復與資源限制 | [Guide](docs/recovery.md) | [指南](docs/recovery.zh-TW.md) |
| 驗收與效率宣稱 | [Guide](docs/validation.md) | [指南](docs/validation.zh-TW.md) |
| RStudio／ClaudeR／MplusAutomation | [Recipe](recipes/windows-rstudio-clauder.en.md) | [配方](recipes/windows-rstudio-clauder.md) |
| 研究批次接續 | [Recipe](recipes/research-batches.en.md) | [配方](recipes/pp-lgcm-mplus-continuation.md) |

其他繁體配方：[Rscript](recipes/windows-r.md)、[直接 Mplus](recipes/windows-mplus.md)、[MplusAutomation](recipes/windows-mplusautomation.md)、[PowerShell／WSL／共用佇列](recipes/windows-wsl-ops-lessons.md)、[遷移／磁碟／驗收](recipes/mac-restore-and-remote-acceptance-lessons.md)。

候選細節：[並行契約](docs/concurrency.md)，含獨立 control server／state；[已授權單一窗口友好關閉](recipes/windows-owned-window-close.md)。

## 相關專案

![圖 3. Tailscale 提供可選用的網路路徑，Windows 上的 R worker 可使用 MplusAutomation 執行模型。](assets/related-projects.svg)

GitHub 資料核查於臺北時間 2026-12-09 02:36。GitHub 將本專案及下列儲存庫均標示為非 fork。

### 外部專案

| 專案 | 用途 | 星標 | GitHub SPDX | 預設分支與最近提交（UTC） |
| --- | --- | ---: | --- | --- |
| [tailscale/tailscale](https://github.com/tailscale/tailscale) | 可選用的網路路徑，連接 Mac 與 Windows 裝置。 [原始碼](https://github.com/tailscale/tailscale/blob/06ec9428ae5a92ad7270d2e09009d2dbe7b5b6f2/cmd/tailscale/cli/status.go#L95-L105) | 40,569 | BSD-3-Clause | main [2026-12-08 18:13:37](https://github.com/tailscale/tailscale/commit/06ec9428ae5a92ad7270d2e09009d2dbe7b5b6f2) |
| [michaelhallquist/MplusAutomation](https://github.com/michaelhallquist/MplusAutomation) | 選用的 R 套件，由 Windows 上執行分析的 R 工作程序載入。 [原始碼](https://github.com/michaelhallquist/MplusAutomation/blob/20993fc59d00e258e67236e33e0835a702eef6d8/R/runModels.R#L253-L263) | 101 | 未標示 ([LGPL-3](https://github.com/michaelhallquist/MplusAutomation/blob/20993fc59d00e258e67236e33e0835a702eef6d8/DESCRIPTION#L21)) | master [2026-11-17 18:53:42](https://github.com/michaelhallquist/MplusAutomation/commit/20993fc59d00e258e67236e33e0835a702eef6d8) |

**Tailscale。** 兩者都協助用戶端連到另一台裝置。Tailscale 提供私人網路並回報節點狀態。本專案可公布設定中指定的 tailnet 位址，再依作業識別碼提交工作並取回結果。 [位址設定](https://github.com/lzhs1995/cross-device-remote/blob/4b97b5f5c2cdf5bdb3a430cb8e046f08d7a5140f/scripts/wbagent.py#L430-L438)

**MplusAutomation。** 兩者都支援批次處理 Mplus 工作。R 套件建立並執行模型、擷取估計結果；本專案則提交及追蹤 Windows 作業。只有使用此 R 套件的分析腳本才須載入它。 [Windows R 配方](https://github.com/lzhs1995/cross-device-remote/blob/4b97b5f5c2cdf5bdb3a430cb8e046f08d7a5140f/recipes/windows-mplusautomation.md#L35) · [套件授權](https://github.com/michaelhallquist/MplusAutomation/blob/20993fc59d00e258e67236e33e0835a702eef6d8/DESCRIPTION#L19-L21)

本次文件更新未複製兩個外部專案的程式碼。

### 同一維護者的相關專案

- [multi-agent-collaboration](https://github.com/lzhs1995/multi-agent-collaboration)：macOS 終端裡 Codex 與 Claude Code 的證據綁定交接。
- [agent-ops-skills-public](https://github.com/lzhs1995/agent-ops-skills-public)：百度網盤傳輸驗證與有界的本機磁碟維護。
- [runtime-recovery-kit](https://github.com/lzhs1995/runtime-recovery-kit)：Agent 執行環境的合成恢復檢查與有界診斷。
- [ccc](https://github.com/lzhs1995/ccc)：在同一個終端機裡接續停下的 Codex 或 Claude Code 工作階段。

| 專案 | 原始碼 | 星標 | GitHub SPDX | 預設分支與最近提交（UTC） |
| --- | --- | ---: | --- | --- |
| multi-agent-collaboration | [原始碼](https://github.com/lzhs1995/multi-agent-collaboration/blob/992b4482785d07379706237338619053c01349d7/scripts/collaboration_profile.py#L40-L49) | 0 | MIT | main [2026-12-08 12:59:46](https://github.com/lzhs1995/multi-agent-collaboration/commit/992b4482785d07379706237338619053c01349d7) |
| agent-ops-skills-public | [原始碼](https://github.com/lzhs1995/agent-ops-skills-public/blob/f80dd10d6fe0bec9664c2c44601f9c313c134e1d/agentops/netdisk.py#L526-L529) | 0 | 未標示 | main [2026-12-08 17:52:57](https://github.com/lzhs1995/agent-ops-skills-public/commit/f80dd10d6fe0bec9664c2c44601f9c313c134e1d) |
| runtime-recovery-kit | [原始碼](https://github.com/lzhs1995/runtime-recovery-kit/blob/fa17276904a4544cd0408c6cd4416947632692ea/scripts/terminal_modes.sh#L1-L6) | 0 | 未標示 | main [2026-12-08 18:27:47](https://github.com/lzhs1995/runtime-recovery-kit/commit/fa17276904a4544cd0408c6cd4416947632692ea) |
| ccc | [原始碼](https://github.com/lzhs1995/ccc/blob/719b3ca9f5be710c4f3ab915fda2f9a99b46352b/cmux_codex_watch.py#L4654-L4661) | 0 | MIT | main [2026-12-01 09:21:16](https://github.com/lzhs1995/ccc/commit/719b3ca9f5be710c4f3ab915fda2f9a99b46352b) |

## 更新紀錄

| 版本 | 改動 | 發布日期 |
| --- | --- | --- |
| main | 可續跑的作業、RStudio 分派與並行 Mplus 批次（[#1](https://github.com/lzhs1995/cross-device-remote/pull/1)）；獨立的 ClaudeR 呼叫端可同時等待，並核驗恢復的回執（[#2](https://github.com/lzhs1995/cross-device-remote/pull/2)）。 | 未發布 |
| [0.1.0](https://github.com/lzhs1995/cross-device-remote/releases/tag/v0.1.0) | 首個公開版本，包含 Mac 控制器、Windows PowerShell 工作程序、安裝腳本、持久作業識別碼與結果驗證。 | 2026-11-10 |

完整紀錄見 [CHANGELOG.md](CHANGELOG.md) 與 [Releases](https://github.com/lzhs1995/cross-device-remote/releases)。

## 引用

如果 cross-device-remote 對已發表的研究有幫助，請引用：

```text
Lu, R. (2026). cross-device-remote (Version 0.1.0) [Computer software]. https://github.com/lzhs1995/cross-device-remote
```

```bibtex
@software{Lu_cross-device-remote_2026,
author = {Lu, Ruipeng},
license = {MIT},
month = nov,
title = {{cross-device-remote}},
url = {https://github.com/lzhs1995/cross-device-remote},
version = {0.1.0},
year = {2026}
}
```

GitHub 儲存庫側欄的「Cite this repository」按鈕會根據 [CITATION.cff](CITATION.cff) 給出相同的 APA 與 BibTeX 條目。

## Star 歷史

[![Star History Chart](https://api.star-history.com/svg?repos=lzhs1995/cross-device-remote&type=Date)](https://star-history.com/#lzhs1995/cross-device-remote&Date)

## 開發與授權

本機檢查執行 `python3 scripts/check.py`，結尾為 `XDEV_OFFLINE_CHECK_PASS`，不會真的提交佇列或呼叫 Mplus。CI 另跑 `python3 scripts/check_public.py --history`，掃描所有追蹤檔案及歷史 blob 中的私有位址與路徑。使用 `scripts/selftest.sh` 前先閱讀：它會建立遠端合成工作與檔案。引擎測試必須有已批准窗口及有限預算。

原始碼與原創配圖採用本倉庫 [MIT 授權](LICENSE)；整合軟體各自保留授權與安裝要求。貢獻請保留 ID 與恢復語義、不攜帶私有部署資訊，並明確記錄驗收範圍。
