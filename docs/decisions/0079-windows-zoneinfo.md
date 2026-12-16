# 0079 Windows 服务器的时区数据

2026-12-16 · 已采纳

## 背景

Windows 的 Python 3.9 和 3.12 在加载额度监控测试时都无法解析 `America/Los_Angeles`。只安装网页服务的依赖后，环境中缺少 IANA 时区数据。服务本身也使用 `zoneinfo` 处理站点时间和额度重置时间，缺少数据时可能退回本机时间。

## 决定

在 `server/requirements.txt` 中仅为 Windows 声明 `tzdata`。这样服务器安装和持续集成使用同一份依赖清单。Linux 和 macOS 沿用原有时区来源。

## 验证

保留原有时区断言，运行 Windows 两个 Python 版本的服务端测试。其他平台可在隔离环境中安装 `tzdata` 并将 `PYTHONTZPATH` 设为空字符串，验证缺少系统时区数据时的解析结果。
