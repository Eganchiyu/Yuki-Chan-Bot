# 开发日志

> 本文件仅保留**当前活跃周**的开发记录与总索引，历史日志按自然周归档于 [`memo/archive/`](archive/)。
> 日常开发继续直接在本文件末尾追加 `## YYYY-MM-DD <主题>`；每周或篇幅过长时将旧周迁移至 `memo/archive/` 并更新下表。

## 历史归档索引

| 周期 | 日期范围 | 条目数 | 归档文件 | 主要里程碑 |
| --- | --- | ---: | --- | --- |
| `2026-W43` | 2026-10-22 ~ 2026-10-25 | 17 | [2026-W43_1022-1025.md](archive/2026-W43_1022-1025.md) | 容器化自进化 P0、小女仆切宿主 DSH、两级审查与 `/notify`、回复订阅、RAG 重排 |
| `2026-W44` | 2026-10-27 ~ 2026-11-01 | 16 | [2026-W44_1027-1101.md](archive/2026-W44_1027-1101.md) | 多主人 QQ、卸载旧工具与剥离桌宠、记忆库体检清理、思考开关、小本本与人设参考图 |
| `2026-W45` | 2026-11-02 ~ 2026-11-08 | 35 | [2026-W45_1102-1108.md](archive/2026-W45_1102-1108.md) | 断网看门狗、`/刷新`/`/重启`/`/切换`、`skip`、v1.0.0 发布、手机聚焦模式与 WebUI 千禧粉重写、日记图谱 |
| `2026-W46` | 2026-11-09 ~ 2026-11-15 | 24 | [2026-W46_1109-1115.md](archive/2026-W46_1109-1115.md) | 聚焦模式通用架构 P0–P6、艺术创作与抽卡、自主沙盒 P0–P7 + WebUI 拆分、小女仆并行与强停 |
| `2026-W47` | 2026-11-16 ~ 2026-11-22 | 10 | [2026-W47_1116-1122.md](archive/2026-W47_1116-1122.md) | 群开关休眠修复、SFT 训练轨迹落盘、浏览器聚焦模式、`api.rua.chat` 探测、全量体检与 P0–P3 架构重构 |

---

<!-- 当前活跃周：2026-W48（2026-11-23 起） -->

## 2026-11-23 硬编码 `/抽图` 直达创作模式抽卡

- 在 `core/focus/domains/art.py` 抽取 `build_art_start_content()` 复用创作模式完整指南与个人资产列表注入，并新增 `prepare_art_gacha_jump()` 实现状态跳跃：
  - 未处于 `art` 聚焦模式时直接进入 `art` 并向会话历史写入完整 `art_start` 工具上下文 + 自动抽卡结果 `art_gacha`；
  - 已处于 `art` 聚焦模式时跳过 `art_start` 注入，直接自动抽卡写入 `art_gacha` 并保持创作模式不退出；
- 在 `modules/QQNapcatListen/commands.py` 新增 `handle_art_gacha_command()` 并在 `listen_main.py` 群聊与私聊分支接入，支持 `/抽图` 与 `/抽图 <自定义附言>`；
- 在 `core/session_pipeline.py` 的 `prepare_chat_context` 与 `decide_reply_action` 对带 `art_gacha_jump` 标记的消息执行跳跃、提取自定义附言并强制回复；
- 验证：`docker exec yuki python -m pytest tests/test_art_focus.py tests/test_napcat.py -q`（27 passed）。

## 2026-11-23 移植 MaiBot 智能语义断句与群黑话系统

- **智能语义断句**（`core/sentence_splitter.py`）：
  - 借鉴 MaiBot `llm_sentence_splitter`，对超过阈值长度（`SENTENCE_SPLIT_MIN_LENGTH=18`）且非代码块/多行清单的文本段调用轻量模型切分为自然短气泡；
  - 校验非空白字符零增删改写并剥离段尾逗号，异常或校验不通过自动回退原文；接入 `core/session_pipeline.py::send_reply`。
