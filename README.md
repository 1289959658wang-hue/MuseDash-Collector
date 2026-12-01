# Muse Dash 独立数据采集包（可单独打包发给其他玩家）

本文件夹**完全独立于主训练仓库**，不需要安装 PyTorch / ONNX / CUDA，只需 Windows + Python 3.10+ + 两个轻量依赖（`mss`、`pillow`）。

## 1. 打包发送前注意（重要）

- 打包压缩发给别人时，请保持目录内干净：**不要把本机生成的 `.venv_rec/` 或 `recordings/` 一起压缩进去**（`.venv_rec` 内含本机绝对路径，换电脑必报错）。
- 接收方**必须先完整解压到一个普通文件夹**（如桌面、D 盘等，避开 `C:\Program Files\`），再双击 `.bat`。

## 2. 首次使用

1. 双击运行 `1_setup.bat`（自动创建独立小环境 `.venv_rec` 并安装 `mss`、`pillow`）。
2. 右键用记事本编辑 `3_start_record.bat`，修改两行配置：
   - `set PLAYER=你的名字`（建议英文/拼音/数字，避免和别人文件重名）
   - `set KEYS=按键1 按键2 按键3 按键4`
     - **四个键的顺序必须固定为：`[上轨副键 上轨主键 下轨主键 下轨副键]`**
     - 支持的特殊符号按键：`SPACE`、`LEFT`、`RIGHT`、`UP`、`DOWN`、`;`、`[`、`]`、`'`、`,`、`.`、`/`（若批处理遇到特殊字符问题，命令行可用 `SEMICOLON`、`LBRACKET`、`RBRACKET`）。
     - 若你平时只用两键（如 `F` 打上轨、`J` 打下轨），请填入不冲突的两个副键占位，例如 `E F J I`。

## 3. 校准截图框（16:9 / 16:10 自动识别）

1. 打开 Muse Dash 进入任意一首歌（停在打歌画面）。
2. 双击运行 `2_preview_roi.bat`，立刻切回游戏等待 2.5 秒，随后会生成：
   - `recordings/roi_preview_full.png`（带绿框全屏图）
   - `recordings/roi_preview_crop.png`（模型实际看到的 224x224 区域）
3. 确认绿框完整包含 **左侧判定圈 + 上下两条音符轨道 + 中右方来袭音符**。如有偏移，可在命令里加 `--roi X1 Y1 X2 Y2` 微调（范围 0~1）。

## 4. 开始录制与回传

1. 双击运行 `3_start_record.bat`（启动时为 `PAUSED` 暂停状态，不会录菜单画面）。
2. 切回 Muse Dash，**进入打歌画面后再按 `F9`** 开始 60fps 录制。
3. **一首歌结束回菜单 / 切歌前按 `F9` 暂停**，下一首歌开始后再按 `F9` 继续（每次恢复都会自动切分 `take`，不会混帧）。
4. 录完后按 **`F12`** 安全退出并写入 `recordings/<player>_<timestamp>/rhythm_manifest.jsonl`。
5. 把整个 `recordings/` 目录下生成的对应文件夹压缩发回，作者直接放入主工程 `data/rhythm_raw/` 即可合并训练。
