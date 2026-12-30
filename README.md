# CineHub 私有影库播放器（Termux + OpenList）

仿 **VidHub** 风格的移动端私人视频播放器（PWA），**完全免费、无广告、无格式/次数限制**，专为 **手机 / 平板 / 电脑 + Termux OpenList NAS** 场景设计。

## 功能特性
- 首页「继续观看」轮播、推荐主卡、快速目录入口
- 影库支持 **海报网格 / 列表视图** 切换、面包屑导航、搜索与排序
- 多设备通过 NAS `data.json` **自动同步**观看进度、收藏与历史记录
- 播放器支持：**双击左右 ±10s、长按 2.0x 倍速、横滑进度、左侧上下滑调亮度、画中画、倍速、自动连播下一集**
- 可选 `ffmpeg` 实时转封装 **MKV/AVI → MP4** 给 iOS Safari 原生播放，并自动生成视频缩略图
- 内置一键唤起 **Outplayer / VLC**（自动对中文文件名和参数做 URL 编码）

## 一键部署到 Termux

1. SSH 登录你的 Termux 设备并安装依赖（`ffmpeg` 可选，推荐安装以支持 MKV 转封装与缩略图）：
   ```bash
   pkg update && pkg install git python ffmpeg tmux -y
   ```
2. 克隆仓库并启动：
   ```bash
   git clone https://github.com/GKeiChandsome/cinehub-nas-player.git
   chmod +x cinehub-nas-player/start.sh
   tmux new -s cinehub '~/cinehub-nas-player/start.sh'
   ```
   > 退出 tmux 保持后台运行：按 `Ctrl+B`，再按 `D`。

3. 手机/平板/电脑打开浏览器访问：
   ```text
   http://<你的NAS内网IP>:8090
   ```
   - 默认自动对接同一台设备上的 OpenList（`5244` 端口）。
   - iPhone / iPad 在 Safari 点击底部分享按钮 → **添加到主屏幕**，即可像原生 App 一样全屏使用！

## 环境变量（可选）
- `PORT`：Web 服务端口（默认 `8090`）
- `OPENLIST_URL`：OpenList 地址（默认 `http://127.0.0.1:5244`）

## 播放器手势
- **双击左/右侧**：快退 / 快进 10 秒
- **长按屏幕**：临时 `2.0x` 倍速
- **左右滑动**：精确拖动进度
- **左侧上下滑**：调节亮度遮罩
- **外部打开**：点击播放器右上角 **外部打开**，一键唤起 Outplayer / VLC 或复制完整编码直链
