# GitHub & PyPI Setup (manual steps)

The v1.0.0 release was pushed to `main` and tagged `v1.0.0`. Complete these one-time settings in the GitHub and PyPI UIs.

## GitHub repository settings

Open [https://github.com/laithtak/Quorum/settings](https://github.com/laithtak/Quorum/settings):

| Setting | Value |
|---------|-------|
| **Description** | Multi-model AI deliberation — models debate before responding |
| **Topics** | `ai`, `llm`, `multi-agent`, `deliberation`, `openai`, `anthropic`, `python`, `fastapi` |
| **Website** | (optional) `https://github.com/laithtak/Quorum#readme` |
| **Visibility** | Public (if not already) |

### Features

- Enable **Issues**
- Enable **Discussions** (optional, for Q&A)

### Branch protection (`main`)

Settings → Branches → Add rule:

- Require status checks: **CI** (`test` job)
- Require branches to be up to date before merging

### Social preview

The repo root `quorum-header.png` is suitable as the Open Graph image (Settings → General → Social preview).

### `gh` CLI (optional)

If you install [GitHub CLI](https://cli.github.com/):

```bash
gh auth login
gh repo edit laithtak/Quorum \
  --description "Multi-model AI deliberation — models debate before responding" \
  --add-topic ai --add-topic llm --add-topic multi-agent \
  --add-topic deliberation --add-topic openai --add-topic anthropic \
  --add-topic python --add-topic fastapi
```

## PyPI trusted publishing

The `council-ai` project on public PyPI is unrelated to Quorum. Do not register a trusted publisher for that name, re-tag to retry publishing under it, or link its PyPI badge from this repository.

Before publishing Quorum to PyPI, choose a distinct distribution name, update the `[project].name` in `council-ai/pyproject.toml`, and configure trusted publishing for that new name. The `council` command and Python import can stay unchanged. Until then, use the [source install](README.md#install-from-source).

## Docker (GHCR)

The release workflow also pushes `ghcr.io/laithtak/quorum:latest` and `:v1.0.0`. Ensure **Actions** write permission is enabled (Settings → Actions → General → Workflow permissions → Read and write).

## Good first issues (optional)

Add label `good first issue` and create starter issues, e.g.:

- Add confidence scoring per counselor
- Add DeepSeek provider
- YAML config support via optional `pyyaml` extra
