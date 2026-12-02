## 改动说明

<!-- 一句话：这个 PR 做了什么、为什么 -->

## 测试证据

<!-- 跑过哪些命令、真实输出（贴关键结果，不要只说"应该可以"） -->

```bash
pytest tests/ -q
```

## 红线自查

- [ ] 无真实个人路径（`/Users/`、`/home/`、Windows 盘符）
- [ ] 无姓名 / 称呼
- [ ] 无密钥凭证（`sk-`、`ghp_`、`AIza`、`Bearer `、`PRIVATE KEY`、长 base64）
- [ ] 无内网 IP 与主机名
- [ ] 无真实邮箱（`SECURITY.md` 用占位邮箱、`LICENSE` 版权署名除外）
- [ ] 私有同步层（`scripts/`）不进包：wheel 只打 `core` + `adapters`，sdist 白名单不含私有层

## 关联 issue

<!-- 有则填，如 closes #123 -->