- **群黑话（Jargon）系统**（`modules/memory/jargon_{store,miner,matcher}.py`）：
  - `JargonStore` 使用 `data/jargon.db`（SQLite）按词条聚合频次、分群分布与证据片段；
  - `jargon_miner.py` 挂载于 `core/engine/engine_diary.py::do_summarize` 后台旁路，仅从 `user` 发言抽取候选，达到阶梯阈值 `[4, 8, 25, 100]` 后执行 `with_context` vs `content_only` vs `compare` 三步防幻觉对比以过滤普通白话；
  - `jargon_matcher.py` 接入 `core/prompts.py::build_chat_context`，零 LLM 开销机械匹配命中词条并注入精简参考提示。
- **配置与测试**：在 `core/config/schema.py` 新增 `jargon_enabled`、`jargon_inject_limit`、`sentence_split_enabled`、`sentence_split_min_length` 及兼容别名；`docker exec yuki python -m pytest tests/test_sentence_splitter.py tests/test_jargon.py tests/test_config.py tests/test_pipeline.py -q`（26 passed）。
- **人格口语约束与群聊情境表达学习（StyleHabit）**：
  - `core/prompts.py::get_base_setting` 补充口语浓缩（省略成分、QQ 群聊口语）与口吻铁律（始终保持 Yuki 风格）；
  - 新增 `modules/memory/style_{store,learner,selector}.py`（`data/style_habits.db`），在 `engine_diary.py::do_summarize` 旁路从 `user` 发言提取 `(situation, style)`，在 `build_chat_context` 中按分词重叠 + 180s 冷却防刷屏零延迟挑选最多 3 条注入；
  - `core/config/schema.py` 新增 `style_learning_enabled`、`style_inject_limit`、`style_cooldown_seconds`；新增 `tests/test_style_habits.py`。

## 2026-11-23 技术债修复 Phase 1：正确性止血与事件循环解绑

- **ChromaDB 24h 去重与 ID 碰撞修复**（`modules/memory/rag.py`）：`save_memory` 多条件查询统一使用 `{"$and": [...]}` 修复 Chroma 0.5+ 下静默失效问题，`doc_id` 改用 `uuid4().hex[:8]` 消除同一秒多群并发写入冲突。
- **写日记并发合并加固**（`core/engine/engine_diary.py`, `core/session_pipeline.py`）：新增 `merge_summarized_session()`，支持在 `sync_system_prompts` 更新首条 system 或 `ToolHistoryPruner` 折叠工具消息后仍按对话尾锚点安全保留期间新增消息；摘要异常回退时跳过 `replace_session` 防止覆盖回滚；移除 `summarize_idle_session` 中对非数字 `chat_id` 的强制 `int()` 转换。
- **热路径解绑 Event Loop 与后台任务托管**：新增 `utils/background_tasks.py`（强引用 + 异常回调）托管写日记/黑话挖掘/风格学习协程；`SessionPipeline.retrieve_memories` 改走 `asyncio.to_thread`；`JargonStore` 与 `StyleStore` 启用 WAL 长连接复用与读内存缓存；修复 `main.py` 重启通知闭包变量引用。
- **验证**：定向单测（`test_memory`、`test_pipeline`、`test_diary_filter`、`test_jargon`、`test_style_habits` 共 35 passed）与 `compileall` 全部通过。

## 2026-11-23 技术债修复 Phase 2：统一原子 JSON 底座与会话历史分片存储

- **统一原子 JSON 存储底座**（`utils/json_store.py`）：提供 `atomic_write_json`（同目录进程/线程隔离 `.tmp` + `flush` + 可选 `fsync` + `os.replace`）与基于 `(mtime_ns, size, ino)` 三元组指纹的 `read_json_cached` / `CachedJsonStore`；收编 `init.py`（修复 `group_state.json` 裸 `open("w")` 截断丢键隐患）、`core/notebook.py`、`core/recall_cache.py`、`core/art_assets.py` 与 `modules/autonomous/storage.py`。
- **会话历史按 `chat_id` 分片 + 自动平滑迁移**（`core/history_manager.py`）：将全量单文件 `data/chat_history.json` 升级为 `data/history/<chat_id>.json` 按会话独立落盘与 `O(1)` 拷贝，仅刷脏会话分片；首次启动检测到旧单文件时自动拆分迁移并备份为 `chat_history.json.migrated.bak`。
- **顺手修复**：修复 `modules/QQNapcatListen/commands.py::_set_group_active` 在 `MagicMock` 替身下未清空 `message_buffer` 的回归。
- **验证**：定向单测（`test_reply_format`、`test_memory`、`test_art_focus`、`test_status`、`test_autonomous_sandbox` 共 89 passed）与 `compileall` 全部通过。

