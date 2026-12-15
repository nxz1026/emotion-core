# systemd 单元说明

**唯一真相源**：本仓 `deploy/systemd/`（Phase 1.2 已从已退役的 Emotion-CPT 迁回本仓，修复了此前 4 处线上漂移）。

对账命令：

```bash
.venv/bin/python scripts/sync_systemd_units.py --check
```

架构测试 `tests/architecture/test_systemd_units.py` 直接校验 `deploy/systemd/` 下的全部 `.service` / `.timer`。
