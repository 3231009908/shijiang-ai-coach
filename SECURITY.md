# Security and privacy

## Keep recordings private

Recordings, transcripts, SQLite databases, generated reports, model weights,
and full research corpora are excluded by `.gitignore`. Curated public fixtures
belong under `examples/`; README screenshots belong under `docs/images/`.

## Keep credentials out of files

Use environment variables for all cloud credentials:

- `DEEPSEEK_API_KEY`
- `DASHSCOPE_API_KEY`
- `ALIYUN_BAILIAN_WORKSPACE_ID`

Never commit `server/config/asr.yaml`, `server/config/llm.yaml`,
`server/config/llm_api.yaml`, `.env`, private keys, or signed OSS URLs.

If a credential is exposed, revoke or rotate it at the provider immediately,
remove it from the entire Git history, and review provider access logs. Deleting
the current file alone is not sufficient.

## Reporting a vulnerability

Before the project has a dedicated security contact, please avoid opening a
public issue containing exploit details, credentials, recordings, or personal
data. Contact the repository owner privately through their GitHub profile.