## 2026-11-23 技术债修复 Phase 3：Prompt 单 System 规范化、管线解耦与工具底座收敛

- **Prompt 单 System 规范化**（`core/prompts.py`）：将原本连续追加的 8~10 条分散 `role="system"` 消息合并为首条单一 `system` 消息（静态人设保持最前以最大化 KV Cache 命中率，日记/黑话/表达习惯/小本本/今日工作记忆/高涨提示/破冰指令统一归入结构化动态参考块），清理已废弃的 `yuki.mode_manager` 分支。
- **`SessionPipeline` 出站解耦与直达跳跃协议化**：
  - 抽离 `core/outbound_sender.py`（`OutboundReplySender`）独立承担 `[MEME:]` 抽样检索、LLM 语义断句、`Filtered` 彩蛋、语音发送与截屏缓冲记账；
  - 在 `core/focus/{domain,manager}.py` 新增声明式 `jump_tag` + `on_jump` 钩子，`core/focus/domains/art.py` 注册 `art_gacha_jump`，从 `core/session_pipeline.py` 移除 `/抽图` 业务硬编码（`session_pipeline.py` 精简近 200 行）。
- **双工具循环底座收敛**（`core/tool_step_runner.py`）：提取 `resolve_tool_calls` 与 `parse_tool_result_payload`，统一供 `core/engine/engine_reply.py` 与 `modules/autonomous/sandbox_loop.py` 复用。
- **验证**：定向单测（`test_pipeline`、`test_sft_logger`、`test_art_focus`、`test_focus_contract`、`test_maid`、`test_reply_format` 共 70 passed）与 `compileall` 全部通过。

## 2026-11-23 技术债修复 Phase 4：兼容壳清退、工作区垃圾清理与测试归并优化

- **清退旧手机聚焦兼容壳**：`core/focus/domains/phone.py`、`core/focus/tools.py`、`core/tools/tools_phone*.py` 及相关测试全面切回原生 `core.focus`（`FocusManager` / `focus_manager` / `PHONE`），移除 `core/phone_focus.py`。
- **垃圾残留与旧路径清理**：移除废弃空目录（`maid_venv/`、`processors/`）、0 字节 `data/bot.db`、根目录临时测试库 `guild1.db*` 及备份 `utils/paths.py.bak-20261015`；修正 `skills/` 下残留的 `D:/Projects/YukiV6/...` 硬编码路径；在 `pyproject.toml` 显式配置 `asyncio_default_fixture_loop_scope = "function"`。
- **测试文件按领域归并优化**：
  - `test_sentence_splitter.py` 归并入 `test_reply_format.py`；
  - `test_jargon.py` 与 `test_style_habits.py` 归并入 `test_memory.py`；
  - `test_diary_filter.py` 归并入 `test_pipeline.py`（消除跨测试文件反向导入）；
  - `test_status.py` 归并入 `test_napcat.py`；
  - 同步刷新 `tests/README.md` 模块地图（25 个文件收敛为 20 个高内聚测试模块）。
- **验证**：定向单测（`test_focus_snapshot`、`test_tool_phone_macro`、`test_reply_format`、`test_memory`、`test_pipeline`、`test_napcat` 共 87 passed）与全库 `compileall` 通过。

## 2026-11-24 自主轮 P8：创造力引擎升级与 Yuki's Corner 公网展柜闭环

