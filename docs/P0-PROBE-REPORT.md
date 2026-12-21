# P0 实测报告：MuMu ADB 与网易大神页面探测

> 探测时间：2026-12-20（基于本机实测 MuMu 模拟器与网易大神安卓客户端）

## 1. 环境探测结果

- **MuMu 内置 ADB 路径（macOS）**：`/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/tools/adb`
- **默认 ADB 端口**：`127.0.0.1:16384`（多开步进 +32，同时监听 `5555`）
- **网易大神包名**：`com.netease.gl`
- **网易大神主入口 Activity**：`com.netease.gl/.ui.activity.welcome.WelcomeActivity`
- **阴阳师客户端包名**：`com.netease.onmyoji.mumumnqmacos_cps`
- **本地 Ollama 服务**：`127.0.0.1:11434` 在线，已安装 `qwen3.6:35b-a3b`、`qwen3:8b`、`bge-m3:latest`

## 2. 网易大神页面结构实测

1. **阴阳师圈子 →「玩必备」页（原生控件）**
   - `uiautomator dump` 可完整读取文本与坐标，主要工具按钮 `resource-id="com.netease.gl:id/tv_name"`：
     - `斗技排行`（`[115,1494][231,1533]`）
     - `斗技阵容`（`[1209,1314][1325,1353]`）
     - `个人战绩`（`[935,1314][1051,1353]`）
     - `式神图鉴`（`[662,1314][778,1353]`）
     - `斗技周数`（`[1209,749][1325,788]`）
2. **进入「斗技排行」后（WebView 页面）**
   - Activity 切换为 `com.netease.gl/.serviceh5.ui.NormalWebActivity`
   - 原生标题栏 `com.netease.gl:id/tv_title` = `斗技排行榜`
   - 页面主体为 `android.webkit.WebView`，加载提示为「精彩即将呈现...」，实测加载耗时超过 4 秒。
   - **关键结论**：
     1. 抓取器进入 H5/WebView 页后必须等待加载完成（轮询最长 12s，直到加载占位消失），不能死等 3 秒就截。
     2. WebView 内部分节点可能无法通过 `uiautomator dump` 暴露完整文本，因此必须内置 **UIAutomator XML + `adb exec-out screencap -p` OCR 兜底** 双通路解析。
     3. MuMu TCP ADB 偶尔出现 `device offline`，ADB 客户端必须具备自动 `disconnect` + `connect` 重连能力。

## 3. 字段缺口与兼容策略

- 大神战报页面是否包含完整 BP 逐手顺序（`draft_action`）取决于具体页面版本：
  - 若仅有双方最终 5 式神 + 阴阳师 + 胜负（无逐手顺序），入库 `match` 与 `match_player`，仅计入胜率模型样本量 `N_val`。
  - 若包含逐手 Pick/Ban（或来自实时识别录屏 / 手动导入完整 BP），同时写入 `draft_action`，计入下一手模型样本量 `N_seq`。
