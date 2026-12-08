# Contributing · 贡献指南

请先查看 [README](README.md) 和[技术架构](docs/ARCHITECTURE.md)。在 Windows x64 使用 Python 3.12，在临时目录设置 `HAKIMI_DOCK_DATA_DIR` 做测试。提交前执行 `python -m unittest discover -v`；修改打包时另跑 `build_win64.ps1` 和 `scripts/smoke_package.py`。

Please open a pull request with its purpose, reproduction or verification steps, and relevant Windows, monitor, and DPI details. Submit only redacted logs or synthetic fixtures. For a new dependency or asset, record its exact version or origin and the redistribution license. By submitting a contribution, you confirm you have the right to contribute it under the license stated in this repository.

安全问题请通过 [SECURITY.md](SECURITY.md) 所述渠道私下报告。
