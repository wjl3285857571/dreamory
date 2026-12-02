# 发布清单（GitHub + PyPI）

> 照着顺序一步步做。**任何 `git push` / 发布动作都由仓库所有者亲自执行**，本清单只备好
> 命令与步骤，不含任何真实凭证。

## 0. 发布前敏感扫描自查（先做，全绿再往下）

```bash
cd ~/Projects/hermes-dreaming-provider-public

# 1) 私有同步层与历史文档不残留
find . -type d \( -name scripts -o -name __pycache__ -o -name .pytest_cache -o -name dist -o -name build \) -prune -o -type f -print \
  | xargs grep -nE 'sync_peer|/Users/|/home/|ghp_|gho_|sk-[A-Za-z0-9]{16,}|AIza|BEGIN [A-Z ]*PRIVATE KEY|192\.168\.|10\.[0-9]+\.[0-9]+\.[0-9]+|172\.(1[6-9]|2[0-9]|3[01])\.' 2>/dev/null || true

# 2) 构建产物内也不残留（构建后执行）
python -m build
python - <<'PY'
import glob, tarfile, zipfile, re
pat = re.compile(r'sync_peer|/Users/|/home/|ghp_|sk-[A-Za-z0-9]{16,}|AIza|BEGIN [A-Z ]*PRIVATE KEY')
for w in glob.glob("dist/*.whl"):
    with zipfile.ZipFile(w) as z:
        for n in z.namelist():
            if not n.endswith((".pyc", "/")):
                if pat.search(z.read(n).decode("utf-8", "replace")):
                    print("HIT wheel", w, n)
for s in glob.glob("dist/*.tar.gz"):
    with tarfile.open(s) as t:
        for m in t.getmembers():
            if m.isfile() and not m.name.endswith(".pyc"):
                if pat.search(t.extractfile(m).read().decode("utf-8", "replace")):
                    print("HIT sdist", s, m.name)
PY
```

期望：**两条命令都 0 命中**。有命中 → 先清干净，别往下走。

## 1. 建仓（GitHub 网页）

1. 登录 GitHub → New repository。
2. 名字：`hermes-dreaming-provider`；描述一句话：「会做梦的记忆提供方（Hermes / MCP / hooks 三档接入）」。
3. 可见性：**Public**。
4. **不要勾**「Add a README file」「Add .gitignore」「Choose a license」——本地已有这三样，勾了会冲突。
5. Create repository。

## 2. 本地初始化与首推

> **本地 `init` + `commit` 已在准备阶段完成**（本次交付已含一个本地提交，未 push）。你只需
> 补 `remote` 并首推。下面列出从零开始的全流程命令，已完成的步骤可跳过：

```bash
cd ~/Projects/hermes-dreaming-provider-public
git init -b main                                  # 已完成，可跳过
git add -A                                        # 已完成，可跳过
git commit -m "feat: dreaming memory layer — core + three adapter tiers"   # 已完成，可跳过
git remote add origin git@github.com:<你的账号>/hermes-dreaming-provider.git
git push -u origin main
```

> 首推前再确认 `.gitignore` 已忽略 `dist/`、`build/`、`*.egg-info/`、`__pycache__/`、
> `.pytest_cache/`。首推只推源码与文档，不推构建产物与缓存。

## 3. 标签与 Release

```bash
git tag -a v0.1.0 -m "v0.1.0 — 首个公开版"
git push origin v0.1.0
```

然后在 GitHub 该仓库 → Releases → Draft a new release → 选 `v0.1.0`，标题写版本号，
正文放一段简介 + 三档能力对照表截图（见第 6 节）。

## 4. 发布到 PyPI

```bash
python -m pip install build twine      # 本机装构建与上传工具（一次性）
cd ~/Projects/hermes-dreaming-provider-public
rm -rf dist build *.egg-info           # 清掉旧产物
python -m build                        # 产出 dist/*.whl + dist/*.tar.gz
twine upload dist/*                    # 用你自己的 PyPI 账号与 token
```

> **不要在本文件或任何仓库文件里写真实 token**。`twine upload` 时按提示输入用户名，token
> 用 `TWINE_USERNAME=__token__ TWINE_PASSWORD=<你的 token> twine upload dist/*` 或
> `~/.pypirc` 配置（`~/.pypirc` 本身也不进仓库）。

上传前务必确认：wheel 只含 `core` + `adapters`（不含 `adapters/hermes`、不含私有同步层），
sdist 白名单只含 `core` / `adapters` / `examples` / `docs/CORE_API.md`。

## 5. 发包前敏感扫描自查（再做一遍）

回到第 0 节，对最终 `dist/` 产物 + 仓库源码跑一遍，确认 0 命中后再 `twine upload`。

## 6. 社区宣传素材（只给建议，不代发）

- **一句话简介**：「一个会做梦的记忆层：白天记原文、夜间做一场梦、关卡把关提交。」
- **首屏图**：截 README 开头的三档能力对照表（Hermes 原生 / hooks / MCP），配一句
  「同一套 core，三种宿主，降级点如实标」。
- **发布渠道建议**：README 首屏 + Release 正文 + 相关社区（如 Hermes / Claude Code / MCP
  相关讨论区）。文案自拟，**发布动作由你本人执行**，这里不代发。

## 7. 回滚 / 撤回 / 下架

发现发错了、或者产物含敏感内容时：

```bash
# 删远程 tag（并同步提示其他协作者）
git push origin :refs/tags/v0.1.0        # 删除远程 tag
git tag -d v0.1.0                        # 删除本地 tag

# 撤 GitHub Release：网页 → Releases → 该版本 → Delete（或 Edit → 撤回发布说明）

# 撤回已推的提交（有他人已拉取时不建议 force-push，改用 revert）
git revert <commit> && git push origin main

# 下架 PyPI 版本（会不可逆地让该版本对公众不可见，谨慎）
python -m pip install twine && twine ...   # 或登录 pypi.org → 项目 → 对应版本 → Delete
```

> PyPI 下架后同一版本号**不能重新上传**，需要换新版本号（如 `v0.1.1`）重新发。
> 涉及生产环境（真实 Hermes / 已部署实例）的步骤，**需仓库所有者在场**再操作。