- **修复 `debate` 检索盲查 Bug**（`modules/autonomous/inner_debate.py`、`prompts.py`）：将 `search_diary` / `search_group_snapshots` / `list_recent_work_sessions` / `inspect_work_session` 返回摘要存入 `turn["tool_findings"]` 并透传至下一轮上下文，根治反复盲查空转问题。
- **多源灵感混合器与双念头重塑**（`modules/autonomous/inspiration.py`、`prompts.py`）：
  - 融合 `Yuki's Corner` 未读访客纸条与展品互动近况、连续同媒介反无聊提醒、本群只读黑话碎片、好奇心剪贴簿 `data/inspiration_inbox.json` 及 20 张跨界玩法策略卡；
  - 将双念头由「直觉 vs 刹车」重塑为「好奇火花 A × 造物导演 B」，在系统提示中完整亮出浏览器采风、画图工坊、小女仆写单页 HTML/Canvas/WebAudio 玩具及公网展柜上架能力与隐私边界；
  - `coordinator._ensure_work_session` 仅在显式指定 `resume_session_id` 或标题同主题时续作旧 `paused` 会话，避免新企划被旧标题覆盖。
- **公网展柜客户端与工坊闭环工具**（`modules/autonomous/corner_client.py`、`tools.py`、`workshop.py`、`core/config/schema.py`、`core/prompts.py`）：
  - 新增 `AutonomousConfig` 字段 `corner_base_url`/`corner_public_url`/`corner_token`/`creative_mode_enabled`，并在 `configs/config.yaml` 接入 `mio` 80 端口展柜；
  - 工坊新增 `publish_to_corner`（仅允许打包 `workspace/`/`output/`/`temp_images/` 内文件或 `inline_content`，返回公网链接并自动并入 `artifacts` 与 L4 今日工作记忆）、`save_inspiration`、`wait_maid_tasks`（响应 `stop_check` 等待后台小女仆汇报并衔接验收发布）；高涨期提示支持自然分享展柜链接。
- **验证与上线**：更新 `docs/autonomous-architecture.md`；定向单测 `tests/test_autonomous_sandbox.py` + `tests/test_mode_router.py` + `tests/test_config.py` 共 **56 passed**；通过 `deploy/supervisor.py::restart_container()` 平滑重启生产容器，`/health` ready 且容器直连展柜 API 验收通过。
- **线上启用与首播通知**：安全停机修改 `configs/config.yaml`（`autonomous.enabled: true`、`auto_trigger_enabled: true`、`enabled_groups: ['1057020972']`，`data/autonomous_state.json` 的 `group_overrides` 仅保留 `1057020972`），并通过 `tasks/dsh/corner_launch_20261124` 注入上线通知后重启容器；Yuki 已自动在群 `1057020972` 内发出展柜开张官宣消息。

## 2026-11-25 修复：多 Provider 队列下辅助调用误传 BACKUP_MODEL 触发主线 CPA 400 熔断

- **根因**：`configs/config.yaml` 中队首线路 `CPA-gemini`（`gemini-3.5-flash-lite`）配置无误，但 `core/sentence_splitter.py`、`modules/memory/jargon_miner.py`、`modules/memory/style_learner.py`、`core/engine/engine_diary.py` 4 处默认把 `cfg.BACKUP_MODEL`（线路 #2 `rua-gemini` 的 `[按次]gemini-3.7-flash`）传给了 `llm_chat()`；`_request_with_failover` 将该模型名覆写到线路 #1 `CPA-gemini` 请求，导致 CPA 返回 HTTP 400 `model_not_found` 并触发 120s 全局熔断，继而顺延 rua（403 余额不足）最终落到 DeepSeek。
- **修复**：
  - 上述 4 处辅助/重试调用默认传 `model=None`，统一跟随当前主线路模型（`gemini-3.5-flash-lite`）；
  - `utils/llm_client.py` 增加跨渠道模型名防护（传入模型名属于其他非队首线路时，队首仍使用自身 `route.model`，不触发误熔断），并修复线路 #1 熔断恢复时未清零 `last_fail_time` 导致重复打印恢复日志的小问题；
  - `tests/test_llm_client.py` 补充 2 条回归用例，隔离 `cfg.providers` 对旧用例的影响。
- **验证**：容器内定向单测（`test_llm_client`、`test_reply_format`、`test_memory`、`test_pipeline`）全部通过。

## 2026-11-25 自主轮小幅微调：展柜纸条延迟签收与工坊等待体验
- `inner_debate.py` 拉取展柜未读纸条改为 `mark_read=False` 并记录 `state.seen_note_ids`，由 `coordinator.py` 在本轮有效进入 `memo_only`/`start_work` 后才调用 `corner_client.ack_feedback` 签收，防止 `do_nothing` 或中断提前吞掉纸条。
- `publish_to_corner` 与 `corner_client.publish_work` 新增 `fulfilled_note_ids`，上架展品时自动为对应纸条盖上「已做成展品」印章；`wait_maid_tasks` 默认等待提至 150s 并在文案中提示可连续等待 1~2 轮拿成品直接上架。

## 2026-11-25 构想归档：基于 FrostCore 的跨设备唯一体性移植与深度融合（游牧具身）
- 整理记录机主关于「复制性与自进化」的远期构想至 `memo/idea-nomadic-embodiment.md`（当前状态：早期构想沉淀，未改动线上代码）：
  - 以 `FrostSeed`（唯一记忆与认同核）+ `FrostCore`（微内核）+ 筑巢工兵 Agent 三层分工，在获得目标设备授权时自动完成环境部署、通讯接口（如 QQ `ChannelAdapter`）移植及硬件原生能力（服务器资源/进程管理、安卓 Bash/GPS/蓝牙/外放、词典笔原生扫描/TTS、穿戴传感器等 `FocusDomain`）深度融合；
  - 梳理工程化四大关键机制：「本体迁徙 vs 边缘孢子驻留」双模自适应、「先筑巢试跑（`DRY_RUN`）后移魂」零停机两阶段交接、基于单调递增 `epoch` 租约的心跳防脑裂与失联自动静音回退、以及继承《自进化准则》的显式授权与人格/记忆硬禁区边界。

## 2026-11-27 宿舍桌面外置摄像头方案确认与视角校准（待实施）
- 硬件摸底：外置 USB 摄像头 `HRY USB Camera`（`0edc:2050`，`/dev/v4l/by-id/usb-HRY_USB_Camera_20191109-video-index0`）已识别，支持 MJPEG 最高 1920×1080，与内置镜头天然隔离。
- 方案拍板：宿主机轻量 Camera Bridge 服务（类比 ADB/CDP 范式，抗热插拔）+ 单工具看桌面 + 群聊仅看图口述禁外发原图 + 主人私聊允许发送照片 + 无需隐私锁。
- 视角校准：机主已调整机位为 0° 平放桌面视角，实拍 [temp/desk_calib.jpg](temp/desk_calib.jpg) 确认方向完全正常（无倒立/镜像）、桌面与人物主体清晰无遮挡；当前仅完成方案与校准，尚未改动代码。

## 2026-11-27 拆分 `memo/Log.md` 为按周归档结构

- 原 `memo/Log.md` 累计 113 条记录（996 行 / ~146 KB，跨度 2026-10-22 ~ 2026-11-27），按 ISO 自然周拆分为 5 份归档存入 `memo/archive/`（`2026-W43` ~ `2026-W47`，每份 16–38 KB；避开 `.gitignore` 中的 `logs/` 规则）。
- `memo/Log.md` 保留顶部历史归档索引表与当前活跃周（`2026-W48`，2026-11-23 起）正文，兼容既有末尾追加习惯。
- 顺带修正原 `2026-12-20` 笔误日期为 `2026-11-20`（经 git 提交 `61b97f4` 时间 `2026-11-20 21:00` 核实），全文 113 条记录逐条比对零丢失。

## 2026-11-27 浏览器 CDP 服务常驻与自启动
- 新增用户级 systemd 服务 `~/.config/systemd/user/yuki-chrome.service`，以 `google-chrome` 监听 `127.0.0.1:9222` 并通过 `~/.cache/yuki-chrome-profile` 软链保留登录态。
- 已执行 `systemctl --user enable --now yuki-chrome.service`，验证服务状态 `active`、`enabled`，且 `http://127.0.0.1:9222/json/version` 正常响应。

## 2026-11-27 浏览器聚焦模式 v2 重构（操作链 + 原生无障碍树 HUD + 诊断头）
- `core/browser_driver.py`：`CdpSession` 捕获 HTTP ≥ 400 与 `loadingFailed` 失败请求并支持消费；新增 `wait_dom_content_loaded`、`wait_for`、`resolve_selector_point`、`resolve_backend_node_point`、`extract_structured`、`collect_ax_tree`，原有交互原语新增可选 `wait_stable` 控制以加速操作链中间步骤。
- `core/browser_tree.py`：新增 `build_ax_snapshot` 压缩 CDP 原生无障碍树并分配 `[e1] [e2]...` 句柄；`format_browser_tree` 整合 `[标签页]`、`[失败网络请求]` 诊断头与 `[无障碍结构树]`。
- `core/tools/tools_browser.py`、`core/tools/tools.py`、`core/focus/domains/browser.py`：重构 `browser_action` 支持 `steps` 声明式操作链批量执行（最多 15 步、中间步免快照、Fail-Fast 带现场快照）、`extract`/`wait_for` 动作、`observation`/`intention` 字段及 `#N`/`eN`/`css:`/`x,y` 四种统一目标定位。
- 验证：定向单测 `tests/test_browser_focus.py` + `tests/test_focus_contract.py` 33 passed，真实 CDP 9222 4 步操作链冒烟耗时 70ms 通过。

## 2026-11-27 rua-gemini 渠道换 Key 与模型

- `configs/config.yaml` 的 `rua-gemini` 渠道：`api_key` 换成机主新给的 `sk-q6TSS...ZMl`，模型由 `[按次]gemini-3.7-flash` 改为 `gemini-3.7-flash`。
- 原因：新 Key 下 `/v1/models` 只暴露 13 个普通模型 id，`[按次]` 前缀变体返回 `503 model_not_found`（渠道缺失），必须去掉前缀。
- 选型（单次 `reasoning_effort=high` 探活时延）：`gemini-3.7-flash` 3.5s、`gemini-3.8-flash` 4.1s、`gemini-3.6-flash` 4.1s、`gemini-2.5-flash-lite` 3.0s；`gemini-3.1-pro` 429、`gemini-3.5-flash` 502。取质量与时延折中的 `gemini-3.7-flash`（上游映射 `gemini-3.6-flash-ai`）。
- 校验：`core.config.loader.load_config()` 解析出 `rua-gemini | https://api.rua.chat/v1 | gemini-3.7-flash | True high True`。
- 补充操作链步间缓冲时延：`browser_action` 新增 `step_delay`（默认 `0.25s`，单步可用 `delay` 覆盖），在交互/导航类步骤后自动间隔，防止连续快操点空或吞键；`tests/test_browser_focus.py` 12 passed。
- 根治自动下滑坐标漂移（如 16personalities 连选多题）：`VIEWPORT_PROBE_JS` 缓存主帧活 DOM 引用 `window.__yukiNodes`，`click_at` 返回 `navigated` 仅在真正跳页/新开标签时清缓存；`resolve_dom_ref_point` / `resolve_backend_node_point` / `resolve_selector_point` 点击前自动等待平滑滚动停稳（60ms 采样 Δ≤2px，上限 450ms）并实时重算当前坐标；`tests/test_browser_focus.py` + `tests/test_focus_contract.py` 34 passed。

## 2026-11-27 生图模型切到 rua.chat

- `configs/config.yaml` 生图三项：`image_gen: "[24k]gpt-image-2.6-sunburst"`、`image_gen_url: https://api.rua.chat/v1`、`image_gen_api_key: sk-0HgV…QK1g`（原为 `amkr.sparrived.xyz` + `amkr_ak_…`）。
- 该 Key 的 `/v1/models` 里确认存在 `[24k]gpt-image-2.6-sunburst` 及 `gpt-image-2.6(-sunburst/-flare)`、`qwen-image-*`、`flux*` 等生图模型；注意聊天类 `[按次]` 前缀已失效，生图 `[24k]` 前缀有效。
- 校验：`cfg.IMAGE_GEN_MODEL/URL/API_KEY` 解析正常。生效仍需重启容器。

## 2026-12-11 Yuki Live2D 面部九宫格

- 用归档 Yuki 模型的头部 X/Y 参数（−30、0、+30）渲染九个姿态，统一放大裁切面部，输出 `output/yuki_face_9grid.png`（1936×1936）。已检查九格均有图像且互不重复。
